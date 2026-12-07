"""Exercise the same provider object used for the options list and both message transports."""
import json
from types import SimpleNamespace

import httpx
import pytest

from pga.agents.adapters import LLM
from pga.agents.base import AgentTask
from pga.llm.router import LLMError, OpenAICompatibleProvider


@pytest.mark.parametrize(("host", "model", "level", "wire"), [
    ("api.deepseek.com", "deepseek-flash", "none", {"reasoning_effort": "none"}),
    ("api.deepseek.com", "deepseek-v4-pro", "max", {"reasoning_effort": "max"}),
    ("api.moonshot.cn", "kimi-k2.5", "off", {"thinking": {"type": "disabled"}}),
    ("dashscope.aliyuncs.com", "qwen3.5-plus", "on", {"enable_thinking": True}),
    ("api.z.ai", "glm-4.7", "on", {"thinking": {"type": "enabled"}}),
    ("api.openai.com", "gpt-5.2", "xhigh", {"reasoning_effort": "xhigh"}),
])
@pytest.mark.parametrize("stream", [False, True])
def test_worker_sends_advertised_native_effort(host, model, level, wire, stream):
    sent = []
    def handle(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": model}]})
        body = json.loads(request.content)
        sent.append(body)
        if body.get("stream"):
            chunk = {"model": model, "choices": [{"delta": {"content": "OK"}}]}
            return httpx.Response(200, text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json={"model": model, "choices": [{"message": {"content": "OK"}}]})
    url = "https://" + host
    with httpx.Client(base_url=url, transport=httpx.MockTransport(handle)) as client:
        provider = OpenAICompatibleProvider("custom-channel", None, url, client)
        assert level in provider.model_options([model])[0]["efforts"]
        adapter = LLM("channel", {}, SimpleNamespace(router=SimpleNamespace(provider=provider)))
        task = AgentTask(prompt="ping", meta={"model": model, "effort": level, "live_id": "test" if stream else None})
        result = adapter.run(task)
        assert result.ok, result.error
        assert result.model == model and sent[0]["model"] == model
        assert {k: sent[0][k] for k in wire} == wire
        assert bool(sent[0].get("stream")) == stream
        if host == "api.openai.com":
            assert sent[0]["max_completion_tokens"] > 0 and "max_tokens" not in sent[0]


def test_unknown_endpoint_does_not_inherit_same_named_models_capabilities():
    def reject(request):
        pytest.fail("unsupported effort reached the transport")
    with httpx.Client(base_url="https://third-party.invalid", transport=httpx.MockTransport(reject)) as client:
        provider = OpenAICompatibleProvider("deepseek", None, str(client.base_url), client)
        with pytest.raises(LLMError, match="does not support"):
            provider.complete(model="deepseek-flash", effort="high", system="", messages=[], max_tokens=8, temperature=None)


def test_claude_read_only_api_resolves_cli_alias_and_forwards_effort(monkeypatch):
    from contextlib import contextmanager
    from pga.agents.adapters import ClaudeLocal
    from pga.agents.links import api_chat
    request = {}
    @contextmanager
    def stream(**kwargs):
        request.update(kwargs)
        final = SimpleNamespace(model="claude-haiku-5-5", usage=SimpleNamespace(input_tokens=1, output_tokens=1))
        yield SimpleNamespace(text_stream=["OK"], get_final_message=lambda: final)
    monkeypatch.setattr("pga.llm.catalog.get_key", lambda _: "test")
    monkeypatch.setattr("anthropic.Anthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    monkeypatch.setattr("pga.agents.options.options", lambda *args: {"models": [{"id": "haiku", "api_model": "claude-haiku-5-5"}]})
    answer = api_chat(ClaudeLocal("claude", {"api": {"key_env": "TEST"}}),
                      AgentTask(prompt="ping", meta={"model": "haiku", "effort": "low"}))
    assert answer.ok and answer.model == request["model"] == "claude-haiku-5-5"
    assert request["output_config"] == {"effort": "low"}


def test_gemini_cli_keeps_credential_error_visible_above_stack_trace():
    from pga.agents.adapters import GeminiLocal
    task = AgentTask(prompt="ping", meta={"model": "gemini-3.8-flash"})
    ad = GeminiLocal("gemini", {})
    assert "--output-format" in ad.command(task, "gemini")
    result = ad.parse("", 'Error: API key not valid.\n' + '    at Turn.run\n' * 80, task)
    assert not result.ok and "GEMINI_API_KEY" in result.error
