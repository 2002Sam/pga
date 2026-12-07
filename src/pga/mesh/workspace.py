"""A local Codex app-server reaches a paired device's credential-free exec-server over iroh."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import secrets
from pathlib import Path

from . import iroh_pair

log = logging.getLogger(__name__)

MAX_MESSAGE = 16 * 1024 * 1024


def workspace_binary(configured=None):
    from pga.agents.adapters import find_cli_binary
    override = os.environ.get("PGA_WORKSPACE_CODEX")
    if override:
        return find_cli_binary(override)
    # A side-by-side install can match a peer's exec protocol while keeping
    # ordinary local chats on the user's existing CLI version.
    dedicated = Path.home() / ".local/share/pga-tools/workspace-codex/node_modules/.bin/codex"
    if dedicated.is_file() and os.access(dedicated, os.X_OK):
        return str(dedicated)
    # Prefer the standalone CLI on every platform. Desktop bundles can ship
    # a newer experimental protocol than the CLI installed by the WSL installer.
    return find_cli_binary("codex") or find_cli_binary(configured, "codex")


async def race(*coroutines):
    tasks = [asyncio.create_task(c) for c in coroutines]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def serve_worker(stream, transport, peer, root: Path):
    """One authorized stream owns one exec-server process."""
    try:
        if not await transport._allowed(peer, "workspace"):
            return
        from pga.agents.adapters import cli_env
        from pga.agents.pool import load
        configured = load()["agents"].get("codex", {}).get("command")
        binary = workspace_binary(configured)
        if not binary:
            return
        root.mkdir(parents=True, exist_ok=True)
        # Keep model credentials supplied via the PGA process environment off the worker.
        env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG", "TMPDIR", "SHELL") if k in os.environ}
        env["PGA_EXECUTION_DEVICE"] = transport.endpoint_id
        proc = await asyncio.create_subprocess_exec(binary, "exec-server", "--listen", "stdio",
                    cwd=root, env=cli_env(binary, base=env), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL)
        try:
            await race(transport._iroh_to_tcp(stream.recv(), proc.stdin),
                       transport._tcp_to_iroh(proc.stdout, stream.send()),
                       transport._monitor_authorization(peer, "workspace"))
        finally:
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), 3)
                except TimeoutError:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()
    finally:
        await transport._reset_stream(stream)


async def open_gateway(runtime, peer):
    """The capability URL is given only to the local app-server via the private operator socket."""
    from websockets.asyncio.server import serve
    from websockets.exceptions import ConnectionClosed

    token = "/" + secrets.token_urlsafe(32)

    async def bridge(ws):
        if not secrets.compare_digest(ws.request.path, token):
            await ws.close(1008)
            return
        contact = runtime.sync_contacts().get("iroh://" + peer)
        if not contact:
            await ws.close(1008)
            return
        transport = runtime.transport
        addr, key = transport._ticket_endpoint(contact.ticket)
        if key != peer:
            await ws.close(1008)
            return
        try:
            connection = await transport._session_for(addr, peer, "exec-session")
            stream = await connection.open_bi()
        except Exception as exc:
            from iroh import IrohError
            reason = exc.kind().name if isinstance(exc, IrohError) else type(exc).__name__
            if isinstance(exc, IrohError) and "application protocol" in exc.debug_message().lower():
                reason = "incompatible application protocol"
            log.warning("Workspace session setup failed (%s)", reason)
            await ws.close(1011, "could not establish execution session")
            return
        try:
            send, recv = stream.send(), stream.recv()

            async def to_worker():
                async for message in ws:
                    if not isinstance(message, str):
                        raise ValueError("expected JSON text")
                    # The exec-server stdio protocol uses newline-delimited JSON.
                    await send.write_all(json.dumps(json.loads(message), separators=(",", ":")).encode() + b"\n")

            async def from_worker():
                pending = bytearray()
                while chunk := await recv.read(65536):
                    pending.extend(chunk)
                    while (end := pending.find(b"\n")) >= 0:
                        if end > MAX_MESSAGE:
                            raise ValueError("oversized workspace message")
                        await ws.send(pending[:end].decode())
                        del pending[:end + 1]
                    if len(pending) > MAX_MESSAGE:
                        raise ValueError("oversized workspace message")

            await race(to_worker(), from_worker(), transport._monitor_authorization(peer, "sync"))
        finally:
            await transport._reset_stream(stream)

    async def forward(ws):
        try:
            await bridge(ws)
        except ConnectionClosed:
            pass
        except Exception as exc:
            from iroh import IrohError
            kind = exc.kind().name if isinstance(exc, IrohError) else type(exc).__name__
            log.warning("Workspace stream failed (%s)", kind)
            # Do not expose the capability URL, address hints or raw worker messages.
            await ws.close(1011, "execution stream failed")

    server = await serve(forward, "127.0.0.1", 0, origins=[None], max_size=MAX_MESSAGE)
    return server, f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}{token}"


def main():
    parser = argparse.ArgumentParser(description="Authorize a paired computer to run a local Codex execution worker")
    parser.add_argument("action", choices=("list", "allow", "revoke"))
    parser.add_argument("peer", nargs="?")
    args = parser.parse_args()
    if args.action == "list":
        for p in iroh_pair.load().peers:
            if p.role == "sync":
                print(p.node_name, p.endpoint_id, "allowed" if p.allow_workspace else "disabled")
        return
    if not args.peer:
        parser.error("specify a peer name or full endpoint ID from list")
    with iroh_pair.edit() as config:
        matches = [p for p in config.peers if p.role == "sync" and args.peer in (p.node_name, p.endpoint_id)]
        if len(matches) != 1:
            parser.error("expected exactly one paired computer")
        matches[0].allow_workspace = args.action == "allow"


if __name__ == "__main__":
    main()
