"""Pair three independent PostgreSQL nodes over actual loopback-only iroh QUIC."""
import asyncio
import socket
import uuid
from contextlib import AsyncExitStack, asynccontextmanager, ExitStack
from unittest.mock import patch

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

iroh = pytest.importorskip("iroh")

from pga.api.app import create_app
from pga.db.models import PermissionPolicy, User
from pga.mesh import iroh_pair
from pga.mesh.config import load_mesh_config
from pga.mesh.hub import router as mesh_router
from pga.mesh.iroh_runtime import IrohRuntime, identity, join_using, operator_command
from pga.mesh.iroh_transport import IrohTransport
from tests.test_mesh import node


def udp_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return "127.0.0.1:" + str(sock.getsockname()[1])


async def eventually(fn, timeout=14):
    async with asyncio.timeout(timeout):
        while not fn():
            await asyncio.sleep(.05)


@asynccontextmanager
async def online(hub):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        hub.iroh.port = sock.getsockname()[1]
        app = create_app(session_factory=hub.factory)
        app.state.mesh = hub
        app.state.mesh_setup_lock = asyncio.Lock()
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await eventually(lambda: server.started)
            await hub.start()
            await eventually(lambda: hub.iroh.ready)
            yield hub
        finally:
            await hub.close()
            server.should_exit = True
            await task


@asynccontextmanager
async def online_with_split_mesh_port(hub):
    """Serve PGA controls and temporary mesh events on distinct authenticated ALPN targets."""
    with socket.socket() as app_sock, socket.socket() as mesh_sock:
        app_sock.bind(("127.0.0.1", 0))
        mesh_sock.bind(("127.0.0.1", 0))
        app_url = "http://127.0.0.1:" + str(app_sock.getsockname()[1])
        hub.iroh.port = app_sock.getsockname()[1]
        hub.iroh.sync_port = mesh_sock.getsockname()[1]
        assert hub.iroh.port != hub.iroh.sync_port

        app = create_app(session_factory=hub.factory)
        app.state.mesh = hub
        mesh_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        mesh_app.state.mesh = hub
        mesh_app.include_router(mesh_router)

        def own_live_rows():
            response = httpx.get(app_url + "/v1/agents/live", trust_env=False, timeout=4)
            response.raise_for_status()
            return [row for row in response.json() if not row.get("mesh_origin")]

        hub.local_live = own_live_rows
        app_server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
        mesh_server = uvicorn.Server(uvicorn.Config(mesh_app, log_level="error", lifespan="off"))
        app_task = asyncio.create_task(app_server.serve(sockets=[app_sock]))
        mesh_task = asyncio.create_task(mesh_server.serve(sockets=[mesh_sock]))
        try:
            await eventually(lambda: app_server.started and mesh_server.started)
            await hub.start()
            await eventually(lambda: hub.iroh.ready)
            yield app_url
        finally:
            await hub.close()
            app_server.should_exit = True
            mesh_server.should_exit = True
            await asyncio.gather(app_task, mesh_task)


def test_pair_replication_introduction_and_mobile_gateway(tmp_path, monkeypatch):
    async def run(nodes):
        a, b, c = nodes
        for h in nodes:
            h.cfg.sync_live = False
            h.iroh = IrohRuntime(path=tmp_path / h.cfg.node_id / "mesh.iroh.yaml", bind_addr=udp_address())
        key = identity(a.iroh.path)
        a.cfg.iroh_enabled = True
        iroh_pair.save(iroh_pair.create_config(node_id=a.cfg.node_id, node_name="A",
                       endpoint_id=key.public().to_bytes().hex(), endpoint_secret_key=key.to_bytes(),
                       relay_urls=[]), a.iroh.path)
        with a.factory.begin() as s:
            policy = PermissionPolicy(rules={})
            s.add(policy)
            s.flush()
            owner = User(locale="de", timezone="UTC", permission_policy_id=policy.id)
            s.add(owner)
            s.flush()
            uid = owner.id

        def locale(h):
            with h.factory() as s:
                u = s.get(User, uid)
                return u.locale if u else None

        async def enroll(h):
            path = h.iroh.path
            origin = f"http://127.0.0.1:{a.iroh.port}"
            async with httpx.AsyncClient(trust_env=False) as client:
                url = origin + "/v1/mesh/settings/invite"
                assert (await client.post(url)).status_code == 403
                result = await client.post(url, headers={"Origin": origin})
                result.raise_for_status()
                assert result.headers["cache-control"] == "no-store"
                code = result.json()["code"]
            key = identity(path)
            dial = IrohTransport(secret_key=key.to_bytes(), local_port=None, authorize=lambda *_: False,
                                 bind_addr=h.iroh.bind_addr, relay_urls=[])
            try:
                await dial.start()
                monkeypatch.setenv("PGA_MESH_FILE", str(path.with_name("mesh.yaml")))
                with patch("pga.db.session.get_sessionmaker", return_value=h.factory), patch("pga.mesh.files.Files", return_value=h.files):
                    await join_using(code, key, dial, path, relay_urls=[])
                    h.cfg = load_mesh_config()
                    h.cfg.poll_seconds, h.cfg.sync_live = .25, False
            finally:
                await dial.close()

        async with AsyncExitStack() as peers:
            async with online(a):
                for h in (b,c):
                    await enroll(h)
                    await peers.enter_async_context(online(h))
                    await eventually(lambda: locale(h) == "de")
                await eventually(lambda: len(b.heads) == len(c.heads) == 2)
                # Every request in the returned workspace goes through B's HTTP gateway.
                source = f"http://127.0.0.1:{a.iroh.port}"
                page_id = "device-" + b.iroh.endpoint_id[:32]
                async with httpx.AsyncClient(trust_env=False) as client:
                    response = await client.post(source + "/v1/mesh/device-pages/" + page_id + "/open",
                                                 headers={"Origin": source})
                    response.raise_for_status()
                    target = response.json()["origin"]
                    assert (await client.get(target + "/v1/mesh/status")).json()["id"] == b.cfg.node_id
                    assert (await client.get(target + "/healthz")).is_success
                    invite = await client.post(source + "/v1/mesh/settings/invite", headers={"Origin": source})
                    invite.raise_for_status()
                    receiver = f"http://127.0.0.1:{b.iroh.port}"
                    joined = await client.post(receiver + "/v1/mesh/settings/join", headers={"Origin": receiver},
                                               json={"code": invite.json()["code"]})
                    joined.raise_for_status()
                    assert joined.json()["joined"]
                    devices = (await client.get(source + "/v1/mesh/status")).json()["devices"]
                    assert page_id in {device["id"] for device in devices}
                    listing = await client.post(source + f"/v1/mesh/device-pages/{page_id}/dirs/{uid}",
                                                headers={"Origin": source})
                    listing.raise_for_status()
                    assert listing.json()["path"] and isinstance(listing.json()["dirs"], list)
                    missing = await client.post(source + "/v1/mesh/device-pages/device-unknown/open",
                                                headers={"Origin": source})
                    assert missing.status_code == 404
                # Mobile provisioning works with just a key file, without another PGA database.
                mobile_path = tmp_path / "gateway.yaml"
                mobile_key = identity(mobile_path)
                def ui_allowed(key, scope):
                    return scope == "http" and any(p.endpoint_id == key for p in iroh_pair.load(mobile_path).peers)
                gateway = IrohTransport(secret_key=mobile_key.to_bytes(), local_port=None, authorize=ui_allowed,
                                        bind_addr="127.0.0.1:0", relay_urls=[])
                await gateway.start()
                try:
                    code = await operator_command({"action":"invite","role":"mobile"}, a.iroh.path)
                    state = await join_using(code, mobile_key, gateway, mobile_path, mobile_only=True, relay_urls=[])
                    assert a.cfg.mesh_token not in mobile_path.read_text()
                    url = await gateway.gateway(state.peers[0].ticket)
                    async with httpx.AsyncClient(trust_env=False) as client:
                        response = await client.get(url+"/mobile/")
                        assert response.status_code == 200
                        assert (await client.get(url+"/v1/mesh/events")).status_code == 403
                finally:
                    await gateway.close()
            # Original issuer is offline. The two introduced peers must still replicate.
            with b.factory.begin() as s:
                s.get(User, uid).locale = "fr"
            await eventually(lambda: locale(c) == "fr")
            rel = "workspaces/example/from-b.txt"
            f = b.files.resolve(rel)
            f.parent.mkdir(parents=True, exist_ok=True)
            (f.parent / "local:only").write_text("skip a non-portable name")
            f.write_text("iroh offline issuer")
            await eventually(lambda: c.files.resolve(rel).exists())
            assert c.files.resolve(rel).read_text() == "iroh offline issuer"

    with ExitStack() as stack:
        nodes = [stack.enter_context(node(tmp_path, name)) for name in ("A", "B", "C")]
        asyncio.run(run(nodes))


def test_live_publication_and_controls_use_http_port_with_split_mesh_scope(tmp_path, monkeypatch):
    """Live rows arrive over sync ALPN; stop and steer reach the owner's PGA HTTP app."""
    async def run(a, b):
        for hub in (a, b):
            hub.cfg.sync_live = True
            hub.iroh = IrohRuntime(path=tmp_path / hub.cfg.node_id / "mesh.iroh.yaml",
                                   bind_addr=udp_address())

        key = identity(a.iroh.path)
        a.cfg.iroh_enabled = True
        iroh_pair.save(iroh_pair.create_config(
            node_id=a.cfg.node_id, node_name="A", endpoint_id=key.public().to_bytes().hex(),
            endpoint_secret_key=key.to_bytes(), relay_urls=[]), a.iroh.path)

        async with online_with_split_mesh_port(a) as a_url:
            code = await operator_command({"action": "invite", "role": "sync"}, a.iroh.path)
            key_b = identity(b.iroh.path)
            dial = IrohTransport(secret_key=key_b.to_bytes(), local_port=None,
                                 authorize=lambda *_: False, bind_addr=b.iroh.bind_addr, relay_urls=[])
            try:
                await dial.start()
                monkeypatch.setenv("PGA_MESH_FILE", str(b.iroh.path.with_name("mesh.yaml")))
                with patch("pga.db.session.get_sessionmaker", return_value=b.factory), \
                     patch("pga.mesh.files.Files", return_value=b.files):
                    await join_using(code, key_b, dial, b.iroh.path, relay_urls=[])
                b.cfg = load_mesh_config()
                b.cfg.poll_seconds = .1
                b.cfg.sync_live = True
            finally:
                await dial.close()

            async with online_with_split_mesh_port(b) as b_url, httpx.AsyncClient(trust_env=False) as client:
                assert a_url != b_url
                assert a.iroh.port != a.iroh.sync_port
                assert b.iroh.port != b.iroh.sync_port
                from pga.agents import live
                uid = str(uuid.uuid4())
                conversation_key = "fixture-" + uuid.uuid4().hex
                conversation = f"{uid}:{conversation_key}"
                delivered = []
                lid = live.start("mesh-dummy-agent", prompt="fixture only",
                                 tags={"conversation": conversation})
                live.bind_steering(lid, lambda text: (delivered.append(text) or {"turnId": "fixture-turn"}))
                remote_lid = f"{b.cfg.node_id}~{lid}"
                try:
                    await eventually(lambda: any(
                        row.get("id") == remote_lid and row.get("mesh_origin") == "iroh://" + b.iroh.endpoint_id
                        for row in a.remote_live.get("iroh://" + b.iroh.endpoint_id, [])))

                    # The local PGA API combines locally running rows with the row
                    # fetched from B's temporary mesh-only sync listener.
                    rows = (await client.get(a_url + "/v1/agents/live")).json()
                    assert any(row.get("id") == remote_lid for row in rows)

                    text = "fixture steer reaches owner"
                    response = await client.post(
                        a_url + f"/v1/users/{uid}/agents/live/{remote_lid}/steer",
                            json={"conversation": conversation_key, "message_id": "fixture-" + uuid.uuid4().hex,
                                  "text": text},
                    )
                    assert response.status_code == 200, response.text
                    assert response.json()["status"] == "accepted", response.json()
                    assert delivered == [text]

                    response = await client.post(a_url + f"/v1/agents/live/{remote_lid}/stop")
                    assert response.status_code == 200, response.text
                    assert response.json()["stopping"] == lid
                    assert live.stopped(lid)
                finally:
                    live.finish(lid, False)

    with ExitStack() as stack:
        a = stack.enter_context(node(tmp_path, "live-a"))
        b = stack.enter_context(node(tmp_path, "live-b"))
        asyncio.run(run(a, b))
