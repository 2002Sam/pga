"""Pending native tool approvals, scoped to an active conversation and live run."""
import threading
import time
import uuid
from pga.agents import live

_LOCK = threading.RLock()
_PENDING = {}
_FULL_RUNS = set()


def _publish(lid):
    # The live row exposes the oldest unanswered operation for this run.
    # Keep publishing under the pending lock so overlapping RPCs cannot hide one another.
    row = next((r for r in _PENDING.values() if r['live_id'] == lid and r['decision'] is None), None)
    live.set_extra(lid, 'approval', {k: row[k] for k in ('id', 'conversation', 'details')} if row else None)


def request(task, details):
    lid, conv = task.meta.get('live_id'), task.meta.get('conversation', '')
    if not lid or ':' not in conv:
        return False
    with _LOCK:
        if lid in _FULL_RUNS:
            return True
        aid = uuid.uuid4().hex
        row = {'id': aid, 'conversation': conv, 'live_id': lid, 'details': details,
               'event': threading.Event(), 'decision': None, 'deadline': time.monotonic() + min(task.timeout_s, 600)}
        _PENDING[aid] = row
        _publish(lid)
    try:
        while not row['event'].wait(.25):
            if live.stopped(lid) or time.monotonic() >= row['deadline']:
                return False
        return row['decision'] in ('allow', 'full')
    finally:
        with _LOCK:
            _PENDING.pop(aid, None)
            _publish(lid)


def pending(aid, uid):
    with _LOCK:
        row = _PENDING.get(aid)
        if (not row or row['decision'] is not None or not row['conversation'].startswith(str(uid) + ':')
                or time.monotonic() >= row['deadline'] or live.stopped(row['live_id'])):
            raise KeyError(aid)
        return {k: row[k] for k in ('id', 'conversation', 'live_id', 'details')}


def answer(aid, uid, decision, *, persist=None):
    if decision not in ('allow', 'deny', 'full'):
        raise ValueError('invalid approval decision')
    with _LOCK:
        pending(aid, uid)
        row = _PENDING[aid]
        if decision == 'full':
            if persist is not None:
                persist()
            _FULL_RUNS.add(row['live_id'])
        for other in _PENDING.values():
            if other is row or (decision == 'full' and other['live_id'] == row['live_id'] and other['decision'] is None):
                other['decision'] = decision
                other['event'].set()
        _publish(row['live_id'])


def finish(lid):
    with _LOCK:
        _FULL_RUNS.discard(lid)
        for row in _PENDING.values():
            if row['live_id'] == lid and row['decision'] is None:
                row['decision'] = 'deny'
                row['event'].set()
        if _PENDING:
            _publish(lid)
