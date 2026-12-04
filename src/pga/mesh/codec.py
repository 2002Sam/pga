"""Wire format for database rows. Unknown schema or constraint conflicts stop replication."""
from __future__ import annotations

import uuid
from datetime import datetime
from functools import lru_cache

from sqlalchemy import DateTime, Uuid, delete, select
from sqlalchemy.dialects.postgresql import insert

from pga.db.models import Base

LOCAL_TABLES = {"jobs", "snapshots", "quota_states", "translation_cache", "audit_log", "usage_records",
                "mesh_events", "mesh_invitations", "mesh_peer_state", "mesh_files", "linked_agents", "agent_conversations"}
# Provider activity imported from this machine and its credentials stays local.


@lru_cache(maxsize=1)
def tables():
    return {t.name: t for t in Base.metadata.sorted_tables if t.name not in LOCAL_TABLES}


PATH_KEYS = {"path", "file", "files", "images", "workspace", "cwd", "working_directory", "paths"}


def local_paths(value, key, roots, folders):
    if isinstance(value, dict):
        return {k: local_paths(v, k, roots, folders) for k, v in value.items()}
    if isinstance(value, list):
        return [local_paths(v, key, roots, folders) for v in value]
    if key in PATH_KEYS and isinstance(value, str):
        for name, source in roots.items():
            if name in folders and source and (value == source or value.startswith(source + "/")):
                rel = value[len(source):].lstrip("/")
                if ".." not in rel.split("/"):
                    return str(folders[name] / rel)
    return value


def apply_ops(session, ops, roots, folders):
    for op in ops:
        table = tables()[op["table"]]
        pk = op["pk"]
        if set(pk) != {col.name for col in table.primary_key}:
            raise ValueError("incompatible mesh primary key")
        if op["op"] == "delete":
            session.execute(delete(table).where(*(table.c[k] == v for k, v in pk.items())))
            continue
        row = dict(op["row"])
        if op["op"] != "upsert" or set(row) != set(table.c.keys()) or any(row[k] != v for k,v in pk.items()):
            raise ValueError("incompatible mesh row")
        if table.name == "agent_runs":
            row["job_id"] = None
        row = local_paths(row, None, roots, folders)
        for col in table.c:
            value = row[col.name]
            if value is not None and isinstance(col.type, DateTime):
                row[col.name] = datetime.fromisoformat(value)
            elif value is not None and isinstance(col.type, Uuid):
                row[col.name] = uuid.UUID(value)
        stmt = insert(table).values(row)
        local_columns = {"job_id"} if table.name == "agent_runs" else set()
        updates = {c.name: stmt.excluded[c.name] for c in table.c if c.name not in pk and c.name not in local_columns}
        stmt = (stmt.on_conflict_do_update(index_elements=list(pk), set_=updates)
                if updates else stmt.on_conflict_do_nothing(index_elements=list(pk)))
        session.execute(stmt)


def snapshot_ops(session, table):
    """Bootstrap from PostgreSQL's own JSON representation (identical to the trigger)."""
    from sqlalchemy import func
    rows = session.scalars(select(func.to_jsonb(table.table_valued())).select_from(table)).all()
    rows = [r for r in rows if not (table.name == "glossary_entries" and r["origin"] == "seed")]
    parents = [f for f in table.foreign_keys if f.column.table is table]
    if parents:
        # Self references can point to older or newer rows. Bootstrap in dependency order.
        emitted = set()
        while rows:
            remaining = []
            for row in rows:
                if all(row[f.parent.name] is None or row[f.parent.name] in emitted for f in parents):
                    yield _upsert(table, row)
                    emitted.add(row[next(iter(table.primary_key)).name])
                else:
                    remaining.append(row)
            if len(remaining) == len(rows):
                raise ValueError(f"cyclic bootstrap references in {table.name}")
            rows = remaining
    else:
        for row in rows:
            yield _upsert(table, row)


def _upsert(table, row):
    return {"op": "upsert", "table": table.name, "pk": {c.name: row[c.name] for c in table.primary_key}, "row": row}
