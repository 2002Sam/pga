"""DeepSeek Harness over ACP: one JSON-RPC bridge process per run, one persistent session per conversation.

The fake bridge below speaks the same standard ACP v1 surface the real `dsh --profile acp` does (initialize,
session/new, session/resume, session/prompt with ordered updates, session/request_permission, session/close),
so the adapter's contract is exercised without a model call.
"""

from __future__ import annotations

import json
import stat
import threading
import time

import pytest

from pga.agents.adapters import DshAcp
from pga.agents.base import FULL, READ_ONLY, WORKSPACE_WRITE, AgentTask

FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time

LOG = os.environ.get("FAKE_LOG") or ""
STATE = os.environ.get("FAKE_STATE") or ""


def load_sessions():
    try:
        with open(STATE, encoding="utf-8") as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()


def save_sessions():
    if STATE:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(sorted(sessions), f)


def log(ev):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")


def send(obj):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **obj}) + "\n")
    sys.stdout.flush()


def note(sid, update):
    send({"method": "session/update", "params": {"sessionId": sid, "update": update}})


if "--version" in sys.argv:
    print("fake-dsh 0.0.0")
    sys.exit(0)

MODEL = {"id": "model", "name": "Model", "category": "model", "type": "select",
         "currentValue": json.dumps(["deepseek-official", "deepseek-v4-flash"]),
         "options": [{"group": "deepseek-official", "name": "DeepSeek", "options": [
             {"value": json.dumps(["deepseek-official", "deepseek-v4-flash"]), "name": "V4 Flash"},
             {"value": json.dumps(["deepseek-official", "deepseek-v4-pro"]), "name": "V4 Pro"}]}]}
EFFORT = {"id": "reasoning_effort", "name": "Reasoning", "category": "reasoning_effort", "type": "select",
          "currentValue": "high", "options": [{"value": "low", "name": "Low"},
                                              {"value": "medium", "name": "Medium"},
                                              {"value": "high", "name": "High"}]}
OPTIONS = [MODEL, EFFORT]
sessions = load_sessions()          # the real bridge persists sessions, so a later process can resume them
ask_id = 1000

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    m = json.loads(line)
    if "method" not in m:
        log({"event": "permission_answer", "result": m.get("result")})
        continue
    rid, method, params = m.get("id"), m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"id": rid, "result": {"protocolVersion": 1, "agentInfo": {"name": "fake-dsh"}, "agentCapabilities": {}}})
    elif method == "session/new":
        sid = "s%d" % (len(sessions) + 1)
        sessions.add(sid)
        save_sessions()
        log({"event": "new", "sid": sid, "cwd": params.get("cwd")})
        send({"id": rid, "result": {"sessionId": sid, "configOptions": OPTIONS}})
    elif method == "session/resume":
        sid = params.get("sessionId")
        if sid not in sessions:
            log({"event": "resume_failed", "sid": sid})
            send({"id": rid, "error": {"code": -32602, "message": "unknown session: %s" % sid}})
        else:
            log({"event": "resume", "sid": sid})
            send({"id": rid, "result": {"sessionId": sid, "configOptions": OPTIONS}})
    elif method == "session/set_config_option":
        log({"event": "config", "configId": params.get("configId"), "value": params.get("value")})
        if not os.environ.get("FAKE_IGNORE_CONFIG"):
            next(o for o in OPTIONS if o["id"] == params["configId"])["currentValue"] = params["value"]
        send({"id": rid, "result": {"configOptions": OPTIONS}})
    elif method == "session/close":
        log({"event": "close", "sid": params.get("sessionId")})
        send({"id": rid, "result": {}})
    elif method == "session/prompt":
        sid = params.get("sessionId")
        text = (params.get("prompt") or [{}])[0].get("text", "")
        log({"event": "prompt", "sid": sid, "text": text})
        note(sid, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "考虑中"}})
        if os.environ.get("FAKE_TOOL") == "1":
            note(sid, {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "bash", "status": "in_progress"})
            note(sid, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed",
                       "content": [{"type": "content", "content": {"type": "text", "text": "real output"}}]})
        if os.environ.get("FAKE_ASK") == "1":
            ask_id += 1
            send({"id": ask_id, "method": "session/request_permission", "params": {
                "sessionId": sid, "toolCall": {"toolCallId": "c1"},
                "options": [{"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
                            {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]}})
            for answer in sys.stdin:
                a = json.loads(answer)
                if a.get("id") == ask_id and "method" not in a:
                    log({"event": "permission_answer", "result": a.get("result")})
                    break
        if os.environ.get("FAKE_SLOW") == "1":
            time.sleep(3)
        note(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "HARNESS "}})
        note(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ANSWER"}})
        note(sid, {"sessionUpdate": "usage_update", "used": 10, "size": 100})
        send({"id": rid, "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        log({"event": "cancel", "sid": params.get("sessionId")})
    else:
        log({"event": "unknown", "method": method})
        if rid is not None:
            send({"id": rid, "error": {"code": -32601, "message": "unsupported"}})
'''


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    """A fake `dsh --profile acp` + the log it writes, with PGA's session store isolated per test."""
    monkeypatch.setenv("PGA_LINKS_FILE", str(tmp_path / "links.json"))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "bridge.jsonl"))
    monkeypatch.setenv("FAKE_STATE", str(tmp_path / "sessions.json"))
    script = tmp_path / "dsh"
    script.write_text(FAKE)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    home = tmp_path / "home"
    (home / ".dsh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))

    def make(**cfg) -> DshAcp:
        return DshAcp("dsh", {"command": str(script),
                              "env": {"FAKE_LOG": str(tmp_path / "bridge.jsonl"), "FAKE_STATE": str(tmp_path / "sessions.json")},
                              **cfg})

    def events() -> list[dict]:
        path = tmp_path / "bridge.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    return make, events, tmp_path


def task(prompt: str, *, permissions: str = READ_ONLY, conv: str = "", **meta) -> AgentTask:
    return AgentTask(prompt=prompt, workspace=meta.pop("workspace", None), permissions=permissions, timeout_s=30,
                     meta={"conversation": conv, "new_text": prompt, **meta} if conv else meta)


def test_a_turn_streams_its_words_and_tools(bridge):
    make, events, tmp_path = bridge
    ad = make()
    r = ad.run(task("say hi", permissions=WORKSPACE_WRITE, workspace=str(tmp_path / "ws")))
    assert r.ok and r.status == "SUCCEEDED" and r.text == "HARNESS ANSWER"
    assert r.session_id == "s1" and r.data["stop_reason"] == "end_turn" and r.data["usage"] == {"context_used": 10, "context_size": 100}
    assert [e["event"] for e in events()] == ["new", "prompt", "close"]
    assert events()[0]["cwd"] == str(tmp_path / "ws")


def test_tool_calls_land_on_the_live_board(bridge, monkeypatch):
    make, events, tmp_path = bridge
    monkeypatch.setenv("FAKE_TOOL", "1")
    from pga.agents import live
    lid = live.start("dsh", prompt="say hi", category="general")
    try:
        r = make().run(AgentTask(prompt="say hi", workspace=str(tmp_path / "ws"), timeout_s=30,
                                 meta={"live_id": lid}))
        assert r.ok and r.data["tools"] == 1
        board = next(x for x in live.snapshot() if x["id"] == lid)
        rows = board["steps"]
        think = [s for s in rows if s["t"] == "think"]
        tool = [s for s in rows if s["t"] == "tool"]
        assert think and think[0]["text"] == "考虑中"
        assert tool and tool[0]["title"] == "bash" and tool[0]["secs"] is not None and tool[0]["output"] == "real output"
    finally:
        live.finish(lid, True, text="HARNESS ANSWER")


def test_permission_requests_follow_the_conversation_level(bridge, monkeypatch):
    make, events, tmp_path = bridge
    monkeypatch.setenv("FAKE_ASK", "1")
    ad = make()
    ad.run(task("write somewhere", permissions=READ_ONLY, workspace=str(tmp_path / "ws")))
    assert events()[-2]["result"] == {"outcome": {"outcome": "selected", "optionId": "reject-once"}}
    ad.run(task("write somewhere", permissions=FULL, workspace=str(tmp_path / "ws")))
    answers = [e for e in events() if e["event"] == "permission_answer"]
    assert answers[0]["result"]["outcome"]["optionId"] == "reject-once"
    assert answers[1]["result"]["outcome"]["optionId"] == "allow-once"


def test_a_conversation_resumes_its_own_session(bridge):
    make, events, tmp_path = bridge
    ad = make(model="deepseek-v4-pro", effort="low")
    ws = str(tmp_path / "ws")
    first = ad.run(task("first question", conv="c1", workspace=ws))
    second = ad.run(task("second question", conv="c1", workspace=ws))
    assert first.ok and second.ok
    assert second.session_id == first.session_id and second.data["resumed"] is True
    prompts = [e for e in events() if e["event"] == "prompt"]
    assert prompts[0]["text"] == "first question"           # a new session sends the whole prompt
    assert prompts[1]["text"] == "second question"          # a resumed one sends only this turn
    assert [e["sid"] for e in events() if e["event"] in ("new", "resume")] == ["s1", "s1"]
    configs = {e["configId"]: e["value"] for e in events() if e["event"] == "config"}
    assert configs["model"] == json.dumps(["deepseek-official", "deepseek-v4-pro"])
    assert configs["reasoning_effort"] == "low"


def test_a_dead_session_falls_back_to_a_new_one(bridge):
    make, events, tmp_path = bridge
    from pga.agents import links
    links.remember_session("dsh", "c1", "gone", str(tmp_path / "ws"))
    r = make().run(AgentTask(prompt="hello", system="be brief", timeout_s=30,
                             meta={"conversation": "c1", "new_text": "hello"}))
    assert r.ok and r.data["resumed"] is False and r.session_id != "gone"
    kinds = [e["event"] for e in events()]
    assert kinds[:3] == ["resume_failed", "new", "prompt"]
    assert events()[2]["text"].startswith("be brief")        # the fresh session gets PGA's framing too


def test_a_missing_bridge_reports_absent(bridge):
    make, _events, _tmp = bridge
    ok, detail = DshAcp("dsh", {"command": "/no/such/dsh"}).available()
    assert not ok and "not found" in detail


def test_the_user_stopping_cancels_the_turn(bridge, monkeypatch):
    make, events, tmp_path = bridge
    monkeypatch.setenv("FAKE_SLOW", "1")
    from pga.agents import live
    lid = live.start("dsh", prompt="long", category="general")
    out: dict = {}

    def work():
        out["r"] = make().run(AgentTask(prompt="long job", workspace=str(tmp_path / "ws"), timeout_s=90,
                                        meta={"live_id": lid, "conversation": "c1"}))

    thread = threading.Thread(target=work)
    thread.start()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not [e for e in events() if e["event"] == "prompt"]:
        time.sleep(0.05)
    live.stop(lid)
    thread.join(60)
    r = out["r"]
    assert r.status == "STOPPED" and r.data["stop_reason"] == "end_turn"
    assert [e for e in events() if e["event"] == "cancel"]
    live.finish(lid, r.ok, text=r.text)

def test_rejected_model_never_prompts_or_reports_the_requested_model(bridge, monkeypatch):
    make, events, tmp_path = bridge
    monkeypatch.setenv("FAKE_IGNORE_CONFIG", "1")
    result = make().run(task("test", model="deepseek-v4-pro", workspace=str(tmp_path)))
    assert not result.ok and "未应用" in result.error
    assert not any(e["event"] == "prompt" for e in events())


def test_discovery_reads_each_models_efforts_without_a_prompt(bridge):
    make, events, _ = bridge
    models, default = make().model_options()
    assert default == "deepseek-v4-flash"
    assert [(m["id"], m["efforts"]) for m in models] == [
        ("deepseek-v4-flash", ["low", "medium", "high"]), ("deepseek-v4-pro", ["low", "medium", "high"])]
    assert not any(e["event"] == "prompt" for e in events())
