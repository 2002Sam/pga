"""Short-lived bearer invitations. PostgreSQL serializes concurrent redemption attempts."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, select

from pga.db.models import MeshInvitation
from pga.db.types import utcnow

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
TAILNAME = re.compile(rf"{LABEL}\.({LABEL}\.ts\.net)")


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def tailnet(origin: str) -> str:
    """Pair only HTTPS machine origins within one MagicDNS domain."""
    p = urlsplit(origin)
    name = p.hostname or ""
    host = TAILNAME.fullmatch(name)
    if (not host or p.scheme != "https" or p.port == 0
            or origin != f"https://{name}" + (f":{p.port}" if p.port is not None else "")):
        raise ValueError("需要本机 Tailscale 的 HTTPS 节点地址")
    return host[1]


def issue(session, cfg, origin):
    tailnet(origin)
    now = utcnow()
    session.execute(delete(MeshInvitation).where(MeshInvitation.expires <= now, MeshInvitation.peer_url.is_(None)))
    secret = secrets.token_urlsafe(32)
    session.add(MeshInvitation(digest=digest(secret), issuer=cfg.node_id, origin=origin,
                               expires=now + timedelta(minutes=15)))
    return f"{origin}#pga1.{secret}"


def decode(code, own_url):
    origin, separator, secret = code.strip().partition("#pga1.")
    if (not separator or not TOKEN.fullmatch(secret) or tailnet(origin) != tailnet(own_url)
            or urlsplit(origin).hostname == urlsplit(own_url).hostname):
        raise ValueError("请使用同一个 Tailscale 网络中另一台 PGA 电脑给出的完整配对码")
    return origin, secret


def redeem(session, cfg, secret, claim, peer_url):
    if not TOKEN.fullmatch(secret) or not TOKEN.fullmatch(claim):
        raise ValueError("配对码无效")
    row = session.scalar(select(MeshInvitation).where(MeshInvitation.digest == digest(secret)).with_for_update())
    if not row or row.issuer != cfg.node_id or row.expires <= utcnow():
        raise ValueError("配对码无效或已过期")
    if (tailnet(row.origin) != tailnet(peer_url)
            or urlsplit(row.origin).hostname == urlsplit(peer_url).hostname):
        raise ValueError("节点必须属于同一个 Tailscale 网络")
    fingerprint = digest(claim)
    if row.claimant and (not hmac.compare_digest(row.claimant, fingerprint) or row.peer_url != peer_url):
        raise ValueError("配对码已被其他设备使用")
    row.claimant, row.peer_url = fingerprint, peer_url
    return {"protocol": 1, "node": cfg.node_id, "mesh_token": cfg.mesh_token}


def paired_urls(session, issuer):
    return list(session.scalars(select(MeshInvitation.peer_url).where(
        MeshInvitation.issuer == issuer, MeshInvitation.peer_url.is_not(None)).distinct()))
