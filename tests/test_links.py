"""Agent links: the Codex app server, kept-alive sessions, link states and the keeper (stand-in processes, no network)."""

from __future__ import annotations

import os
import time
import stat
import sys
import textwrap

import pytest
from sqlalchemy import select

from pga.agents import links
from pga.agents.adapters import ClaudeLocal, CodexLocal, Process
from pga.agents.base import AgentTask
from pga.agents.pool import AgentPool
from pga.db.models import Notification
from pga.runtime import Runtime

FAKE_APP_SERVER = """
import json, sys, uuid
threads = {}
def send(m):
    sys.stdout.write(json.dumps(m) + "\\n"); sys.stdout.flush()
for line in sys.stdin:
    m = json.loads(line); meth, mid, p = m.get("method"), m.get("id"), m.get("params") or {}
    if meth == "initialize":
        send({"id": mid, "result": {"userAgent": "fake"}})
    elif meth == "account/read":
        account = None if p.get("refreshToken") else {"type": "chatgpt", "planType": "plus"}
        send({"id": mid, "result": {"account": account, "requiresOpenaiAuth": True}})
    elif meth == "account/rateLimits/read":
        send({"id": mid, "result": {"rateLimits": {"primary": {"usedPercent": 30, "windowDurationMins": 10080, "resetsAt": 1999999999}}}})
    elif meth == "thread/start":
        tid = "t-" + uuid.uuid4().hex[:6]; threads[tid] = 0
        send({"id": mid, "result": {"thread": {"id": tid}, "reasoningEffort": "xhigh"}})
    elif meth == "thread/resume":
        threads.setdefault(p["threadId"], 10)              # a resumed thread remembers its earlier turns
        send({"id": mid, "result": {"thread": {"id": p["threadId"]}, "reasoningEffort": "high"}})
    elif meth == "turn/start":
        tid = p["threadId"]; threads[tid] += 1; turn = "u-" + uuid.uuid4().hex[:6]
        send({"id": mid, "result": {"turn": {"id": turn, "status": "inProgress"}}})
        reply = "turn %d heard: %s" % (threads[tid], p["input"][0]["text"])
        for piece in (reply[:5], reply[5:]):
            send({"method": "item/agentMessage/delta", "params": {"threadId": tid, "turnId": turn, "itemId": "i", "delta": piece}})
        send({"method": "item/completed", "params": {"threadId": tid, "turnId": turn, "item": {"type": "agentMessage", "id": "i", "text": reply}}})
        send({"method": "turn/completed", "params": {"threadId": tid, "turn": {"id": turn, "status": "completed"}}})
"""

FAKE_STREAM_CLI = """
import json, os, sys, uuid
args = sys.argv[1:]
assert "--input-format" in args and "--no-session-persistence" not in args
sid = args[args.index("--resume") + 1] if "--resume" in args else "s-" + uuid.uuid4().hex[:6]
n = 0
for line in sys.stdin:
    text = json.loads(line)["message"]["content"][0]["text"]; n += 1
    out = "pid %d msg %d resumed %s: %s" % (os.getpid(), n, "--resume" in args, text)
    for ev in ({"type": "system", "subtype": "init", "session_id": sid},
               {"type": "assistant", "session_id": sid, "message": {"content": [{"type": "text", "text": out}]}},
               {"type": "result", "subtype": "success", "is_error": False, "result": out, "session_id": sid, "num_turns": 1}):
        print(json.dumps(ev), flush=True)
"""


def _script(tmp_path, name: str, body: str) -> str:
    p = tmp_path / name
    p.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


@pytest.fixture(autouse=True)
def _clean_links(tmp_path, monkeypatch):
    monkeypatch.setenv("PGA_LINKS_FILE", str(tmp_path / "links.json"))
    yield
    links.CodexServer.close_all()
    links.StreamSession.close_all()
    links._ACTIVE.clear()


def test_codex_keeps_one_thread_per_conversation_and_resumes_it_after_a_restart(tmp_path):
    ad = CodexLocal("cx", {"command": _script(tmp_path, "codex", FAKE_APP_SERVER)})
    ask = lambda new, prompt: ad.run(AgentTask(prompt=prompt, workspace=str(tmp_path), meta={"conversation": "u:card", "new_text": new}))  # noqa: E731
    r1 = ask("first", "Earlier: hello\nNow the user says:\nfirst")
    assert r1.ok and r1.text == "turn 1 heard: Earlier: hello\nNow the user says:\nfirst"     # a new thread gets the history
    assert r1.data["via"] == "app-server"
    r2 = ask("second", "the whole history again")
    assert r2.text == "turn 2 heard: second" and r2.session_id == r1.session_id            # the thread remembers: only the new words
    links.CodexServer.close_all()                                                         # PGA restarts …
    r3 = ask("third", "the whole history again")
    assert r3.text == "turn 11 heard: third" and r3.session_id == r1.session_id           # … and resumes the same thread
    assert [r.data["effort"] for r in (r1, r2, r3)] == ["xhigh", "xhigh", "high"]
    one_off = ad.run(AgentTask(prompt="a task", workspace=str(tmp_path)))
    assert one_off.text == "turn 1 heard: a task" and one_off.session_id != r1.session_id
    c = links.probe("cx", ad, {}, None)                                                   # the heartbeat: no model call
    assert c.state == "online" and c.via == "app-server" and "plus" in c.detail
    assert c.quota["remaining"] == pytest.approx(0.7) and c.quota["source"] == "codex_live"


def test_codex_reports_server_reroute_for_this_turn(tmp_path):
    from pga.agents.adapters import CodexLocal
    server = links.CodexServer("codex", [], {})
    class Peer:
        def request(self, method, params, timeout):
            if method == "thread/start":
                return {"thread": {"id": "thread"}, "model": "gpt-6.2-astra"}
            assert method == "turn/start" and params["model"] == "gpt-6.2-astra"
            for turn, mid in [("turn", "gpt-6-sol"), ("other", "gpt-6-luna")]:
                server._notify({"method": "model/rerouted", "params": {
                    "threadId": "thread", "turnId": turn, "toModel": mid}})
            server._notify({"method": "item/agentMessage/delta", "params": {"threadId": "thread", "delta": "4"}})
            server._notify({"method": "turn/completed", "params": {"threadId": "thread", "turn": {"status": "completed"}}})
            return {"turn": {"id": "turn"}}
    server.rpc = Peer()
    result = server.turn(CodexLocal("codex", {}), AgentTask("test", workspace=str(tmp_path),
                         meta={"model": "gpt-6.2-astra", "effort": "low"}))
    assert result.ok and result.model == "gpt-6-sol"


def test_codex_idle_reaper_preserves_active_turn_then_reaps_and_can_restart():
    server = links.CodexServer("cx", ["codex", "app-server"], {})

    class FakeRpc:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    rpc = server.rpc = FakeRpc()
    links.CodexServer._ALL["cx"] = server
    server.last_used = time.monotonic() - 100
    with server.active_turn():
        assert links.CodexServer.reap(idle_s=0) == 0
        assert not rpc.closed and links.CodexServer._ALL["cx"] is server
    with server.protected_operation():
        server.last_used = time.monotonic() - 100
        assert links.CodexServer.reap(idle_s=0) == 0
        assert not rpc.closed
    server.last_used = time.monotonic() - 100
    assert links.CodexServer.reap(idle_s=0) == 1
    assert rpc.closed and "cx" not in links.CodexServer._ALL
    assert server.closing


def test_codex_ensure_does_not_restart_after_reaper_claims_server(monkeypatch):
    server = links.CodexServer("cx", ["codex", "app-server"], {})
    server.closing = True
    starts = []
    monkeypatch.setattr(links, "RpcProcess", lambda *a, **k: starts.append((a, k)))

    with pytest.raises(links.LinkDown, match="closing"):
        server.ensure()
    assert not starts


def test_codex_settings_replacement_does_not_close_server_with_maintenance_operation():
    server = links.CodexServer("cx", ["old", "app-server"], {})

    class FakeRpc:
        def __init__(self):
            self.closed = False

        def alive(self):
            return True

        def close(self):
            self.closed = True

    rpc = server.rpc = FakeRpc()
    links.CodexServer._ALL["cx"] = server

    class Adapter:
        name = "cx"

        def server_command(self, full=False):
            return ["new", "app-server"]

        def env(self):
            return {}

    with server.protected_operation():
        selected = links.CodexServer.get(Adapter())
        assert selected is server
        assert not rpc.closed and not server.closing


@pytest.mark.skipif(os.name != "posix", reason="private process group cleanup is POSIX-specific")
def test_rpc_process_close_terminates_owned_helper_and_closes_pipes(tmp_path):
    import signal
    import sys

    child_pid_file = tmp_path / "child.pid"
    body = """
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])
    open(sys.argv[1], 'w').write(str(child.pid))
    time.sleep(300)
    """
    proc = links.RpcProcess([sys.executable, "-c", textwrap.dedent(body), str(child_pid_file)],
                           os.environ.copy(), str(tmp_path), lambda _m: None, lambda _m: {})
    deadline = time.monotonic() + 3
    while not child_pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert child_pid_file.exists()
    child_pid = int(child_pid_file.read_text())
    proc.close()
    assert proc.p.poll() is not None
    assert all(stream.closed for stream in (proc.p.stdin, proc.p.stdout, proc.p.stderr))
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


@pytest.mark.parametrize("name", ["chatgpt", "codex"])
def test_default_codex_pool_runs_four_isolated_conversations(tmp_path, monkeypatch, name):
    import threading
    import uuid
    from concurrent.futures import ThreadPoolExecutor

    from pga.agents import live, pool

    # Keep the real pool, adapter and thread/event routing; replace only the RPC peer.
    srv = links.CodexServer(name, [], {})
    turns = {}
    lock = threading.Lock()

    def complete_together():
        # Interleave messages from all four threads before any of them completes.
        for tid, prompt in turns.items():
            srv._notify({"method": "item/agentMessage/delta", "params": {"threadId": tid, "delta": prompt}})
        for tid in reversed(list(turns)):
            srv._notify({"method": "turn/completed", "params": {"threadId": tid, "turn": {"status": "completed"}}})

    ready = threading.Barrier(4, action=complete_together)

    class Peer:
        def request(self, method, params, timeout):
            if method == "thread/start":
                return {"thread": {"id": uuid.uuid4().hex}}
            assert method == "turn/start"
            tid = params["threadId"]
            with lock:
                turns[tid] = params["input"][0]["text"]
            ready.wait(timeout=3)  # fails if a single global slot serializes the windows
            return {"turn": {"id": tid}}

    srv.rpc = Peer()
    monkeypatch.setattr(links.CodexServer, "get", classmethod(lambda cls, ad, full=False: srv))
    p = AgentPool(None)
    with ThreadPoolExecutor(max_workers=4) as workers:
        futures = [workers.submit(p._call, name, AgentTask(prompt=f"window-{i}", workspace=str(tmp_path),
                    timeout_s=5, meta={"conversation": f"parallel-{i}"}), "test") for i in range(4)]
        results = [f.result(timeout=8).result for f in futures]
    assert all(r.ok and r.data["via"] == "app-server" for r in results)
    assert len({r.session_id for r in results}) == 4
    for i, r in enumerate(results):
        assert r.text.endswith(f"window-{i}")
        assert all(f"window-{j}" not in r.text for j in range(4) if j != i)
        assert live.text(r.data["live_id"]).strip() == r.text
        assert links.thread_for(name, f"parallel-{i}") == r.session_id
    assert not srv.listeners
    assert not pool.busy(name, 4)


def test_a_conversation_stays_in_one_running_session_and_is_resumed_after_it_idles_out(tmp_path):
    ad = ClaudeLocal("cl", {"command": _script(tmp_path, "claude", FAKE_STREAM_CLI)})
    ask = lambda new: ad.run(AgentTask(prompt=f"history … {new}", workspace=str(tmp_path), meta={"conversation": "u:c", "new_text": new}))  # noqa: E731
    r1, r2 = ask("one"), ask("two")
    assert r1.ok and "msg 1" in r1.text and r1.text.endswith("history … one") and r1.data["via"] == "session"
    pid = r1.text.split()[1]
    assert r2.text == f"pid {pid} msg 2 resumed False: two"                                 # same process, only the new words
    assert links.StreamSession.reap(idle_s=0) == 1
    r3 = ask("three")
    assert r3.text.split()[1] != pid and "msg 1 resumed True: three" in r3.text           # a new process, same session id
    assert r3.session_id == r1.session_id
    plain = ad.run(AgentTask(prompt="no conversation", workspace=str(tmp_path)))           # tasks still run one-off
    assert plain.data.get("via") != "session"


def test_link_states_steer_routing_only_while_the_keeper_runs(rt):
    pool = AgentPool(rt)
    name = next(n for n, a in pool.adapters.items() if a.type == "llm")
    links.record(name, links.Check("login", "api", "key 无效"))
    assert pool.usable(name, 0)[0]                                                         # no keeper: never steered
    links._ACTIVE.set()
    ok, why = pool.usable(name, 0)
    assert not ok and "需要登录" in why
    links.record(name, links.Check("online", "api", "ok"))
    assert pool.usable(name, 0)[0] and links.ok_at(name) is not None


def test_stream_session_applies_changed_turn_limit_on_resume(tmp_path):
    ad = ClaudeLocal("cl", {"command": _script(tmp_path, "claude", FAKE_STREAM_CLI)})
    task = AgentTask(prompt="first", workspace=str(tmp_path), max_turns=40, meta={"conversation": "u:limits"})
    first = ad.run(task)
    task.max_turns = 400
    task.meta["new_text"] = "second"
    second = ad.run(task)
    assert first.ok and second.ok and first.session_id == second.session_id
    assert first.text.split()[1] != second.text.split()[1]
    assert "msg 1 resumed True: second" in second.text
    assert links.StreamSession._ALL["cl|u:limits"].max_turns == 400


def test_stream_conversations_keep_replies_separate(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    ad = ClaudeLocal("cl", {"command": _script(tmp_path, "claude", FAKE_STREAM_CLI)})

    def ask(conv):
        return ad.run(AgentTask(prompt=conv, workspace=str(tmp_path), meta={"conversation": conv}))

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(ask, ["first-window", "second-window"]))
    assert all(r.ok for r in results)
    assert results[0].session_id != results[1].session_id
    assert results[0].text.endswith(": first-window")
    assert results[1].text.endswith(": second-window")


def test_the_keeper_tells_the_owner_once_when_a_link_drops(session_factory, session, user, policy, provider, backend, monkeypatch):
    user.preferences = {"owner": True}
    session.flush()
    make_rt = lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend, channels={})  # noqa: E731
    k = links.Keeper(session_factory, make_rt)
    name = next(iter(AgentPool(make_rt(session)).adapters))
    seen = []
    monkeypatch.setattr(links, "probe", lambda n, ad, cfg, rt: seen.append(n) or links.Check("login", "session", "登录过期了"))
    assert k.check(name)["state"] == "login"
    k.check(name)                                                                          # still down: no second message
    notes = list(session.scalars(select(Notification).where(Notification.user_id == user.id)))
    assert len(notes) == 1 and name in notes[0].title_en and notes[0].dedupe_key == f"link:{name}:login"
    monkeypatch.setattr(links, "probe", lambda n, ad, cfg, rt: links.Check("online", "session", "ok"))
    assert k.check(name)["state"] == "online"
    assert len(list(session.scalars(select(Notification).where(Notification.user_id == user.id)))) == 1
    assert os.path.exists(links.state_file())


def test_codex_records_native_compaction_without_starting_another_thread(tmp_path):
    events = '''
        if "compact-me" in p["input"][0]["text"]:
            for method in ("item/started", "item/completed"):
                send({"method": method, "params": {"threadId": tid, "turnId": turn, "item": {"type": "contextCompaction", "id": "compact"}}})
'''
    script = FAKE_APP_SERVER.replace('        reply = ', events + '        reply = ', 1)
    ad = CodexLocal("cx", {"command": _script(tmp_path, "codex-compact", script)})
    first = ad.run(AgentTask(prompt="compact-me", workspace=str(tmp_path), meta={"conversation": "compact-test"}))
    assert first.ok and first.data["compaction"] == {"status": "completed"}
    second = ad.run(AgentTask(prompt="next", workspace=str(tmp_path), meta={"conversation": "compact-test", "new_text": "next"}))
    assert second.ok and second.session_id == first.session_id
    assert "compaction" not in second.data  # previous compression is not a permanent status


def test_codex_exec_honors_selected_model_and_effort(tmp_path):
    ad = CodexLocal("cx", {"model": "old-model", "reasoning": "low"})
    task = AgentTask(prompt="hello", workspace=str(tmp_path), meta={"model": "chosen-model", "effort": "high"})
    cmd = ad.command(task, "codex")
    assert cmd[cmd.index("-m") + 1] == "chosen-model"
    assert 'model_reasoning_effort="high"' in cmd
    assert 'model_reasoning_effort="low"' not in cmd


def test_claude_native_tool_request_waits_for_pga_response(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import time
    from pga.agents import live, approvals
    from pga.agents.base import AUTO
    body = FAKE_STREAM_CLI.replace('    out = ', '''    print(json.dumps({"type":"control_request","request_id":"approval-1","request":{"subtype":"can_use_tool","tool_name":"Write","input":{"file_path":"notes.txt","content":"test"}}}),flush=True)
    response = json.loads(sys.stdin.readline())
    assert response["type"] == "control_response"
    assert response["response"]["request_id"] == "approval-1"
    assert response["response"]["response"]["behavior"] == "allow"
    out = ''', 1)
    ad = ClaudeLocal('approval-claude', {'command':_script(tmp_path,'claude-approval',body)})
    lid = live.start(ad.name,tags={'conversation':'user:chat:approval'})
    task = AgentTask(prompt='test',workspace=str(tmp_path),permissions=AUTO,timeout_s=5,
                     meta={'conversation':'user:chat:approval','live_id':lid})
    with ThreadPoolExecutor() as pool:
        f = pool.submit(ad.run,task)
        for _ in range(100):
            row = next(x for x in live.snapshot() if x['id']==lid)
            if row.get('approval'): break
            time.sleep(.01)
        assert row.get('approval') and not f.done()
        approvals.answer(row['approval']['id'],'user','allow')
        assert f.result(timeout=3).ok
    live.finish(lid,True)


def test_codex_turn_overrides_sandbox_and_folder_after_permission_changes(tmp_path):
    import json
    from pga.agents.base import AUTO, FULL, READ_ONLY
    peer = FAKE_APP_SERVER.replace(
        'reply = "turn %d heard: %s" % (threads[tid], p["input"][0]["text"])',
        'reply = json.dumps({k: p.get(k) for k in ("sandboxPolicy", "cwd", "approvalPolicy")})')
    ad = CodexLocal("permission-test", {"command": _script(tmp_path, "codex-access", peer)})
    seen = []
    for i, perm in enumerate((READ_ONLY, FULL, AUTO, READ_ONLY)):
        folder = tmp_path / str(i)
        folder.mkdir()
        result = ad.run(AgentTask(prompt="check", workspace=str(folder), permissions=perm,
                                 meta={"conversation": "u:permissions"}))
        assert result.ok, result.error
        seen.append(json.loads(result.text))
        assert seen[-1]["cwd"] == str(folder)
    assert [r["sandboxPolicy"]["type"] for r in seen] == ["readOnly", "dangerFullAccess", "workspaceWrite", "readOnly"]
    assert seen[2]["sandboxPolicy"]["writableRoots"] == [str(tmp_path / "2")]
    assert [r["approvalPolicy"] for r in seen] == ["never", "never", "on-request", "never"]


def test_codex_command_output_arrives_before_completion(tmp_path):
    from pga.agents import live
    script = FAKE_APP_SERVER.replace('        reply = ', '''        send({"method":"item/started","params":{"threadId":tid,"turnId":turn,"item":{"type":"commandExecution","id":"cmd","command":"echo hello"}}})
        send({"method":"item/commandExecution/outputDelta","params":{"threadId":tid,"turnId":turn,"itemId":"cmd","delta":"hello\\n"}})
        send({"method":"item/completed","params":{"threadId":tid,"turnId":turn,"item":{"type":"commandExecution","id":"cmd","command":"echo hello","exitCode":0}}})
        reply = ''')
    lid = live.start('stream-test')
    try:
        ad = CodexLocal('stream-test', {'command': _script(tmp_path, 'stream-peer', script)})
        result = ad.run(AgentTask(prompt='test', workspace=str(tmp_path), meta={'conversation':'stream:test','live_id':lid}))
        assert result.ok, result.error
        row = next(x for x in live.snapshot() if x['id'] == lid)
        assert row['steps'][0]['output'] == 'hello\n'
        assert row['steps'][0]['secs'] is not None
        assert '\nhello\n' not in row['text']
    finally:
        live.finish(lid, True)


def test_resume_context_is_bound_to_native_session():
    task = AgentTask(prompt='fresh history', meta={'new_text': 'question',
                     'resume_context': {'session': 'old', 'text': 'missed turns plus question'}})
    assert links._resume_text(task, 'old') == 'missed turns plus question'
    assert links._resume_text(task, 'new') == 'fresh history'


@pytest.mark.parametrize('adapter,script', [(CodexLocal, FAKE_APP_SERVER), (ClaudeLocal, FAKE_STREAM_CLI)])
def test_native_transport_delivers_catchup_after_restart(tmp_path, adapter, script):
    ad = adapter('handoff', {'command': _script(tmp_path, 'agent', script)})
    first = ad.run(AgentTask(prompt='first', workspace=str(tmp_path), meta={'conversation': 'u:handoff'}))
    assert first.ok
    links.CodexServer.close_all()
    links.StreamSession.close_all()
    task = AgentTask(prompt='recent history', workspace=str(tmp_path), meta={
        'conversation': 'u:handoff', 'new_text': 'continue',
        'resume_context': {'session': first.session_id, 'text': 'other agent changed plan\ncontinue'}})
    reply = ad.run(task)
    assert reply.ok and reply.session_id == first.session_id
    assert reply.text.endswith('other agent changed plan\ncontinue')


@pytest.mark.parametrize('adapter,script,marker', [
    (CodexLocal, FAKE_APP_SERVER, '        reply = '),
    (ClaudeLocal, FAKE_STREAM_CLI, '    out = '),
    (Process, 'import sys\nreply = sys.stdin.read()\nprint(reply)\n', 'print(reply)'),
])
@pytest.mark.parametrize('mode', ['conversation', 'bounded', 'stop'])
def test_long_conversations_complete_and_remain_stoppable(tmp_path, adapter, script, marker, mode):
    from pga.agents import live

    # Delay the fake agent beyond a tiny deadline instead of waiting 15 minutes.
    script = script.replace(marker, marker[:len(marker) - len(marker.lstrip())] +
                            '__import__("time").sleep(0.15)\n' + marker)
    ad = adapter('long-reply', {'command': _script(tmp_path, 'slow-agent', script)})
    lid = live.start('long-reply')
    meta = {'live_id': lid}
    if mode != 'bounded':
        meta['conversation'] = 'u:long-reply'
    task = AgentTask(prompt='finish naturally', workspace=str(tmp_path), timeout_s=0.01, meta=meta)
    if mode == 'stop':
        live.stop(lid)
    result = ad.run(task)
    if mode == 'bounded':
        assert result.status == 'TIMEOUT'
    elif mode == 'stop':
        assert result.status == 'STOPPED'
    else:
        assert result.ok and 'finish naturally' in result.text
        assert '秒内没有完成' not in live.text(lid)


def test_stop_interrupts_a_session_that_never_reads_a_large_prompt(tmp_path):
    import threading
    from pga.agents import live

    ad = ClaudeLocal('blocked-pipe', {'command': _script(tmp_path, 'blocked', 'import time\ntime.sleep(60)\n')})
    lid = live.start(ad.name)
    task = AgentTask(prompt='x' * 2_000_000, workspace=str(tmp_path), meta={'conversation':'u:blocked','live_id':lid})
    timer = threading.Timer(0.2, live.stop, args=(lid,))
    timer.start()
    # A safety timer makes a regression fail rather than hanging the test suite.
    safety = threading.Timer(3, lambda: [s.p.kill() for s in list(links.StreamSession._ALL.values()) if s.alive()])
    safety.start()
    try:
        result = ad.run(task)
        assert result.status == 'STOPPED'
        assert result.duration_s < 2
        assert not links.StreamSession._ALL['blocked-pipe|u:blocked'].alive()
    finally:
        timer.cancel(); safety.cancel(); live.finish(lid, False)


def test_explicit_provider_error_finishes_without_waiting_for_result(tmp_path):
    from pga.agents import live

    script = '''
import sys,json,time
sys.stdin.readline()
print(json.dumps({'type':'assistant','error':'authentication_failed','message':{'content':[{'type':'text','text':"API Error: Your account can't receive replies from Claude right now."}]}}),flush=True)
time.sleep(60)
'''
    ad = ClaudeLocal('denied', {'command': _script(tmp_path, 'denied', script)})
    lid = live.start(ad.name)
    task = AgentTask(prompt='hello', workspace=str(tmp_path), meta={'conversation':'u:denied','live_id':lid})
    import threading
    safety = threading.Timer(10, live.stop, args=(lid,)); safety.start()
    try:
        result = ad.run(task)
        assert result.status == 'FAILED' and not result.ok
        assert "can't receive replies" in result.error
        assert result.duration_s < 8
        assert not links.StreamSession._ALL['denied|u:denied'].alive()
    finally:
        safety.cancel(); live.finish(lid, False)


def test_session_eof_does_not_report_partial_output_as_success(tmp_path):
    from pga.agents import live

    script = '''
import sys,json
sys.stdin.readline()
print(json.dumps({'type':'assistant','message':{'content':[{'type':'text','text':'partial answer'}]}}),flush=True)
'''
    ad = ClaudeLocal('broken', {'command': _script(tmp_path, 'broken', script)})
    lid = live.start(ad.name)
    try:
        result = ad.run(AgentTask(prompt='hello', workspace=str(tmp_path), meta={'conversation':'u:broken','live_id':lid}))
        assert not result.ok and result.status == 'FAILED'
        assert 'partial answer' in result.text
        assert '未收到完成确认' in result.error
    finally:
        live.finish(lid, False)


def test_codex_forks_before_selected_turn_and_checks_server_boundary():
    from types import SimpleNamespace
    inputs = [{"type": "text", "text": "original question"}]
    turns = [{"id": "prior"}, {"id": "question", "items": [{"type": "userMessage", "content": inputs},
             {"type": "agentMessage", "text": "old answer"}]}, {"id": "later"}]
    calls = []
    prefix = turns[:1]

    def request(method, params, timeout):
        calls.append((method, params))
        if method == "thread/read":
            return {"thread": {"id": "parent", "turns": turns}}
        assert method == "thread/fork" and params["lastTurnId"] == "prior" and params["threadId"] == "parent"
        return {"thread": {"id": "child", "turns": prefix}}

    server = SimpleNamespace(rpc=SimpleNamespace(request=request))
    fork = lambda point: links.CodexServer._fork_before(server, {"thread": "parent", "turn": point}, {})
    assert fork("question") == ("child", inputs)
    prefix = turns  # old server ignored lastTurnId
    assert fork("question") is None
    assert fork("prior") is None and fork("unknown") is None
    legacy = {"thread": "parent", "question": "original question", "prompt": "", "answer": "old answer"}
    prefix = turns[:1]
    assert links.CodexServer._fork_before(server, legacy, {}) == ("child", inputs)
    turns.append({**turns[1], "id": "duplicate"})
    assert links.CodexServer._fork_before(server, legacy, {}) is None
    assert sum(method == "thread/fork" for method, _ in calls) == 3


def test_resumed_codex_can_read_source_after_directory_changes_at_same_access_level(tmp_path):
    code = FAKE_APP_SERVER.replace('for piece in (reply[:5], reply[5:]):',
        'from pathlib import Path\n'
        '        source = Path(p["cwd"]) / "project.txt"\n'
        '        reply += " | " + (source.read_text() if source.is_file() else "attachments only")\n'
        '        for piece in (reply[:5], reply[5:]):')
    ad = CodexLocal("cx", {"command": _script(tmp_path, "codex", code)})
    attachments = tmp_path / 'attachments'
    attachments.mkdir()
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'project.txt').write_text('source found')

    def ask(folder):
        return ad.run(AgentTask(prompt='inspect', workspace=str(folder),
                                meta={'conversation': 'u:manager-worker', 'new_text': 'inspect'}))
    original = ask(attachments)
    resumed = ask(source)
    assert original.text.endswith('attachments only')
    assert resumed.ok and resumed.session_id == original.session_id
    assert str(source) in resumed.text and resumed.text.endswith('source found')


def test_model_switch_keeps_each_thread_and_effort_switch_resumes_it(tmp_path):
    ad = CodexLocal("cx", {"command": _script(tmp_path, "codex", FAKE_APP_SERVER)})

    def ask(window, model, effort):
        key = links.model_conversation(ad.name, window, model)
        return ad.run(AgentTask(prompt="full history", workspace=str(tmp_path), meta={
            "conversation": window, "native_chat_key": key, "model": model, "effort": effort, "new_text": "next",
        }))

    first = ask("user:one", "model-a", "medium")
    second = ask("user:one", "model-b", "high")
    other = ask("user:two", "model-a", "medium")
    assert first.ok and second.ok and other.ok
    assert len({first.session_id, second.session_id, other.session_id}) == 3
    links.CodexServer.close_all()
    resumed = ask("user:one", "model-a", "xhigh")
    assert resumed.session_id == first.session_id and resumed.text.endswith("next")
    assert resumed.data["effort"] == "xhigh"


def test_gemini_cli_continues_only_the_selected_window(tmp_path):
    from pga.agents.adapters import GeminiLocal

    cli = _script(tmp_path, "gemini", """
        import json, sys, uuid
        args = sys.argv[1:]
        sid = args[args.index('--resume') + 1] if '--resume' in args else uuid.uuid4().hex
        print(json.dumps({'session_id': sid, 'response': sys.stdin.read().strip()}))
    """)
    ad = GeminiLocal("gemini", {"command": cli})

    def ask(key, text):
        return ad.run(AgentTask(prompt="history plus " + text, workspace=str(tmp_path), meta={
            "native_chat_key": key, "conversation": key, "new_text": text,
        }))

    first = ask("window A", "first")
    second = ask("window A", "second")
    other = ask("window B", "third")
    assert first.ok and first.text == "history plus first"
    assert second.ok and second.text == "second" and second.session_id == first.session_id
    assert other.ok and other.text == "history plus third" and other.session_id != first.session_id


def test_codex_screen_results_reach_live_image_urls(tmp_path):
    from pga.agents import live
    from fastapi.testclient import TestClient
    from pga.api.app import create_app

    script = FAKE_APP_SERVER.replace('        reply = ', '''        item = {"type":"mcpToolCall","server":"cua_repl","tool":"js","arguments":{"title":"Browser"},"id":"browser"}
        send({"method":"item/started","params":{"threadId":tid,"turnId":turn,"item":item}})
        item["result"] = {"content":[{"type":"image","mimeType":"image/png","data":"YQ=="},{"type":"image","mimeType":"image/svg+xml","data":"Yg=="}]}
        send({"method":"item/completed","params":{"threadId":tid,"turnId":turn,"item":item}})
        second = {"id":"desktop","type":"dynamicToolCall","tool":"js","namespace":"cua_repl","contentItems":[{"type":"inputImage","imageUrl":"data:image/png;base64,Yg=="}]}
        send({"method":"item/completed","params":{"threadId":tid,"turnId":turn,"item":second}})
        reply = ''')
    lid = live.start('screen-test')
    try:
        ad = CodexLocal('screen-test', {'command': _script(tmp_path, 'screen-peer', script)})
        result = ad.run(AgentTask(prompt='test', workspace=str(tmp_path), meta={'conversation':'test:screens','live_id':lid}))
        assert result.ok, result.error
        row = next(x for x in live.snapshot() if x['id'] == lid)
        assert [(s['server'], s['images']) for s in row['steps']] == [('cua_repl', [0]), ('cua_repl', [1])]
        import json
        item = {'id': 'fallback', 'type': 'mcp_tool_call', 'server': 'computer', 'tool': 'screenshot',
                'result': {'content': [{'type': 'image', 'mimeType': 'image/png', 'data': 'Yw=='}]}}
        ad.progress(json.dumps({'type': 'item.completed', 'item': item}), AgentTask(prompt='test', meta={'live_id': lid}))
        with TestClient(create_app()) as client:
            for ref, expected in enumerate([b'a', b'b', b'c']):
                response = client.get(f'/v1/agents/live/{lid}/image/{ref}')
                assert response.content == expected
                assert response.headers['content-type'] == 'image/png'
    finally:
        live.finish(lid, True)
