"""Bind the sync engine to authenticated iroh identities and local operator commands."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
import stat
import tempfile
import threading
import time

from . import iroh_pair
from .iroh_transport import IrohTransport, ticket_id


def identity(path):
    import iroh
    if path.exists():
        state = iroh_pair.load(path)
        key = iroh.SecretKey.from_bytes(base64.urlsafe_b64decode(state.endpoint_secret_key_b64 + "=="))
        if key.public().to_bytes().hex() != state.endpoint_id:
            raise ValueError("saved iroh identity does not match its key")
        return key
    return iroh.SecretKey.generate()


def bind_address():
    return os.environ.get("PGA_IROH_BIND_ADDR", "0.0.0.0:28471")


async def advertised_ticket(transport):
    # A custom deployment may have no address lookup service. Give its home
    # relay time to appear in the ticket while retaining offline LAN support.
    if transport.relay_urls != [] and transport.endpoint.addr().relay_url() is None:
        try:
            await asyncio.wait_for(transport.endpoint.online(), timeout=5)
        except TimeoutError:
            pass
    return transport.ticket()


async def join_using(code, key, transport, path, *, mobile_only=False, relay_urls=None):
    invitation = iroh_pair.parse_invitation(code, allow_expired=True)
    if ticket_id(invitation.issuer_ticket) != invitation.issuer_endpoint_id:
        raise ValueError("issuer ticket does not match the invitation key")

    async def exchange(ticket, payload):
        reply = await transport.send_pair(ticket, payload)
        return reply, ticket_id(ticket)

    return await iroh_pair.join_node(code, endpoint_id=transport.endpoint_id,
                                     endpoint_secret_key=key.to_bytes(), request_pair=exchange,
                                     ticket=await advertised_ticket(transport), path=path, mobile_only=mobile_only,
                                     relay_urls=relay_urls)


async def join_offline_node(code, *, path=None, mobile_only=False, relay_urls=None):
    path = path or iroh_pair.config_path()
    key = identity(path)
    if path.exists():
        relay_urls = iroh_pair.load(path).relay_urls
    transport = IrohTransport(secret_key=key.to_bytes(), authorize=lambda *_: False, local_port=None,
                              relay_urls=relay_urls, bind_addr=None if mobile_only else bind_address())
    try:
        await transport.start()
        return await join_using(code, key, transport, path, mobile_only=mobile_only, relay_urls=relay_urls)
    finally:
        await transport.close()


def control_path(state_file: Path) -> Path:
    # AF_UNIX has short path limits, especially on macOS.
    folder = Path(tempfile.gettempdir()) / f"pga-iroh-{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    st = folder.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError("local iroh control directory must be private to the PGA user")
    digest = hashlib.sha256(os.fsencode(state_file.resolve())).hexdigest()[:24]
    return folder / (digest + ".sock")


async def operator_command(request, path=None):
    sock = control_path(path or iroh_pair.config_path())
    reader, writer = await asyncio.open_unix_connection(str(sock))
    try:
        writer.write(json.dumps(request).encode() + b"\n")
        await writer.drain()
        response = json.loads(await asyncio.wait_for(reader.readline(), 65))
        if "error" in response:
            raise ValueError(response["error"])
        return response["result"]
    finally:
        writer.close()
        await writer.wait_closed()


class IrohRuntime:
    def __init__(self, *, path=None, port=None, sync_port=None, bind_addr=None, control=True):
        self.path = path or iroh_pair.config_path()
        self.sync_port = sync_port
        self.port = port if port is not None else int(os.environ.get("PGA_PORT", "8000"))
        self.bind_addr = bind_addr or bind_address()
        self.control = control
        self.server = None
        self.settings_server = None
        self.transport = None
        self.state_lock = threading.RLock()
        self.stamp = None
        self.state = None
        self.peers = {}
        self.connections = set()
        self.workspace_gateways = {}
        self.workspace_lock = asyncio.Lock()
        self.return_attempts = {}
        self.ready = False

    def read(self):
        # The store publishes complete snapshots by atomic rename.
        with self.state_lock:
            return self._read_locked()

    def _read_locked(self):
        metadata = self.path.stat()
        stamp = (metadata.st_ino, metadata.st_mtime_ns)
        if stamp != self.stamp:
            state = iroh_pair.load(self.path)
            self.peers = {p.endpoint_id: p for p in state.peers}
            self.state, self.stamp = state, stamp
        return self.state

    def authorize(self, key, scope):
        self.read()
        peer = self.peers.get(key)
        if scope == "workspace":
            return bool(peer and peer.role == "sync" and peer.allow_workspace)
        return bool(peer and (scope == "http" or (scope == "sync" and peer.role == "sync")))

    def sync_contacts(self):
        self.read()
        return {"iroh://" + key: p for key, p in self.peers.items() if p.role == "sync"}

    def _card(self, key, node, name, ticket):
        body = [key, node, name, ticket]
        data = b"pga/iroh/sync-member/1\0" + json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode()
        proof = hmac.digest(self.mesh_cfg.mesh_token.encode(), data, "sha256").hex()
        return [*body, proof]

    def members(self):
        state = self.read()
        rows = [self._card(state.endpoint_id, state.node_id, state.node_name, self.transport.ticket())]
        for p in self.sync_contacts().values():
            if p.ticket and len(rows) < 128:
                rows.append(self._card(p.endpoint_id, p.node_id, p.node_name, p.ticket))
        return rows

    def learn(self, source, rows):
        # Full replication members may introduce each other. Browser gateways never
        # receive the shared secret, and a local revocation wins over introductions.
        if source not in self.sync_contacts() or not isinstance(rows, list) or len(rows) > 128:
            return
        changes = []
        for row in rows:
            if not isinstance(row, list) or len(row) != 5 or not all(isinstance(x, str) for x in row):
                continue
            key, node, name, ticket, proof = row
            if (not re.fullmatch(r"[a-f0-9]{64}", key) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", node)
                    or not 0 < len(name) <= 200 or not 0 < len(ticket) <= 4096
                    or not re.fullmatch(r"[a-f0-9]{64}", proof)
                    or key == self.endpoint_id or node == self.mesh_cfg.node_id):
                continue
            former = self.peers.get(key)
            if key in self.state.revoked or (former and (former.role != "sync" or former.node_id != node)):
                continue
            if former and (former.ticket == ticket or source != "iroh://" + key):
                continue
            if not hmac.compare_digest(self._card(key, node, name, ticket)[-1], proof):
                continue
            try:
                if ticket_id(ticket) == key:
                    changes.append((key, node, name, ticket))
            except ValueError:
                continue
        if changes:
            with iroh_pair.edit(self.path) as cfg:
                for key, node, name, ticket in changes:
                    if key in cfg.revoked or any(p.node_id == node and p.endpoint_id != key for p in cfg.peers):
                        continue
                    p = next((item for item in cfg.peers if item.endpoint_id == key), None)
                    if p is None and len(cfg.peers) < 128:
                        cfg.peers.append(iroh_pair.IrohPeer(endpoint_id=key, node_id=node, node_name=name,
                                                           ticket=ticket, role="sync", paired_at=int(time.time())))
                    elif p and p.node_id == node and p.role == "sync" and source == "iroh://" + key:
                        p.ticket = ticket

    async def origin(self, logical_url, scope="sync"):
        peer = self.sync_contacts()[logical_url]
        if not peer.ticket or ticket_id(peer.ticket) != peer.endpoint_id:
            raise ValueError("peer ticket does not match the paired key")
        if scope == "sync":
            # A NAT-only node may be able to dial its peer but not receive a
            # fresh dial. Keep a scoped return connection available to the peer.
            addr, key = self.transport._ticket_endpoint(peer.ticket)
            now = asyncio.get_running_loop().time()
            scopes = ["http"] if self.transport.endpoint.addr().relay_url() is None else []
            if peer.allow_workspace:
                scopes.append("exec-session")
            for role in scopes:
                pair = (key, role)
                if now >= self.return_attempts.get(pair, 0):
                    self.return_attempts[pair] = now + 25
                    self.transport._track(self.transport._session_for(addr, key, role), "pga-iroh-return")
        return await self.transport.gateway(peer.ticket, scope=scope)

    @property
    def endpoint_id(self):
        return self.transport.endpoint_id

    async def start(self, mesh_cfg):
        self.mesh_cfg = mesh_cfg
        state = self.read()
        if state.node_id != mesh_cfg.node_id:
            raise ValueError("iroh key and PGA mesh identity belong to different nodes")

        async def redeem(key, payload):
            return await asyncio.to_thread(iroh_pair.handle_pair, key, payload, own_ticket=self.transport.ticket(),
                                           mesh_cfg=mesh_cfg, iro_path=self.path)

        self.transport = IrohTransport(
            secret_key=base64.urlsafe_b64decode(state.endpoint_secret_key_b64 + "=="),
            local_port=self.port, sync_port=self.sync_port, authorize=self.authorize, pair_handler=redeem,
            relay_urls=state.relay_urls, bind_addr=self.bind_addr)
        try:
            from .workspace import serve_worker
            from pga.agents.pool import ROOT
            self.transport.workspace_handler = lambda stream, key: serve_worker(
                stream, self.transport, key, ROOT.parent / "device-workspaces" / key)
            await self.transport.start()
            if self.endpoint_id != state.endpoint_id:
                raise ValueError("iroh private key does not match the stored endpoint ID")
            from .workspace_settings import start_workspace_settings
            self.settings_server = await start_workspace_settings(self)
            if self.control:
                path = control_path(self.path)
                if path.exists():
                    try:
                        _, writer = await asyncio.open_unix_connection(str(path))
                    except ConnectionRefusedError:
                        path.unlink()
                    else:
                        writer.close()
                        await writer.wait_closed()
                        raise RuntimeError("another PGA process is using this iroh identity")
                self.server = await asyncio.start_unix_server(self.handle_operator, str(path), limit=16384)
                os.chmod(path, 0o600)
            self.ready = True
        except BaseException:
            if self.settings_server:
                self.settings_server.close()
                await self.settings_server.wait_closed()
                self.settings_server = None
            await self.transport.close()
            raise

    async def handle_operator(self, reader, writer):
        task = asyncio.current_task()
        self.connections.add(task)
        try:
            request = json.loads(await asyncio.wait_for(reader.readline(), 10))
            if request.get("action") == "invite":
                role = request.get("role", "sync")
                if role not in ("sync", "mobile"):
                    raise ValueError("invalid invitation role")
                result = await asyncio.to_thread(iroh_pair.issue_code, await advertised_ticket(self.transport), role, path=self.path,
                                                 mesh_cfg=self.mesh_cfg)
            elif request.get("action") == "join":
                await join_using(request["code"], identity(self.path), self.transport, self.path)
                result = True
            elif request.get("action") == "workspace":
                from .workspace import open_gateway
                prefix = request.get("peer")
                matches = [url[7:] for url in self.sync_contacts() if url[7:39] == prefix]
                if len(matches) != 1:
                    raise ValueError("unknown execution device")
                key = matches[0]
                async with self.workspace_lock:
                    if key not in self.workspace_gateways:
                        self.workspace_gateways[key] = await open_gateway(self, key)
                    result = self.workspace_gateways[key][1]
            elif request.get("action") == "status":
                result = {"id": self.endpoint_id, "peers": list(self.sync_contacts()), "sync_port": self.sync_port}
            else:
                raise ValueError("unknown local iroh command")
            response = {"result": result}
        except (ValueError, KeyError, RuntimeError, OSError, TimeoutError) as exc:
            # Never echo the operator's JSON, bearer invitation or an FFI traceback.
            response = {"error": "iroh command failed (" + type(exc).__name__ + "). Check pairing role, expiry and connectivity."}
        finally:
            self.connections.discard(task)
            if 'response' in locals():
                writer.write(json.dumps(response).encode() + b"\n")
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def close(self):
        self.ready = False
        if self.settings_server:
            self.settings_server.close()
            await self.settings_server.wait_closed()
            self.settings_server = None
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            control_path(self.path).unlink(missing_ok=True)
            self.server = None
        for task in tuple(self.connections):
            task.cancel()
        await asyncio.gather(*tuple(self.connections), return_exceptions=True)
        for server, _ in self.workspace_gateways.values():
            server.close()
            await server.wait_closed()
        self.workspace_gateways.clear()
        if self.transport:
            await self.transport.close()
