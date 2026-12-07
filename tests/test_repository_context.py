import json
import subprocess

from pga import project_context as pc, projectsort
from pga.db.models import AgentRun
from pga.repository_context import snapshot


def test_snapshot_refresh_and_document_fallback(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "src").mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "entry.py").touch()
    subprocess.run(["git", "-C", str(root), "add", "entry.py"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=test", "-c", "user.email=t@localhost",
                    "commit", "-qm", "initial implementation"], check=True)
    note = snapshot(root)
    assert "src/" in note and "initial implementation" in note
    (root / "ARCHITECTURE.md").write_text("worker entry points")
    assert "worker entry points" in snapshot(root)
    (root / "ARCHITECTURE.md").unlink()
    private = tmp_path / "private"
    private.write_text("external content")
    (root / "ARCHITECTURE.md").symlink_to(private)
    assert "external content" not in snapshot(root)
    assert "src/" in snapshot(root)


def test_handoff_follows_task_not_project_recency(rt, user, session):
    for key, prompt, answer in [
        ("chat:worker", "实现上下文插入", "已定位 project_context.py"),
        ("chat:worker", "按刚说的调整", "待验证首轮注入"),
        ("chat:ui", "调整图标", "换成紫色"),
    ]:
        projectsort.assign(user, key, "PGA")
        session.add(AgentRun(user_id=user.id, workflow="ask", pattern="single", step="run",
                             agent="codex", adapter="x", status="SUCCEEDED", prompt=prompt,
                             output=json.dumps({"answer": answer}), data={"conversation": key}))
        session.flush()
    projectsort.assign(user, "chat:new", "PGA")
    for args in [dict(question="继续实现上下文插入"), dict(question="接着做", predecessor="chat:worker")]:
        result = pc.build(rt, user, "chat:new", **args)["text"]
        assert "<task_handoff>" in result and "待验证首轮注入" in result and "换成紫色" not in result
    assert "<task_handoff>" not in pc.build(rt, user, "chat:new", "继续")["text"]
