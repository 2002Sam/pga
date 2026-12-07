"""Build a portable PGA mesh deployment ZIP from the current source tree."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import tomllib
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

if __package__:
    from . import iroh_wheels, postgres_image
else:
    import iroh_wheels
    import postgres_image

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = "PGA-Mesh-部署源码.zip"
# Only deployment inputs belong in the archive. Local agent settings, user data,
# credentials, and build products can all exist beside the source checkout.
REQUIRED = (
    ".env.example", "LICENSE", "README.md", "README.zh-CN.md", "THIRD_PARTY_NOTICES.md",
    "PGA安装.cmd", "PGA组网.cmd", "PGA组网.command", "alembic.ini", "pyproject.toml", "install.sh",
    "docs/mesh.md", "scripts/install.py", "scripts/run.py", "scripts/network.py", "scripts/install_iroh_runtime.py", "scripts/iroh_wheels.py",
    "scripts/agent_setup.py", "scripts/mesh_preflight.py", "scripts/prepare_wsl_tools.py",
    "scripts/package_mesh.py", "scripts/postgres_image.py",
    "deploy/compose.postgres.yml", "deploy/linux/Dockerfile", "deploy/linux/Dockerfile.dockerignore", "deploy/linux/docker-compose.yml",
    "deploy/linux/entrypoint.sh", "deploy/linux/install-linux.sh", "deploy/linux/ensure-user-node-cli.sh",
    "deploy/linux/README.md", "deploy/linux/iroh-docker.sh", "deploy/linux/repair-workspace.sh", "deploy/windows/network.ps1", "deploy/windows/network.cmd",
    "deploy/windows/install-wsl.ps1", "deploy/windows/setup-wsl-node.sh", "deploy/windows/README.md",
    "deploy/iroh-relay/compose.yaml", "deploy/iroh-relay/install.sh",
    "deploy/iroh-safari/Caddyfile", "deploy/iroh-safari/Dockerfile", "deploy/iroh-safari/Dockerfile.dockerignore",
    "deploy/iroh-safari/compose.yaml", "deploy/iroh-safari/install.sh", "docs/iroh.md",
    "deploy/iphone/native/PGACompanion.xcodeproj/project.pbxproj",
    "deploy/iphone/native/PGACompanion.xcodeproj/project.xcworkspace/contents.xcworkspacedata",
    "deploy/iphone/native/project.yml", "deploy/iphone/native/README.md",
    "deploy/iphone/native/PGACompanion/Info.plist", "deploy/iphone/native/PGACompanion/KeychainStore.swift",
    "deploy/iphone/native/PGACompanion/MeshClient.swift", "deploy/iphone/native/PGACompanion/PGACompanionApp.swift",
    "deploy/iphone/README.md", "deploy/iphone/install-utm-se.sh", "desktop-linux/pga-desktop.py",
    "desktop-linux/install-desktop.sh", "desktop-linux/README.md", "migrations/env.py",
    "migrations/script.py.mako", "third_party/fastchat/LICENSE", "third_party/graphiti/LICENSE",
    "third_party/moa/LICENSE", "third_party/iroh/LICENSE-MIT", "third_party/iroh/LICENSE-APACHE",
)


def source_files(root: Path):
    paths = {root / name for name in REQUIRED}
    with (root / "pyproject.toml").open("rb") as stream:
        assets = tomllib.load(stream)["tool"]["setuptools"]["package-data"]["pga"]
    for pattern in ("src/pga/**/*.py", "migrations/versions/*.py", *("src/pga/" + asset for asset in assets)):
        for path in root.glob(pattern):
            relative = path.relative_to(root)
            if relative.as_posix() == "src/pga/web/local-environments.js":
                continue
            if path.is_file() and not any(p.startswith(".") or p == "__pycache__" for p in relative.parts):
                paths.add(path)
    for path in sorted(paths):
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Expected a regular deployment file: {path.relative_to(root)}")
        yield path


def member(name: str, *, compressed=True) -> ZipInfo:
    # Fixed timestamps and modes make repeat builds independent of the host.
    entry = ZipInfo("pga/" + name, date_time=(1980, 1, 1, 0, 0, 0))
    entry.create_system = 3
    entry.external_attr = (0o100755 if name.endswith((".command", ".sh")) else 0o100644) << 16
    entry.compress_type = ZIP_DEFLATED if compressed else ZIP_STORED
    return entry


def build(root: Path, output: Path, db_image: Path | None = None, wheels=()):
    if output.suffix.lower() != ".zip":
        raise ValueError("The deployment output must be a .zip file")
    root = root.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    wheels = tuple(wheels)
    if len({w.name for w in wheels}) != len(wheels):
        raise ValueError("duplicate iroh wheel")
    for wheel in wheels:
        iroh_wheels.verify(wheel)
    if db_image:
        postgres_image.archive_platform(db_image)
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".pga-mesh-", delete=False) as tmp:
        scratch = Path(tmp.name)
    try:
        with ZipFile(scratch, "w") as bundle:
            if (root / ".git").exists():
                revision = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"])
                bundle.writestr(member("PGA-REVISION"), revision)
            for file in source_files(root):
                name = file.relative_to(root).as_posix()
                with file.open("rb") as src, bundle.open(member(name), "w") as dest:
                    shutil.copyfileobj(src, dest)
            for wheel in wheels:
                bundle.writestr(member("deploy/iroh-wheels/" + wheel.name, compressed=False), wheel.read_bytes())
            if db_image:
                digest = hashlib.sha256()
                with db_image.open("rb") as src, bundle.open(member(postgres_image.ARCHIVE, compressed=False), "w", force_zip64=True) as dest:
                    while chunk := src.read(2**20):
                        dest.write(chunk)
                        digest.update(chunk)
                bundle.writestr(member(postgres_image.CHECKSUM), digest.hexdigest() + "\n")
        with ZipFile(scratch) as bundle:
            bad = bundle.testzip()
            if bad:
                raise ValueError(f"Deployment archive verification failed for {bad}")
        os.replace(scratch, output)
    finally:
        scratch.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / DEFAULT_OUTPUT)
    parser.add_argument("--postgres-image", type=Path, metavar="ARCHIVE",
                        help="bundle a trusted single-platform docker save archive of " + postgres_image.IMAGE)
    parser.add_argument("--iroh-wheel", action="append", default=[], type=Path,
                        help="include a hash-verified platform wheel for offline iroh installation (repeatable)")
    args = parser.parse_args()
    build(ROOT, args.output, args.postgres_image, args.iroh_wheel)
    print(f"{args.output.resolve()}\nSHA-256 {postgres_image.sha256(args.output)}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
