"""Exercise dispatch and transcript isolation with real worker threads and a gated agent."""
import threading

import pytest
from sqlalchemy.orm import sessionmaker

from pga import manager_dispatch, project_context
from pga.agents.routing import AgentRouter
from pga.api.app import create_app
from pga.db.models import AgentRun, User
from pga.db.types import utcnow
from pga.permissions import create_default_policy
from pga.runtime import Runtime


@pytest.mark.parametrize("kind", ["qa", "execute", "all"])
def test_parallel_questions_contextual_followup_and_public_feed(engine, policy, provider, backend, monkeypatch, kind, tmp_path):
    sessions = sessionmaker(engine, expire_on_commit=False)
    runtime = lambda s: Runtime(s, policy=policy, provider=provider, translation_backend=backend)
    app = create_app(session_factory=sessions, runtime_factory=runtime)
    endpoint = lambda name: next(r.endpoint for r in app.routes if getattr(r, 'name', None) == name)
    first, other, follow = '解释缓存命中率', '月球是什么颜色', '继续解释刚才的缓存命中率'
    entered = {q: threading.Event() for q in (first, other, follow)}
    unblock = threading.Event()
    received = {}
    routes = {}
    workspaces = {}
    async def offline(*args):
        raise TimeoutError()
    monkeypatch.setattr(manager_dispatch, '_request_plan', offline)
    monkeypatch.setattr(manager_dispatch, '_ranks', lambda *args: ({k: [{'agent': 'fake', 'score': 1, 'usable': True, 'tools': True}]
                                                          for k in manager_dispatch.KINDS}, {}, {}))
    def answer(router, user, text, **kw):
        received[text] = (kw['conversation'], [h['text'] for h in kw['history']], kw['tail'])
        routes[text] = (kw['agent'], kw['failover'])
        workspaces[text] = (kw['access'], kw['folder'])
        entered[text].set()
        if text == first:
            assert unblock.wait(15)
        row = AgentRun(user_id=user.id, workflow='ask', pattern='single', step='workflow',
                       agent='answer-agent', adapter='pool', status='SUCCEEDED', prompt=text, output='答' + text,
                       data={'conversation': kw['conversation'], 'manager_task_id': kw['manager_task_id']},
                       started_at=utcnow(), finished_at=utcnow())
        router.rt.session.add(row)
        router.rt.session.flush()
        return {'ok': True, 'run_id': str(row.id)}
    monkeypatch.setattr(AgentRouter, 'ask', answer)

    with sessions() as session:
        rt = runtime(session)
        permission = create_default_policy(session, policy)
        u = User(permission_policy_id=permission.id, preferences={})
        session.add(u)
        manager = project_context.manager_key(u, 'PGA')
        session.commit()
        def submit(text, **fields):
            result = endpoint('manager_submit')(u.id, {'conversation':manager, 'text':text, **fields}, rt)
            return result['entry']['tasks'][0]
        def wait_for_thread(key):
            previous, release = manager_dispatch.execution_slot(u.id, key)
            try:
                assert previous is None or previous.wait(10)
            finally:
                release()
        try:
            feed_key = project_context.manager_defaults(u, 'PGA')['all']['key'].removesuffix('all') + kind
            def submit_feed(text):
                return endpoint('agents_ask')(u.id, {'conversation': feed_key, 'text': text}, rt)['entry']['tasks'][0]
            a = submit_feed(first)
            assert a['key'] == project_context.manager_defaults(u, 'PGA')['all']['key']
            assert entered[first].wait(5)
            b = submit_feed(other)
            assert entered[other].wait(5)
            c = submit(follow)
            assert a['worker'] != b['worker'] and c['worker'] == a['worker']
            assert not entered[follow].is_set()
            unblock.set()
            wait_for_thread(a['worker'])
            wait_for_thread(b['worker'])
            assert received[first][1] == received[other][1] == []
            assert received[follow][1] == [first, '答' + first]
            assert other not in received[follow][2]
            assert a['key'] == b['key'] == c['key']
            feed = endpoint('chats_one')(u.id, a['key'], rt)
            assert feed['qa_count'] == 3
            assert {t['text'] for t in feed['turns'] if t['role'] == 'agent'} == {'答' + q for q in entered}
            assert {r['key'] for r in project_context.activity(rt, u, 'PGA')} == {a['key']}
            assert a['worker'] not in project_context.members(u, 'PGA')
            # A selected answer overrides an ambiguous request from the feed composer.
            run = next(t['run'] for t in feed['turns'] if t['text'] == other)
            reply = '再举个例子'
            entered[reply] = threading.Event()
            result = endpoint('agents_ask')(u.id, {'conversation':a['key'], 'reply_to':run, 'text':reply,
                                                   'history':[{'role':'user','text':first}]}, rt)
            assert result['entry']['tasks'][0]['worker'] == b['worker']
            wait_for_thread(b['worker'])
            assert received[reply][1] == [other, '答' + other]
            assert routes[reply] == ('answer-agent', False)
            # Changing intent or referencing a second topic still appends one turn.
            compound = '修改缓存的代码。另解释一下为什么海水是咸的？'
            entered[compound] = threading.Event()
            run = next(t['run'] for t in feed['turns'] if t['text'] == first)
            result = endpoint('agents_ask')(u.id, {'conversation':a['key'], 'reply_to':run,
                                                   'text':compound}, rt)
            task, = result['entry']['tasks']
            assert (task['worker'], task['destination']) == (a['worker'], 'all')
            wait_for_thread(task['worker'])
            assert received[compound][:2] == (a['worker'], [first, '答' + first, follow, '答' + follow])
            assert routes[compound] == ('answer-agent', False)
            # A regenerated answer on an old feed uses the root's worker and the displayed version's agent.
            from pga import qa_pool
            from tests.test_chats import _run
            root = _run(u, '旧问题', '初版', utcnow(), feed_key)
            session.add(root)
            session.flush()
            alt = _run(u, root.prompt, '改写后的回答', utcnow(), feed_key, agent='other-agent')
            alt.data = {**alt.data, 'regen_of': str(root.id)}
            session.add(alt)
            worker = qa_pool.turn_thread(feed_key, root.id)
            endpoint('access_put')(u.id, {'key': worker, 'access':'read', 'folder':str(tmp_path)}, rt)
            session.commit()
            text = '解释一下这句话'
            entered[text] = threading.Event()
            result = endpoint('agents_ask')(u.id, {'conversation': feed_key, 'reply_to': str(alt.id), 'text':text}, rt)
            task, = result['entry']['tasks']
            assert (task['worker'], task['destination']) == (worker, 'all')
            wait_for_thread(worker)
            assert received[text][:2] == (worker, [root.prompt, '改写后的回答'])
            assert routes[text] == ('other-agent', False)
            assert workspaces[text] == ('read', str(tmp_path))
        finally:
            unblock.set()
            session.delete(u)
            session.flush()
            session.delete(permission)
            session.commit()


def test_legacy_execution_turn_opens_its_isolated_worker_and_keeps_followups(rt, user):
    from datetime import timedelta
    from pga import chats, qa_pool
    from tests.test_chats import _run

    feed = project_context.manager_defaults(user, 'PGA')['all']['key'].removesuffix('all') + 'execute'
    now = utcnow()
    first = _run(user, 'original', 'one', now, feed)
    other = _run(user, 'unrelated', 'two', now, feed)
    rt.session.add_all([first, other])
    rt.session.flush()
    key = qa_pool.turn_thread(feed, first.id)
    follow = _run(user, 'followup', 'three', now + timedelta(seconds=1), key)
    rt.session.add(follow)
    rt.session.flush()
    app = create_app()
    read = next(r.endpoint for r in app.routes if getattr(r, 'name', None) == 'chats_one')
    unified = qa_pool.public_key(feed)
    old_qa = _run(user, 'legacy qa', 'answer', now, feed.removesuffix('execute') + 'qa')
    rt.session.add(old_qa)
    rt.session.flush()
    rows = read(user.id, unified, rt)['turns']
    assert {t['text'] for t in rows if t['role'] == 'user'} == {'original', 'unrelated', 'followup', 'legacy qa'}
    activity = {r['id']: r for r in project_context.activity(rt, user, 'PGA')}
    assert activity[str(first.id)]['worker'] == key
    assert activity[str(first.id)]['key'] == unified
    assert [t['text'] for t in rows if t['thread'] == key] == ['original', 'one', 'followup', 'three']
    assert [t['text'] for t in read(user.id, key, rt)['turns']] == ['original', 'one', 'followup', 'three']
    assert [t['text'] for t in chats.history(rt, user, key, first.id)] == ['original', 'one']
    assert not chats.branch_of(user, key)

    chats.set_branch(user, 'chat:previous-continuation', key, str(first.id))
    legacy_child, = read(user.id, feed, rt)['children']
    assert legacy_child['key'] == 'chat:previous-continuation'
    assert legacy_child['upto'] == str(first.id)


def test_feed_direct_input_matches_manager_submit_for_manual_model_and_fast_tier(rt, user, monkeypatch):
    from pga.agents import pool as ap

    feed = project_context.manager_defaults(user, 'PGA')['all']['key']
    rt.session.commit()
    def fake_pool_init(self, _rt):
        self.adapters = {'claude': object(), 'deepseek': object()}
        self.cfg = {'agents': {'claude': {}, 'deepseek': {}}, 'routing': {}}
    monkeypatch.setattr(ap.AgentPool, '__init__', fake_pool_init)
    monkeypatch.setattr('pga.agents.options.options', lambda name, *a, **k: {
        'models': [{'id': 'opus', 'label': 'Claude Opus', 'efforts': [{'id': 'high'}], 'images': True}],
        'default_model': 'opus',
    })
    monkeypatch.setattr(AgentRouter, 'fast_candidates', lambda self, *a, **k: [
        {'agent': 'deepseek', 'model': 'deepseek-chat', 'effort': ''},
    ])

    async def plan(*args, **kwargs):
        return {'tasks': [{'title': '手动模型任务', 'text': args[0], 'agent': 'codex', 'context': '', 'kind': 'serious'}]}

    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    started = []

    class Worker:
        def __init__(self, target, args, **kwargs):
            self.request = args[0]

        def start(self):
            started.append(self.request)

    monkeypatch.setattr('pga.api.app.threading.Thread', Worker)
    app = create_app()
    ask = next(r.endpoint for r in app.routes if getattr(r, 'name', None) == 'agents_ask')

    manual = ask(user.id, {
        'conversation': feed,
        'text': '用 Opus 分析一下',
        'effort': 'high',
        'manager_manual_model': True,
        'manager_agent': 'claude',
        'manager_model': 'opus',
    }, rt)
    fast = ask(user.id, {
        'conversation': feed,
        'text': '快速回答',
        'effort': 'fast',
        'manager_manual_model': True,
        'manager_agent': 'claude',
        'manager_model': 'opus',
    }, rt)
    try:
        assert manual['ok'] and fast['ok'] and len(started) == 2
        assert started[0]['agent'] == 'claude'
        assert started[0]['model'] == 'opus'
        assert started[0]['effort'] == 'high'
        assert started[0]['manager_manual_model'] is True
        assert started[1]['agent'] == 'deepseek'
        assert started[1]['effort'] == 'fast'
        assert fast['entry']['planner'] == 'fast'
    finally:
        for req in started:
            req['_execution_slot'][1]()
