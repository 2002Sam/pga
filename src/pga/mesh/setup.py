"""Local enrollment actions used by the desktop launchers."""
from __future__ import annotations

import getpass
import os
import secrets
import sys
import tempfile
from pathlib import Path

import httpx
from sqlalchemy import select

from pga.db.models import MeshPeerState, User
from pga.db.session import get_sessionmaker
from . import pairing
from .__main__ import save
from .config import MeshConfig, PeerConfig, config_path, load_mesh_config
from .files import Files
from .sync import SELF


def initialize(origin=None):
    if config_path().exists():
        cfg = load_mesh_config()
        if not cfg.enabled:
            raise ValueError("本机已有停用的 mesh.yaml，请先检查原来的配置")
        if origin and cfg.public_url and pairing.tailnet(origin) != pairing.tailnet(cfg.public_url):
            raise ValueError("当前节点已加入另一个 Tailscale 网络。请先使用原网络，或另建安装来加入新网络")
        if origin and cfg.public_url != origin:
            cfg.public_url = origin
            save(config_path(), cfg, new=False)
        return cfg
    with get_sessionmaker()() as s:
        if s.get(MeshPeerState, SELF):
            raise ValueError("此数据库已加入过组网，请恢复它原来的 mesh.yaml")
    cfg = MeshConfig(enabled=True, public_url=origin, background_worker=bool(origin))
    save(config_path(), cfg, new=True)
    return cfg


def join(code, origin):
    remote, secret = pairing.decode(code, origin)
    if config_path().exists():
        raise ValueError("当前安装已经有组网配置")
    with get_sessionmaker()() as s:
        if s.get(MeshPeerState, SELF) or s.scalar(select(User.id).limit(1)):
            raise ValueError("加入其他节点需要新安装的空数据库，当前数据已保留")
    if any(p.is_dir() and any(p.iterdir()) for p in Files().folders.values()):
        raise ValueError("当前同步目录已有文件，请在独立的新安装中加入")
    # Keep an independent recovery secret so a dropped response after redemption
    # can be retried from this machine without making a used code transferable.
    path = config_path()
    attempt = path.with_name("." + path.name + ".join")
    if not attempt.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(secrets.token_urlsafe(32))
                f.flush()
                os.fsync(f.fileno())
                f.close()
                try:
                    os.link(tmp, attempt)
                except FileExistsError:
                    pass
            finally:
                tmp.unlink(missing_ok=True)
    claim = attempt.read_text().strip()
    if not pairing.TOKEN.fullmatch(claim):
        raise ValueError("本机配对恢复文件损坏。请移走该 .join 文件，重新生成配对码，再加入")
    with httpx.Client(trust_env=False, timeout=20) as client:
        r = client.post(remote + "/v1/mesh/pair", json={"code": secret, "claim": claim, "url": origin})
        if r.status_code == 403:
            raise ValueError("配对码无效、过期或已被使用，请在发起节点生成新码")
        r.raise_for_status()
        data = r.json()
    if data["protocol"] != 1:
        raise ValueError("两端 PGA 配对版本不兼容")
    cfg = MeshConfig(enabled=True, mesh_token=data["mesh_token"], peers=[PeerConfig(url=remote)],
                     public_url=origin)
    save(path, cfg, new=True)
    attempt.unlink(missing_ok=True)
    return cfg


def invite(cfg, origin):
    if cfg.public_url and cfg.public_url != origin:
        raise ValueError("邀请地址与本机保存的 Tailscale 地址不一致，请重新运行组网向导")
    with get_sessionmaker().begin() as s:
        return pairing.issue(s, cfg, origin)


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("init", "join", "invite"))
    parser.add_argument("--url", required=True)
    opts = parser.parse_args()
    pairing.tailnet(opts.url)
    if opts.mode == "join":
        join(getpass.getpass("粘贴配对码（输入隐藏），再按回车："), opts.url)
    elif opts.mode == "init":
        initialize()
    elif config_path().is_file():
        print(invite(load_mesh_config(), opts.url))
    else:
        parser.error("请先建网")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, httpx.HTTPError) as exc:
        sys.exit(str(exc))
