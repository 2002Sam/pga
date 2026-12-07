"""The agent pool: many agents behind one interface, run single / as a council / as a convoy."""

from __future__ import annotations

import json
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pga.agents import AgentPool, pool
from pga.api.app import create_app
from pga.db.models import AgentRun, Job
from pga.llm.router import default_fake_reply
from pga.runtime import Runtime
from pga.workflow.worker import HANDLERS

AGENT = r'''
import json, sys
label, prompt = sys.argv[1], sys.stdin.read()
if label == "broken":
    sys.exit(3)
if "anonymised answers" in prompt:                     # the council's peer review: everyone prefers B
    print(json.dumps({"ranking": ["B", "A", "C"], "notes": "B is most specific"}))
elif "Your part" in prompt:
    print(f"{label} did: " + prompt.split("Your part")[1].strip()[:40])
else:
    print(f"{label} says: the answer is {len(prompt) % 7}")
'''


def brain(system, messages):
    if system.startswith("You chair a council"):
        return "SYNTHESIS: B wins, with A's caveat"
    if system.startswith("You plan a convoy"):
        return json.dumps({"subtasks": [{"title": "papers", "prompt": "find the papers"},
                                        {"title": "code", "prompt": "find the code"}]})
    if system.startswith("You are the refinery"):
        return "MERGED: " + " + ".join(l for l in messages[-1]["content"].splitlines() if " did: " in l)
    return default_fake_reply("m", system, messages)


@pytest.fixture
def cfg(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(AGENT)
    proc = lambda label: {"adapter": "process", "command": [sys.executable, str(script), label], "capabilities": ["general"]}  # noqa: E731
    return {
        "agents": {"broken": proc("broken"), "alpha": proc("alpha"), "beta": proc("beta"), "gamma": proc("gamma"),
                   "missing": {"adapter": "process", "command": ["/no/such/agent"]},
                   "model": {"adapter": "llm", "tier": 2, "max_concurrent": 3}},
        "workflows": {
            "general": {"pattern": "single", "agents": ["missing", "broken", "alpha"]},
            "review": {"pattern": "council", "members": ["alpha", "beta", "gamma"], "chair": "model", "peer_review": True},
            "deep_dive": {"pattern": "convoy", "planner": "model", "workers": ["alpha", "beta"], "merge": "model", "max_subtasks": 3},
        },
        "run": {"retries": 1, "max_backoff_s": 0, "daily_usd_cap": 1.0, "workspace_root": str(tmp_path / "ws")},
    }


def test_single_falls_back_and_everything_is_recorded(rt, user, provider, cfg):
    provider.handler = brain
    res = AgentPool(rt, cfg).run("general", "what is 2+2?", user=user)
    assert res.ok and res.text.startswith("alpha says") and res.data["agent"] == "alpha"
    seen = [(s.step, s.result.agent, s.result.status) for s in res.steps]
    assert seen == [("skip", "missing", "SKIPPED"), ("run", "broken", "FAILED"), ("run", "broken", "FAILED"), ("run", "alpha", "SUCCEEDED")]
    rows = list(rt.session.scalars(select(AgentRun).where(AgentRun.parent_id == res.run_id)))
    assert len(rows) == 4 and rt.session.get(AgentRun, res.run_id).status == "SUCCEEDED"


def test_council_answers_ranks_and_synthesises(rt, user, provider, cfg):
    provider.handler = brain
    res = AgentPool(rt, cfg).run("review", "is this patch safe?", user=user)
    assert res.ok and res.text.startswith("SYNTHESIS") and res.data["chair"] == "model"
    steps = [s.step for s in res.steps]
    assert steps.count("answer") == 3 and steps.count("review") == 3 and steps[-1] == "synthesis"
    top = res.data["answers"][0]
    assert top["label"] == "B" and top["agent"] == "beta" and top["score"] == 2         # first for both others (own vote ignored)
    assert [a["agent"] for a in res.data["answers"]] == ["beta", "alpha", "gamma"]
    assert res.data["agreement"] > 0
    chair_prompt = provider.calls[-1].messages[-1]["content"]
    assert "<answer label=\"A\">" in chair_prompt and "peer score" in chair_prompt


def test_convoy_plans_works_in_parallel_and_merges(rt, user, provider, cfg):
    provider.handler = brain
    res = AgentPool(rt, cfg).run("deep_dive", "survey world models", user=user)
    assert res.ok and res.text.startswith("MERGED")
    assert [p["title"] for p in res.data["plan"]] == ["papers", "code"]
    assert {p["agent"] for p in res.data["parts"]} == {"alpha", "beta"} and all(p["ok"] for p in res.data["parts"])
    assert [s.step for s in res.steps][0] == "plan" and [s.step for s in res.steps][-1] == "merge"


def test_the_daily_cap_stops_external_agents_not_the_own_model(rt, user, provider, cfg):
    provider.handler = brain
    rt.session.add(AgentRun(workflow="x", pattern="single", step="run", agent="alpha", adapter="process", status="SUCCEEDED",
                            cost_usd=5.0))
    rt.session.flush()
    p = AgentPool(rt, cfg)
    assert p.usable("alpha", p.spent_today()) == (False, "daily cost cap reached ($5.00)")
    assert p.usable("model", p.spent_today())[0]


def test_api_config_status_background_run_and_history(session_factory, policy, provider, backend, cfg):
    provider.handler = brain
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    with TestClient(app) as c:
        uid = c.post("/v1/users", json={"locale": "en"}).json()["id"]
        view = c.get("/v1/agents").json()
        assert view["configured"] is False and {"deepseek", "chatgpt", "claude", "workbuddy", "codex", "hermes"} <= set(view["agents"])
        assert view["routing"]["categories"]["office"]["prefer"][0] == "workbuddy" and "quota" in view["status"]["chatgpt"]
        assert c.put("/v1/agents", json={**cfg, "agents": {"x": {"adapter": "nope"}}}).status_code == 422
        bad_flow = {**cfg, "workflows": {"w": {"pattern": "single", "agents": ["ghost"]}}}
        assert c.put("/v1/agents", json=bad_flow).status_code == 422
        view = c.put("/v1/agents", json=cfg).json()
        assert view["configured"] and view["status"]["alpha"]["available"] and not view["status"]["missing"]["available"]
        assert pool.CONFIG.exists()

        t = c.post("/v1/agents/test", json={"agent": "alpha"}).json()
        assert t["ok"] and "alpha says" in t["reply"]
        queued = c.post(f"/v1/users/{uid}/agents/run", json={"workflow": "review", "prompt": "ship it?"}).json()
        with session_factory() as s:
            job = s.get(Job, queued["job_id"])
            rt = Runtime(s, policy=policy, provider=provider, translation_backend=backend)
            out = HANDLERS["agents.run"](rt, job, job.run_at)
            s.commit()
        assert out["ok"] and out["text"].startswith("SYNTHESIS")
        hist = c.get(f"/v1/users/{uid}/agents/runs").json()
        assert hist[0]["workflow"] == "review" and hist[0]["pattern"] == "council" and len(hist[0]["steps"]) == 7
        now = c.post(f"/v1/users/{uid}/agents/run", json={"workflow": "general", "prompt": "hi", "wait": True}).json()
        assert now["ok"] and now["text"].startswith("alpha says")
        assert c.post(f"/v1/users/{uid}/agents/run", json={"workflow": "nope", "prompt": "x"}).status_code == 422


def _agent_test_client(monkeypatch, session_factory, policy, provider, backend, adapter, agent="probe"):
    from pga.agents import pool as ap

    class FakePool:
        def __init__(self, rt):
            self.cfg = {"agents": {agent: {"max_concurrent": 1}}}
            self.adapters = {agent: adapter}

    monkeypatch.setattr(ap, "AgentPool", FakePool)
    app = create_app(session_factory=session_factory,
                     runtime_factory=lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend))
    return TestClient(app), agent


def test_agent_test_passes_selected_model_and_effort_without_creating_a_chat(monkeypatch, session_factory, policy, provider, backend):
    from pga.agents import AgentResult

    seen = []

    class Adapter:
        type = "codex_local"
        def available(self): return True, "available"
        def run(self, task):
            seen.append(task)
            return AgentResult(ok=True, text="2 + 2 = 4.", model=task.meta["model"], data={"via": "test"})

    client, name = _agent_test_client(monkeypatch, session_factory, policy, provider, backend, Adapter())
    with client:
        result = client.post("/v1/agents/test", json={"agent": name, "model": "model-exact", "effort": "high", "timeout_s": 12}).json()
    task = seen[0]
    assert result["ok"] and result["status"] == "SUCCEEDED" and result["reply"] == "2 + 2 = 4."
    assert result["model"] == "model-exact" and result["model_confirmed"] is True and result["effort"] == "high"
    assert task.meta == {"model": "model-exact", "effort": "high", "lock_model": True, "lock_effort": True}
    assert abs(task.timeout_s - 12) < 0.01 and task.max_turns == 1 and task.permissions == "read_only"
    assert task.workspace is None and "conversation" not in task.meta


def test_model_picker_keeps_astra_under_quota_pressure(monkeypatch, session_factory, policy, provider, backend):
    from types import SimpleNamespace
    from pga.agents import AgentResult
    from pga.agents.adapters import CodexLocal

    adapter = CodexLocal("codex", {"quota": {"source": "codex_sessions"}})
    monkeypatch.setattr(adapter, "available", lambda: (True, "ready"))
    monkeypatch.setattr("pga.agents.quota.codex_account_quota", lambda *args: SimpleNamespace(
        pace={"cap": "low", "boost": False}, exhausted=False))
    monkeypatch.setattr("pga.agents.options.options", lambda *args: {"models": [
        {"id": mid, "efforts": [{"id": "low"}]} for mid in ("gpt-6.2-astra", "gpt-6-luna")
    ]})
    def answer(task):
        return AgentResult(ok=True, text="4", model=task.meta["model"], data={"effort": task.meta["effort"]})
    monkeypatch.setattr(adapter, "_run", answer)
    client, name = _agent_test_client(monkeypatch, session_factory, policy, provider, backend, adapter, agent="codex")
    with client:
        result = client.post("/v1/agents/test", json={"agent": name, "model": "gpt-6.2-astra", "effort": "low"}).json()
    assert result["ok"] and result["model_confirmed"] and result["model"] == "gpt-6.2-astra"


def test_agent_test_treats_empty_model_and_effort_as_default_and_resolves_llm_model(monkeypatch, session_factory, policy, provider, backend):
    from types import SimpleNamespace
    from pga.agents.adapters import LLM

    # The frontend represents implicit choices as empty strings. Resolve the actual current tier
    # model and send it explicitly so the probe cannot route to a different tier/model.
    rt = SimpleNamespace(provider=provider,
                         router=SimpleNamespace(provider=provider, model_for=lambda tier: "deepseek-chat"))
    adapter = LLM("probe", {"tier": 2, "max_concurrent": 1}, rt)
    client, name = _agent_test_client(monkeypatch, session_factory, policy, provider, backend, adapter)
    with client:
        response = client.post("/v1/agents/test", json={"agent": name, "model": "", "effort": ""})
    result = response.json()
    assert response.status_code == 200 and result["ok"]
    assert result["requested_model"] == "deepseek-chat" and result["model"] == "deepseek-chat"
    assert result["model_confirmed"] is True and result["effort"] is None


def test_agent_test_accepts_provider_reported_llm_alias_without_claiming_confirmation(monkeypatch, session_factory, policy, provider, backend):
    from pga.agents import AgentResult

    class Adapter:
        type = "llm"
        def available(self): return True, "available"
        def run(self, task):
            assert task.meta["model"] == "deepseek-chat"
            return AgentResult(ok=True, text="2 + 2 = 4.", model="deepseek-flash")

    client, name = _agent_test_client(monkeypatch, session_factory, policy, provider, backend, Adapter())
    with client:
        result = client.post("/v1/agents/test", json={"agent": name, "model": "deepseek-chat"}).json()
    assert result["ok"] and result["status"] == "SUCCEEDED"
    assert result["model"] == "deepseek-flash" and result["requested_model"] == "deepseek-chat"
    assert result["model_confirmed"] is False


def test_agent_test_provider_uses_request_deadline_without_retries_or_shared_client_mutation():
    from pga.api.app import _agent_test_provider
    from pga.llm.router import LLMError, OpenAICompatibleProvider

    class Response:
        status_code = 503
        text = "temporary provider failure"

    class Client:
        def __init__(self): self.calls = []
        def post(self, path, *, json, timeout):
            self.calls.append((path, timeout))
            return Response()

    shared_client = Client()
    shared = OpenAICompatibleProvider("deepseek", None, "https://example.test", client=shared_client)
    probe = _agent_test_provider(shared, 3.25)
    assert probe is not shared and probe._client is not shared_client and probe.RETRIES == 0
    assert shared.RETRIES == 3 and shared._client is shared_client
    with pytest.raises(LLMError, match="HTTP 503"):
        probe.complete(model="deepseek-chat", system="", messages=[{"role": "user", "content": "test"}],
                       max_tokens=8, temperature=None)
    assert shared_client.calls == [("/chat/completions", 3.25)]


def test_agent_test_reports_wrong_model_and_empty_answers_as_failures(monkeypatch, session_factory, policy, provider, backend):
    from pga.agents import AgentResult

    class Adapter:
        type = "codex_local"
        def __init__(self, result): self.result = result
        def available(self): return True, "available"
        def run(self, task): return self.result

    client, name = _agent_test_client(monkeypatch, session_factory, policy, provider, backend,
                                      Adapter(AgentResult(ok=True, text="A real answer.", model="other-model")))
    with client:
        wrong = client.post("/v1/agents/test", json={"agent": name, "model": "chosen-model"}).json()
    assert not wrong["ok"] and wrong["status"] == "FAILED" and "other-model" in wrong["error"]

    client, name = _agent_test_client(monkeypatch, session_factory, policy, provider, backend,
                                      Adapter(AgentResult(ok=True, text="  ", model="chosen-model")))
    with client:
        empty = client.post("/v1/agents/test", json={"agent": name, "model": "chosen-model"}).json()
    assert not empty["ok"] and empty["status"] == "FAILED" and "empty answer" in empty["error"]


def test_agent_test_timeout_is_bounded_and_keeps_capacity_until_worker_exits(monkeypatch, session_factory, policy, provider, backend):
    import threading
    from pga.agents import AgentResult

    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    class Adapter:
        type = "codex_local"
        def available(self): return True, "available"
        def run(self, task):
            started.set()
            release.wait(3)
            finished.set()
            return AgentResult(ok=True, text="done", model=task.meta.get("model"))

    client, name = _agent_test_client(monkeypatch, session_factory, policy, provider, backend, Adapter())
    with client:
        timed_out = client.post("/v1/agents/test", json={"agent": name, "model": "chosen-model", "timeout_s": 1}).json()
        assert started.is_set() and timed_out["status"] == "TIMEOUT" and not timed_out["ok"]
        busy = client.post("/v1/agents/test", json={"agent": name, "model": "other-model", "timeout_s": 1}).json()
        assert busy["busy"] and busy["status"] == "BUSY"
    release.set()
    assert finished.wait(2), "timed-out adapter worker should eventually release its bounded slot"


def test_the_live_board_shows_output_while_an_agent_works(rt, user, provider, tmp_path):
    """Lines appear on the live board as the agent prints them, before it finishes."""
    import threading
    import time

    from pga.agents import live
    slow = tmp_path / "slow.py"
    slow.write_text("import sys, time\nsys.stdin.read()\nprint('first thought', flush=True)\ntime.sleep(1.2)\nprint('final answer', flush=True)\n")
    cfg = {"agents": {"slow": {"adapter": "process", "command": [sys.executable, str(slow)]}},
           "workflows": {"general": {"pattern": "single", "agents": ["slow"]}},
           "run": {"retries": 0, "workspace_root": str(tmp_path / "ws")}}
    p = AgentPool(rt, cfg)
    seen = {}

    def watch():
        for _ in range(40):
            mine = [r for r in live.snapshot() if r["agent"] == "slow" and r["running"]]
            if mine and "first thought" in mine[0]["text"]:
                seen["mid"] = mine[0]["text"]
                return
            time.sleep(0.05)
    t = threading.Thread(target=watch)
    t.start()
    res = p.run("general", "go", user=user)
    t.join()
    assert res.ok and "final answer" in res.text
    assert "first thought" in seen["mid"] and "final answer" not in seen["mid"]          # streamed, not at the end
    done = [r for r in live.snapshot() if r["agent"] == "slow"][-1]
    assert not done["running"] and done["ok"] and "final answer" in done["text"]


def test_a_cli_failure_reports_its_reason_and_an_expired_login_reads_as_one(rt, user):
    """CodeBuddy 2.x puts "Authentication required" in the stream and ends with subtype error_during_execution."""
    from pga.agents.adapters import ClaudeLocal, CodebuddyLocal
    from pga.agents.base import AgentTask
    from pga.agents.quota import AUTH_ERROR
    msg = "Authentication required. Please use /login command to sign in to your account"
    stream = "\n".join(json.dumps(e) for e in [
        {"type": "system", "subtype": "init"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": msg}]}},
        {"type": "result", "subtype": "error_during_execution", "is_error": True, "num_turns": 2, "errors": [msg]}])
    task = AgentTask(prompt="你好")
    r = CodebuddyLocal("workbuddy", {}).parse(stream, "", task)
    assert not r.ok and r.status == "FAILED" and "/login" in r.error and AUTH_ERROR.search(r.error)
    plain = stream.replace(msg, "the model is overloaded")
    r = ClaudeLocal("claude", {}).parse(plain, "", task)
    assert not r.ok and r.error == "the model is overloaded"                  # not just "error_during_execution"


def test_a_second_claude_has_its_own_token_and_joins_after_the_first(session_factory, policy, provider, backend, tmp_path, monkeypatch):
    from pga.agents import pool as ap
    from pga.llm import catalog
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    c = TestClient(create_app(session_factory, lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend)))
    v = c.post("/v1/agents/claude/clone", json={}).json()
    assert v["name"] == "claude-2"
    a = v["agents"]["claude-2"]
    assert a["secret_keys"] == {"CLAUDE_CODE_OAUTH_TOKEN": "CLAUDE_CODE_OAUTH_TOKEN__CLAUDE_2"} and a["api"]["key_env"] == "ANTHROPIC_API_KEY__CLAUDE_2"
    code = v["routing"]["categories"]["code"]["prefer"]
    assert code.index("claude-2") == code.index("claude") + 1
    keys = {"CLAUDE_CODE_OAUTH_TOKEN": "first-account", "CLAUDE_CODE_OAUTH_TOKEN__CLAUDE_2": "second-account"}
    monkeypatch.setattr(catalog, "get_key", lambda n: keys.get(n))
    pool = AgentPool(Runtime(session_factory(), policy=policy, provider=provider, translation_backend=backend))
    assert pool.adapters["claude"].env()["CLAUDE_CODE_OAUTH_TOKEN"] == "first-account"
    assert pool.adapters["claude-2"].env()["CLAUDE_CODE_OAUTH_TOKEN"] == "second-account"          # the CLI sees its own account
    assert "ANTHROPIC_API_KEY__CLAUDE_2" not in pool.adapters["claude-2"].env()                   # never the API key
    assert c.delete("/v1/agents/claude").status_code == 422                                      # built-ins stay
    v = c.delete("/v1/agents/claude-2").json()
    assert "claude-2" not in v["agents"] and "claude-2" not in v["routing"]["categories"]["code"]["prefer"]


def test_plus_adds_a_second_account_with_its_token_in_one_step(session_factory, policy, provider, backend, tmp_path, monkeypatch):
    from pga.agents import pool as ap
    from pga.llm import catalog
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    saved = {}
    monkeypatch.setattr(catalog, "set_key", lambda n, v: saved.__setitem__(n, v))
    c = TestClient(create_app(session_factory, lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend)))
    assert c.post("/v1/agents/claude/clone", json={"secrets": {"NOPE": "x"}}).status_code == 422
    assert "claude-2" not in c.get("/v1/agents").json()["agents"]                               # nothing half-made
    v = c.post("/v1/agents/claude/clone", json={"secrets": {"CLAUDE_CODE_OAUTH_TOKEN": " sk-ant-oat-second "}}).json()
    assert v["name"] == "claude-2" and saved == {"CLAUDE_CODE_OAUTH_TOKEN__CLAUDE_2": "sk-ant-oat-second"}
    v = c.post("/v1/agents/claude/clone", json={"secrets": {"ANTHROPIC_API_KEY": "k3"}}).json()
    assert v["name"] == "claude-3" and saved["ANTHROPIC_API_KEY__CLAUDE_3"] == "k3"


FAKE_LOGIN = r'''#!/bin/sh
# a stand-in for `codex login --device-auth` / `hermes auth add …`: prints the link and code, then "signs in"
echo "1. Open this link in your browser and sign in to your account"
echo "   https://auth.openai.com/codex/device"
echo "2. Enter this one-time code"
echo "   ABCD-EFG12"
sleep 1
[ -n "$CODEX_HOME" ] && echo '{}' > "$CODEX_HOME/auth.json"
echo "$CODEX_HOME" > "$(dirname "$0")/home.txt"
exit 0
'''


def test_signing_in_another_chatgpt_account_and_a_hermes_pool_account(session_factory, policy, provider, backend, tmp_path, monkeypatch):
    import time as _t
    from pga.agents import accounts
    from pga.agents import pool as ap
    script = tmp_path / "fakecli"
    script.write_text(FAKE_LOGIN)
    script.chmod(0o755)
    (tmp_path / "dotcodex").mkdir()
    (tmp_path / "dotcodex" / "config.toml").write_text('model = "gpt-x"\n')
    monkeypatch.setattr(ap, "CONFIG", tmp_path / "agents.yaml")
    monkeypatch.setattr(accounts, "ACCOUNTS_DIR", tmp_path / "accounts")
    monkeypatch.setattr(accounts, "CODEX_HOME", tmp_path / "dotcodex")
    c = TestClient(create_app(session_factory, lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend)))
    d = c.get("/v1/agents").json()
    d["agents"]["chatgpt"]["command"] = str(script)
    d["agents"]["hermes"]["command"] = str(script)
    assert c.put("/v1/agents", json={k: d[k] for k in ("agents", "workflows", "routing", "run")}).status_code == 200

    v = c.post("/v1/agents/chatgpt/accounts/login").json()
    assert v["agent"] == "chatgpt-2" and v["url"] == "https://auth.openai.com/codex/device" and v["code"] == "ABCD-EFG12"
    home = tmp_path / "accounts" / "chatgpt-2"
    assert v["agents"]["chatgpt-2"]["env"]["CODEX_HOME"] == str(home) and (home / "config.toml").exists()   # settings, not the login
    for _ in range(40):
        s = c.get(f"/v1/agents/logins/{v['id']}").json()
        if s["status"] != "waiting":
            break
        _t.sleep(0.2)
    assert s["status"] == "done" and (home / "auth.json").exists()
    assert (tmp_path / "home.txt").read_text().strip() == str(home)                 # signed in inside its own folder

    h = c.post("/v1/agents/hermes/accounts/login").json()
    assert h["agent"] == "hermes" and h["code"] == "ABCD-EFG12" and "hermes-2" not in h["agents"]   # Hermes' own pool, no copy
    assert c.post("/v1/agents/claude/accounts/login").status_code == 422           # tokens use ＋ beside the token
    assert c.delete(f"/v1/agents/logins/{h['id']}").json()["status"] in ("cancelled", "done")
