"""Ordered PostgreSQL journal shared by ordinary transactions, bootstrap and peer imports."""
from __future__ import annotations

import json
import uuid

from sqlalchemy import case, func, null, select, text

from pga.db.models import MeshEvent, MeshPeerState
from .codec import apply_ops, snapshot_ops, tables

# All appenders take the same transaction lock *before* allocating a journal offset.
# Otherwise another connection can commit a higher BIGSERIAL and strand a slow write behind a cursor.
LOCK = 194773201
IMPORT_LOCK = LOCK + 1
SETUP_LOCK = LOCK + 2
SELF = "@local"

CAPTURE = """
CREATE OR REPLACE FUNCTION pga_mesh_capture() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    obj jsonb; pk jsonb; op jsonb; pos bigint; ident text; old_pk jsonb; roots jsonb;
BEGIN
    IF current_setting('pga.applying', true) = 'yes' THEN RETURN NULL; END IF;
    obj := CASE WHEN TG_OP = 'DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
    IF TG_TABLE_NAME = 'glossary_entries' AND obj->>'origin' = 'seed' THEN RETURN NULL; END IF;
    SELECT jsonb_object_agg(k,obj->k) INTO pk FROM unnest(TG_ARGV) k;
    op := jsonb_build_object('table',TG_TABLE_NAME,'pk',pk,'op','delete');
    IF TG_OP <> 'DELETE' THEN
        op := op || jsonb_build_object('op','upsert','row',obj);
    END IF;
    IF TG_OP = 'UPDATE' THEN
        SELECT jsonb_object_agg(k,to_jsonb(OLD)->k) INTO old_pk FROM unnest(TG_ARGV) k;
        IF old_pk <> pk THEN RAISE EXCEPTION 'changing a mesh primary key requires delete + insert'; END IF;
    END IF;
    PERFORM pg_advisory_xact_lock(194773201);
    pos := nullif(current_setting('pga.batch',true),'')::bigint;
    IF pos IS NULL THEN
        SELECT peer_name, watermarks INTO STRICT ident, roots FROM mesh_peer_state WHERE peer_node_id='@local';
        pos := nextval(pg_get_serial_sequence('mesh_events','seq'));
        INSERT INTO mesh_events(seq,event_id,origin_node_id,origin_seq,hlc_ms,kind,payload,created_at)
        VALUES(pos,gen_random_uuid(),ident,pos,0,'db_batch',jsonb_build_object('ops',jsonb_build_array(op),'roots',roots),now());
        PERFORM set_config('pga.batch',pos::text,true);
    ELSE
        UPDATE mesh_events SET payload=jsonb_set(payload,'{ops}',(payload->'ops') || jsonb_build_array(op)) WHERE seq=pos;
    END IF;
    RETURN NULL;
END $$;
"""


def lock(session):
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK})


def append(session, node, kind, payload, wire=None):
    lock(session)
    seq = session.scalar(text("SELECT nextval(pg_get_serial_sequence('mesh_events','seq'))"))
    event = MeshEvent(seq=seq, event_id=uuid.UUID(wire["event_id"]) if wire else uuid.uuid4(),
                      origin_node_id=wire["origin_node_id"] if wire else node,
                      origin_seq=wire["origin_seq"] if wire else seq, hlc_ms=0, kind=kind, payload=payload)
    session.add(event)
    session.flush()
    return event


def _capture_trigger(session, name, table):
    keys = ",".join("'" + c.name + "'" for c in table.primary_key)
    # Row images are queued in statement order. The journal offset is allocated
    # at commit, after application work and row locks, including on slow jobs.
    session.execute(text(f'''CREATE CONSTRAINT TRIGGER pga_mesh_change
        AFTER INSERT OR UPDATE OR DELETE ON "{name}"
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        WHEN (current_setting('pga.applying', true) IS DISTINCT FROM 'yes')
        EXECUTE FUNCTION pga_mesh_capture({keys})'''))


def initialize(session, cfg, files):
    roots = {name: str(path) for name, path in files.folders.items()}
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SETUP_LOCK})
    state = session.get(MeshPeerState, SELF)
    if state:
        if state.peer_name != cfg.node_id:
            raise ValueError("mesh.yaml node_id differs from this database's recorded identity")
        legacy = session.execute(text("""
            SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            WHERE t.tgname='pga_mesh_change' AND NOT t.tginitdeferred
              AND pg_table_is_visible(c.oid) ORDER BY c.relname
        """)).scalars().all()
        for name in legacy:
            table = tables()[name]
            session.execute(text(f'DROP TRIGGER pga_mesh_change ON "{name}"'))
            _capture_trigger(session, name, table)
        lock(session)
        state.watermarks = roots
        return
    # Triggers, consistent seed and identity become visible together.
    names = ", ".join('"' + name + '"' for name in tables())
    session.execute(text(f"LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE"))
    lock(session)
    session.add(MeshPeerState(peer_node_id=SELF, peer_name=cfg.node_id, peer_url="", watermarks=roots))
    session.flush()
    session.execute(text(CAPTURE))
    for name, table in tables().items():
        _capture_trigger(session, name, table)
        for chunk in chunks(snapshot_ops(session, table), 64):
            append(session, cfg.node_id, "db_batch", {"ops": chunk, "roots": roots})


def chunks(items, size):
    from itertools import islice
    it = iter(items)
    while batch := list(islice(it, size)):
        yield batch


def latest(session):
    return session.scalar(select(func.max(MeshEvent.seq))) or 0


class MissingEventBody(ValueError):
    """A recipient requested references but its local journal needs a full event."""


def page(session, since, known_origin=None):
    # Across a relay, one request per small file can take hours on a first sync.
    # Stream ordered rows from PostgreSQL so a batch of large files never has to
    # fit in RAM. An individually large event is still returned on its own.
    payload = MeshEvent.payload
    if known_origin:
        # A replica frequently returns thousands of events originally emitted
        # by the requester. Transfer their IDs until a requester asks for bodies.
        payload = case((MeshEvent.origin_node_id == known_origin, null()), else_=payload)
    query = (select(MeshEvent.seq, MeshEvent.event_id, MeshEvent.origin_node_id, MeshEvent.origin_seq,
                    MeshEvent.kind, payload.label("payload")).where(MeshEvent.seq > since).order_by(MeshEvent.seq)
             .limit(64).execution_options(yield_per=1))
    events = []
    size = 0
    with session.execute(query) as rows:
        for row in rows:
            if row.payload is None:
                cost = 256
            elif row.kind == "file_put":
                cost = len(row.payload["content"]) + len(row.payload["rel"]) + 512
            else:
                cost = len(json.dumps(row.payload, ensure_ascii=True)) + 256
            if events and size + cost > 2 * 1024 * 1024:
                break
            events.append({"seq": row.seq, "event_id": str(row.event_id), "origin_node_id": row.origin_node_id,
                           "origin_seq": row.origin_seq, "kind": row.kind if row.payload is not None else "reference",
                           "payload": row.payload})
            size += cost
            if size >= 2 * 1024 * 1024:
                break
    return events


def receive(session, node, peer_id, url, events, files):
    # Serialize incoming pages for deduplication while allowing unrelated local
    # transactions to publish. Apply row changes before taking the journal lock.
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": IMPORT_LOCK})
    state = session.get(MeshPeerState, peer_id)
    if state is None:
        state = MeshPeerState(peer_node_id=peer_id, peer_name=peer_id, peer_url=url, last_remote_seq=0)
        session.add(state)
    state.peer_url = url
    changed = False
    session.execute(text("SELECT set_config('pga.applying','yes',true)"))
    from pga.db.types import utcnow
    pending = {}
    for wire in events:
        if wire["seq"] <= state.last_remote_seq:
            continue
        known = session.scalar(select(MeshEvent.seq).where(MeshEvent.event_id == uuid.UUID(wire["event_id"])))
        if known is None and wire["event_id"] not in pending:
            kind, payload = wire["kind"], wire["payload"]
            if kind == "reference":
                raise MissingEventBody("the local journal needs the full event")
            changed = True
            if kind == "db_batch":
                apply_ops(session, payload["ops"], payload["roots"], files.folders)
            elif kind not in ("file_put", "file_delete"):
                raise ValueError("incompatible mesh event")
            pending[wire["event_id"]] = wire
        state.last_remote_seq = wire["seq"]
    for wire in pending.values():
        event = append(session, node, wire["kind"], wire["payload"], wire)
        if event.kind.startswith("file_"):
            files.queue(session, event)
    state.last_sync_at = utcnow()
    state.status = "online"
    return changed
