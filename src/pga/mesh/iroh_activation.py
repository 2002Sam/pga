"""Activate replication during a live PGA job, then hand back to the normal service."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import socket
from urllib.parse import urlsplit

from fastapi import FastAPI
import httpx
import uvicorn

from pga.db.session import get_sessionmaker
from .config import load_mesh_config
from .hub import MeshHub, router
from .iroh_runtime import IrohRuntime


@asynccontextmanager
async def during_live_job(local):
    """Only the replica router runs here. UI, WebSockets and agent control stay in PGA."""
    parsed = urlsplit(local)
    if parsed.hostname != "127.0.0.1" or parsed.port is None:
        raise ValueError("expected the loopback PGA listener")

    def live_rows():
        response = httpx.get(local + "/v1/agents/live", trust_env=False, timeout=4)
        response.raise_for_status()
        return [row for row in response.json() if not row.get("mesh_origin")]

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        runtime = IrohRuntime(port=parsed.port, sync_port=sock.getsockname()[1])
        hub = MeshHub(get_sessionmaker(), load_mesh_config(), iroh_runtime=runtime, local_live=live_rows)
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.state.mesh = hub
        app.include_router(router)
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("temporary PGA sync listener stopped")
                    await asyncio.sleep(.05)
            await hub.start()
            async with asyncio.timeout(120):
                while not runtime.ready:
                    if hub.errors.get("iroh"):
                        raise RuntimeError("could not start temporary iroh endpoint: " + hub.errors["iroh"])
                    await asyncio.sleep(.1)
            yield runtime
        finally:
            await hub.close()
            server.should_exit = True
            await task
