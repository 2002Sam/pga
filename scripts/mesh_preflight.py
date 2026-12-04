#!/usr/bin/env python3
"""Read-only mesh join readiness summary; never prints node or user identifiers."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


def preflight(root: Path) -> dict[str, object]:
    root = root.resolve()
    sys.path.insert(0, str(root / "scripts"))
    from dotenv import load_dotenv

    load_dotenv(root / ".env", override=True)
    if db_url := os.environ.get("PGA_DATABASE_URL"):
        from install import normalized_url

        os.environ["PGA_DATABASE_URL"] = normalized_url(db_url)

    from sqlalchemy import func, select
    from pga.db.models import MeshPeerState, User
    from pga.db.session import get_sessionmaker
    from pga.mesh.files import Files
    from pga.mesh.sync import SELF

    with get_sessionmaker()() as session:
        user_count = int(session.scalar(select(func.count(User.id))) or 0)
        self_present = session.get(MeshPeerState, SELF) is not None
    entry_count = sum(
        sum(1 for _ in folder.iterdir())
        for folder in Files().folders.values()
        if folder.is_dir()
    )
    config_present = Path(os.environ.get("PGA_MESH_FILE") or root / "mesh.yaml").expanduser().exists()
    already_paired = config_present or self_present
    return {
        "available": True,
        "already_paired": already_paired,
        "mesh_config_present": config_present,
        "mesh_self_present": self_present,
        "user_id_present": user_count > 0,
        "user_count": user_count,
        "synced_folder_entry_count": entry_count,
        "synced_folders_empty": entry_count == 0,
        "pair_ready": not already_paired and user_count == 0 and entry_count == 0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    try:
        result = preflight(args.root)
    except Exception:
        print(json.dumps({"available": False, "pair_ready": False}, separators=(",", ":")))
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
