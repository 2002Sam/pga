"""Validate and load an optional docker-save archive for the installer database."""
from __future__ import annotations

import hashlib
import json
import subprocess
import tarfile
from pathlib import Path

IMAGE = "pgvector/pgvector:pg16"
ARCHIVE = "deploy/offline/pgvector.tar"
CHECKSUM = ARCHIVE + ".sha256"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def archive_platform(path: Path) -> str:
    def metadata(archive, name):
        member = archive.getmember(name)
        if not member.isfile() or member.size > 2**20:
            raise ValueError("Invalid Docker image metadata")
        with archive.extractfile(member) as stream:
            return json.load(stream)

    try:
        with tarfile.open(path, "r:*") as archive:
            manifest = metadata(archive, "manifest.json")
            if not isinstance(manifest, list) or len(manifest) != 1 or manifest[0].get("RepoTags") != [IMAGE]:
                raise ValueError(f"Expected a docker save archive with the single tag {IMAGE}")
            config = metadata(archive, manifest[0]["Config"])
            if config["os"] != "linux" or not config["architecture"]:
                raise ValueError("Expected a Linux database image")
            return config["os"] + "/" + config["architecture"]
    except (AttributeError, KeyError, OSError, TypeError, tarfile.TarError) as exc:
        raise ValueError(f"Unreadable docker save archive: {path.name}") from exc


def load_bundled(root: Path):
    archive = root / ARCHIVE
    checksum = root / CHECKSUM
    if not archive.exists() and not checksum.exists():
        return
    # Existing installations retain the database image selected by their operator.
    if subprocess.run(["docker", "image", "inspect", IMAGE], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL, check=False).returncode == 0:
        return
    if not archive.is_file() or not checksum.is_file() or sha256(archive) != checksum.read_text().strip():
        raise ValueError("Bundled PostgreSQL image failed its SHA-256 check. Extract a fresh copy of the package.")
    bundled = archive_platform(archive)
    server = subprocess.check_output(["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"],
                                     text=True).strip()
    if server != bundled:
        print(f"Bundled database image uses {bundled}. Docker Compose will fetch the image for {server}.", flush=True)
        return
    print(f"Loading bundled {IMAGE} ({bundled})…", flush=True)
    subprocess.run(["docker", "load", "--input", str(archive)], check=True)
