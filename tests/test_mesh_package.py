"""Exercise the release boundary and optional DB bootstrap without running Docker."""
import io
import json
from pathlib import Path
import subprocess
import tarfile
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import yaml

from scripts import network, package_mesh, postgres_image


def saved_image(path, tag=postgres_image.IMAGE):
    with tarfile.open(path, "w:gz") as archive:
        members = {"manifest.json": [{"Config": "db.json", "RepoTags": [tag]}],
                   "db.json": {"os": "linux", "architecture": "amd64"}}
        for name, data in members.items():
            content = json.dumps(data).encode()
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))


def test_bundle_is_reproducible_and_excludes_user_files(tmp_path):
    root = tmp_path / "checkout"
    for rel in package_mesh.REQUIRED:
        file = root / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    (root / "pyproject.toml").write_text('[tool.setuptools.package-data]\npga = ["web/*.css"]\n')
    for rel in ("src/pga/mesh/pairing.py", "src/pga/web/mobile.css", ".env",
                "src/pga/.private/secret.py", "mesh.yaml", "state/record.py", "unrelated.docx"):
        file = root / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    out = tmp_path / "deploy.zip"
    package_mesh.build(root, out)
    first = out.read_bytes()
    package_mesh.build(root, out)
    assert first == out.read_bytes()
    with ZipFile(out) as archive:
        assert set(archive.namelist()) == {"pga/" + rel for rel in (*package_mesh.REQUIRED, "src/pga/mesh/pairing.py",
                                                                      "src/pga/web/mobile.css")}
        assert archive.getinfo("pga/PGA组网.command").external_attr >> 16 & 0o111 == 0o111
    (root / "src/pga/linked.py").symlink_to(root / ".env")
    with pytest.raises(ValueError, match="regular deployment file"):
        package_mesh.build(root, out)
    assert out.read_bytes() == first


def test_optional_database_archive_is_validated_before_load(tmp_path, monkeypatch):
    compose = yaml.safe_load((package_mesh.ROOT / "deploy/compose.postgres.yml").read_text())
    assert compose["services"]["postgres"]["image"] == postgres_image.IMAGE
    archive = tmp_path / postgres_image.ARCHIVE
    archive.parent.mkdir(parents=True)
    saved_image(archive)
    commands = []
    def docker(args, **kw):
        commands.append(tuple(args[:2]))
        return SimpleNamespace(returncode=1 if args[1] == "image" else 0)
    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "linux/amd64")
    checksum = tmp_path / postgres_image.CHECKSUM
    checksum.write_text("wrong")
    with pytest.raises(ValueError, match="SHA-256"):
        postgres_image.load_bundled(tmp_path)
    assert ("docker", "load") not in commands
    checksum.write_text(postgres_image.sha256(archive))
    postgres_image.load_bundled(tmp_path)
    assert commands.count(("docker", "load")) == 1
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "linux/arm64")
    postgres_image.load_bundled(tmp_path)
    assert commands.count(("docker", "load")) == 1
    saved_image(archive, "unrelated:tag")
    with pytest.raises(ValueError, match="single tag"):
        postgres_image.archive_platform(archive)


@pytest.mark.parametrize("mac, opener", [(True, "/usr/bin/open"), (False, "rundll32.exe")])
def test_desktop_login_uses_only_official_device_link(mac, opener, monkeypatch, capsys):
    good = "https://login.tailscale.com/a/opaque-device-id"
    states = iter([{"AuthURL": "https://login.tailscale.com.example.org/a/invalid"},
                   {"AuthURL": good}, {"AuthURL": good}, {"BackendState": "Running"}])
    calls = []
    monkeypatch.setattr(network, "MAC", mac)
    monkeypatch.setattr(network, "ts_status", lambda cli: next(states))
    monkeypatch.setattr(network.time, "sleep", lambda _: None)
    monkeypatch.setattr(network.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(
        poll=lambda: None, terminate=lambda: None, wait=lambda **kw: None))
    def command(args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(network, "command", command)
    assert network.desktop_login("tailscale")["BackendState"] == "Running"
    assert [c[0] for c in calls if c[-1] == good] == [opener]
    assert all("invalid" not in c[-1] for c in calls)
    assert good not in capsys.readouterr().out
