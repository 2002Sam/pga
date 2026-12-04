"""Two independent PostgreSQL schemas and real loopback HTTP servers, with no live PGA data."""
import contextlib
import socket
import threading
import time
import uuid

import httpx
import pytest
import uvicorn
from unittest.mock import patch
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.orm import sessionmaker

from pga.db.models import AgentRun, Base, MeshEvent, PermissionPolicy, User
from pga.mesh import sync
from pga.mesh.config import MeshConfig, PeerConfig
from pga.mesh.files import Files
from pga.mesh.hub import MeshHub
from pga.api.app import create_app
from tests.conftest import TEST_DB


@contextlib.contextmanager
def node(tmp_path, name):
    schema = "mesh_test_" + uuid.uuid4().hex
    admin = create_engine(TEST_DB)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(TEST_DB, connect_args={"options": f"-csearch_path={schema}"})
    try:
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        cfg = MeshConfig(enabled=True, node_id=name, mesh_token="t" * 32, poll_seconds=.2)
        yield MeshHub(factory, cfg, Files(tmp_path / name))
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@contextlib.contextmanager
def serving(hub, sock):
    with patch("pga.mesh.config.load_mesh_config", return_value=hub.cfg), patch("pga.mesh.hub.MeshHub", return_value=hub):
        app = create_app(session_factory=hub.factory)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    try:
        wait(lambda: server.started)
        yield "http://127.0.0.1:" + str(sock.getsockname()[1])
    finally:
        server.should_exit = True
        t.join(10)
        sock.close()


def wait(condition):
    deadline = time.monotonic() + 8
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("mesh did not converge")
        time.sleep(.05)


def test_journal_two_nodes(tmp_path):
    with node(tmp_path, "alpha") as a, node(tmp_path, "beta") as b:
        with a.factory.begin() as s:
            policy = PermissionPolicy(rules={})
            user = User(permission_policy=policy)
            s.add(user)
            s.flush()
            uid = user.id
        rel = "notes/pad/example/pad.md"
        f = a.files.resolve(rel)
        f.parent.mkdir(parents=True)
        f.write_text("before joining")
        sock_a, sock_b = socket.socket(), socket.socket()
        sock_b.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock_a.bind(("127.0.0.1", 0))
        sock_b.bind(("127.0.0.1", 0))
        other = f"http://127.0.0.1:{sock_b.getsockname()[1]}"
        a.cfg.peers = [PeerConfig(url=other)]
        with serving(a, sock_a) as url:
            assert httpx.get(url + "/v1/mesh/events", trust_env=False).status_code == 403
            b.cfg.peers = [PeerConfig(url=url)]
            with serving(b, sock_b), httpx.Client(trust_env=False) as client:
                g = b.files.resolve(rel)
                wait(lambda: g.exists() and g.read_text() == "before joining")
                with b.factory.begin() as s:
                    assert s.get(User, uid) is not None
                with a.factory() as s:
                    s.execute(update(User).where(User.id == uid).values(locale="rollback"))
                    s.rollback()
                with a.factory.begin() as s:
                    with s.begin_nested() as inner:
                        s.execute(update(User).where(User.id == uid).values(locale="discard"))
                        inner.rollback()
                    run = AgentRun(user_id=uid, workflow="ask", agent="test", pattern="single", step="answer",
                                   adapter="fake", status="SUCCEEDED", prompt="hello", output="world")
                    s.add(run)
                    s.execute(update(User).where(User.id == uid).values(locale="fr"))
                    s.flush()
                    rid = run.id
                def delivered():
                    with b.factory() as s:
                        return s.get(AgentRun, rid) is not None
                wait(delivered)
                with b.factory.begin() as s:
                    assert s.get(User, uid).locale == "fr"
                    s.execute(update(AgentRun).where(AgentRun.id == rid).values(output="return"))
                g.unlink()
                wait(lambda: not tracked(b, rel))
                wait(lambda: not f.exists())
                with a.factory() as s:
                    assert s.get(AgentRun, rid).output == "return"
                    assert all("rollback" not in str(p) and "discard" not in str(p)
                               for p in s.scalars(select(MeshEvent.payload)))
                notes = f"/v1/users/{uid}/chats/note"
                result = client.post(url + notes, json={"text": "from the normal API"})
                result.raise_for_status()
                key = result.json()["key"]
                detail = other + f"/v1/users/{uid}/chats/{key}"
                wait(lambda: any(t["text"] == "from the normal API" for t in client.get(detail).json().get("turns", [])))
                assert client.get(other + "/mobile/").status_code == 200
                assert client.get(other + "/mobile/mobile.webmanifest").json()["scope"] == "/mobile/"
                from pga.agents import live
                lid = live.start("mesh-test", tags={"conversation": f"{uid}:{key}"})
                try:
                    remote_id = f"alpha~{lid}"
                    wait(lambda: any(row["id"] == remote_id for row in client.get(other + "/v1/agents/live").json()))
                    assert client.post(other + f"/v1/agents/live/{remote_id}/stop").json()["stopping"] == lid
                    assert live.stopped(lid)
                finally:
                    live.finish(lid, False)
            # Subsequent edits and file versions while B is down arrive after its restart.
            with a.factory.begin() as s:
                s.execute(update(AgentRun).where(AgentRun.id == rid).values(output="while offline"))
            f.write_text("restored")
            wait(lambda: tracked(a, rel))
            reopened = MeshHub(b.factory, b.cfg, b.files)
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", int(other.rsplit(":", 1)[1])))
            with serving(reopened, sock):
                wait(lambda: g.exists() and g.read_text() == "restored")
                with b.factory() as s:
                    assert s.get(AgentRun, rid).output == "while offline"
                # Replaying an entire old page from a relay only acknowledges known IDs.
                with a.factory() as source, b.factory.begin() as target:
                    before = sync.latest(target)
                    sync.receive(target, "beta", "test-relay", "loopback", sync.page(source, 0), b.files)
                    assert sync.latest(target) == before


def tracked(hub, path):
    from pga.db.models import MeshFile
    with hub.factory() as s:
        return bool(s.get(MeshFile, path))



def test_background_run_leaves_dispatch_and_commit_order_free(tmp_path):
    with node(tmp_path, "concurrent") as hub:
        with hub.factory.begin() as s:
            user = User(permission_policy=PermissionPolicy(rules={}))
            s.add(user)
            s.flush()
            uid = user.id
        hub.initialize()
        # Simulate an installation created with the former immediate trigger.
        with hub.factory.begin() as s:
            s.execute(text("DROP TRIGGER pga_mesh_change ON agent_runs"))
            s.execute(text("CREATE TRIGGER pga_mesh_change AFTER INSERT OR UPDATE OR DELETE ON agent_runs "
                           "FOR EACH ROW EXECUTE FUNCTION pga_mesh_capture('id')"))
            since = sync.latest(s)
        hub.initialize()
        with hub.factory.begin() as slow:
            slow.add(AgentRun(user_id=uid, workflow="background", agent="test", pattern="single",
                              step="run", adapter="fake", status="RUNNING"))
            slow.flush()
            # An agent can stay here waiting for an external model for minutes.
            with hub.factory.begin() as manager:
                manager.execute(text("SET LOCAL lock_timeout = '1s'"))
                user = manager.get(User, uid)
                manager.refresh(user, with_for_update={"key_share": True})
                user.preferences = {"dispatched": True}
            with hub.factory() as reader:
                first, = sync.page(reader, since)
                assert first["payload"]["ops"][0]["table"] == "users"
        with hub.factory() as reader:
            second, = sync.page(reader, first["seq"])
            assert second["payload"]["ops"][0]["table"] == "agent_runs"


def test_paths_and_credentials(tmp_path):
    files = Files(tmp_path)
    for path in ["notes/pad/../../bad", "/etc/hosts", ".env", "workspaces/.git/config", "notes/pad/private\\file"]:
        with pytest.raises(ValueError):
            files.resolve(path)
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "pad").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        files.resolve("notes/pad/file")
    with pytest.raises(ValueError):
        PeerConfig(url="http://insecure.example")


def test_third_node_can_catch_up_from_relay_without_origin(tmp_path):
    with node(tmp_path, "source") as a, node(tmp_path, "relay") as b, node(tmp_path, "new") as c:
        for hub in (a, b, c):
            hub.initialize()
        with a.factory.begin() as s:
            user = User(permission_policy=PermissionPolicy(rules={}))
            s.add(user)
            s.flush()
            uid = user.id
        rel = "workspaces/chat/uploads/example.txt"
        path = a.files.resolve(rel)
        path.parent.mkdir(parents=True)
        path.write_text("first")
        a.files.scan(a.factory, a.cfg.node_id)
        path.write_text("second version")
        a.files.scan(a.factory, a.cfg.node_id)

        def replicate(src, dest):
            url = "http://127.0.0.1/" + src.cfg.node_id
            since = 0
            while True:
                with src.factory() as s:
                    events = sync.page(s, since)
                if not events:
                    break
                dest.store(src.cfg.node_id, url, events)
                since = events[-1]["seq"]
            dest.files.scan(dest.factory, dest.cfg.node_id)

        replicate(a, b)
        replicate(b, c)
        assert c.files.resolve(rel).read_text() == "second version"
        with c.factory() as s:
            assert s.get(User, uid) is not None
        with a.factory() as s:
            count = sync.latest(s)
        replicate(c, a)
        with a.factory() as s:
            assert sync.latest(s) == count


def test_journal_batches_small_files_and_preserves_large_event_order(tmp_path):
    # A large file between small ones must not disappear at the byte boundary.
    with node(tmp_path, "pages") as hub:
        hub.initialize()
        with hub.factory.begin() as session:
            since = sync.latest(session)
            for content in ("a", "b", "c" * (2 * 1024 * 1024), "d"):
                sync.append(session, "pages", "file_put", {"rel": "workspaces/demo/file.txt", "content": content})
        with hub.factory() as session:
            small = sync.page(session, since)
            assert [e["payload"]["content"] for e in small] == ["a", "b"]
            large = sync.page(session, small[-1]["seq"])
            assert len(large) == 1 and len(large[0]["payload"]["content"]) == 2 * 1024 * 1024
            last = sync.page(session, large[0]["seq"])
            assert [e["payload"]["content"] for e in last] == ["d"]


def test_echo_references_require_the_recipient_to_have_the_original(tmp_path):
    with node(tmp_path, "source") as src, node(tmp_path, "other") as dest:
        src.initialize()
        dest.initialize()
        with src.factory.begin() as session:
            since = sync.latest(session)
            sync.append(session, "source", "file_delete", {"rel": "workspaces/demo/missing.txt"})
        with src.factory() as session:
            refs = sync.page(session, since, known_origin="source")
            full = sync.page(session, since)
        assert refs[0]["kind"] == "reference" and refs[0]["payload"] is None
        with pytest.raises(sync.MissingEventBody):
            dest.store("source", "fixture", refs)
        assert dest.cursor("fixture")[1] == 0
        dest.store("source", "fixture", full)
        assert dest.cursor("fixture")[1] == refs[-1]["seq"]
