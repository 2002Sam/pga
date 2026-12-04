"""Persistent, key-pinned invitations for PGA's iroh transport."""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[3]

INVITE_PREFIX = "pga-iroh1:"
SECRET = re.compile(r"^[A-Za-z0-9_-]{43}$")
ENDPOINT_ID = re.compile(r"^[0-9a-f]{64}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
INVITATION_TTL = 15 * 60
MAX_INVITE_SIZE = 8192


class IrohPeer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint_id: str
    node_id: str
    node_name: str
    role: Literal["sync", "mobile"]
    ticket: str | None = None
    paired_at: int
    allow_workspace: bool = False

    @field_validator("endpoint_id")
    @classmethod
    def valid_endpoint_id(cls, value: str) -> str:
        if not ENDPOINT_ID.fullmatch(value):
            raise ValueError("invalid iroh endpoint ID")
        return value

    @field_validator("node_id", "node_name")
    @classmethod
    def bounded_identity_text(cls, value: str) -> str:
        if not value or len(value) > 120 or any(ord(char) < 0x20 for char in value):
            raise ValueError("invalid PGA peer identity")
        return value

    @field_validator("ticket")
    @classmethod
    def bounded_ticket(cls, value: str | None) -> str | None:
        if value is not None and (not value or len(value) > 4096 or any(ord(c) < 0x20 for c in value)):
            raise ValueError("invalid iroh peer ticket")
        return value


class PendingInvitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    digest: str
    role: Literal["sync", "mobile"]
    issued_at: int
    expires_at: int
    claimant_endpoint_id: str | None = None
    claimant_node_id: str | None = None
    claimant_node_name: str | None = None
    revoked: bool = False


class PendingJoin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invite: str
    mesh_token: str | None = None

    @field_validator("invite")
    @classmethod
    def bounded_invitation(cls, value: str) -> str:
        if len(value) > MAX_INVITE_SIZE:
            raise ValueError("invalid saved iroh invitation")
        return value


class IrohMeshConfig(BaseModel):
    """Transport identity and peer trust, separate from the legacy mesh.yaml."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    node_id: str
    node_name: str
    endpoint_id: str
    endpoint_secret_key_b64: str
    peers: list[IrohPeer] = Field(default_factory=list)
    revoked: list[str] = Field(default_factory=list)
    invitations: list[PendingInvitation] = Field(default_factory=list)
    relay_urls: list[str] | None = None
    pending_join: PendingJoin | None = None

    @field_validator("revoked")
    @classmethod
    def valid_revoked(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value) or any(not ENDPOINT_ID.fullmatch(item) for item in value):
            raise ValueError("invalid revoked iroh identities")
        return value

    @model_validator(mode="after")
    def unique_peers(self):
        ids = [peer.endpoint_id for peer in self.peers]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate trusted iroh endpoint")
        return self

    @field_validator("endpoint_id")
    @classmethod
    def valid_local_endpoint_id(cls, value: str) -> str:
        if not ENDPOINT_ID.fullmatch(value):
            raise ValueError("invalid iroh endpoint ID")
        return value

    @field_validator("endpoint_secret_key_b64")
    @classmethod
    def valid_secret_key(cls, value: str) -> str:
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except (ValueError, TypeError):
            raise ValueError("invalid iroh secret key") from None
        if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
            raise ValueError("invalid iroh secret key")
        return value

    @field_validator("relay_urls")
    @classmethod
    def valid_relays(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        from urllib.parse import urlsplit
        for relay in value:
            parsed = urlsplit(relay)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("custom iroh relays must use HTTPS URLs")
        return value


class Invitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    issuer_node_id: str
    issuer_node_name: str
    issuer_endpoint_id: str
    issuer_ticket: str
    secret: str
    role: Literal["sync", "mobile"]
    issued_at: int
    expires_at: int

    @field_validator("issuer_endpoint_id")
    @classmethod
    def valid_issuer_endpoint_id(cls, value: str) -> str:
        if not ENDPOINT_ID.fullmatch(value):
            raise ValueError("invalid issuer endpoint ID")
        return value

    @field_validator("secret")
    @classmethod
    def valid_secret(cls, value: str) -> str:
        if not SECRET.fullmatch(value):
            raise ValueError("invalid invitation secret")
        return value

    @field_validator("issuer_ticket")
    @classmethod
    def valid_ticket(cls, value: str) -> str:
        if not value or len(value) > 4096 or any(ord(char) < 0x20 for char in value):
            raise ValueError("invalid iroh endpoint ticket")
        return value


def config_path() -> Path:
    return Path(os.environ.get("PGA_IROH_MESH_FILE") or ROOT / "mesh.iroh.yaml").expanduser()


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def _encode(value: dict) -> str:
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode()
    return INVITE_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(value: str) -> dict:
    if not isinstance(value, str) or not value.startswith(INVITE_PREFIX) or len(value) > MAX_INVITE_SIZE:
        raise ValueError("invalid PGA iroh invitation")
    encoded = value[len(INVITE_PREFIX):]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", encoded):
        raise ValueError("invalid PGA iroh invitation")
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        result = json.loads(raw)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("invalid PGA iroh invitation") from None
    if not isinstance(result, dict):
        raise ValueError("invalid PGA iroh invitation")
    return result


def parse_invitation(value: str, *, now: int | None = None, allow_expired: bool = False) -> Invitation:
    try:
        invite = Invitation.model_validate(_decode(value))
    except (ValidationError, ValueError):
        raise ValueError("invalid PGA iroh invitation") from None
    current = int(time.time()) if now is None else now
    if ((invite.expires_at <= current and not allow_expired) or invite.issued_at > current + 60
            or invite.expires_at <= invite.issued_at
            or invite.expires_at - invite.issued_at > INVITATION_TTL):
        raise ValueError("PGA iroh invitation is expired or invalid")
    return invite


def load(path: Path | None = None) -> IrohMeshConfig:
    config_file = path or config_path()
    raw = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("invalid PGA iroh configuration")
    try:
        return IrohMeshConfig.model_validate(raw)
    except ValidationError:
        raise ValueError("invalid PGA iroh configuration") from None


def save(cfg: IrohMeshConfig, path: Path | None = None, *, create: bool = False) -> None:
    target = path or config_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    encoded = yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    fd, name = tempfile.mkstemp(prefix="." + target.name + ".", dir=target.parent)
    temp = Path(name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if create:
            try:
                os.link(temp, target)
            except FileExistsError:
                raise ValueError("PGA iroh configuration already exists") from None
        else:
            os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


@contextlib.contextmanager
def edit(path: Path | None = None):
    """Serialize peer changes across HTTP handlers and CLI processes."""
    target = path or config_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = target.with_name("." + target.name + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        cfg = load(target)
        yield cfg
        save(cfg, target)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def create_config(*, node_id: str, node_name: str, endpoint_id: str,
                  endpoint_secret_key: bytes, relay_urls: list[str] | None = None) -> IrohMeshConfig:
    if len(endpoint_secret_key) != 32:
        raise ValueError("iroh private key must contain exactly 32 bytes")
    key = base64.urlsafe_b64encode(endpoint_secret_key).decode().rstrip("=")
    return IrohMeshConfig(node_id=node_id, node_name=node_name, endpoint_id=endpoint_id,
                          endpoint_secret_key_b64=key, relay_urls=relay_urls)


def sync_proof(mesh_token: str, invite: Invitation, claimant_endpoint_id: str) -> str:
    if not TOKEN.fullmatch(mesh_token) or not ENDPOINT_ID.fullmatch(claimant_endpoint_id):
        raise ValueError("invalid PGA sync proof inputs")
    message = ("pga-iroh-sync-enroll-v1\0" + invite.secret + "\0"
               + claimant_endpoint_id + "\0" + invite.issuer_endpoint_id).encode("ascii")
    return hmac.new(mesh_token.encode("ascii"), message, hashlib.sha256).hexdigest()


def issue(cfg: IrohMeshConfig, issuer_ticket: str, role: Literal["sync", "mobile"] = "sync",
          *, now: int | None = None) -> str:
    current = int(time.time()) if now is None else now
    invite = Invitation(issuer_node_id=cfg.node_id, issuer_node_name=cfg.node_name,
                        issuer_endpoint_id=cfg.endpoint_id, issuer_ticket=issuer_ticket,
                        secret=secrets.token_urlsafe(32), role=role,
                        issued_at=current, expires_at=current + INVITATION_TTL)
    cfg.invitations = [row for row in cfg.invitations
                       if row.expires_at > current or row.claimant_endpoint_id is not None]
    cfg.invitations.append(PendingInvitation(digest=_digest(invite.secret), role=role,
                                             issued_at=invite.issued_at, expires_at=invite.expires_at))
    return _encode(invite.model_dump())


def redeem(cfg: IrohMeshConfig, invitation: str, *, authenticated_remote_id: str,
           claimant_endpoint_id: str, claimant_node_id: str, claimant_node_name: str,
           claimant_ticket: str | None = None, mesh_token: str | None = None,
           mesh_proof: str | None = None, now: int | None = None) -> tuple[IrohPeer, dict]:
    """Consume invitation only after transport authentication binds the presented peer key."""
    parsed = parse_invitation(invitation, now=now, allow_expired=True)
    if parsed.issuer_endpoint_id != cfg.endpoint_id or parsed.issuer_node_id != cfg.node_id:
        raise ValueError("invitation belongs to a different PGA iroh node")
    if parsed.role == "sync" and (not mesh_token or not TOKEN.fullmatch(mesh_token)):
        raise ValueError("sync pairing needs a valid PGA synchronization token")
    if not ENDPOINT_ID.fullmatch(authenticated_remote_id) or claimant_endpoint_id != authenticated_remote_id:
        raise ValueError("claimed endpoint ID does not match authenticated iroh connection")
    digest = _digest(parsed.secret)
    pending = next((row for row in cfg.invitations if secrets.compare_digest(row.digest, digest)), None)
    current = int(time.time()) if now is None else now
    retry = pending is not None and pending.claimant_endpoint_id == authenticated_remote_id
    if (not pending or (pending.expires_at <= current and not retry)
            or pending.role != parsed.role or pending.revoked):
        raise ValueError("invitation is invalid, expired, or already consumed")
    if parsed.role == "sync" and mesh_proof is not None:
        if not mesh_token or not hmac.compare_digest(
                mesh_proof, sync_proof(mesh_token, parsed, authenticated_remote_id)):
            raise ValueError("peer belongs to a different PGA mesh")
    if authenticated_remote_id in cfg.revoked:
        # Only an unused, live invitation can grant access again after explicit revoke.
        if pending.claimant_endpoint_id is not None:
            raise ValueError("revoked iroh peer must use a fresh invitation")
    previous = next((peer for peer in cfg.peers if peer.endpoint_id == authenticated_remote_id), None)
    if pending.claimant_endpoint_id is not None:
        if pending.claimant_endpoint_id != authenticated_remote_id:
            raise ValueError("invitation has already been used by another device")
        if (pending.claimant_node_id, pending.claimant_node_name) != (claimant_node_id, claimant_node_name):
            raise ValueError("invitation retry identity does not match")
    if previous and (previous.node_id != claimant_node_id or previous.role != parsed.role):
        raise ValueError("this iroh endpoint is already trusted under a different identity")
    peer = previous or IrohPeer(endpoint_id=authenticated_remote_id, node_id=claimant_node_id,
                                node_name=claimant_node_name, role=parsed.role,
                                ticket=claimant_ticket, paired_at=current)
    pending.claimant_endpoint_id = authenticated_remote_id
    pending.claimant_node_id = claimant_node_id
    pending.claimant_node_name = claimant_node_name
    if not previous:
        cfg.peers.append(peer)
    cfg.revoked = [item for item in cfg.revoked if item != authenticated_remote_id]
    response = {"version": 1, "role": parsed.role, "node_id": cfg.node_id,
                "node_name": cfg.node_name, "endpoint_id": cfg.endpoint_id,
                "issuer_ticket": parsed.issuer_ticket}
    if parsed.role == "sync":
        response["mesh_token"] = mesh_token
    return peer, response


def add_joined_peer(cfg: IrohMeshConfig, invite_text: str, *, endpoint_secret_key: bytes,
                    endpoint_id: str, authenticated_remote_id: str,
                    claimant_ticket: str | None = None,
                    now: int | None = None) -> tuple[IrohMeshConfig, Invitation]:
    """Record inviter as a trusted peer after verifying the ticket's advertised key."""
    invite = parse_invitation(invite_text, now=now)
    if len(endpoint_secret_key) != 32 or endpoint_id == invite.issuer_endpoint_id:
        raise ValueError("invalid local endpoint identity")
    if authenticated_remote_id != invite.issuer_endpoint_id:
        raise ValueError("invitation endpoint does not match authenticated peer")
    if any(peer.endpoint_id == endpoint_id for peer in cfg.peers):
        raise ValueError("local endpoint cannot be its own peer")
    previous = next((p for p in cfg.peers if p.endpoint_id == invite.issuer_endpoint_id), None)
    if previous and (previous.node_id != invite.issuer_node_id or previous.role != invite.role):
        raise ValueError("invitation issuer identity conflicts with a saved peer")
    if not previous:
        cfg.peers.append(IrohPeer(endpoint_id=invite.issuer_endpoint_id,
                                  node_id=invite.issuer_node_id, node_name=invite.issuer_node_name,
                                  role=invite.role, ticket=invite.issuer_ticket,
                                  paired_at=int(time.time()) if now is None else now))
    return cfg, invite


def authorized_peer(cfg: IrohMeshConfig, endpoint_id: str, *, role: str | None = None) -> IrohPeer:
    peer = next((item for item in cfg.peers if secrets.compare_digest(item.endpoint_id, endpoint_id)), None)
    if peer is None or (role is not None and peer.role != role):
        raise PermissionError("iroh peer is not authorized for this PGA operation")
    return peer


def revoke(cfg: IrohMeshConfig, endpoint_id: str) -> bool:
    if not ENDPOINT_ID.fullmatch(endpoint_id):
        raise ValueError("invalid iroh endpoint ID")
    original = len(cfg.peers)
    cfg.peers = [peer for peer in cfg.peers if not secrets.compare_digest(peer.endpoint_id, endpoint_id)]
    changed = len(cfg.peers) != original
    for invitation in cfg.invitations:
        if invitation.claimant_endpoint_id == endpoint_id:
            changed = changed or not invitation.revoked
            invitation.revoked = True
    if endpoint_id not in cfg.revoked:
        cfg.revoked.append(endpoint_id)
        changed = True
    return changed


def learn_sync_contacts(cfg: IrohMeshConfig, contacts: list[IrohPeer]) -> int:
    """Learn explicitly introduced sync peers without undoing a local revocation."""
    changed = 0
    current = {peer.endpoint_id: peer for peer in cfg.peers}
    for peer in contacts:
        if peer.role != "sync" or peer.endpoint_id in cfg.revoked or peer.endpoint_id == cfg.endpoint_id:
            continue
        existing = current.get(peer.endpoint_id)
        if existing and (existing.node_id != peer.node_id or existing.role != peer.role):
            continue
        if existing is None:
            cfg.peers.append(peer)
            current[peer.endpoint_id] = peer
            changed += 1
    return changed




def issue_code(ticket: str, role: Literal["sync", "mobile"] = "sync",
               *, path: Path | None = None, mesh_cfg=None, now: int | None = None) -> str:
    with edit(path) as cfg:
        if role == "sync":
            if mesh_cfg is None:
                from .config import load_mesh_config
                mesh_cfg = load_mesh_config()
            legacy = mesh_cfg
            if not legacy.enabled or not legacy.mesh_token:
                raise ValueError("sync pairing requires an initialized PGA mesh")
        code = issue(cfg, ticket, role, now=now)
    return code


def handle_pair(authenticated_remote_id: str, request: dict[str, object], *,
                own_ticket: str, mesh_path: Path | None = None, mesh_cfg=None,
                iro_path: Path | None = None, now: int | None = None) -> dict:
    """Redeem a bounded transport-authenticated request and persist trust before responding."""
    if not isinstance(request, dict) or len(json.dumps(request)) > 4096:
        raise ValueError("invalid iroh pairing request")
    allowed = {"invite", "claimant_endpoint_id", "claimant_node_id", "claimant_node_name",
               "claimant_ticket", "claimant_mesh_proof"}
    if set(request) - allowed:
        raise ValueError("unexpected iroh pairing fields")
    invite = request.get("invite")
    endpoint_id = request.get("claimant_endpoint_id")
    node_id = request.get("claimant_node_id")
    node_name = request.get("claimant_node_name")
    ticket = request.get("claimant_ticket")
    claimant_mesh_proof = request.get("claimant_mesh_proof")
    if (not isinstance(invite, str) or not isinstance(endpoint_id, str)
            or not isinstance(node_id, str) or not isinstance(node_name, str)
            or (ticket is not None and not isinstance(ticket, str))
            or (claimant_mesh_proof is not None and not isinstance(claimant_mesh_proof, str))):
        raise ValueError("invalid iroh pairing request")
    parsed = parse_invitation(invite, now=now, allow_expired=True)
    if ticket is not None:
        try:
            from .iroh_transport import ticket_id
            if ticket_id(ticket) != authenticated_remote_id:
                raise ValueError("claimant ticket does not match authenticated iroh connection")
        except (TypeError, ValueError):
            raise ValueError("claimant ticket does not match authenticated iroh connection") from None
    if parsed.role == "sync":
        if mesh_cfg is not None:
            legacy = mesh_cfg
        elif mesh_path is not None:
            from .config import MeshConfig
            legacy = MeshConfig.model_validate(yaml.safe_load(mesh_path.read_text(encoding="utf-8")))
        else:
            from .config import load_mesh_config
            legacy = load_mesh_config()
        if not legacy.enabled or not legacy.mesh_token:
            raise ValueError("this PGA node is not configured for data synchronization")
        sync_secret = legacy.mesh_token
    else:
        sync_secret = None
    with edit(iro_path) as cfg:
        if not own_ticket:
            raise ValueError("own iroh ticket is unavailable")
        _, response = redeem(cfg, invite, authenticated_remote_id=authenticated_remote_id,
                             claimant_endpoint_id=endpoint_id, claimant_node_id=node_id,
                             claimant_node_name=node_name, claimant_ticket=ticket,
                             mesh_token=sync_secret, mesh_proof=claimant_mesh_proof, now=now)
        response["issuer_ticket"] = own_ticket
    return response


def fresh_node_guard(*, mobile_only: bool = False):
    """Refuse data sync enrollment if the target already contains independent PGA data."""
    if mobile_only:
        return None
    from sqlalchemy import func, select
    from pga.db.models import MeshPeerState, User
    from pga.db.session import get_sessionmaker
    from .config import config_path as legacy_config_path, load_mesh_config
    from .sync import SELF

    path = legacy_config_path()
    if path.exists():
        cfg = load_mesh_config()
        if not cfg.enabled:
            raise ValueError("the local PGA mesh is disabled")
        return cfg
    with get_sessionmaker()() as session:
        if session.get(MeshPeerState, SELF) or session.scalar(select(func.count(User.id))):
            raise ValueError("joining a different mesh requires a fresh PGA database")
    from .files import Files
    if any(folder.is_dir() and any(folder.iterdir()) for folder in Files().folders.values()):
        raise ValueError("joining a different mesh requires empty PGA-managed folders")
    return None


def initialize_node(*, endpoint_id: str, endpoint_secret_key: bytes, node_name: str | None = None,
                    relay_urls: list[str] | None = None, local_port: int | None = None,
                    mobile_only: bool = False, path: Path | None = None) -> IrohMeshConfig:
    """Create the local iroh identity while preserving an existing PGA mesh identity."""
    target = path or config_path()
    if target.exists():
        cfg = load(target)
        if cfg.endpoint_id != endpoint_id or base64.urlsafe_b64decode(
                cfg.endpoint_secret_key_b64 + "=" * (-len(cfg.endpoint_secret_key_b64) % 4)) != endpoint_secret_key:
            raise ValueError("this installation already has a different iroh identity")
        if not mobile_only:
            from .config import config_path as legacy_config_path, load_mesh_config
            from .__main__ import save as save_legacy
            if not legacy_config_path().is_file() or cfg.pending_join:
                raise ValueError("finish the pending PGA enrollment before issuing invitations")
            legacy = load_mesh_config()
            if legacy.node_id != cfg.node_id or not legacy.enabled:
                raise ValueError("saved iroh identity does not belong to this PGA node")
            if not legacy.iroh_enabled:
                legacy.iroh_enabled = True
                save_legacy(legacy_config_path(), legacy, new=False)
        return cfg
    if mobile_only:
        import socket
        node_id = secrets.token_hex(16)
        local_name = node_name or socket.gethostname()
    else:
        from .config import config_path as legacy_config_path, load_mesh_config
        legacy_path = legacy_config_path()
        if legacy_path.exists():
            legacy = load_mesh_config()
            if not legacy.enabled:
                raise ValueError("the local PGA mesh is disabled")
        else:
            from .setup import initialize
            legacy = initialize()
            legacy.background_worker = True
        node_id = legacy.node_id
        local_name = node_name or legacy.node_name
    cfg = create_config(node_id=node_id, node_name=local_name,
                        endpoint_id=endpoint_id, endpoint_secret_key=endpoint_secret_key,
                        relay_urls=relay_urls)
    save(cfg, target, create=True)
    # Root integrations may set iroh_enabled after the transport has bound its identity.
    if not mobile_only:
        from .__main__ import save as save_legacy
        from .config import config_path as legacy_config_path
        legacy.iroh_enabled = True
        save_legacy(legacy_config_path(), legacy, new=False)
    return cfg


async def join_node(code: str, *, endpoint_id: str, endpoint_secret_key: bytes,
                    request_pair, ticket: str | None = None, node_name: str | None = None,
                    mobile_only: bool = False, relay_urls: list[str] | None = None,
                    path: Path | None = None, now: int | None = None) -> IrohMeshConfig:
    """Persist local key before pairing, then idempotently complete after a lost reply."""
    invite = parse_invitation(code, now=now, allow_expired=True)
    expected_role = "mobile" if mobile_only else "sync"
    if invite.role != expected_role:
        raise ValueError(f"this invitation is for the {invite.role} role")
    legacy = fresh_node_guard(mobile_only=mobile_only)
    target = path or config_path()
    if target.exists():
        with edit(target) as stored:
            if stored.endpoint_id != endpoint_id:
                raise ValueError("local transport key differs from the saved iroh identity")
            if stored.pending_join and stored.pending_join.invite != code:
                previous = parse_invitation(stored.pending_join.invite, now=now, allow_expired=True)
                if previous.issuer_endpoint_id != invite.issuer_endpoint_id or previous.role != invite.role:
                    raise ValueError("another PGA iroh pairing is already pending")
                parse_invitation(code, now=now)
                stored.pending_join.invite = code
            if stored.pending_join is None:
                parse_invitation(code, now=now)
                stored.pending_join = PendingJoin(invite=code,
                                                  mesh_token=legacy.mesh_token if legacy else None)
            cfg = stored.model_copy(deep=True)
    else:
        parse_invitation(code, now=now)
        import socket
        node_id = legacy.node_id if legacy is not None else secrets.token_hex(16)
        cfg = create_config(node_id=node_id, node_name=node_name or socket.gethostname(),
                            endpoint_id=endpoint_id, endpoint_secret_key=endpoint_secret_key,
                            relay_urls=relay_urls)
        cfg.pending_join = PendingJoin(invite=code,
                                       mesh_token=legacy.mesh_token if legacy is not None else None)
        save(cfg, target, create=True)
    request = {"invite": code, "claimant_endpoint_id": cfg.endpoint_id,
               "claimant_node_id": cfg.node_id, "claimant_node_name": cfg.node_name,
               "claimant_ticket": ticket,
               "claimant_mesh_proof": (sync_proof(cfg.pending_join.mesh_token, invite, cfg.endpoint_id)
                                       if cfg.pending_join.mesh_token else None)}
    result = await request_pair(invite.issuer_ticket, request)
    if isinstance(result, tuple) and len(result) == 2:
        response, authenticated_remote_id = result
    else:
        response = result
        authenticated_remote_id = response.get("_authenticated_remote_id") if isinstance(response, dict) else None
    if authenticated_remote_id != invite.issuer_endpoint_id:
        raise ValueError("iroh pairing response came from an untrusted endpoint")
    if (not isinstance(response, dict) or response.get("version") != 1
            or response.get("role") != expected_role or response.get("endpoint_id") != invite.issuer_endpoint_id
            or response.get("node_id") != invite.issuer_node_id):
        raise ValueError("invalid iroh pairing response")
    # The transport pins the remote handshake key to the ticket. The returned
    # ticket can carry fresher route hints, so only its identity may be used.
    response_ticket = response.get("issuer_ticket")
    if response_ticket is not None:
        try:
            from .iroh_transport import ticket_id
            if ticket_id(response_ticket) != invite.issuer_endpoint_id:
                raise ValueError("iroh pairing response does not match the invitation key")
        except (TypeError, ValueError):
            raise ValueError("iroh pairing response does not match the invitation key") from None
    if expected_role == "sync":
        token = response.get("mesh_token")
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise ValueError("invalid PGA mesh synchronization token")
        if legacy is not None and not secrets.compare_digest(legacy.mesh_token, token):
            raise ValueError("local PGA data belongs to a different mesh")
        if legacy is None:
            from .__main__ import save as save_legacy
            from .config import MeshConfig, config_path as legacy_config_path
            legacy = MeshConfig(enabled=True, node_id=cfg.node_id, node_name=cfg.node_name,
                                mesh_token=token, iroh_enabled=True)
            save_legacy(legacy_config_path(), legacy, new=True)
        else:
            legacy.iroh_enabled = True
            from .__main__ import save as save_legacy
            from .config import config_path as legacy_config_path
            save_legacy(legacy_config_path(), legacy, new=False)
    elif "mesh_token" in response:
        raise ValueError("mobile-only pairing must not receive a synchronization token")
    with edit(target) as stored:
        if stored.endpoint_id != cfg.endpoint_id:
            raise ValueError("saved iroh identity changed during pairing")
        if stored.pending_join is not None and stored.pending_join.invite != code:
            raise ValueError("a newer pairing is in progress for this node")
        existing = next((peer for peer in stored.peers if peer.endpoint_id == invite.issuer_endpoint_id), None)
        if existing and (existing.node_id != invite.issuer_node_id or existing.role != expected_role):
            raise ValueError("invited iroh node conflicts with a saved peer")
        if not existing:
            stored.peers.append(IrohPeer(endpoint_id=invite.issuer_endpoint_id,
                                         node_id=invite.issuer_node_id, node_name=invite.issuer_node_name,
                                         role=expected_role, ticket=response_ticket or invite.issuer_ticket,
                                         paired_at=int(time.time()) if now is None else now))
        else:
            existing.ticket = response_ticket or invite.issuer_ticket
            existing.node_name = invite.issuer_node_name
        stored.revoked = [item for item in stored.revoked if item != invite.issuer_endpoint_id]
        stored.pending_join = None
        cfg = stored.model_copy(deep=True)
    return cfg
