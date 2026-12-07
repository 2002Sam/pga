import json
from types import SimpleNamespace

from pga.agents import quota


def test_official_quota_commands_preserve_zero_and_independent_groups(monkeypatch):
    adapter = SimpleNamespace(exe=lambda: "agy", env=lambda: {"HOME": "/test/agy-quota"})
    usage = {"groups": [{"name": "Gemini Models", "buckets": [
        {"window": "weekly", "remaining_fraction": 0, "reset_time": "2026-12-03T15:00:00Z"},
        {"window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
        {"window": "unknown"}]}]}
    calls = []

    def run(args, **kwargs):
        cmd = args[args.index("-p") + 1].strip("/")
        calls.append(cmd)
        data = usage if cmd == "usage" else {"remaining_credits": 0}
        return SimpleNamespace(returncode=0, stdout=json.dumps({"command": {"name": cmd, "data": data}}))

    monkeypatch.setattr(quota.subprocess, "run", run)
    result = quota.antigravity_account("fixture", adapter)
    assert result.credits == 0 and result.remaining is None and not result.exhausted
    assert result.groups[0]["buckets"] == [
        {"window": "weekly", "remaining": 0, "resets_at": "2026-12-03T15:00:00Z"},
        {"window": "5h", "remaining": 1, "resets_at": None}]
    assert quota.antigravity_account("fixture", adapter) == result
    assert calls == ["usage", "credits"]


def test_missing_credit_command_does_not_invent_a_balance(monkeypatch):
    adapter = SimpleNamespace(exe=lambda: "agy", env=lambda: {})
    monkeypatch.setattr(quota.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="{}"))
    result = quota.antigravity_account("missing", adapter)
    assert result.credits is None and not result.groups and not result.exhausted
