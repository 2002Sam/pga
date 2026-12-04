import asyncio
import json
from types import SimpleNamespace

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError, InvalidStatus

from pga.mesh import iroh_pair
from pga.mesh.workspace_settings import start_workspace_settings


def test_receiver_grants_are_local_and_peer_specific(tmp_path):
    async def run():
        receiver, peer, mobile = "11" * 32, "22" * 32, "33" * 32
        runtime = SimpleNamespace(port=8010, path=tmp_path / "mesh.yaml", endpoint_id=receiver)
        state = iroh_pair.create_config(node_id="receiver", node_name="Linux", endpoint_id=receiver,
                                        endpoint_secret_key=bytes(32))
        for key, role in [(peer, "sync"), (mobile, "mobile")]:
            state.peers.append(iroh_pair.IrohPeer(endpoint_id=key, node_id=key[:32], node_name="Mac",
                                                 role=role, paired_at=1))
        iroh_pair.save(state, runtime.path)
        async with await start_workspace_settings(runtime) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            for origin in [None, "https://example.org", "http://127.0.0.1:1234"]:
                with pytest.raises(InvalidStatus):
                    async with connect(url, origin=origin, proxy=None):
                        pass

            async def request(**changes):
                async with connect(url, origin="http://localhost:8010", proxy=None) as ws:
                    await ws.send(json.dumps(dict({"receiver": receiver, "peer": peer, "allowed": True}, **changes)))
                    return json.loads(await ws.recv())

            for invalid in [dict(peer=mobile), dict(receiver=mobile), dict(peer="44"*32), dict(allowed="false")]:
                with pytest.raises(ConnectionClosedError):
                    await request(**invalid)
            for allowed in (True, True, False):
                assert await request(allowed=allowed) == {"allowed": allowed}
                saved = iroh_pair.load(runtime.path)
                assert saved.peers[0].allow_workspace is allowed
                assert not saved.peers[1].allow_workspace
    asyncio.run(run())
