"""Configure this checkout's mesh identity without placing a token in shell history."""
import argparse
import getpass
import os
import sys
import tempfile
from pathlib import Path

import httpx
import yaml
from sqlalchemy import select

from pga.db.models import MeshPeerState, User
from pga.db.session import get_sessionmaker
from .config import MeshConfig, PeerConfig, config_path, load_mesh_config
from .sync import SELF


def save(path: Path, cfg, *, new: bool):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
        temp = Path(f.name)
        try:
            yaml.safe_dump(cfg.model_dump(), f, sort_keys=False, allow_unicode=True)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            if new:
                os.link(temp, path)
            else:
                os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(prog="python -m pga.mesh")
    parser.add_argument("command", choices=["init", "join", "add-peer", "token"])
    parser.add_argument("--peer", action="append", default=[], help="HTTPS URL from tailscale serve status")
    parser.add_argument("--name", help="name for a new installation")
    args = parser.parse_args()
    path = config_path()
    new = args.command in ("init", "join")
    if path.exists() == new:
        parser.error("configuration already exists" if new else "configure this node first")
    cfg = MeshConfig(enabled=True) if new else load_mesh_config()
    if args.command == "token":
        print(cfg.mesh_token)
        return
    if args.command != "init" and not args.peer:
        parser.error("--peer is required")
    if args.name and new:
        cfg.node_name = args.name
    for value in args.peer:
        peer = PeerConfig(url=value.rstrip("/"))
        if peer not in cfg.peers:
            cfg.peers.append(peer)
    if args.command == "join":
        from .files import Files
        with get_sessionmaker()() as s:
            if s.get(MeshPeerState, SELF) or s.scalar(select(User.id).limit(1)):
                parser.error("join needs a fresh PGA database; keep your existing copy and use a new installation")
        if any(p.is_dir() and any(p.iterdir()) for p in Files().folders.values()):
            parser.error("join needs empty local synced folders; keep the existing data and use a new installation")
        token = getpass.getpass("Existing mesh token: ").strip()
        if len(token) < 32:
            parser.error("mesh token must be at least 32 characters")
        cfg.mesh_token = token
        response = httpx.get(cfg.peers[0].normalized_url() + "/v1/mesh/identity",
                             headers={"X-PGA-Mesh-Token": token}, timeout=10, trust_env=False)
        response.raise_for_status()
        if response.json()["protocol"] != 1:
            parser.error("incompatible peer")
    save(path, cfg, new=new)
    print(f"Saved {path}. Restart PGA to apply.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, httpx.HTTPError) as exc:
        sys.exit(str(exc))
