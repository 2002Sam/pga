"""Local peer identity and explicitly trusted HTTPS endpoints."""
from __future__ import annotations

import os
import secrets
import socket
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, model_validator

from pga.agents.pool import ROOT


class PeerConfig(BaseModel):
    url: str
    enabled: bool = True

    def normalized_url(self) -> str:
        return self.url.rstrip("/")

    @model_validator(mode="after")
    def valid_endpoint(self):
        parsed = urlsplit(self.url)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parsed.hostname or parsed.username or parsed.password or parsed.path.rstrip("/")
                or parsed.query or parsed.fragment or parsed.scheme not in ({"https", "http"} if local else {"https"})):
            raise ValueError("peer must be an HTTPS origin (loopback also accepts HTTP)")
        return self


class MeshConfig(BaseModel):
    enabled: bool = False
    iroh_enabled: bool = False
    node_id: str = Field(default_factory=lambda: secrets.token_hex(16), pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    node_name: str = Field(default_factory=socket.gethostname)
    mesh_token: str = Field(default_factory=lambda: secrets.token_urlsafe(32), min_length=32)
    peers: list[PeerConfig] = Field(default_factory=list)
    # The Tailscale HTTPS origin used by the one-click enrollment flow. When
    # present, authenticated peers may exchange other origins in this tailnet.
    public_url: str | None = None
    sync_live: bool = True
    poll_seconds: float = Field(default=1.0, ge=0.2, le=60)
    # Only one node should schedule unattended work for replicated users.
    background_worker: bool = False

    @model_validator(mode="after")
    def valid_public_url(self):
        if self.public_url is None:
            return self
        from .pairing import tailnet
        try:
            tailnet(self.public_url)
        except ValueError:
            raise ValueError("public_url must be this node's canonical Tailscale HTTPS origin")
        return self


def config_path() -> Path:
    return Path(os.environ.get("PGA_MESH_FILE") or ROOT / "mesh.yaml").expanduser()


def load_mesh_config() -> MeshConfig:
    path = config_path()
    if not path.exists():
        return MeshConfig()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or (raw.get("enabled") and not {"node_id", "mesh_token"}.issubset(raw)):
        raise ValueError("incomplete mesh identity; restore the configuration created by python -m pga.mesh")
    return MeshConfig.model_validate(raw)
