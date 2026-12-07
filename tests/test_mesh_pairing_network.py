"""Three invited computers can continue replicating after the original node goes offline."""
import asyncio

import httpx
from fastapi import FastAPI

from pga.mesh import pairing
from pga.mesh.config import PeerConfig
from pga.mesh.hub import MeshHub, router
from tests.test_mesh import node


def test_invited_nodes_discover_and_reconnect_without_issuer(tmp_path):
    with node(tmp_path, "mac") as mac, node(tmp_path, "windows") as win, node(tmp_path, "linux") as linux:
        asyncio.run(connect_three(mac, win, linux))


async def connect_three(mac, win, linux):
    routes = {}

    async def dispatch(request):
        transport = routes.get(request.url.host)
        if not transport:
            raise httpx.ConnectError("node offline", request=request)
        return await transport.handle_async_request(request)

    def attach(hub):
        name = hub.cfg.node_id + ".private-net.ts.net"
        app = FastAPI()
        app.include_router(router)
        app.state.mesh = hub
        hub.cfg.public_url = "https://" + name
        hub.cfg.sync_live = False
        hub.client = httpx.AsyncClient(transport=httpx.MockTransport(dispatch))
        routes[name] = httpx.ASGITransport(app=app)

    async def until(predicate):
        async with asyncio.timeout(12):
            while not predicate():
                await asyncio.sleep(.05)

    for hub in (mac, win, linux):
        await hub.client.aclose()
        attach(hub)
    active = []
    try:
        await mac.start()
        active.append(mac)
        for other in (win, linux):
            with mac.factory.begin() as session:
                invite = pairing.issue(session, mac.cfg, mac.cfg.public_url)
            remote, code = pairing.decode(invite, other.cfg.public_url)
            response = await other.client.post(remote + "/v1/mesh/pair", json={
                "code": code, "url": other.cfg.public_url, "claim": "k" * 43})
            response.raise_for_status()
            other.cfg.mesh_token = response.json()["mesh_token"]
            other.cfg.peers = [PeerConfig(url=remote)]
            await other.start()
            active.append(other)
        await until(lambda: win.cfg.public_url in linux.heads and linux.cfg.public_url in win.heads)
        await mac.close()
        active.remove(mac)
        routes.pop("mac.private-net.ts.net")

        # Restart the Windows node while the only computer it manually paired with is offline.
        await win.close()
        active.remove(win)
        win = MeshHub(win.factory, win.cfg, win.files)
        await win.client.aclose()
        attach(win)
        await win.start()
        active.append(win)
        await until(lambda: linux.cfg.public_url in win.heads)

        rel = "notes/pad/example/pad.md"
        f = linux.files.resolve(rel)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("edited with the first computer offline")
        received = win.files.resolve(rel)
        await until(lambda: received.is_file() and received.read_text() == f.read_text())
        received.write_text("reply from Windows")
        await until(lambda: f.read_text() == "reply from Windows")
    finally:
        await asyncio.gather(*(h.close() for h in active))
