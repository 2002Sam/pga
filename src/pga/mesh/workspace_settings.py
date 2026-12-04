"""Receiver-side workspace grants, reachable only on a separate loopback socket."""
import asyncio
import json

from websockets.asyncio.server import serve

from . import iroh_pair


async def start_workspace_settings(runtime):
    # Mesh HTTP streams also originate on loopback. Never expose this operation
    # on the forwarded PGA API. Only the receiver's own browser can reach it.
    origins = [f"http://{host}:{runtime.port}" for host in ("127.0.0.1", "localhost", "[::1]")]

    def update(peer, allowed):
        with iroh_pair.edit(runtime.path) as state:
            if state.endpoint_id != runtime.endpoint_id or peer in state.revoked:
                raise PermissionError
            iroh_pair.authorized_peer(state, peer, role="sync").allow_workspace = allowed

    async def handle(ws):
        try:
            body = json.loads(await asyncio.wait_for(ws.recv(), 8))
            if (not isinstance(body, dict) or body.get("receiver") != runtime.endpoint_id
                    or not isinstance(body.get("peer"), str) or not iroh_pair.ENDPOINT_ID.fullmatch(body["peer"])
                    or type(body.get("allowed")) is not bool):
                raise ValueError
            await asyncio.to_thread(update, body["peer"], body["allowed"])
            await ws.send(json.dumps({"allowed": body["allowed"]}))
        except (ValueError, PermissionError, TimeoutError):
            await ws.close(1008, "invalid request or peer")

    return await serve(handle, "127.0.0.1", 0, origins=origins, max_size=1024)
