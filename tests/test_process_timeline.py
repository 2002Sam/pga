"""Cross-model process timeline metadata tests (Claude, Codex, Hermes, DeepSeek/OpenAI)."""
from __future__ import annotations

import json
import types
import httpx

from pga.agents import live
from pga.agents.adapters import CodexLocal, LLM, _stream_json_progress
from pga.agents.base import AUTO, AgentTask
from pga.agents.hermes import progress_event
from pga.hub.steps import Work, exit_code_of, explicit_summary_of, line_range_of
from pga.llm.router import LLMResult, OpenAICompatibleProvider


def test_step_metadata_extractors_cover_cross_model_conventions():
    assert line_range_of("Read", {"file_path": "README.md", "offset": 1, "limit": 58}) == "L1-58"
    assert line_range_of("read_file", {"Path": "a.py", "StartLine": 10, "EndLine": 93}) == "L10-93"
    assert line_range_of("read_file", {"path": "a.py", "start_line": 5, "end_line": 5}) == "L5"
    assert line_range_of("Read", {"file_path": "a.py", "limit": 25}) == "L1-25"
    assert line_range_of("Bash", {"command": "ls"}) is None

    assert explicit_summary_of("Bash", {"command": "git status", "description": "Check git status"}) == "Check git status"
    assert explicit_summary_of("run_command", {"toolSummary": "Inspect untracked files"}) == "Inspect untracked files"
    assert exit_code_of("Process exited with code 128\nfatal: not a git repo") == 128
    assert exit_code_of('{"exit_code": 2, "output": "fail"}') == 2
    assert exit_code_of("ok", explicit=0) == 0


def test_claude_stream_json_enriches_thinking_lines_summary_and_exit_code():
    lid = live.start("claude")
    task = AgentTask(prompt="check", permissions=AUTO, meta={"live_id": lid})
    try:
        _stream_json_progress(json.dumps({
            "type": "stream_event",
            "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "Checking git status"}},
        }), task)
        _stream_json_progress(json.dumps({
            "type": "stream_event",
            "event": {"type": "content_block_stop"},
        }), task)
        _stream_json_progress(json.dumps({
            "type": "assistant",
            "message": {"content": [
                {"type": "thinking", "thinking": "Checking git status"},
                {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/repo/README.md", "offset": 1, "limit": 58}},
                {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "git status", "description": "check git status and files"}},
            ]},
        }), task)
        _stream_json_progress(json.dumps({
            "type": "user",
            "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "# PGA\n"},
                {"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": "Exited with code 128\nfatal: not a git repository"},
            ]},
        }), task)
        row = next(r for r in live.snapshot() if r["id"] == lid)
        assert [s["t"] for s in row["steps"]] == ["think", "tool", "tool"]
        assert row["steps"][0]["text"] == "Checking git status" and row["steps"][0]["secs"] is not None
        assert row["steps"][1]["lines"] == "L1-58"
        assert row["steps"][2]["summary"] == "check git status and files"
        assert row["steps"][2]["sandbox"] is True
        assert row["steps"][2]["exit_code"] == 128 and row["steps"][2]["error"] is True
        assert "not a git repository" in row["steps"][2]["output"]
    finally:
        live.finish(lid, True)


def test_codex_cli_progress_emits_structured_steps_with_exit_code_and_reasoning():
    lid = live.start("codex")
    task = AgentTask(prompt="check", permissions=AUTO, meta={"live_id": lid})
    ad = CodexLocal("codex", {})
    try:
        ad.progress(json.dumps({"type": "item.completed", "item": {"type": "reasoning", "id": "r1", "text": "Inspect repo first"}}), task)
        ad.progress(json.dumps({"type": "item.started", "item": {"type": "command_execution", "id": "c1", "command": "git status -sb"}}), task)
        ad.progress(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "id": "c1", "command": "git status -sb", "exit_code": 128, "aggregated_output": "fatal"}}), task)
        row = next(r for r in live.snapshot() if r["id"] == lid)
        assert row["steps"][0]["t"] == "think" and "Inspect repo first" in row["steps"][0]["text"]
        assert row["steps"][1]["tool"] == "Bash" and row["steps"][1]["sandbox"] is True
        assert row["steps"][1]["exit_code"] == 128 and row["steps"][1]["error"] is True
    finally:
        live.finish(lid, True)


def test_hermes_and_saved_work_record_lines_and_exit_code():
    lid = live.start("hermes")
    task = AgentTask(prompt="check", permissions=AUTO, meta={"live_id": lid})
    try:
        progress_event({"type": "tool_use", "id": "h1", "name": "read_file", "input": {"path": "README.md", "start_line": 1, "end_line": 26}}, task)
        progress_event({"type": "tool_result", "tool_call_id": "h1", "name": "read_file", "output": "ok", "is_error": False}, task)
        progress_event({"type": "tool_use", "id": "h2", "name": "terminal", "input": {"command": "pytest"}}, task)
        progress_event({"type": "tool_result", "tool_call_id": "h2", "name": "terminal", "output": "Process exited with code 1", "is_error": True}, task)
        row = next(r for r in live.snapshot() if r["id"] == lid)
        assert row["steps"][0]["lines"] == "L1-26"
        assert row["steps"][1]["exit_code"] == 1 and row["steps"][1]["sandbox"] is True
    finally:
        live.finish(lid, True)

    work = Work()
    work.tool("Read", {"file_path": "/repo/test_linux_support.py", "offset": 1, "limit": 93}, "1.0", None, "c1")
    work.result("c1", "2.0", None)
    work.tool("Bash", {"command": "git status", "description": "check git status"}, "3.0", None, "c2")
    work.result("c2", "4.0", None, error=True, exit_code=128)
    how = work.take(None)
    assert how["steps"][0]["lines"] == "L1-93"
    assert how["steps"][1]["summary"] == "check git status" and how["steps"][1]["exit_code"] == 128


def test_openai_compatible_stream_emits_reasoning_content_and_inline_think_tags():
    sse = (
        'data: {"model":"deepseek-reasoner","choices":[{"delta":{"reasoning_content":"Step 1: check config"}}]}\n'
        'data: {"model":"deepseek-reasoner","choices":[{"delta":{"content":"Final answer."}}]}\n'
        'data: [DONE]\n'
    )
    client = httpx.Client(base_url="https://x", transport=httpx.MockTransport(lambda req: httpx.Response(200, text=sse)))
    prov = OpenAICompatibleProvider("deepseek", None, "https://x", client=client)
    thoughts, texts = [], []
    res = prov.stream(model="deepseek-reasoner", system="", messages=[{"role": "user", "content": "hi"}],
                      max_tokens=64, temperature=None, on_delta=texts.append, on_thinking=thoughts.append)
    assert thoughts == ["Step 1: check config"]
    assert texts == ["Final answer."] and res.text == "Final answer."

    class InlineThinkProvider:
        name = "ollama"
        def stream(self, *, model, system, messages, max_tokens, temperature, on_delta, on_thinking=None):
            for chunk in ["<thi", "nk>Plan A", " -> B</th", "ink>\n\nDone!"]:
                on_delta(chunk)
            return LLMResult(text="<think>Plan A -> B</think>\n\nDone!", input_tokens=5, output_tokens=5, model=model, provider="ollama", tier=2)

    rt = types.SimpleNamespace(router=types.SimpleNamespace(provider=InlineThinkProvider(), model_for=lambda t: "qwen3"))
    lid = live.start("deepseek")
    try:
        out = LLM("deepseek", {"tier": 2}, rt=rt)._run(AgentTask(prompt="hi", meta={"live_id": lid}))
        row = next(r for r in live.snapshot() if r["id"] == lid)
        assert out.text == "Done!"
        assert row["steps"][0]["t"] == "think" and row["steps"][0]["text"] == "Plan A -> B"
        assert row["steps"][0]["secs"] is not None
        assert row["text"].strip() == "Done!"
    finally:
        live.finish(lid, True)
