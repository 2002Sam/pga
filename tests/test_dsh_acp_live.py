"""A real DeepSeek Harness round through PGA's pool — opt-in, because it spends a model call.

Run:  PGA_LIVE_DSH=1 .venv/bin/python -m pytest tests/test_dsh_acp_live.py -q
"""

from __future__ import annotations

import os

import pytest

from pga.agents import live
from pga.agents.pool import AgentPool

pytestmark = pytest.mark.skipif(not os.environ.get("PGA_LIVE_DSH"), reason="a live harness run: set PGA_LIVE_DSH=1")


def test_a_real_harness_round_through_the_pool(rt, user, tmp_path):
    cfg = {"agents": {"dsh": {"adapter": "dsh_acp", "model": "deepseek-v4-flash", "effort": "high",
                              "capabilities": ["general"], "timeout_s": 240}},
           "workflows": {"general": {"pattern": "single", "agents": ["dsh"]}},
           "run": {"retries": 0, "max_backoff_s": 0, "workspace_root": str(tmp_path / "ws")}}
    res = AgentPool(rt, cfg).run("general", "运行 bash 命令 echo ACP-LIVE-OK，然后只回复它的输出。",
                                 user=user, permissions="read_only", timeout_s=240)
    assert res.ok, res.error
    assert res.data["agent"] == "dsh" and res.text.strip().endswith("ACP-LIVE-OK")
    assert res.steps[-1].result.data.get("session") and res.steps[-1].result.data["tools"] >= 1
    board = [x for x in live.snapshot() if x["agent"] == "dsh"]
    assert board and board[-1]["ok"] and "ACP-LIVE-OK" in board[-1]["text"]
