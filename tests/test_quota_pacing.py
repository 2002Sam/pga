import json
from datetime import datetime, timezone

import pytest

from pga.agents import links, quota, quota_pacing as pacing
from pga.agents.adapters import CodexLocal
from pga.agents.base import AgentResult, AgentTask

NOW = 1800000000
WEEK = 7 * 1440


def window(used, minutes=WEEK, reset=NOW + 3 * pacing.DAY):
    return {'usedPercent': used, 'windowDurationMins': minutes, 'resetsAt': reset}


def test_daily_projection_and_recent_speed(tmp_path):
    pacing.observe(tmp_path, {'secondary': window(38.75)}, NOW - 3600)
    pacing.observe(tmp_path, {'secondary': window(40)}, NOW)
    pace = pacing.forecast(tmp_path, NOW)
    assert (pace['daily_budget'], pace['daily_rate'], pace['ratio'], pace['cap']) == (20, 30, 1.5, 'medium')
    assert not pace['boost']
    assert pacing.limited_effort('medium', pace) == 'low'


def test_short_window_vetoes_weekly_upgrade_and_accounts_are_separate(tmp_path):
    for t, weekly, short in [(NOW - 3600, 39.5, 35), (NOW, 40, 80)]:
        pacing.observe(tmp_path, {'secondary': window(weekly), 'primary': window(short, 300, NOW + 3600)}, t)
    pace = pacing.forecast(tmp_path, NOW)
    assert pace['window_minutes'] == 300 and pace['cap'] == 'low' and not pace['boost']
    assert pacing.forecast(tmp_path / 'other', NOW) is None


def test_model_upgrade_keeps_image_support_and_never_weakens_effort():
    def model(name, images, *levels):
        return dict(id=name, images=images, efforts=[{'id': level} for level in levels])
    catalog = {'models': [model('gpt-luna', True, 'low', 'medium'), model('gpt-sol', False, 'medium'),
                          model('gpt-astra', True, 'medium', 'high')]}
    assert pacing.upgraded_model(catalog, 'gpt-luna', 'low', True) == ('gpt-astra', 'medium')
    assert pacing.upgraded_model(catalog, 'gpt-astra', 'high', True) == (None, None)


def test_on_budget_and_single_sample_do_not_trigger_an_upgrade(tmp_path):
    pacing.observe(tmp_path, {'secondary': window(39)}, NOW - 3600)
    # 72 points over three days and one point used per hour are both 24 points/day.
    pacing.observe(tmp_path, {'secondary': window(28)}, NOW)
    assert not pacing.forecast(tmp_path, NOW)['boost']  # earlier reading exceeds current use
    other = tmp_path / 'balance'
    pacing.observe(other, {'secondary': window(27)}, NOW - 3600)
    pacing.observe(other, {'secondary': window(28)}, NOW)
    pace = pacing.forecast(other, NOW)
    assert pace['ratio'] == 1 and not pace['boost'] and pace['cap'] is None


def test_sparse_expired_and_new_windows(tmp_path):
    pacing.observe(tmp_path, {'secondary': window(40)}, NOW)
    assert not pacing.forecast(tmp_path, NOW)['boost']
    assert pacing.forecast(tmp_path, NOW + pacing.MAX_AGE + 1) is None
    pacing.observe(tmp_path, {'secondary': window(5, WEEK, NOW + 7 * pacing.DAY)}, NOW + 300)
    assert not pacing.forecast(tmp_path, NOW + 300)['boost']
    pacing.observe(tmp_path, {'secondary': window(100, WEEK, NOW + 7 * pacing.DAY)}, NOW + 600)
    assert pacing.forecast(tmp_path, NOW + 600)['cap'] == 'low'
    assert pacing.forecast(tmp_path, NOW + 7 * pacing.DAY) is None


@pytest.mark.parametrize('previous,baseline,expected,manager', [
    (39.5, ('gpt-luna', 'low'), ('gpt-sol', 'medium'), False),
    (39.5, ('gpt-luna', 'low'), ('gpt-luna', 'low'), True),
    (38.75, ('gpt-astra', 'high'), ('gpt-sol', 'medium'), False),
    (38.75, ('gpt-astra', 'high'), ('gpt-astra', 'medium'), True),
    (38, ('gpt-astra', 'high'), ('gpt-astra', 'low'), True),
    (38, ('gpt-astra', 'high'), ('gpt-luna', 'low'), False),
    (38, ('gpt-6.2-astra', 'high'), ('gpt-6.2-astra', 'low'), 'auto'),
    (38, ('gpt-6.2-astra', 'high'), ('gpt-6.2-astra', 'low'), True),
    (39.5, ('gpt-astra', 'medium'), ('gpt-astra', 'high'), False),
    (39.5, ('gpt-astra', 'medium'), ('gpt-astra', 'medium'), True),
    (39.5, ('gpt-luna', 'none'), ('gpt-luna', 'none'), False),
    (38, ('gpt-6.2-astra', 'medium'), ('gpt-6.2-astra', 'medium'), 'manual'),
    (38.75, ('gpt-6.2-astra', 'high'), ('gpt-6.2-astra', 'high'), 'manual'),
    (39.5, ('gpt-6.2-astra', 'medium'), ('gpt-6.2-astra', 'medium'), 'manual'),
])
def test_adjustment_reaches_adapter_without_changing_original(tmp_path, monkeypatch, previous, baseline, expected, manager):
    stamp = datetime.fromtimestamp(NOW, timezone.utc)
    monkeypatch.setattr(quota, 'utcnow', lambda: stamp)
    monkeypatch.setattr(links, 'live_quota', lambda *args: None)
    ad = CodexLocal('test', {'quota': {'source': 'codex_sessions'}, 'env': {'CODEX_HOME': str(tmp_path)}})
    server = links.CodexServer('test', [], ad.config['env'])
    for t, used in [(NOW - 3600, previous), (NOW, 40)]:
        monkeypatch.setattr(links.time, 'time', lambda: t)
        server._notify({'method': 'account/rateLimits/updated', 'params': {'rateLimits': {'secondary': window(used)}}})
    models = [{'id': 'gpt-' + f, 'images': True, 'efforts': [{'id': e} for e in ('low', 'medium', 'high')]}
              for f in ('luna', 'sol', 'astra', '6.2-astra')]
    monkeypatch.setattr('pga.agents.options.options', lambda *args: {'models': models})
    actual = []
    def execute(task):
        actual.append((task.meta['model'], task.meta['effort']))
        return AgentResult(ok=True)
    monkeypatch.setattr(ad, '_run', execute)
    task = AgentTask('work', meta=dict(zip(('model', 'effort'), baseline)))
    if manager:
        task.meta['manager_failover'] = True
        task.meta['lock_model'] = manager == 'auto'
        task.meta['lock_effort'] = manager == 'manual'
    result = ad.run(task)
    assert result.ok and actual == [expected]
    assert (task.meta['model'], task.meta['effort']) == baseline
    assert ('quota_pacing' in result.data) == (baseline != expected)


def test_session_history_restores_recent_rate_with_partial_final_line(tmp_path, monkeypatch):
    stamp = datetime.fromtimestamp(NOW, timezone.utc)
    monkeypatch.setattr(quota, 'utcnow', lambda: stamp)
    root = tmp_path / 'sessions'
    directory = root / '2026/11/26'
    directory.mkdir(parents=True)
    with (directory / 'test.jsonl').open('w') as stream:
        for at, used in [(NOW - 3600, 39.5), (NOW, 40)]:
            stream.write(json.dumps({'timestamp': datetime.fromtimestamp(at, timezone.utc).isoformat(),
                'payload': {'type': 'token_count', 'rate_limits': {'secondary': {
                    'used_percent': used, 'resets_at': NOW + 3 * pacing.DAY, 'window_minutes': WEEK}}}}) + '\n')
        stream.write('{"rate_limits":')
    q = quota.codex_account_quota('test', {'env': {'CODEX_HOME': str(tmp_path)}})
    assert q.remaining == .6 and q.pace['daily_rate'] == 12 and q.pace['boost']
