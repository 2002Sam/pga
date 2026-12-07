import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from pga.agents import approvals, live, links
from pga.agents.base import AgentTask, AUTO, READ_ONLY


def wait_pending(lid):
    for _ in range(100):
        r = next(x for x in live.snapshot() if x['id'] == lid)
        if r.get('approval'):
            return r['approval']['id']
        time.sleep(.01)
    raise AssertionError('no pending approval')


def test_codex_waits_for_user_and_full_is_run_scoped():
    lid = live.start('cx', tags={'conversation': 'user:chat:a'})
    task = AgentTask(prompt='test', permissions=AUTO, timeout_s=5, meta={'live_id':lid,'conversation':'user:chat:a'})
    srv = links.CodexServer('cx', [], {})
    srv.approval_tasks['t'] = task
    msg = {'method':'item/fileChange/requestApproval','params':{'threadId':'t','reason':'write file'}}
    with ThreadPoolExecutor() as pool:
        f = pool.submit(srv._answer, msg)
        aid = wait_pending(lid)
        assert not f.done()
        with pytest.raises(KeyError): approvals.answer(aid,'other','full')
        approvals.answer(aid,'user','full')
        assert f.result(timeout=2) == {'decision':'accept'}
        assert srv._answer(msg) == {'decision':'accept'}
    task.permissions = READ_ONLY
    assert srv._answer(msg) == {'decision':'decline'}
    live.finish(lid, True)
    assert lid not in approvals._FULL_RUNS


def test_denial_and_stop_do_not_release_tool():
    lid = live.start('cx', tags={'conversation':'user:chat:b'})
    task = AgentTask(prompt='test', permissions=AUTO, timeout_s=3, meta={'live_id':lid,'conversation':'user:chat:b'})
    with ThreadPoolExecutor() as pool:
        f = pool.submit(approvals.request, task, {'tool':'Write'})
        aid = wait_pending(lid)
        approvals.answer(aid,'user','deny')
        assert f.result(timeout=2) is False
        with pytest.raises(KeyError): approvals.answer(aid,'user','allow')
    live.finish(lid, True)


def test_overlapping_requests_remain_visible_and_cannot_be_decided_twice():
    lid = live.start('cx', tags={'conversation': 'user:chat:worker'})
    task = AgentTask(prompt='test', permissions=AUTO, timeout_s=5, meta={'live_id': lid, 'conversation':'user:chat:worker'})
    try:
        with ThreadPoolExecutor() as pool:
            a = pool.submit(approvals.request, task, {'command': 'first'})
            first = wait_pending(lid)
            b = pool.submit(approvals.request, task, {'command': 'second'})
            approvals.answer(first, 'user', 'deny')
            assert not a.result(timeout=2)
            second = wait_pending(lid)
            assert second != first and not b.done()
            persisted = []
            with pytest.raises(KeyError):
                approvals.answer(first, 'user', 'full', persist=lambda: persisted.append(True))
            assert not persisted
            approvals.answer(second, 'user', 'allow')
            assert b.result(timeout=2)
    finally:
        live.finish(lid, True)


@pytest.mark.parametrize('method,key,decision,expected', [
    ('item/permissions/requestApproval', 'threadId', 'deny', {'permissions': {}, 'scope': 'turn'}),
    ('item/permissions/requestApproval', 'threadId', 'allow', {'permissions': {'network': {'enabled': True}}, 'scope': 'turn'}),
    ('execCommandApproval', 'conversationId', 'allow', {'decision': 'approved'}),
    ('applyPatchApproval', 'conversationId', 'deny', {'decision': 'abort'}),
])
def test_codex_approval_protocols_wait_on_the_same_worker(method, key, decision, expected):
    lid = live.start('cx', tags={'conversation': 'user:chat:worker'})
    task = AgentTask(prompt='test', workspace='/test/project', permissions=AUTO, timeout_s=4,
                     meta={'live_id': lid, 'conversation':'user:chat:worker'})
    srv = links.CodexServer('cx', [], {})
    srv.approval_tasks['t'] = task
    try:
        with ThreadPoolExecutor() as pool:
            f = pool.submit(srv._answer, {'method': method, 'params': {key: 't', 'permissions': {'network': {'enabled': True}}}})
            aid = wait_pending(lid)
            assert approvals.pending(aid, 'user')['details']['cwd'] == task.workspace
            approvals.answer(aid, 'user', decision)
            assert f.result(timeout=2) == expected
    finally:
        live.finish(lid, True)
