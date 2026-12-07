"""Tests for the fast (快速) thinking-intensity tier: routing, config API, failover, and manager submit."""
from __future__ import annotations

import pytest

from pga.agents import pool as ap
from pga.agents.base import Adapter, AgentResult, AgentTask
from pga.agents.routing import AgentRouter
from pga.api.app import create_app


class _StubAdapter(Adapter):
    type = "stub"

    def __init__(self, name: str, config: dict, seen: list[dict], *, fail: bool = False):
        super().__init__(name, config)
        self.seen = seen
        self.fail = fail

    def available(self) -> tuple[bool, str]:
        return True, "stub"

    def _run(self, task: AgentTask) -> AgentResult:
        self.seen.append({
            "agent": self.name,
            "model": task.meta.get("model"),
            "effort": task.meta.get("effort"),
        })
        if self.fail:
            return AgentResult(ok=False, text="", error="simulated failure", status="FAILED")
        return AgentResult(ok=True, text=f"fast reply from {self.name}", model=task.meta.get("model") or f"{self.name}-default")


def _write_cfg(tmp_path, monkeypatch, fast_targets=None):
    cfg_path = tmp_path / "agents.yaml"
    monkeypatch.setattr(ap, "CONFIG", cfg_path)
    data = {
        "agents": {
            "deepseek": {"adapter": "llm", "tier": 2, "role": "DeepSeek", "capabilities": ["quick", "general"]},
            "chatgpt": {"adapter": "codex_local", "role": "GPT", "capabilities": ["quick", "serious"]},
            "dsh": {"adapter": "dsh_acp", "role": "DSH", "capabilities": ["quick", "code"]},
        },
        "workflows": {"general": {"pattern": "single", "agents": ["deepseek", "chatgpt"]}},
        "routing": {
            "enabled": True,
            "mode": "performance",
            "categories": {
                "quick": {"label": "日常快速", "prefer": ["deepseek", "chatgpt", "dsh"]},
                "serious": {"label": "严肃问题", "prefer": ["chatgpt", "deepseek"]},
            },
            **({"fast": {"targets": fast_targets}} if fast_targets is not None else {}),
        },
        "run": {"workspace_root": str(tmp_path / "ws")},
    }
    ap.save(data)
    return cfg_path


def test_fast_tier_defaults_to_deepseek_and_never_leaks_fast_effort(rt, user, tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch)
    seen = []
    pool = ap.AgentPool(rt)
    pool.adapters["deepseek"] = _StubAdapter("deepseek", pool.cfg["agents"]["deepseek"], seen)
    pool.adapters["deepseek"].type = "llm"
    pool.adapters["chatgpt"] = _StubAdapter("chatgpt", pool.cfg["agents"]["chatgpt"], seen)

    res = AgentRouter(rt, pool).ask(user, "今天星期几", agent="auto", effort="fast")
    assert res["ok"] is True
    assert res["agent"] == "deepseek"
    assert res["effort"] == "fast"
    assert len(seen) == 1
    assert seen[0]["agent"] == "deepseek"
    assert seen[0]["effort"] is None
    assert seen[0]["model"] == rt.router.model_for(1)

    # Auto-switched deepseek model also uses fast tier without leaking "fast".
    res2 = AgentRouter(rt, pool).ask(user, "现在几点", agent="deepseek", model="deepseek-chat", effort="fast")
    assert res2["ok"] is True
    assert res2["agent"] == "deepseek"
    assert res2["effort"] == "fast"
    assert seen[1]["effort"] is None


def test_fast_tier_honors_explicit_non_default_model_override(rt, user, tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch, fast_targets=[
        {"agent": "deepseek", "model": "deepseek-chat", "effort": "", "enabled": True},
        {"agent": "chatgpt", "model": "gpt-6-luna", "effort": "low", "enabled": True},
    ])
    seen = []
    pool = ap.AgentPool(rt)
    pool.adapters["deepseek"] = _StubAdapter("deepseek", pool.cfg["agents"]["deepseek"], seen)
    pool.adapters["chatgpt"] = _StubAdapter("chatgpt", pool.cfg["agents"]["chatgpt"], seen)

    res = AgentRouter(rt, pool).ask(user, "快速用 GPT 回答", agent="chatgpt", model="gpt-6-luna", effort="fast")
    assert res["ok"] is True
    assert res["agent"] == "chatgpt"
    assert res["effort"] == "fast"
    assert len(seen) == 1
    assert seen[0] == {"agent": "chatgpt", "model": "gpt-6-luna", "effort": "low"}


def test_fast_tier_respects_custom_order_and_failover(rt, user, tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch, fast_targets=[
        {"agent": "deepseek", "model": "deepseek-chat", "effort": "", "enabled": False},
        {"agent": "chatgpt", "model": "gpt-6-luna", "effort": "low", "enabled": True},
        {"agent": "dsh", "model": "deepseek-v4-flash", "effort": "minimal", "enabled": True},
    ])
    seen = []
    pool = ap.AgentPool(rt)
    pool.adapters["deepseek"] = _StubAdapter("deepseek", pool.cfg["agents"]["deepseek"], seen)
    pool.adapters["chatgpt"] = _StubAdapter("chatgpt", pool.cfg["agents"]["chatgpt"], seen, fail=True)
    pool.adapters["dsh"] = _StubAdapter("dsh", pool.cfg["agents"]["dsh"], seen)

    res = AgentRouter(rt, pool).ask(user, "快速回答", agent="auto", effort="fast")
    assert res["ok"] is True
    assert res["agent"] == "dsh"
    assert res["effort"] == "fast"
    assert [s["agent"] for s in seen] == ["chatgpt", "dsh"]
    assert seen[0] == {"agent": "chatgpt", "model": "gpt-6-luna", "effort": "low"}
    assert seen[1] == {"agent": "dsh", "model": "deepseek-v4-flash", "effort": "minimal"}


def test_fast_tier_config_api_get_and_put(rt, tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch)
    app = create_app()
    get_fast = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/v1/agents/fast" and "GET" in r.methods)
    put_fast = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/v1/agents/fast" and "PUT" in r.methods)

    initial = get_fast(rt)
    assert initial["targets"][0]["agent"] == "deepseek"

    updated = put_fast({
        "targets": [
            {"agent": "chatgpt", "model": "gpt-6-luna", "effort": "low", "enabled": True},
            {"agent": "deepseek", "model": "deepseek-chat", "effort": "", "enabled": True},
        ]
    }, rt)
    assert updated["ok"] is True
    assert [t["agent"] for t in updated["targets"]] == ["chatgpt", "deepseek"]
    assert get_fast(rt)["targets"][0]["model"] == "gpt-6-luna"


def test_manager_submit_fast_bypasses_slow_planner_and_uses_fast_target(rt, user, tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch, fast_targets=[
        {"agent": "deepseek", "model": "deepseek-chat", "effort": "", "enabled": True},
        {"agent": "chatgpt", "model": "gpt-6-luna", "effort": "low", "enabled": True},
    ])
    from pga import manager_dispatch
    key = "chat:pm-fast"
    user.preferences = {**(user.preferences or {}), "project_managers": {key: "PGA"}}
    rt.session.commit()

    async def fail_plan(*args, **kwargs):
        raise AssertionError("fast tier should bypass slow LLM planner")
    monkeypatch.setattr(manager_dispatch, "plan", fail_plan)
    monkeypatch.setattr(AgentRouter, "fast_candidates", lambda self, *a, **k: [
        {"agent": "deepseek", "model": "deepseek-chat", "effort": ""},
        {"agent": "chatgpt", "model": "gpt-6-luna", "effort": "low"},
    ])
    started = []

    class Worker:
        def __init__(self, target, args, **kwargs):
            self.request = args[0]

        def start(self):
            started.append(self.request)

    monkeypatch.setattr("pga.api.app.threading.Thread", Worker)
    app = create_app()
    submit = next(r.endpoint for r in app.routes if getattr(r, "path", "").endswith("/chats/manager-submit"))

    result = submit(user.id, {
        "conversation": key,
        "text": "顺便问一下这个缩写是什么意思",
        "effort": "fast",
        "manager_agent": "deepseek",
        "manager_model": "deepseek-chat",
    }, rt)
    assert result["ok"] and len(started) == 1
    req = started[0]
    try:
        assert req["agent"] == "deepseek"
        assert req["model"] == "deepseek-chat"
        assert req["effort"] == "fast"
        assert req["category"] == "quick"
        assert req["needs_code"] is False
        assert result["entry"]["planner"] == "fast"
        assert result["entry"]["effort"] == "fast"
        assert result["entry"]["tasks"][0]["agent"] == "deepseek"
        assert result["entry"]["tasks"][0]["model"] == "deepseek-chat"
        assert result["entry"]["tasks"][0]["effort"] == "fast"
    finally:
        req["_execution_slot"][1]()

    # Explicit non-default model override while on fast also bypasses slow planner and honors chosen model.
    started.clear()
    override = submit(user.id, {
        "conversation": key,
        "text": "用 GPT 快速回答一下",
        "effort": "fast",
        "manager_manual_model": True,
        "manager_agent": "chatgpt",
        "manager_model": "gpt-6-luna",
    }, rt)
    assert override["ok"] and len(started) == 1
    req2 = started[0]
    try:
        assert req2["agent"] == "chatgpt"
        assert req2["model"] == "gpt-6-luna"
        assert req2["effort"] == "fast"
        assert req2["manager_manual_model"] is True
        assert override["entry"]["planner"] == "fast"
        assert override["entry"]["tasks"][0]["agent"] == "chatgpt"
        assert override["entry"]["tasks"][0]["model"] == "gpt-6-luna"
    finally:
        req2["_execution_slot"][1]()
