"""What agents may do in your conversations: auto until you change it, per conversation or as your default."""
from fastapi.testclient import TestClient

from pga.agents.adapters import ClaudeLocal
from pga.agents.base import AUTO, FULL, READ_ONLY, WORKSPACE_WRITE, AgentTask
from pga.agents.routing import AgentRouter
from pga.api.app import create_app
from pga.runtime import Runtime


def _cmd(perms, **meta):
    ad = ClaudeLocal.__new__(ClaudeLocal)
    ad.config = {}
    return ad.command(AgentTask(prompt="x", permissions=perms, meta=meta), "claude")


def test_claude_flags_follow_the_level_and_mcp(monkeypatch):
    import pga.agents.adapters as A
    monkeypatch.setattr(A, "_mcp_rules", lambda: ",mcp__notes")
    ro = _cmd(READ_ONLY)
    assert "--strict-mcp-config" in ro and "Bash,Edit,Write,NotebookEdit" in ro and "default" in ro
    rw = _cmd(WORKSPACE_WRITE, mcp=True)
    assert "--strict-mcp-config" not in rw and any("mcp__notes" in x for x in rw) and "acceptEdits" in rw
    full = _cmd(FULL)                                                            # a full-access project: your MCP tools too
    assert "--strict-mcp-config" not in full and any(x.startswith("Bash,") and "mcp__notes" in x for x in full)
    assert "--strict-mcp-config" in _cmd(FULL, mcp=False)                        # …unless you turned them off
    auto = _cmd(AUTO)                                                            # the default: acts on its own, Claude Code's auto mode
    assert "default" in auto and "--permission-prompt-tool" in auto and "stdio" in auto and "--disallowedTools" not in auto
    assert "Bash" not in auto[auto.index("--allowedTools") + 1]
    assert "bypassPermissions" not in " ".join(ro + rw + auto) and "bypassPermissions" in " ".join(full)   # only 完全批准 skips the checks


def test_settings_per_conversation_and_default(session_factory, policy, provider, backend, user, session, monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(AgentRouter, "ask", lambda self, u, text, **kw: seen.append(kw) or {"ok": True, "text": "ok"})
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        assert c.get(f"/v1/users/{user.id}/access", params={"key": "chat:a"}).json()["current"] == {"access": "auto", "folder": "", "mcp": False, "resolved_folder": ""}
        assert c.put(f"/v1/users/{user.id}/access", json={"key": "chat:a", "access": "nope"}).status_code == 422
        assert c.put(f"/v1/users/{user.id}/access", json={"key": "chat:a", "access": "full", "folder": "/no/such/dir"}).status_code == 422
        r = c.put(f"/v1/users/{user.id}/access", json={"key": "chat:a", "access": "full", "folder": str(tmp_path), "mcp": True}).json()
        assert r == {"access": "full", "folder": str(tmp_path), "mcp": True}
        c.post(f"/v1/users/{user.id}/agents/ask", json={"text": "hi", "conversation": "chat:a"})
        c.post(f"/v1/users/{user.id}/agents/ask", json={"text": "hi", "conversation": "chat:b"})
        assert (seen[0]["access"], seen[0]["folder"], seen[0]["mcp"]) == ("full", str(tmp_path), True)
        assert (seen[1]["access"], seen[1]["folder"], seen[1]["mcp"]) == ("auto", None, False)    # another chat: the default, auto
        c.put(f"/v1/users/{user.id}/access", json={"access": "read", "as_default": True})
        c.post(f"/v1/users/{user.id}/agents/ask", json={"text": "hi", "conversation": "chat:c"})
        assert seen[2]["access"] == "read"
        assert c.put(f"/v1/users/{user.id}/access", json={"key": "chat:d", "access": "write"}).json()["access"] == "auto"   # the old middle level


def test_worker_folder_round_trip_and_execution(session_factory, policy, provider, backend, user, monkeypatch, tmp_path):
    """Choosing a folder in a task window must reach the agent, not its feed's empty folder."""
    from pga.qa_pool import worker_prefix

    feed = 'chat:summary-750d48b4a163f5edc7ea-execute'
    worker = worker_prefix(feed) + 'a' * 32
    sibling = worker_prefix(feed) + 'b' * 32
    seen = []
    monkeypatch.setattr(AgentRouter, 'ask', lambda self, u, text, **kw: seen.append(kw) or {'ok': True, 'text': 'ok'})
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        base = f'/v1/users/{user.id}'
        assert c.put(base + '/access', json={'key': feed, 'access': 'full'}).status_code == 200
        assert c.get(base + '/access', params={'key': worker}).json()['current']['access'] == 'full'
        selected = {'access': 'auto', 'folder': str(tmp_path), 'mcp': True}
        assert c.put(base + '/access', json={'key': worker, **selected}).json() == selected
        assert c.get(base + '/access', params={'key': worker}).json()['current'] == {**selected, 'resolved_folder': str(tmp_path)}
        # A later send/reload, with no settings in the request, must use the saved task settings.
        assert c.post(base + '/agents/ask', json={'conversation': worker, 'text': 'continue'}).status_code == 200
        assert {k: seen[-1][k] for k in selected} == selected
        # Message-level changes are also local to this task.
        assert c.post(base + '/agents/ask', json={'conversation': worker, 'text': 'continue', **selected}).status_code == 200
        for key in (feed, sibling):
            current = c.get(base + '/access', params={'key': key}).json()['current']
            assert current['folder'] == '' and current['access'] == 'full' and current['mcp'] is False
        # Explicitly clearing a worker's folder must override a nonempty feed default.
        c.put(base + '/access', json={'key': feed, 'access': 'full', 'folder': str(tmp_path)})
        c.put(base + '/access', json={'key': worker, 'access': 'auto', 'folder': ''})
        assert c.get(base + '/access', params={'key': worker}).json()['current']['folder'] == ''
        assert c.get(base + '/access', params={'key': sibling}).json()['current']['folder'] == str(tmp_path)


def test_background_work_leaves_claude_for_you_and_usage_splits(session_factory, policy, provider, backend, user, session, monkeypatch, tmp_path):
    import json
    from datetime import datetime, timezone

    from pga.agents import pool as ap
    from pga.db.models import AgentRun
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    assert ap.load()["routing"]["keep_for_me"] == ["claude_local"]
    now = datetime.now(timezone.utc)
    mine = AgentRun(user_id=user.id, workflow="ask", pattern="single", step="workflow", agent="claude", adapter="pool", status="SUCCEEDED",
                    prompt="你好", output=json.dumps({"answer": "hi"}), data={"conversation": "u:chat:z"}, started_at=now)
    bg = AgentRun(user_id=user.id, workflow="task:synthesis", pattern="single", step="workflow", agent="chatgpt", adapter="pool", status="SUCCEEDED",
                  prompt="x", output="", data={}, started_at=now)
    session.add_all([mine, bg])
    session.flush()
    session.add_all([AgentRun(user_id=user.id, parent_id=mine.id, workflow="ask", pattern="single", step="run", agent="claude", adapter="claude_local",
                              status="SUCCEEDED", prompt="你好", output="hi", started_at=now,
                              data={"usage": {"input_tokens": 4, "cache_read_input_tokens": 700000, "cache_creation_input_tokens": 0, "output_tokens": 9}}),
                     AgentRun(user_id=user.id, parent_id=bg.id, workflow="task:synthesis", pattern="single", step="run", agent="chatgpt", adapter="codex_local",
                              status="SUCCEEDED", prompt="x", output="y", started_at=now, data={"usage": {"last": {"inputTokens": 5000, "outputTokens": 10}}})])
    session.commit()
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        sp = c.get(f"/v1/users/{user.id}/usage/split").json()
        assert sp["agents"]["claude"]["yours"]["input"] == 700004 and sp["agents"]["chatgpt"]["background"]["input"] == 5000
        assert sp["heavy"][0]["input"] == 700004 and sp["keep_for_me"] == ["claude_local"]
        assert c.put("/v1/agents/background", json={"keep_for_me": []}).json()["keep_for_me"] == []
        assert ap.load()["routing"]["keep_for_me"] == []


def test_approval_full_persists_only_this_conversation(session_factory, policy, provider, backend, user, session):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from pga.agents import approvals, live
    lid = live.start('claude', tags={'conversation':f'{user.id}:chat:approval'})
    task = AgentTask(prompt='write', permissions=AUTO, timeout_s=5,
                     meta={'live_id':lid,'conversation':f'{user.id}:chat:approval'})
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c, ThreadPoolExecutor() as pool:
        f = pool.submit(approvals.request, task, {'tool':'Write','input':{'file_path':'notes.txt'}})
        aid = None
        for _ in range(100):
            row = next(x for x in live.snapshot() if x['id'] == lid)
            if row.get('approval'):
                aid = row['approval']['id']; break
            time.sleep(.01)
        assert aid
        r = c.post(f'/v1/users/{user.id}/approvals/{aid}', json={'decision':'full'})
        assert r.status_code == 200 and r.json()['access']['access'] == 'full'
        assert f.result(timeout=2)
        assert c.get(f'/v1/users/{user.id}/access',params={'key':'chat:approval'}).json()['current']['access'] == 'full'
        assert c.get(f'/v1/users/{user.id}/access',params={'key':'chat:other'}).json()['current']['access'] == 'auto'
        assert c.post(f'/v1/users/{user.id}/approvals/{aid}', json={'decision':'allow'}).status_code == 404
    live.finish(lid, True)


def test_top_bar_create_binds_registered_folder_and_preserves_default(session_factory, policy, provider, backend, user, session, tmp_path):
    from pga.db.models import Project
    session.add(Project(user_id=user.id, name="PGA", path=str(tmp_path), full_access=True))
    session.commit()
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        def create():
            r = c.post(f"/v1/users/{user.id}/conversation-projects", json={"project": "PGA", "create": True})
            assert r.status_code == 200, r.text
            return r.json()["key"]
        key = create()
        current = c.get(f"/v1/users/{user.id}/access", params={"key": key}).json()["current"]
        assert (current["access"], current["folder"]) == ("full", str(tmp_path))
        c.put(f"/v1/users/{user.id}/access", json={"access": "read", "as_default": True})
        second = create()
        assert c.get(f"/v1/users/{user.id}/access", params={"key": second}).json()["current"]["access"] == "read"
        assert c.get(f"/v1/users/{user.id}/access", params={"key": key}).json()["current"]["access"] == "full"
        c.put(f"/v1/users/{user.id}/access", json={"key": second, "access": "auto", "folder": str(tmp_path)})
        assert c.get(f"/v1/users/{user.id}/access", params={"key": second}).json()["current"]["access"] == "auto"


def test_split_agents_use_current_parent_permissions(session_factory, policy, provider, backend, user, session, monkeypatch, tmp_path):
    user.preferences = {**(user.preferences or {}),
        "chat_splits": {"chat:main": {"lanes": [{"key": "second:a"}, {"key": "second:b"}]}},
        "agent_access": {"keys": {"second:a": {"access": "read"}, "second:b": {"access": "read"}}}}
    session.commit()
    seen = []
    monkeypatch.setattr(AgentRouter, 'ask', lambda self, u, text, **kw: seen.append(kw) or {'ok': True, 'text': 'ok'})
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        for mode in ('full', 'read'):
            assert c.put(f'/v1/users/{user.id}/access', json={'key':'chat:main', 'access':mode, 'folder':str(tmp_path)}).status_code == 200
            for lane in ('second:a', 'second:b'):
                assert c.post(f'/v1/users/{user.id}/agents/ask', json={'conversation':lane,'text':'check'}).status_code == 200
                assert seen[-1]['access'] == mode
                assert seen[-1]['folder'] == str(tmp_path)
        assert c.get(f'/v1/users/{user.id}/access',params={'key':'chat:unrelated'}).json()['current']['access'] == 'auto'


def test_ask_releases_preference_lock_before_native_approval(engine, policy, provider, backend, monkeypatch):
    """Use independent DB connections: a SAVEPOINT fixture cannot expose this deadlock."""
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy import select, text
    from pga.db.models import User, PermissionPolicy
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory.begin() as s:
        pp = PermissionPolicy(rules={})
        s.add(pp); s.flush()
        u = User(permission_policy_id=pp.id, preferences={})
        s.add(u); s.flush()
        uid, pid = u.id, pp.id
    checked = []
    def ask(self, user, prompt, **kw):
        # A real router queries the DB and autoflushes pending preference writes.
        self.rt.session.flush()
        with factory.begin() as other:
            other.execute(text("SET LOCAL lock_timeout = '500ms'"))
            fresh = other.scalar(select(User).where(User.id == uid).with_for_update())
            assert fresh.preferences['agent_access']['keys']['chat:approval-lock']['access'] == 'auto'
            checked.append(True)
        return {'ok': True, 'text': 'done'}
    monkeypatch.setattr(AgentRouter, 'ask', ask)
    monkeypatch.setattr('pga.associate.block', lambda *a, **k: ('', []))
    app = create_app(session_factory=factory,
        runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    try:
        with TestClient(app) as c:
            r = c.post(f'/v1/users/{uid}/agents/ask', json={'conversation':'chat:approval-lock', 'text':'hi', 'access':'auto'})
            assert r.status_code == 200, r.text
        assert checked == [True]
    finally:
        with factory.begin() as s:
            s.delete(s.get(User, uid)); s.delete(s.get(PermissionPolicy, pid))


def test_full_approval_lock_timeout_leaves_allow_once_available(engine, policy, provider, backend):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker
    from pga.db.models import User, PermissionPolicy
    from pga.agents import approvals, live
    from tests.test_approvals import wait_pending
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory.begin() as s:
        pp = PermissionPolicy(rules={}); s.add(pp); s.flush()
        u = User(permission_policy_id=pp.id, preferences={}); s.add(u); s.flush()
        uid, pid = u.id, pp.id
    lid = live.start('test', tags={'conversation': f'{uid}:chat:locked'})
    task = AgentTask(prompt='test', permissions=AUTO, timeout_s=15,
                     meta={'live_id': lid, 'conversation': f'{uid}:chat:locked'})
    app = create_app(session_factory=factory, runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    try:
        with TestClient(app) as client, ThreadPoolExecutor() as pool:
            waiting = pool.submit(approvals.request, task, {'tool': 'Write'})
            aid = wait_pending(lid)
            with factory.begin() as blocker:
                blocker.scalar(select(User).where(User.id == uid).with_for_update())
                started = time.monotonic()
                r = client.post(f'/v1/users/{uid}/approvals/{aid}', json={'decision':'full'})
                assert r.status_code == 503, r.text
                assert time.monotonic() - started < 6
                assert not waiting.done()
                assert approvals.pending(aid, uid)
                r = client.post(f'/v1/users/{uid}/approvals/{aid}', json={'decision':'allow'})
                assert r.status_code == 200, r.text
                assert waiting.result(timeout=2)
            with factory() as s:
                assert not s.get(User, uid).preferences.get('agent_access')
    finally:
        live.finish(lid, True)
        with factory.begin() as s:
            s.delete(s.get(User, uid)); s.delete(s.get(PermissionPolicy, pid))


def test_manager_create_uses_category_folder_and_full_access(session_factory, policy, provider, backend, user, session, tmp_path, monkeypatch):
    from pga.db.models import Project
    category = tmp_path / 'category'
    category.mkdir()
    global_folder = tmp_path / 'global'
    global_folder.mkdir()
    session.add(Project(user_id=user.id, name='PGA', path=str(category), full_access=False))
    session.commit()
    seen = []
    monkeypatch.setattr(AgentRouter, 'ask', lambda self, u, text, **kw: seen.append(kw) or {'ok': True, 'text': 'ok'})
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        c.put(f'/v1/users/{user.id}/access', json={'access':'read', 'folder':str(global_folder), 'as_default':True})
        for _ in range(2):
            made = c.post(f'/v1/users/{user.id}/conversation-projects', json={'project':'PGA', 'create':True, 'manager':True})
            assert made.status_code == 200, made.text
            key = made.json()['key']
            current = c.get(f'/v1/users/{user.id}/access', params={'key':key}).json()['current']
            assert (current['access'], current['folder']) == ('full', str(category))
            # Simulate an older server creating the task with inherited read-only access.
            c.put(f'/v1/users/{user.id}/access', json={'key':key, 'access':'read', 'folder':str(category)})
            r = c.post(f'/v1/users/{user.id}/agents/ask', json={
                'conversation':key, 'text':'check', 'scope':'PGA',
                'access':'full', 'folder':str(category), 'mcp':False})
            assert r.status_code == 200, r.text
            assert (seen[-1]['access'], seen[-1]['folder']) == ('full', str(category))
            saved = c.get(f'/v1/users/{user.id}/access', params={'key':key}).json()['current']
            assert (saved['access'], saved['folder']) == ('full', str(category))
        current = c.get(f'/v1/users/{user.id}/access', params={'key':'chat:unrelated'}).json()['current']
        assert (current['access'], current['folder']) == ('read', str(global_folder))
