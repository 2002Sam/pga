from contextlib import nullcontext
from types import SimpleNamespace
import pytest
from pga.agents.adapters import CodexLocal, CLIAdapter
from pga.agents.base import AgentTask, AgentResult, READ_ONLY, AUTO
from pga.agents import links

@pytest.mark.parametrize('error,text,permission,retry', [
    ('workspace routing discovery failed', '', READ_ONLY, True),
    ('workspace routing discovery failed', '', AUTO, False),
    ('workspace routing discovery failed', 'already answered', READ_ONLY, False),
    ('authentication failed', '', READ_ONLY, False),
])
def test_only_pre_execution_discovery_failure_retries(monkeypatch, error, text, permission, retry):
    ad = CodexLocal('codex', {})
    failure = AgentResult(ok=False, status='FAILED', error=error, text=text)
    server = SimpleNamespace(active_turn=nullcontext, turn=lambda *a:failure)
    monkeypatch.setattr(ad, 'linked', lambda:True)
    monkeypatch.setattr(links.CodexServer, 'get', lambda *a, **kw:server)
    calls=[]
    def cli(self, task):
        calls.append(task)
        return AgentResult(ok=True, text='OK')
    monkeypatch.setattr(CLIAdapter, '_run', cli)
    task=AgentTask('diagnostic',permissions=permission)
    result=ad._run(task)
    assert bool(calls) == retry
    assert result.ok == retry
