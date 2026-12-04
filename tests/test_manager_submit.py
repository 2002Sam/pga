"""The manager persists its map before handing tasks to server workers."""
from pga.api.app import create_app
from pga import manager_dispatch
import pytest


@pytest.mark.parametrize("model", [None, "gpt-6.2-astra", "gpt-6-luna"])
@pytest.mark.parametrize("selection", ["high", "auto"])
@pytest.mark.parametrize("grant", [None, False, True])
def test_submit_persists_tasks(rt, user, monkeypatch, model, selection, grant):
    if model:
        monkeypatch.setattr("pga.agents.options.options", lambda *args: {
            "models": [{"id": model, "efforts": [{"id": "high"}]}]})
    key = 'chat:pm-test'
    user.preferences = {**(user.preferences or {}), 'project_managers': {key: 'PGA'}}
    rt.session.commit()
    async def plan(*args, **kwargs):
        return {'planner': 'rules', 'tasks': [{'title': '实现', 'text': '实现功能', 'agent': 'codex', 'kind': 'code', 'needs_code': True, 'context': '', 'effort': 'low'}]}
    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    started = []
    class Worker:
        def __init__(self, target, args, **kwargs):
            self.request = args[0]
        def start(self):
            started.append(self.request)
    monkeypatch.setattr('pga.api.app.threading.Thread', Worker)
    app = create_app()
    submit = next(r.endpoint for r in app.routes if getattr(r, 'path', '').endswith('/chats/manager-submit'))
    result = submit(user.id, {'conversation': key, 'text': '实现功能', 'effort': selection, 'manager_model': model,
                              'manager_manual_model': model == 'gpt-6-luna',
                              **({} if grant is None else {'new_worker_full_access': grant})}, rt)
    assert result['ok'] and len(started) == 1
    request = started[0]
    assert request['access'] == ('read' if grant is False else 'full') and request['scope'] == 'PGA'
    assert user.preferences['agent_access']['keys'][request['conversation']]['access'] == request['access']
    assert request.get('model') == model
    expected = 'high' if selection == 'high' or model else 'low'
    assert request.get('effort', request.get('manager_effort')) == expected
    assert ('manager_effort' in request) == (selection == 'auto')
    assert request['category'] == 'code' and request['needs_code'] is True
    assert result['entry']['create_conversations'] is True
    assert result['entry']['effort'] == selection
    assert result['entry']['tasks'][0]['text'] == '实现功能'
    assert result['entry']['tasks'][0]['effort'] == expected
    from pga.db.models import AgentRun
    import uuid
    note = rt.session.get(AgentRun, uuid.UUID(result['entry']['run']))
    assert note.data['dispatch']['tasks'][0]['worker'] == request['conversation']
    assert note.data['dispatch']['tasks'][0]['key'] == result['defaults']['all']['key']
    assert note.data['dispatch']['tasks'][0]['text'] == '实现功能'
    assert note.data['dispatch']['create_conversations'] is True
    assert note.data['dispatch']['planner'] == result['entry']['planner'] == 'rules'
    assert note.data['manager_owner'] == manager_dispatch.dispatch_owner()
    assert note.data['manager_pending'] == [request['manager_task_id']]


def _agent_plan(monkeypatch):
    async def plan(*args, **kwargs):
        return {'planner': 'rules', 'tasks': [{'title': '实现', 'text': '实现功能', 'agent': 'codex', 'kind': 'code', 'context': '', 'effort': 'low'}]}
    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    started = []
    class Worker:
        def __init__(self, target, args, **kwargs): self.request = args[0]
        def start(self): started.append(self.request)
    monkeypatch.setattr('pga.api.app.threading.Thread', Worker)
    app = create_app()
    submit = next(r.endpoint for r in app.routes if getattr(r, 'path', '').endswith('/chats/manager-submit'))
    return submit, started


@pytest.mark.parametrize(('chosen', 'strength', 'expected'), [
    ('medium', 'medium', 'medium'), ('high', 'high', 'high'), ('high', 'auto', 'low'),
])
def test_manager_neon_variant_reaches_execution(rt, user, monkeypatch, chosen, strength, expected):
    from pga import project_context
    from pga.agents import pool
    from pga.agents.adapters import AntigravityLocal
    from pga.agents.base import AgentTask
    monkeypatch.setitem(pool.DEFAULT['agents'], 'antigravity', {'adapter': 'antigravity_local'})
    base = 'gemini-4-neon-'
    key = project_context.manager_key(user, 'PGA')
    monkeypatch.setattr('pga.agents.options.options', lambda *args: {
        'via': 'antigravity cli', 'models': [{'id': base + level, 'efforts': []} for level in ('low', 'medium', 'high')]})
    submit, workers = _agent_plan(monkeypatch)
    result = submit(user.id, {'conversation': key, 'text': '测试', 'effort': strength,
                              'manager_agent': 'antigravity', 'manager_model': base + chosen}, rt)
    request, = workers
    try:
        assert request['agent'] == 'antigravity' and not request['failover']
        assert request['effort'] == expected
        task, = result['entry']['tasks']
        assert task['model'] == request['model'] == base + expected
        assert task['effort'] == expected
        command = AntigravityLocal('antigravity', {}).command(AgentTask(prompt='测试', meta=request), 'agy')
        assert command[command.index('--model') + 1] == base + expected
        assert command[command.index('--effort') + 1] == expected
        assigned = user.preferences['chat_options'][request['conversation']]
        assert assigned == {'agent': 'antigravity', 'model': base + expected, 'effort': expected}
    finally:
        request['_execution_slot'][1]()


@pytest.mark.parametrize("selection", ["high", "auto"])
def test_orchestrator_neon_uses_its_own_effort(rt, user, monkeypatch, selection):
    from pga import project_context
    from pga.agents import pool
    from pga.agents.adapters import AntigravityLocal
    from pga.agents.base import AgentTask

    model = "gemini-pro-orchestrator-neon"
    monkeypatch.setitem(pool.DEFAULT["agents"], "antigravity", {"adapter": "antigravity_local"})
    monkeypatch.setattr("pga.agents.options.options", lambda *args: {
        "via": "antigravity cli", "models": [{"id": model, "efforts": []}]})
    submit, workers = _agent_plan(monkeypatch)
    result = submit(user.id, {"conversation": project_context.manager_key(user, "PGA"), "text": "测试",
                              "manager_agent": "antigravity", "manager_model": model, "effort": selection}, rt)
    request, = workers
    try:
        assert request["model"] == model
        assert "effort" not in request and "manager_effort" not in request
        assert result["entry"]["tasks"][0]["effort"] is None
        # An adapter default also must not leak onto the command line.
        cmd = AntigravityLocal("antigravity", {"effort": "high"}).command(AgentTask(prompt="test", meta=request), "agy")
        assert cmd[cmd.index("--model") + 1] == model and "--effort" not in cmd
    finally:
        request["_execution_slot"][1]()


def test_stale_explicit_model_is_rejected_without_dispatch(rt, user, monkeypatch):
    from fastapi import HTTPException
    from pga import project_context
    key = project_context.manager_key(user, 'PGA')
    submit, started = _agent_plan(monkeypatch)
    with pytest.raises(HTTPException) as error:
        submit(user.id, {'conversation': key, 'text': '继续查找',
                         'manager_agent': 'old-agent', 'manager_model': 'old-model'}, rt)
    assert error.value.status_code == 422 and not started


def test_submit_accepts_agent_with_native_default(rt, user, monkeypatch):
    key = 'chat:pm-agent-default'
    user.preferences = {**(user.preferences or {}), 'project_managers': {key: 'PGA'}}
    rt.session.commit()
    monkeypatch.setattr('pga.agents.options.options', lambda name, *args, **kwargs: {
        'models': [{'id': '', 'label': 'Hermes 默认模型', 'efforts': [{'id': 'high'}, {'id': 'low'}], 'images': False}],
        'default_model': None})
    submit, started = _agent_plan(monkeypatch)
    result = submit(user.id, {'conversation': key, 'text': '实现功能', 'effort': 'high', 'manager_agent': 'hermes'}, rt)
    assert result['ok'] and started[0]['agent'] == 'hermes'
    assert started[0]['effort'] == 'high' and 'model' not in started[0]


def test_submit_rejects_a_model_that_the_named_agent_does_not_offer(rt, user, monkeypatch):
    from fastapi import HTTPException
    key = 'chat:pm-agent-wrong'
    user.preferences = {**(user.preferences or {}), 'project_managers': {key: 'PGA'}}
    rt.session.commit()
    def fake_options(name, *args, **kwargs):
        return {'models': [{'id': 'opus', 'efforts': [{'id': 'high'}], 'images': True}]}
    monkeypatch.setattr('pga.agents.options.options', fake_options)
    submit, _ = _agent_plan(monkeypatch)
    with pytest.raises(HTTPException) as error:
        submit(user.id, {'conversation': key, 'text': '实现功能', 'effort': 'high',
                         'manager_agent': 'claude', 'manager_model': 'gpt-6.2-astra'}, rt)
    assert error.value.status_code == 422


@pytest.mark.parametrize(('prompt', 'planned_effort', 'selection', 'expected'), [
    ('修复运行失败的测试', 'medium', {'effort': 'auto'}, 'medium'),
    ('你好？', 'low', {}, 'low'),
    ('你好?', 'medium', {'effort': 'default'}, 'medium'),
])
def test_submit_can_publish_generated_conversations(rt, user, monkeypatch, prompt, planned_effort, selection, expected):
    key = 'chat:pm-publish'
    user.preferences = {**(user.preferences or {}), 'project_managers': {key: 'PGA'}}
    rt.session.commit()
    async def plan(*args, **kwargs):
        return {'tasks': [{'title': prompt, 'text': prompt, 'agent': 'codex', 'context': '', 'effort': planned_effort}]}
    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    started = []
    class Worker:
        def __init__(self, target, args, **kwargs): self.request = args[0]
        def start(self): started.append(self.request)
    monkeypatch.setattr('pga.api.app.threading.Thread', Worker)
    app = create_app()
    submit = next(r.endpoint for r in app.routes if getattr(r, 'path', '').endswith('/chats/manager-submit'))
    result = submit(user.id, {'conversation': key, 'text': prompt, 'create_conversations': True, **selection}, rt)
    assert result['ok'] and len(started) == 1
    task = result['entry']['tasks'][0]
    assert task['create_conversations'] is True
    assert task['text'] == prompt
    assert result['entry']['effort'] == 'auto'
    key = 'manager_effort'
    assert started[0][key] == task['effort'] == expected
    started[0]['_execution_slot'][1]()


def test_worker_startup_error_is_a_durable_failed_reply(rt, user, monkeypatch, session_factory):
    from pga import project_context
    key = 'chat:pm-worker-fail'
    user.preferences = {**(user.preferences or {}), 'project_managers':{key:'PGA'}}
    async def plan(*args, **kwargs):
        return {'tasks':[{'title':'测试启动失败','text':'测试启动失败','agent':'codex','context':''}]}
    monkeypatch.setattr(manager_dispatch,'plan',plan)
    workers=[]
    class Worker:
        def __init__(self,target,args,**kwargs): self.target,self.args=target,args
        def start(self): workers.append(self)
    monkeypatch.setattr('pga.api.app.threading.Thread',Worker)
    def unavailable_runtime(session):
        raise RuntimeError('模拟执行服务不可用')
    app=create_app(session_factory=session_factory,runtime_factory=unavailable_runtime)
    submit=next(r.endpoint for r in app.routes if getattr(r,'path','').endswith('/chats/manager-submit'))
    result=submit(user.id,{'conversation':key,'text':'测试启动失败'},rt)
    workers[0].target(*workers[0].args)
    rows=project_context.activity(rt,user,'PGA')
    row=next(r for r in rows if r['key']==result['entry']['tasks'][0]['key'])
    assert row['status']=='FAILED' and '模拟执行服务不可用' in row['error']


def test_all_manager_tasks_share_a_feed_and_keep_related_context(rt, user, monkeypatch, tmp_path):
    from pga import memos
    monkeypatch.setattr(memos, "MEMO_DIR", tmp_path)
    image = {"name":"图", "data":"data:image/png;base64,YQ==", "paragraph":1}
    from pga import project_context, projectsort
    manager = project_context.manager_key(user, 'PGA')
    projectsort.assign(user, 'chat:related', 'PGA', create=True)
    projectsort.assign(user, 'chat:foreign', 'Other', create=True)
    rt.session.commit()
    planned = [{'title':'解释概念','text':'解释这个概念','kind':'serious','destination':'qa','context':''},
               {'title':'修复代码','text':'修复代码','kind':'code','destination':'execute','context':''},
               {'title':'继续修复','text':'继续修复','kind':'code','context':'chat:related'},
               {'title':'越界上下文','text':'解释概念','kind':'quick','context':'chat:foreign'}]
    async def plan(*args, **kwargs): return {'tasks':[{**t, 'agent':'codex'} for t in planned]}
    monkeypatch.setattr(manager_dispatch,'plan',plan)
    started=[]
    class Worker:
        def __init__(self,target,args,**kwargs): self.request=args[0]
        def start(self): started.append(self.request)
    monkeypatch.setattr('pga.api.app.threading.Thread',Worker)
    app=create_app()
    submit=next(r.endpoint for r in app.routes if getattr(r,'path','').endswith('/chats/manager-submit'))
    first=submit(user.id,{'conversation':manager,'text':'测试混合派发\n\n配图','images':[image],'files':[{'name':'文件'}],'effort':'high','workspace_folder':''},rt)
    second=submit(user.id,{'conversation':manager,'text':'再次派发'},rt)
    keys=[t['key'] for t in first['entry']['tasks']]
    assert keys==[t['key'] for t in second['entry']['tasks']]
    assert keys[0]==first['defaults']['all']['key']==keys[3]
    assert keys[1]==first['defaults']['all']['key']
    assert keys == [first['defaults']['all']['key']] * 4
    assert set(first['defaults']) == {'all'}
    assert first['output']==''
    assert len({r['manager_task_id'] for r in started})==8
    assert [r.get('history_from') for r in started] == [None, None, 'chat:related', None] * 2
    assert started[0]['images']==[image] and started[0]['files']==[{'name':'文件'}]
    from pga.db.models import AgentRun
    import uuid
    note=rt.session.get(AgentRun,uuid.UUID(first['entry']['run']))
    picture, = note.data["manager_pictures"]
    assert picture["paragraph"] == 1
    assert memos.image_path(user.id, picture["url"].rsplit("/", 1)[-1]).read_bytes() == b"a"
    assert note.data['dispatch']['tasks'][0]['task_id']==started[0]['manager_task_id']
    assert user.preferences['chat_titles'][keys[0]]=='对话总集'
    assert project_context.scope_of(user,keys[0])=='PGA'
    other=project_context.manager_defaults(user,'Other')
    assert other['all']['key']!=keys[0]
    # No worker/model runs in this test; release all reserved slots.
    for r in started: r['_execution_slot'][1]()


def test_related_worker_keeps_its_selected_folder(rt, user, monkeypatch, tmp_path):
    from pga import project_context, qa_pool

    manager = project_context.manager_key(user, 'PGA')
    feed = project_context.manager_defaults(user, 'PGA')['all']['key']
    worker = qa_pool.worker_prefix(feed) + 'a' * 32
    user.preferences = {**user.preferences, 'agent_access': {'keys': {
        feed: {'access': 'full', 'folder': '', 'mcp': False},
        worker: {'access': 'auto', 'folder': str(tmp_path), 'mcp': False},
    }}}
    rt.session.commit()
    async def plan(*args, **kwargs):
        return {'workspace': {'folder': str(tmp_path / 'other')},
                'tasks': [{'text': '继续修复', 'agent': 'codex', 'context': worker, 'kind': 'code'}]}
    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    requests = []
    class Worker:
        def __init__(self, target, args, **kwargs): self.request = args[0]
        def start(self): requests.append(self.request)
    monkeypatch.setattr('pga.api.app.threading.Thread', Worker)
    app = create_app()
    submit = next(r.endpoint for r in app.routes if getattr(r, 'path', '').endswith('/chats/manager-submit'))
    submit(user.id, {'conversation': manager, 'text': '继续修复'}, rt)
    try:
        assert requests[0]['conversation'] == worker
        assert requests[0]['folder'] == str(tmp_path)
        assert user.preferences['agent_access']['keys'][feed]['folder'] == ''
    finally:
        for request in requests: request['_execution_slot'][1]()


def test_execution_slots_are_fifo_per_user_and_conversation():
    p1, done1=manager_dispatch.execution_slot('user','target')
    p2, done2=manager_dispatch.execution_slot('user','target')
    p3, done3=manager_dispatch.execution_slot('user','other')
    assert p1 is None and p3 is None and not p2.is_set()
    done1(); assert p2.is_set()
    done2(); done3()
    p4, done4=manager_dispatch.execution_slot('user','target')
    assert p4 is None
    done4()


def test_default_conversations_survive_category_rename_and_are_not_one_off(rt, user):
    from pga import project_context, projectsort, recycle
    original=project_context.manager_defaults(user,'PGA')
    # The same manager identity follows a category rename.
    prefs=user.preferences
    state=projectsort.state(user)
    state['list']=[*state['list'],'Renamed']
    projectsort.save(user,state)
    user.preferences={**user.preferences,'project_managers':{k:'Renamed' if v=='PGA' else v for k,v in prefs['project_managers'].items()}}
    renamed=project_context.manager_defaults(user,'Renamed')
    assert renamed==original
    assert all(project_context.scope_of(user,x['key'])=='Renamed' for x in renamed.values())
    assert recycle.plan(rt,user)==[]


def test_unavailable_agent_creates_no_assignment(rt, user, monkeypatch):
    import pytest
    from fastapi import HTTPException
    from sqlalchemy import func, select
    from pga import project_context
    from pga.db.models import AgentRun

    key = project_context.manager_key(user, 'PGA')
    async def no_agent(*args, **kwargs):
        return {'tasks': [{'agent': None, 'why': '没有可用的 agent'}]}
    monkeypatch.setattr(manager_dispatch, 'plan', no_agent)
    submit = next(r.endpoint for r in create_app().routes if getattr(r, 'name', None) == 'manager_submit')
    with pytest.raises(HTTPException) as error:
        submit(user.id, {'conversation': key, 'text': '实现功能'}, rt)
    assert error.value.status_code == 503
    assert rt.session.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.user_id == user.id)) == 0


def test_followup_reuses_worker_across_change_of_intent(rt, user, monkeypatch):
    from pga import project_context, qa_pool
    key = 'chat:pm-switch'
    user.preferences = {**(user.preferences or {}), 'project_managers': {key:'PGA'}}
    defaults = project_context.manager_defaults(user, 'PGA')
    original = qa_pool.worker_prefix(defaults['all']['key']) + 'a' * 32
    rt.session.commit()
    async def plan(*args, **kwargs):
        return {'tasks':[dict(title='解释', text='解释刚才的修改', agent='antigravity', kind='quick',
                             needs_code=False, context=original, destination='qa', effort='low')]}
    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    started = []
    class Worker:
        def __init__(self, target, args, **kwargs): self.request = args[0]
        def start(self): started.append(self.request)
    monkeypatch.setattr('pga.api.app.threading.Thread', Worker)
    submit = next(r.endpoint for r in create_app().routes if getattr(r, 'path', '').endswith('/chats/manager-submit'))
    result = submit(user.id, {'conversation':key, 'text':'解释刚才的修改', 'source_feed':defaults['all']['key']}, rt)
    task, = result['entry']['tasks']
    assert task['key'] == defaults['all']['key']
    assert 'history_from' not in started[0]
    assert started[0]['conversation'] == original
    started[0]['_execution_slot'][1]()


@pytest.mark.parametrize("level", ["read", "auto", "full"])
def test_daily_manager_reuses_legacy_project_conversation_and_forwards_its_own_grant(rt, user, monkeypatch, tmp_path, level):
    from pga import project_context, projectsort
    from pga.db.models import Project

    manager = project_context.manager_key(user, '日常对话')
    old = 'chat:legacy'
    projectsort.assign(user, old, '日常对话', create=True)
    rt.session.add(Project(user_id=user.id, name='PGA', path=str(tmp_path)))
    user.preferences = {**user.preferences, 'chat_titles': {old: 'PGA 对话界面、备忘、归档与分支树开发'},
                        'agent_access': {'keys': {manager: {'access': level, 'mcp': True, 'folder': ''},
                                                  old: {'access': 'full', 'mcp': False, 'folder': ''}}}}
    rt.session.commit()
    text = '现在点击这里的加号创建不了新的分类，尝试修正一下'
    submit, started = _agent_plan(monkeypatch)

    async def plan(*args, **kwargs):
        return {'tasks': [{'agent': 'codex', 'kind': 'code', 'text': text, 'context': old},
                          {'agent': 'codex', 'kind': 'code', 'text': '整理PGA代码', 'context': '', 'destination': 'execute'}]}
    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    submit(user.id, {'conversation': manager, 'text': text + '\n\n整理PGA代码'}, rt)
    try:
        assert [r['folder'] for r in started] == [str(tmp_path)] * 2
        assert [r['access'] for r in started] == [level] * 2
        assert all(r['mcp'] for r in started)
        assert started[0]['history_from'] == old and 'history_from' not in started[1]
        feed = project_context.manager_feeds(manager)['all']['key']
        assert not user.preferences['agent_access']['keys'].get(feed, {}).get('folder')
    finally:
        for request in started: request['_execution_slot'][1]()


def test_unbound_screenshot_fix_requires_one_folder_choice_before_storing_or_dispatching(rt, user, monkeypatch, tmp_path):
    from fastapi import HTTPException
    from sqlalchemy import func, select
    from pga import project_context
    from pga.db.models import AgentRun, Project

    manager = project_context.manager_key(user, '日常对话')
    rt.session.add(Project(user_id=user.id, name='PGA', path=str(tmp_path)))
    rt.session.commit()
    submit, started = _agent_plan(monkeypatch)
    body = {'conversation': manager, 'text': '修一下这个按钮', 'images': [{'data': 'data:image/png;base64,YQ=='}]}
    with pytest.raises(HTTPException) as caught:
        submit(user.id, body, rt)
    assert caught.value.status_code == 409 and caught.value.detail['code'] == 'manager_workspace_required'
    assert any(p['path'] == str(tmp_path) for p in caught.value.detail['projects'])
    assert not started and not rt.session.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.user_id == user.id))
    rt.session.rollback()
    result = submit(user.id, {**body, 'workspace_folder': str(tmp_path)}, rt)
    try:
        assert started[0]['folder'] == str(tmp_path) and len(result['manager_pictures']) == 1
    finally:
        started[0]['_execution_slot'][1]()
        from pga import memos
        memos.image_path(user.id, result['manager_pictures'][0]['url'].rsplit('/', 1)[-1]).unlink(missing_ok=True)


def test_recovery_settles_only_missing_results_of_a_dead_api_owner(rt, user, session):
    from sqlalchemy import select
    from pga.db.models import AgentRun
    from pga.db.types import utcnow
    tasks = [dict(task_id=k, worker="chat:shared", text=k, agent="codex") for k in ("done", "lost", "cleared")]
    note = AgentRun(user_id=user.id, workflow="ask", pattern="single", step="note", agent="you",
                    adapter="note", status="SUCCEEDED", started_at=utcnow(), data={
                        "dispatch": {"tasks": tasks}, "manager_owner": manager_dispatch.dispatch_owner(),
                        "manager_pending": [t["task_id"] for t in tasks]})
    done = AgentRun(user_id=user.id, workflow="ask", pattern="single", step="workflow", agent="codex",
                    adapter="pool", status="SUCCEEDED", data={"manager_task_id": "done"})
    session.add_all([note, done])
    session.flush()
    manager_dispatch.finish_dispatch_task(session, note.id, "cleared")
    manager_dispatch.recover_manager_tasks(session)
    assert note.data["manager_pending"] == ["done", "lost"]
    # A replacement process can get the same PID after a machine restart.
    note.data = {**note.data, "manager_owner": note.data["manager_owner"].rsplit(":", 1)[0] + ":old"}
    manager_dispatch.recover_manager_tasks(session)
    manager_dispatch.recover_manager_tasks(session)
    results = list(session.scalars(select(AgentRun).where(AgentRun.user_id == user.id, AgentRun.step == "workflow")))
    assert sorted((r.data["manager_task_id"], r.status) for r in results) == [("done", "SUCCEEDED"), ("lost", "INTERRUPTED")]
    assert next(r for r in results if r.status == "INTERRUPTED").data["conversation"] == "chat:shared"
    assert "manager_pending" not in note.data and "manager_owner" not in note.data


@pytest.mark.parametrize(("agent", "model", "levels", "selection"), [
    ("codex", "gpt-6.2-astra", ["low", "medium", "high", "ultra"], "ultra"),
    ("claude", "sonnet", ["low", "medium", "high", "max"], "max"),
    ("deepseek", "deepseek-flash", ["none", "low", "high", "max"], "none"),
    ("dsh", "deepseek-v4-flash", ["off", "low", "high", "max"], "off"),
    ("workbuddy", "kimi-k2.5", ["medium"], "medium"),
    ("gemini", "gemini-3.5-flash", [], "auto"),
])
def test_explicit_provider_model_and_strength_survive_manager_dispatch(rt, user, monkeypatch, agent, model, levels, selection):
    from pga.project_context import manager_key
    from pga.agents import pool
    if agent == "dsh":
        monkeypatch.setitem(pool.DEFAULT["agents"], agent, {"adapter": "dsh_acp"})
    key = manager_key(user, "PGA")
    monkeypatch.setattr("pga.agents.options.options", lambda *args: {
        "models": [{"id": model, "efforts": [{"id": level} for level in levels]}]})
    submit, workers = _agent_plan(monkeypatch)
    submit(user.id, {"conversation": key, "text": "测试", "manager_agent": agent, "manager_model": model, "effort": selection}, rt)
    request, = workers
    try:
        assert (request["agent"], request["model"]) == (agent, model)
        assert request.get("effort") == (None if selection == "auto" else selection)
        assert request["manager_manual_model"] and not request["failover"]
    finally:
        request["_execution_slot"][1]()


def test_antigravity_variant_resolves_sibling_effort_and_rejects_missing_effort(rt, user, monkeypatch):
    from fastapi import HTTPException
    from pga.project_context import manager_key
    from pga.agents import pool

    monkeypatch.setitem(pool.DEFAULT["agents"], "antigravity", {"adapter": "antigravity_local"})
    key = manager_key(user, "PGA")
    monkeypatch.setattr("pga.agents.options.options", lambda *args: {
        "via": "antigravity cli",
        "models": [
            {"id": "gemini-4-neon-high", "efforts": [], "images": True},
            {"id": "gemini-4-neon-medium", "efforts": [], "images": True},
            {"id": "gemini-4-neon-low", "efforts": [], "images": True},
        ],
    })
    submit, workers = _agent_plan(monkeypatch)
    submit(user.id, {"conversation": key, "text": "测试", "manager_agent": "antigravity",
                     "manager_model": "gemini-4-neon-high", "effort": "medium"}, rt)
    request, = workers
    try:
        assert (request["agent"], request["model"], request["effort"]) == ("antigravity", "gemini-4-neon-medium", "medium")
    finally:
        request["_execution_slot"][1]()
    with pytest.raises(HTTPException) as caught:
        submit(user.id, {"conversation": key, "text": "测试", "manager_agent": "antigravity",
                         "manager_model": "gemini-4-neon-high", "effort": "max"}, rt)
    assert caught.value.status_code == 422 and "思考强度" in str(caught.value.detail)


def test_new_workers_share_category_directory(rt, user, monkeypatch, tmp_path):
    from pathlib import Path
    from pga import project_context
    from pga.db.models import Project

    manager = project_context.manager_key(user, '论文思考')
    rt.session.add(Project(user_id=user.id, name='论文思考', path=str(tmp_path)))
    rt.session.commit()
    submit, started = _agent_plan(monkeypatch)

    async def plan(*args, **kwargs):
        return {'tasks': [{'agent': 'codex', 'kind': 'office', 'text': text} for text in ('初稿', '提纲')]}

    monkeypatch.setattr(manager_dispatch, 'plan', plan)
    submit(user.id, {'conversation': manager, 'text': '写初稿和提纲'}, rt)
    try:
        folders = [Path(request['folder']) for request in started]
        assert folders == [tmp_path, tmp_path]
        saved = user.preferences['agent_access']['keys']
        assert all(saved[r['conversation']]['folder'] == r['folder'] for r in started)
    finally:
        for request in started:
            request['_execution_slot'][1]()
