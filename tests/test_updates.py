import subprocess

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from pga import updates


def test_update_preserves_local_work_and_only_applies_checked_revision(tmp_path, monkeypatch):
    upstream, local = tmp_path / "upstream", tmp_path / "local"

    def git(*args):
        subprocess.run(["git", *map(str, args)], check=True, capture_output=True)

    git("init", "-b", "main", upstream)
    (upstream / "app").write_text("old")
    git("-C", upstream, "add", "app")

    def commit():
        git("-C", upstream, "-c", "user.email=test@example.com", "-c", "user.name=test", "commit", "-am", "update")

    commit()
    git("clone", upstream, local)
    monkeypatch.setattr(updates, "ROOT", local)
    monkeypatch.setattr(updates, "REMOTE", str(upstream))
    monkeypatch.setattr(updates, "cached", None)
    (upstream / "app").write_text("new")
    commit()
    state = updates.check()
    assert state["available"]
    request = Request({"type":"http", "scheme":"http", "path":"/", "server":("localhost",80),
                       "client":("127.0.0.1",1234), "headers":[(b"origin",b"http://localhost")]})
    (local / "app").write_text("work")
    with pytest.raises(HTTPException):
        updates.apply(request, state["remote"])
    assert (local / "app").read_text() == "work"
    (local / "app").write_text("old")
    (local / "notes").write_text("mine")
    assert updates.apply(request)["updated"]
    assert not updates.apply(request)["updated"]
    assert (local / "app").read_text() == "new"
    assert (local / "notes").read_text() == "mine"
    assert updates.git("rev-parse", "refs/pga/before-update") == state["current"]
