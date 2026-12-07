"""Independent pull loops. A dead peer never holds up another peer or the local UI."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import logging
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from pga.db.models import MeshPeerState
from . import pairing, sync
from .files import Files

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/mesh")


class MeshHub:
    def __init__(self, factory, cfg, files=None, *, iroh_runtime=None, local_live=None):
        self.factory = factory
        self.cfg = cfg
        self.files = files or Files()
        self.errors = {}
        self.heads = {}
        self.remote_live = {}
        self.tasks = []
        self.active_urls = set()
        self.trusted_urls = set()
        self.verified_urls = {}
        self.stop = asyncio.Event()
        self.last_scan = None
        self.revision = 0
        # Relay latency can outlast the peer HTTP server's keep-alive window.
        # Each request gets a fresh stream on the existing QUIC session.
        self.client = httpx.AsyncClient(timeout=10, trust_env=False,
                                        headers={"Connection": "close"} if cfg.iroh_enabled else None)
        if local_live is None:
            from pga.agents import live
            local_live = live.snapshot
        self.local_live = local_live
        self.iroh = iroh_runtime
        self.iroh_tasks = {}
        self.iroh_tickets = {}

    def initialize(self):
        with self.factory.begin() as s:
            sync.initialize(s, self.cfg, self.files)
            if self.cfg.iroh_enabled:
                return [], []
            paired = pairing.paired_urls(s, self.cfg.node_id)
            stored = list(s.scalars(select(MeshPeerState.peer_url).where(
                MeshPeerState.peer_node_id != sync.SELF, MeshPeerState.peer_url != "")))
            if self.cfg.public_url:
                network = pairing.tailnet(self.cfg.public_url)

                def same_network(url):
                    try:
                        return pairing.tailnet(url) == network
                    except ValueError:
                        return False

                paired = [url for url in paired if same_network(url)]
                stored = [url for url in stored if same_network(url)]
            else:
                # Legacy/manual meshes take peers only from mesh.yaml. Their old
                # database cursors are not enrollment records and must not revive
                # an endpoint the operator removed from the configuration.
                stored = []
            return paired, stored

    async def start(self):
        paired, stored = await asyncio.to_thread(self.initialize)
        self.tasks.append(asyncio.create_task(self.loop("files", self.scan)))
        if self.cfg.iroh_enabled:
            if self.iroh is None:
                from .iroh_runtime import IrohRuntime
                self.iroh = IrohRuntime()
            self.tasks.append(asyncio.create_task(self.loop("iroh", self.refresh_iroh)))
            return
        configured = [p.normalized_url() for p in self.cfg.peers if p.enabled]
        self.trusted_urls.update(paired)
        self.trusted_urls.update(configured)
        disabled = self.disabled_urls
        for url in dict.fromkeys([*paired, *stored, *configured]):
            if url not in disabled:
                self.follow(url)

    @property
    def disabled_urls(self):
        return {p.normalized_url() for p in self.cfg.peers if not p.enabled}

    async def verify_origin(self, url):
        """Prove an advertised origin owns the shared key before sending it any credentials."""
        nonce = secrets.token_urlsafe(32)
        response = await self.client.get(url + "/v1/mesh/prove", params={"nonce": nonce})
        response.raise_for_status()
        proof = response.json()
        node = proof.get("node")
        if (proof.get("protocol") != 1 or proof.get("origin") != url or proof.get("nonce") != nonce
                or not isinstance(node, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", node)):
            raise ValueError("advertised peer did not prove its mesh identity")
        message = f"pga-mesh-proof-v1\n{nonce}\n{node}\n{url}".encode()
        expected = hmac.new(self.cfg.mesh_token.encode(), message, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(str(proof.get("proof", "")), expected):
            raise ValueError("advertised peer has no matching mesh key")
        self.verified_urls[url] = (node, proof["proof"])
        return node

    def follow(self, url):
        if url in self.active_urls or self.stop.is_set():
            return
        self.active_urls.add(url)
        self.tasks.append(asyncio.create_task(self.loop(url, lambda: self.pull(url))))

    async def close(self):
        self.stop.set()
        for task in self.iroh_tasks.values():
            task.cancel()
        await asyncio.gather(*self.iroh_tasks.values(), return_exceptions=True)
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.iroh:
            await self.iroh.close()
        await self.client.aclose()

    async def refresh_iroh(self):
        if not self.iroh.ready:
            await self.iroh.start(self.cfg)
        contacts = self.iroh.sync_contacts()
        for url in contacts.keys() & self.iroh_tasks.keys():
            ticket = contacts[url].ticket
            if ticket != self.iroh_tickets[url]:
                self.iroh.transport.refresh_gateway_address(ticket)
                self.iroh_tickets[url] = ticket
        for url in self.iroh_tasks.keys() - contacts.keys():
            task = self.iroh_tasks.pop(url)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            old_ticket = self.iroh_tickets.pop(url, None)
            if old_ticket:
                await self.iroh.transport.close_gateway(old_ticket)
            self.active_urls.discard(url)
            self.remote_live.pop(url, None)
            self.heads.pop(url, None)
            self.errors.pop(url, None)
        for url in contacts.keys() - self.iroh_tasks.keys():
            self.active_urls.add(url)
            self.iroh_tickets[url] = contacts[url].ticket
            self.iroh_tasks[url] = asyncio.create_task(self.loop(url, lambda u=url: self.pull(u)))

    async def request_origin(self, url, scope="sync"):
        return await self.iroh.origin(url, scope) if self.cfg.iroh_enabled else url

    async def scan(self):
        await asyncio.to_thread(self.files.scan, self.factory, self.cfg.node_id)
        self.last_scan = datetime.now(timezone.utc).isoformat()

    async def loop(self, key, fn):
        while not self.stop.is_set():
            try:
                backlog = await fn()
                self.errors.pop(key, None)
                if backlog:
                    continue
            except Exception as exc:
                self.remote_live.pop(key, None)
                msg = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    msg += f" HTTP {exc.response.status_code}"
                if self.errors.get(key) != msg:
                    log.warning("mesh sync %s: %s", key, msg)
                self.errors[key] = msg
            try:
                await asyncio.wait_for(self.stop.wait(), self.cfg.poll_seconds)
            except asyncio.TimeoutError:
                pass

    def cursor(self, url):
        with self.factory() as s:
            state = s.scalar(select(MeshPeerState).where(MeshPeerState.peer_url == url))
            return (state.peer_node_id, state.last_remote_seq) if state else ("", 0)

    def store(self, node, url, events):
        with self.factory.begin() as s:
            return sync.receive(s, self.cfg.node_id, node, url, events, self.files)

    async def pull(self, url, *, references=True):
        identity, since = await asyncio.to_thread(self.cursor, url)
        proven_node = None
        if self.cfg.iroh_enabled:
            proven_node = self.iroh.sync_contacts()[url].node_id
        elif url not in self.trusted_urls:
            proof = self.verified_urls.get(url)
            proven_node = proof[0] if proof else await self.verify_origin(url)
            if identity and identity != proven_node:
                raise ValueError("advertised peer identity changed; verify the mesh database")
        origin = await self.request_origin(url)
        params = {"since": since}
        if references:
            params["known_origin"] = self.cfg.node_id
        # A local gateway can spend up to 20 seconds establishing the remote
        # QUIC connection. Large first-sync batches may also arrive via a relay.
        response = await self.client.get(origin + "/v1/mesh/events", params=params,
                                         headers={"X-PGA-Mesh-Token": self.cfg.mesh_token},
                                         timeout=httpx.Timeout(90, connect=10))
        response.raise_for_status()
        batch = response.json()
        node = batch["node"]
        if (batch.get("protocol") != 1 or node in (self.cfg.node_id, sync.SELF)
                or (identity and identity != node) or (proven_node and proven_node != node)
                or batch["head"] < since):
            raise ValueError("incompatible or replaced peer; verify node identity and database")
        if self.cfg.iroh_enabled:
            self.iroh.learn(url, batch.get("iroh_members", []))
        else:
            self.learn_members(url, batch.get("members", []))
        events = batch["events"]
        if events or not identity:
            try:
                changed = await asyncio.to_thread(self.store, node, url, events)
            except sync.MissingEventBody:
                if references:
                    return await self.pull(url, references=False)
                raise
            if changed:
                self.revision += 1
        pos = events[-1]["seq"] if events else since
        self.heads[url] = {"node": node, "cursor": pos, "head": batch["head"]}
        # A displayed remote run must already have a route for its controls.
        if self.cfg.sync_live:
            rows = batch.get("live", [])
            for row in rows:
                row["id"] = f"{node}~{row['id']}"
                row["mesh_origin"] = url
                if row.get("approval"):
                    approval = row["approval"]
                    approval["id"] = f"{node}~{approval['id']}"
            self.remote_live[url] = rows
        return bool(events and pos < batch["head"])

    def learn_members(self, source, members):
        """Learn only authenticated, same-tailnet origins from an enrolled node."""
        own = self.cfg.public_url
        if not own or not isinstance(members, list):
            return
        try:
            network = pairing.tailnet(own)
            if pairing.tailnet(source) != network:
                return
        except ValueError:
            return
        if len(members) > 128:
            return
        seen = {own}
        for candidate in members:
            if not isinstance(candidate, str) or len(candidate) > 512:
                continue
            try:
                if pairing.tailnet(candidate) != network:
                    continue
            except ValueError:
                continue
            if (candidate not in seen and urlsplit(candidate).hostname != urlsplit(own).hostname
                    and candidate not in self.disabled_urls):
                seen.add(candidate)
                self.follow(candidate)

    def live_rows(self):
        return [r for rows in self.remote_live.values() for r in rows]

    async def forward(self, lid, method, path, body=None):
        node, _, local = lid.partition("~")
        url = next((u for u, info in self.heads.items() if info["node"] == node), None)
        if not url or not re.fullmatch("(?:[a-f0-9]{12}|[a-f0-9]{32})", local):
            raise HTTPException(404, "unknown mesh run")
        try:
            origin = await self.request_origin(url, "http")
            response = await self.client.request(method, origin + path.format(lid=local), json=body,
                                                 headers={"X-PGA-Mesh-Token": self.cfg.mesh_token})
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise HTTPException(exc.response.status_code, "peer rejected live operation") from exc
        except (httpx.RequestError, KeyError, OSError, ValueError) as exc:
            raise HTTPException(503, "execution node unavailable") from exc
        return response


def authorized(request, token):
    hub = getattr(request.app.state, "mesh", None)
    if not hub:
        raise HTTPException(404)
    if not hmac.compare_digest((token or "").encode(), hub.cfg.mesh_token.encode()):
        raise HTTPException(403)
    return hub


@router.get("/events")
def events(request: Request, since: int = 0, x_pga_mesh_token: str = Header(default=""),
           known_origin: Annotated[str | None, Query(pattern=r"^[a-zA-Z0-9_-]{1,64}$")] = None):
    hub = authorized(request, x_pga_mesh_token)
    with hub.factory() as s:
        head = sync.latest(s)
        rows = hub.local_live() if hub.cfg.sync_live else []
        for row in rows:
            row.pop("elapsed_s", None)
        members = []
        if hub.cfg.public_url and not hub.cfg.iroh_enabled:
            members = [hub.cfg.public_url]
            for peer_url in s.scalars(select(MeshPeerState.peer_url).where(
                    MeshPeerState.peer_node_id != sync.SELF, MeshPeerState.peer_url != "")):
                if peer_url in hub.disabled_urls:
                    continue
                try:
                    if pairing.tailnet(peer_url) == pairing.tailnet(hub.cfg.public_url):
                        members.append(peer_url)
                except ValueError:
                    continue
            members = list(dict.fromkeys(members))[:128]
        result = {"protocol": 1, "node": hub.cfg.node_id, "head": head, "events": sync.page(s, since, known_origin),
                  "live": rows, "members": members}
        if hub.iroh and hub.iroh.ready:
            result["iroh_members"] = hub.iroh.members()
        response = JSONResponse(result, headers={"Vary": "Accept-Encoding"})
        encodings = (part.strip().lower() for part in request.headers.get("accept-encoding", "").split(","))
        if len(response.body) > 16384 and "gzip" in encodings:
            return Response(gzip.compress(response.body, compresslevel=1), media_type="application/json",
                            headers={"Vary": "Accept-Encoding", "Content-Encoding": "gzip"})
        return response


@router.get("/prove")
def prove(request: Request, nonce: str = Query(pattern=r"^[A-Za-z0-9_-]{43}$")):
    """Answer an unauthenticated challenge without disclosing the mesh token."""
    hub = getattr(request.app.state, "mesh", None)
    if not hub or not hub.cfg.public_url or hub.cfg.iroh_enabled:
        raise HTTPException(404)
    origin = hub.cfg.public_url
    node = hub.cfg.node_id
    message = f"pga-mesh-proof-v1\n{nonce}\n{node}\n{origin}".encode()
    signature = hmac.new(hub.cfg.mesh_token.encode(), message, hashlib.sha256).hexdigest()
    return {"protocol": 1, "node": node, "origin": origin, "nonce": nonce, "proof": signature}


@router.get("/status")
def status(request: Request):
    hub = getattr(request.app.state, "mesh", None)
    if not hub:
        return {"enabled": False}
    return {"enabled": True, "transport": "iroh" if hub.cfg.iroh_enabled else "https",
            "iroh_endpoint_id": hub.iroh.endpoint_id if hub.iroh and hub.iroh.ready else None,
            "workspace_settings_port": (hub.iroh.settings_server.sockets[0].getsockname()[1]
                                        if hub.iroh and hub.iroh.ready and hub.iroh.settings_server else None),
            "devices": [{"id": "device-" + p.endpoint_id[:32], "name": p.node_name,
                         "endpoint_id": p.endpoint_id, "allow_workspace": p.allow_workspace}
                        for p in hub.iroh.sync_contacts().values()] if hub.iroh and hub.iroh.ready else [],
            "pairing_version": 1, "node": hub.cfg.node_name, "id": hub.cfg.node_id,
            "public_url": hub.cfg.public_url, "revision": hub.revision,
            "last_file_scan": hub.last_scan, "peers": hub.heads.copy(), "errors": hub.errors.copy(), "configured": sorted(hub.active_urls)}


def require_local_page(request):
    if (request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or request.client is None or request.client.host not in {"127.0.0.1", "::1"}
            or request.headers.get("origin") != str(request.base_url).rstrip("/")):
        raise HTTPException(403, "请从这台电脑的本机 PGA 打开设备页面")


class JoinCode(BaseModel):
    code: str = Field(min_length=1, max_length=16384)


async def pair_from_settings(request, code=None):
    require_local_page(request)
    from . import iroh_pair
    from .config import load_mesh_config
    from .iroh_runtime import IrohRuntime, identity, join_offline_node, operator_command

    state = request.app.state
    async with state.mesh_setup_lock:
        hub = state.mesh
        try:
            if hub and not hub.cfg.iroh_enabled:
                raise HTTPException(409, "本机正在使用其他组网方式")
            if hub is None:
                path = iroh_pair.config_path()
                if code:
                    await join_offline_node(code, path=path)
                else:
                    key = identity(path)
                    await asyncio.to_thread(iroh_pair.initialize_node, endpoint_id=key.public().to_bytes().hex(),
                                            endpoint_secret_key=key.to_bytes(), path=path)
                hub = MeshHub(state.mesh_factory, load_mesh_config(),
                              iroh_runtime=IrohRuntime(port=request.scope["server"][1]))
                try:
                    await hub.start()
                except BaseException:
                    await hub.close()
                    raise
                state.mesh = hub
                if code:
                    return {"joined": True}
            async with asyncio.timeout(25):
                while not hub.iroh or not hub.iroh.ready:
                    await asyncio.sleep(.1)
            if code:
                await operator_command({"action": "join", "code": code}, hub.iroh.path)
                return {"joined": True}
            invitation = await operator_command({"action": "invite", "role": "sync"}, hub.iroh.path)
            return JSONResponse({"code": invitation}, headers={"Cache-Control": "no-store"})
        except ImportError as exc:
            raise HTTPException(503, "当前 PGA 安装缺少 iroh 组件，请更新安装包") from exc
        except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
            raise HTTPException(409, "配对失败，请检查组网状态、配对码有效期及本机是否已有独立数据") from exc


@router.post("/settings/invite")
async def settings_invite(request: Request):
    return await pair_from_settings(request)


@router.post("/settings/join")
async def settings_join(body: JoinCode, request: Request):
    if not body.code.strip():
        raise HTTPException(422, "请输入配对码")
    return await pair_from_settings(request, body.code.strip())


@router.post("/device-pages/{page_id}/open")
async def open_device_page(page_id: str, request: Request):
    require_local_page(request)
    hub = getattr(request.app.state, "mesh", None)
    if not hub or not hub.iroh or not hub.iroh.ready:
        raise HTTPException(503, "本机组网尚未就绪")
    matches = [url for url in hub.iroh.sync_contacts()
               if page_id == "device-" + url.removeprefix("iroh://")[:32]]
    if len(matches) != 1:
        raise HTTPException(404, "找不到此页面绑定的已配对设备")
    peer = matches[0]
    try:
        origin = await hub.request_origin(peer, scope="http")
        response = await hub.client.get(origin + "/v1/mesh/status", timeout=20)
        response.raise_for_status()
        if response.json().get("iroh_endpoint_id") != peer.removeprefix("iroh://"):
            raise HTTPException(503, "对端返回的设备身份与页面绑定不一致")
    except httpx.TimeoutException as exc:
        raise HTTPException(503, "通过 iroh 等待对端 PGA 响应超时") from exc
    except httpx.RemoteProtocolError as exc:
        raise HTTPException(503, "iroh 网关连接已关闭，对端未返回完整 HTTP 响应") from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(503, f"对端 PGA 状态检查返回 HTTP {exc.response.status_code}") from exc
    except (OSError, httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:
        log.warning("device page gateway failed: %s", type(exc).__name__)
        raise HTTPException(503, "无法连接或确认目标设备，请检查对端 PGA 和组网连接") from exc
    return {"origin": origin}


@router.post("/device-pages/{page_id}/dirs/{user_id}")
async def device_dirs(page_id: str, user_id: uuid.UUID, request: Request, path: str = Query("", max_length=1000)):
    gateway = await open_device_page(page_id, request)
    try:
        response = await request.app.state.mesh.client.get(
            gateway["origin"] + f"/v1/users/{user_id}/dirs", params={"path": path}, timeout=20)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "无法读取对端目录") from exc


@router.get("/identity")
def identity(request: Request, x_pga_mesh_token: str = Header(default="")):
    hub = authorized(request, x_pga_mesh_token)
    return {"protocol": 1, "node": hub.cfg.node_id}


class PairRequest(BaseModel):
    code: str = Field(max_length=100)
    claim: str = Field(max_length=100)
    url: str = Field(max_length=512)


@router.post("/pair")
async def pair(request: Request, body: PairRequest):
    hub = getattr(request.app.state, "mesh", None)
    if not hub or hub.cfg.iroh_enabled:
        raise HTTPException(404)
    if body.url in hub.disabled_urls:
        raise HTTPException(403, "this peer is disabled in the local mesh configuration")

    def commit_pair():
        with hub.factory.begin() as session:
            return pairing.redeem(session, hub.cfg, body.code, body.claim, body.url)

    try:
        result = await asyncio.to_thread(commit_pair)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from exc
    hub.trusted_urls.add(body.url)
    hub.follow(body.url)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
