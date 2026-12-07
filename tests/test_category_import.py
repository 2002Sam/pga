"""Tests for importing other categories into a conversation (read-only folder, global description, retrieval)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from pga import project_context, projectsort
from pga.agents.adapters import ClaudeLocal
from pga.agents.base import AgentTask
from pga.api.app import create_app
from pga.db.models import Project


def test_import_category_api_and_context(rt, user, session_factory, tmp_path):
    u = user
    cat_dir = tmp_path / "alpha-repo"
    cat_dir.mkdir()
    (cat_dir / "README.md").write_text("Alpha project docs", encoding="utf-8")

    # Register project matching category "Alpha"
    rt.session.add(Project(user_id=u.id, name="Alpha", path=str(cat_dir)))
    rt.session.flush()

    # Set up categories "Alpha" and "Beta"
    st = projectsort.state(u)
    st["list"] = ["Alpha", "Beta"]
    st["of"] = {"chat:alpha-1": "Alpha", "chat:beta-1": "Beta"}
    projectsort.save(u, st)
    project_context.update(rt, u, "Alpha", {"revision": 0, "instructions": "Alpha is the core engine.", "memory": "Uses Python 3.12."})
    rt.session.commit()

    client = TestClient(create_app(session_factory))

    # 1. Importable endpoint lists Alpha with its folder and description
    r = client.get(f"/v1/users/{u.id}/project-context/importable", params={"key": "chat:beta-1"})
    assert r.status_code == 200
    cats = {c["name"]: c for c in r.json()["categories"]}
    assert "Alpha" in cats
    assert cats["Alpha"]["folder"] == str(cat_dir)
    assert cats["Alpha"]["has_instructions"] is True
    assert cats["Alpha"]["current"] is False
    assert cats["Beta"]["current"] is True

    # 2. Save imports via /access PUT and read back via GET
    r = client.put(f"/v1/users/{u.id}/access", json={
        "key": "chat:beta-1",
        "access": "auto",
        "folder": "",
        "mcp": False,
        "imports": ["Alpha"],
    })
    assert r.status_code == 200
    assert r.json()["imports"] == ["Alpha"]

    r = client.get(f"/v1/users/{u.id}/access", params={"key": "chat:beta-1"})
    assert r.status_code == 200
    assert r.json()["current"]["imports"] == ["Alpha"]

    # 3. build_imported returns read_dirs, global description, and skips current category
    built = project_context.build_imported(rt, u, "chat:beta-1", ["Alpha", "Beta"], "core engine")
    assert built["categories"] == ["Alpha"]
    assert built["read_dirs"] == [str(cat_dir)]
    assert "Alpha is the core engine." in built["text"]
    assert "Uses Python 3.12." in built["text"]
    assert str(cat_dir) in built["text"]
    assert "Read-only folder access granted" in built["text"]

    # 4. ClaudeLocal passes --add-dir for read_dirs
    adapter = ClaudeLocal("claude", {})
    task = AgentTask(
        kind="chat",
        prompt="hi",
        workspace=str(tmp_path),
        meta={"read_dirs": [str(cat_dir)]},
    )
    cmd = adapter.command(task, "claude")
    assert "--add-dir" in cmd
    assert cmd[cmd.index("--add-dir") + 1] == str(cat_dir)
