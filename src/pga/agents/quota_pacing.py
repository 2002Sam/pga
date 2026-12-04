"""Pace GPT subscription use in percentage points of each provider window per day."""
from __future__ import annotations

from math import isfinite
from threading import Lock

DAY = 86400
HOUR = 3600
MAX_AGE = 65 * 60  # allow two normal heartbeat intervals
LEVELS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
GPT_FAMILIES = ('luna', 'sol', 'astra')
_samples = {}
_lock = Lock()


def observe(account, limits, at):
    """Keep one sample per minute per account and window. Live and CLI reports share units."""
    if not isinstance(limits, dict) or not isfinite(at) or limits.get('limitId', limits.get('limit_id')) not in (None, 'codex'):
        return
    for slot in ('primary', 'secondary'):
        w = limits.get(slot)
        if not isinstance(w, dict):
            continue
        try:
            used = float(w.get('usedPercent', w.get('used_percent')))
            minutes = int(w.get('windowDurationMins', w.get('window_minutes')))
            reset = int(w.get('resetsAt', w.get('resets_at')))
        except (ValueError, TypeError, OverflowError):
            continue
        if not 0 <= used <= 100 or minutes <= 0 or not reset - minutes * 60 <= at < reset:
            continue
        with _lock:
            history = _samples.setdefault((account, slot), {})
            bucket = int(at // 60)
            newest = max(history, default=bucket)
            if bucket < newest - 125 or (bucket in history and at < history[bucket][0]):
                continue
            history[bucket] = (at, used, reset, minutes)
            for old in [b for b in history if b < bucket - 125]:
                del history[old]


def forecast(account, now):
    """Return the window with the largest projected overrun, comparing like units."""
    with _lock:
        histories = [sorted(_samples.get((account, slot), {}).values()) for slot in ('primary', 'secondary')]
    worst = None
    measured_all = True
    for history in histories:
        if not history:
            continue
        at, used, reset, minutes = history[-1]
        if not 0 <= now - at <= MAX_AGE or now >= reset:
            measured_all = False
            continue
        # Without two comparable readings, use consumption since this window opened.
        start, previous = reset - minutes * 60, 0.0
        for earlier, amount, end, span in history:
            if end == reset and span == minutes and amount <= used and 300 <= at - earlier <= HOUR:
                start, previous = earlier, amount
                break
        else:
            measured_all = False
        if at <= start:
            continue
        rate = (used - previous) * DAY / (at - start)
        budget = (100 - used) * DAY / (reset - now)
        if budget == 0:
            return dict(window_minutes=minutes, resets_at=reset, measured_at=at, daily_budget=0,
                        daily_rate=rate, ratio=None, cap='low', boost=False)
        ratio = rate / budget
        if worst is None or ratio > worst['ratio']:
            cap = None
            if ratio >= 2:
                cap = 'low'
            elif ratio > 1:
                cap = 'medium'
            worst = dict(window_minutes=minutes, resets_at=reset, measured_at=at, daily_budget=budget,
                         daily_rate=rate, ratio=ratio, cap=cap)
    if worst:
        worst['boost'] = measured_all and worst['ratio'] < 1
    return worst


def limited_effort(requested, pace):
    """One step down at moderate pressure, at most low at twice the sustainable pace."""
    cap = pace and pace['cap']
    if not cap:
        return None
    if requested in LEVELS:
        level = LEVELS.index(requested)
        if level <= LEVELS.index('low'):
            return None
        return LEVELS[min(level - 1, LEVELS.index(cap))]
    return cap


def family_tier(mid):
    tokens = (mid or '').lower().split('-')
    return next((i for i, family in enumerate(GPT_FAMILIES) if family in tokens), -1)


def upgraded_model(catalog, current, effort, images):
    """Prefer the next advertised GPT family that can maintain or raise this effort."""
    level = LEVELS.index(effort) if effort in LEVELS else LEVELS.index('medium')
    current_tier = family_tier(current)
    candidates = []
    for m in catalog['models']:
        mid = m['id'] or None
        if mid != current and (current_tier < 0 or family_tier(mid) <= current_tier):
            continue
        if images and not m.get('images'):
            continue
        efforts = {v['id'] for v in m['efforts']}
        supported = [i for i, e in enumerate(LEVELS) if e in efforts]
        higher = next((i for i in supported if i > level), None)
        if higher is None and (mid == current or level not in supported):
            continue
        next_level = level if higher is None else higher
        # Prefer moving both knobs, then the nearest stronger family.
        candidates.append(((higher is None, mid == current, family_tier(mid)), mid, LEVELS[next_level]))
    if not candidates:
        return None, None
    _, mid, next_effort = min(candidates, key=lambda item: item[0])
    return mid, next_effort


def execution_adjustment(ad, task):
    """Check after queueing, using the account and model of this execution attempt."""
    from pga.agents.options import options
    from pga.agents.quota import codex_account_quota
    # Account pacing is advisory for automatic choices, never a manual override.
    if task.meta.get('lock_effort'):
        return None
    if (ad.config.get('quota') or {}).get('source') != 'codex_sessions':
        return None
    if ad.type == 'hermes_local':
        provider = task.meta.get('provider') or ad.config.get('provider')
        if provider and provider != 'openai-codex':
            return None
    quota = codex_account_quota(ad.name, ad.config)
    pace = quota.pace
    # The manager already chose the worker's baseline from the job or the user's selection.
    boost = pace and pace['boost'] and not quota.exhausted and not task.meta.get('manager_failover') and not task.meta.get('lock_model')
    if not pace or not (pace['cap'] or boost):
        return None
    catalog = options(ad.name, ad, ad.config)
    mid = task.meta.get('model') or catalog.get('default_model')
    model = next((m for m in catalog['models'] if (m['id'] or None) == mid), {})
    requested = task.meta.get('effort') or catalog.get('default_effort') or model.get('default_effort')
    chosen_model = mid
    if boost:
        if requested == 'none':
            return None
        chosen_model, target = upgraded_model(catalog, mid, requested, bool(task.meta.get('images')))
    else:
        target = limited_effort(requested, pace)
        # Preserve already-low effort when only the model can be made cheaper.
        desired = target or requested
        cheaper = [m for m in catalog['models'] if 0 <= family_tier(m['id']) < family_tier(mid)
                   and (not task.meta.get('images') or m.get('images'))
                   and desired in {e['id'] for e in m['efforts']}]
        # Manager tasks may reduce reasoning effort, never change their assigned model.
        # Enforce this here as well as at routing so older/explicit-effort callers stay safe.
        if cheaper and not task.meta.get('lock_model') and not task.meta.get('manager_failover'):
            choose = min if pace['cap'] == 'low' else max
            chosen_model = choose(cheaper, key=lambda m: family_tier(m['id']))['id']
            target = desired
        elif target and model:
            supported = {e['id'] for e in model['efforts']}
            target = next((e for e in reversed(LEVELS[:LEVELS.index(target) + 1]) if e in supported), None)
    if target:
        return {**pace, 'requested_effort': requested, 'effective_effort': target,
                'requested_model': mid, 'effective_model': chosen_model}
    return None
