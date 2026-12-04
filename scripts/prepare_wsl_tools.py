#!/usr/bin/env python3
"""Atomically add missing PGA setup helpers to an existing WSL checkout."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import tempfile


TOOLS = (
    Path("scripts/agent_setup.py"),
    Path("scripts/mesh_preflight.py"),
    Path("src/pga/agents/setup.py"),
)


def inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def add_missing(source_root: Path, target_root: Path) -> tuple[int, int, int]:
    source_root, target_root = source_root.resolve(), target_root.resolve()
    added = unchanged = conflicts = 0
    missing: list[tuple[Path, Path]] = []
    for relative in TOOLS:
        source = source_root / relative
        destination = target_root / relative
        if source.is_symlink() or not source.is_file() or not inside(source, source_root):
            raise ValueError("source deployment helper is missing or not a regular file")
        if destination.is_symlink():
            conflicts += 1
            continue
        if destination.exists():
            if destination.is_file() and source.read_bytes() == destination.read_bytes():
                unchanged += 1
            else:
                conflicts += 1
            continue
        missing.append((source, destination))
    if conflicts:
        return added, unchanged, conflicts

    for source, destination in missing:
        if not inside(destination.parent, target_root):
            raise ValueError("target helper directory resolves outside the checkout")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not inside(destination.parent, target_root):
            raise ValueError("target helper directory resolves outside the checkout")
        fd, temp_name = tempfile.mkstemp(prefix=".pga-helper-", dir=destination.parent)
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(temp, 0o644)
            try:
                os.link(temp, destination)
                added += 1
            except FileExistsError:
                if destination.is_file() and not destination.is_symlink() and source.read_bytes() == destination.read_bytes():
                    unchanged += 1
                else:
                    conflicts += 1
        finally:
            temp.unlink(missing_ok=True)
    return added, unchanged, conflicts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    args = parser.parse_args()
    try:
        added, unchanged, conflicts = add_missing(args.source, args.target)
    except (OSError, ValueError) as exc:
        print(f"setup_tools=error ({exc})")
        return 1
    print(f"setup_tools_added={added} unchanged={unchanged} preserved_differences={conflicts}")
    return 2 if conflicts else 0


if __name__ == "__main__":
    raise SystemExit(main())
