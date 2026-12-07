import asyncio
import json
import time
import httpx
from pga import manager_dispatch as m


def test_manager_requests_configured_planner(monkeypatch):
    monkeypatch.setattr('pga.llm.catalog.load', lambda: {'providers': {'openai': {'tiers': {1: 'planner-current'}}}})
    def reply(request):
        assert str(request.url) == 'https://api.openai.com/v1/chat/completions'
        assert request.headers['Authorization'] == 'Bearer test-planner'
        payload = json.loads(request.content)
        assert payload['model'] == 'planner-current'
        assert payload['reasoning_effort'] == 'low'
        assert 'temperature' not in payload
        answer = {'tasks': [{'parts': [1], 'kind': 'quick'}]}
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(answer)}}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(reply), **kw))
    monkeypatch.setenv('OPENAI_API_KEY', 'test-planner')
    plan = asyncio.run(m.plan('解释彩虹。'))
    assert plan['planner'] == 'planner-current' and not plan['fallback']
    assert plan['tasks'][0]['text'] == '解释彩虹。'


def test_explicit_reply_is_one_turn_in_the_selected_conversation(monkeypatch):
    def unexpected(*args):
        raise AssertionError("Explicit replies do not need planning or candidate ranking")

    monkeypatch.setattr(m, '_request_plan', unexpected)
    monkeypatch.setattr(m, 'routing_candidates', unexpected)
    target = {'key': 'chat:older-worker', 'agent': 'codex'}
    text = '接着「讨论 4」中的方案说。然后修改文件。'
    plan = asyncio.run(m.plan(text, rt=object(), user=object(), project='PGA', reply_target=target))
    task, = plan['tasks']
    assert plan['planner'] == 'reply'
    assert (task['context'], task['destination'], task['agent'], task['text']) == ('chat:older-worker', 'execute', 'codex', text)


def test_plan_maps_numbered_pieces_and_rejects_self_assignment(monkeypatch):
    async def good(*args):
        return '{"tasks":[{"title":"修复","parts":[1],"kind":"code"},{"title":"调研","parts":[2],"kind":"serious","note":"列出来源"}]}'
    monkeypatch.setattr(m, '_request_plan', good)
    r = asyncio.run(m.plan('修复界面。调研框架。'))
    assert r['planner'] == 'semantic'
    assert [t['text'] for t in r['tasks']] == ['修复界面。', '调研框架。\n要求：列出来源']
    assert [t['kind'] for t in r['tasks']] == ['code', 'serious']

    async def bad(*args):
        return '{"tasks":[{"text":"测试","context":"manager"}]}'
    monkeypatch.setattr(m, '_request_plan', bad)
    r = asyncio.run(m.plan('测试'))
    assert r['fallback'] and r['tasks'][0]['text'] == '测试'


def test_pieces_no_task_took_are_kept_and_unknown_context_is_dropped(monkeypatch):
    async def partial(*args):
        return '{"tasks":[{"title":"一","parts":[1],"context":"chat:made-up"}]}'
    monkeypatch.setattr(m, '_request_plan', partial)
    t = asyncio.run(m.plan('第一件事。第二件事。'))['tasks'][0]
    assert '第二件事' in t['text'] and t['context'] == ''


def test_deadline_cancels_model_and_preserves_entire_request(monkeypatch):
    cancelled = []
    async def slow(*args):
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.append(True)
    monkeypatch.setattr(m, '_request_plan', slow)
    monkeypatch.setattr(m, 'BUDGET', .03)
    start = time.monotonic()
    r = asyncio.run(m.plan('修复功能，同时保持旧行为'))
    assert time.monotonic() - start < .5
    assert r['fallback'] and r['tasks'][0]['text'] == '修复功能，同时保持旧行为'
    assert cancelled


def test_a_group_becomes_one_job_in_order_with_its_hardest_kind():
    jobs = m.jobs_of([{'title': '写脚本', 'text': 'A', 'kind': 'code', 'context': '', 'group': 'g'},
                      {'title': '列问题', 'text': 'B', 'kind': 'serious', 'context': '', 'group': ''},
                      {'title': '改段落', 'text': 'C', 'kind': 'write' if False else 'serious', 'context': 'chat:x', 'group': 'g'}])
    assert len(jobs) == 2
    assert jobs[0]['steps'] == 2 and jobs[0]['kind'] == 'code' and jobs[0]['context'] == 'chat:x'
    assert jobs[0]['text'].index('写脚本') < jobs[0]['text'].index('改段落')


def _row(agent, score, tools, usable=True, pref=None, rem=1.0):
    return {'agent': agent, 'score': score, 'tools': tools, 'usable': usable, 'preference': pref, 'remaining': rem}


def test_schedule_filters_to_agents_with_tools_outside_daily_chat():
    ranks = {'quick': [_row('deepseek', 6.0, False), _row('tool-worker', 4.0, True)]}
    job = lambda: [{'kind': 'quick', 'context': '', 'title': 't', 'text': 't'}]
    assert m.schedule(job(), ranks, tools_only=True, load={}, affinity={})[0]['agent'] == 'tool-worker'
    assert m.schedule(job(), ranks, tools_only=False, load={}, affinity={})[0]['agent'] == 'deepseek'
    only_chat = {'quick': [_row('deepseek', 6.0, False)]}
    j = m.schedule(job(), only_chat, tools_only=True, load={}, affinity={})[0]
    assert j['agent'] == 'deepseek' and '改用对话模型' in j['why']


def test_quota_shortfall_prevents_assignment_at_any_difficulty():
    row = {**_row('codex', 9, True, usable=False, rem=.03), 'why_not': '剩余用量不足（剩余 3%）'}
    for effort in ('low', 'high'):
        job = {'kind': 'code', 'context': '', 'title': '任务', 'text': '任务', 'effort': effort}
        result, = m.schedule([job], {'code': [row]}, tools_only=True, load={}, affinity={})
        assert result['agent'] is None and '剩余 3%' in result['why']


def test_schedule_weighs_load_spreads_parallel_work_and_follows_context():
    ranks = {'serious': [_row('claude', 6.3, True, pref=1), _row('claude-2', 5.8, True, pref=2), _row('spare', 4.0, True, pref=3),
                      _row('down', 9.0, True, usable=False)]}
    two = [{'kind': 'serious', 'context': '', 'title': str(i), 'text': ''} for i in range(2)]
    assert [j['agent'] for j in m.schedule(two, ranks, tools_only=True, load={'claude': (0, 4)}, affinity={})] == ['claude', 'claude-2']
    busy = m.schedule([dict(two[0])], ranks, tools_only=True, load={'claude': (3, 4)}, affinity={})[0]
    assert busy['agent'] == 'claude-2'
    ctx = [{'kind': 'serious', 'context': 'chat:old', 'title': 'x', 'text': ''}]
    j = m.schedule(ctx, {'serious': [_row('claude', 5.0, True), _row('spare', 4.5, True)]}, tools_only=True, load={}, affinity={'chat:old': 'spare'})[0]
    assert j['agent'] == 'spare' and '上次处理过' in j['why']


def test_segments_split_lines_and_sentences():
    assert m.segments('1. 修bar\n2. 调研。然后写对比') == ['1. 修bar\n', '2. 调研。', '然后写对比']


def test_default_destination_distinguishes_explanation_from_action():
    assert m.destination('如何实现缓存', 'code') == 'qa'
    assert m.destination('解释为何要修改配置', 'serious') == 'qa'
    assert m.destination('修复缓存并测试', 'code') == 'execute'
    assert m.destination('生成汇报文档', 'office') == 'execute'
    tasks=m._clean({'tasks':[{'parts':[1],'kind':'code','destination':'qa'}]},set(),'解释缓存代码')
    assert m.jobs_of(tasks)[0]['destination']=='qa'


def test_manager_prefers_codex_for_all_task_kinds():
    rows = [_row('claude', 9, True), _row('chatgpt', 6, True), _row('codex', 4, True)]
    def pick(kind, text):
        job = {'kind': kind, 'text': text, 'context': 'old'}
        result = m.schedule([job], {kind: rows}, tools_only=True, load={}, affinity={'old': 'chatgpt'})[0]
        return [result['agent'], *result['fallback']]

    assert pick('code', '写一个脚本') == ['codex', 'claude', 'chatgpt']
    assert pick('code', '解释这段代码') == ['codex', 'claude', 'chatgpt']
    assert pick('code', '这个函数是什么意思？') == ['codex', 'claude', 'chatgpt']
    assert pick('office', '整理会议纪要') == ['codex', 'claude', 'chatgpt']
    rows[-1]['usable'] = False
    assert pick('code', '写一个脚本') == ['claude', 'chatgpt']


def test_group_uses_each_steps_coding_requirement():
    steps = [{'title': '代码说明', 'text': '解释这段代码', 'kind': 'code', 'destination': 'qa', 'group': 'a'},
             {'title': '输出文档', 'text': '整理成文档', 'kind': 'office', 'destination': 'execute', 'group': 'a'}]
    assert not m.jobs_of(steps)[0]['needs_code']
    steps[0].update(text='给出完整实现', needs_code=True)
    assert m.jobs_of(steps)[0]['needs_code']



def test_offline_planning_recognizes_feature_implementation():
    job, = m.jobs_of(m.fallback('实现一个搜索功能'))
    assert job['needs_code'] and job['kind'] == 'code'
    job, = m.jobs_of(m.fallback('部署现有脚本'))
    assert not job['needs_code']


def test_offline_context_menu_change_prefers_codex():
    text = '现在鼠标在管理员上右键不要显示这么多的功能，右键只负责移动，不要有别的东西弹出来'
    rows = [_row('claude', 8, True), _row('chatgpt', 7, True), _row('codex', 4, True)]
    mistaken = m._clean({'tasks': [{'parts': [1], 'needs_code': False, 'kind': 'quick',
                                     'destination': 'execute'}]}, set(), text)
    for steps in (m.fallback(text),):
        job, = m.jobs_of(steps)
        assert job['kind'] == 'code' and job['needs_code']
        result, = m.schedule([job], {'code': rows}, tools_only=True, load={}, affinity={})
        assert result['agent'] == 'codex'
    assert not m.needs_code({'text': '为什么右键只用于拖动？', 'kind': 'quick'})


def test_each_job_uses_its_own_effort_and_group_uses_highest():
    steps = m._clean({'tasks': [
        {'parts': [1], 'group': 'a', 'effort': 'high'},
        {'parts': [2], 'group': 'a', 'effort': 'low'},
        {'parts': [3], 'kind': 'code', 'effort': 'unexpected'},
    ]}, set(), '证明算法收敛。整理证明。修改按钮文案。')
    assert [j['effort'] for j in m.jobs_of(steps)] == ['high', 'low']
    for text, expected in [('查明死锁根因', 'high'), ('修改按钮文案', 'low'), ('实现一个搜索功能', 'medium')]:
        assert m.jobs_of(m.fallback(text))[0]['effort'] == expected


def test_offline_web_change_after_question_is_execution():
    text = '现在为啥有些时候的网页显示是这样的？默认弃用这个，所有的链接指向等等全部采用打开新的页面的形式'
    mistaken = m._clean({'tasks': [{'parts': [1, 2], 'needs_code': False, 'kind': 'quick',
                                   'destination': 'qa'}]}, set(), text)
    for steps in (m.fallback(text),):
        job, = m.jobs_of(steps)
        assert job['needs_code'] and job['kind'] == 'code' and job['destination'] == 'execute'
    for question in ('现在为啥有些时候的网页显示是这样的？', '为什么右键只用于拖动？',
                     '只讨论网页是否应该默认弃用这个显示方式，不要修改代码'):
        assert not m.needs_code({'text': question, 'kind': 'quick'})


def test_manager_selects_supported_model_and_effort():
    from pga.agents.options import manager_choice
    def model(mid, levels, images):
        return {'id': mid, 'efforts': [{'id': e} for e in levels], 'images': images}
    default = model('worker-default', ['low'], False)
    vision = model('worker-vision', ['high'], True)
    catalog = {'models': [vision, default], 'default_model': default['id']}
    assert manager_choice(catalog, 'low') == ('worker-default', 'low')
    assert manager_choice(catalog, 'high') == ('worker-vision', 'high')
    assert manager_choice(catalog, 'low', images=True) == ('worker-vision', None)
    assert manager_choice(catalog, 'low', images=True, strict=True) is None
    assert manager_choice({'models': []}, 'low') == (None, None)
    assert manager_choice({'models': []}, 'low', images=True) is None
    variants = {'via': 'antigravity cli', 'models': [model('next-high', [], True), model('next-low', [], True)]}
    assert manager_choice(variants, 'low', strict=True, preferred='retired') == ('next-low', 'low')


def test_numbered_plan_preserves_long_input_and_fenced_code():
    code = "```python\nif ready:\n    call(); finish()\n```\n"
    text = "先分析。\n" + code + "再验证。\n" * 45 + "终验" * 4500
    pieces = m.segments(text)
    assert len(pieces) == 40 and code in pieces and ''.join(pieces) == text
    tasks = m._clean({'tasks': [{'parts': list(range(1, 41))}]}, set(), text)
    assert tasks[0]['text'] == text


def test_overlapping_plans_fall_back_to_one_complete_request(monkeypatch):
    async def repeated(*args):
        return '{"tasks":[{"parts":[1,2]},{"parts":[2]}]}'
    monkeypatch.setattr(m, '_request_plan', repeated)
    text = '改一次。记录结果。'
    plan = asyncio.run(m.plan(text))
    assert plan['planner'] == 'rules'
    assert [task['text'] for task in plan['tasks']] == [text]


def test_offline_optimization_routes_edits_and_advice_separately():
    def route(text):
        job, = m.jobs_of(m.fallback(text))
        return job['destination'], job['needs_code']
    assert route('你再给我优化一下现在的管理员agent') == ('execute', True)
    assert route('这个函数有什么优化建议？') == ('qa', False)
    assert route('优化一下我的简历') == ('execute', False)
    candidates = [{'key': 'chat:manager', 'title': '管理员', 'overlap': 3},
                  {'key': 'chat:other', 'title': '其他', 'overlap': 1}]
    assert m.fallback_context('再给我优化一下管理员', candidates) == 'chat:manager'


def test_intent_overrides_topic_and_incorrect_planner_bucket():
    cases = [
        ('这个函数如何实现缓存？', 'code', 'qa'),
        ('请解释为什么要修改配置', 'code', 'qa'),
        ('文档格式有哪些区别？', 'office', 'qa'),
        ('能不能帮我修一下这个报错？', 'code', 'execute'),
        ('请修复代码，然后解释原因', 'code', 'execute'),
        ('先不修改，只分析性能问题', 'code', 'qa'),
        ('帮我生成一个报告文件', 'office', 'execute'),
    ]
    for text, kind, expected in cases:
        assert m.destination(text, kind) == expected, text
        task = dict(text=text, title=text, kind=kind, context='', destination='execute' if expected == 'qa' else 'qa')
        assert m.jobs_of([task])[0]['destination'] == expected, text


def test_qa_and_execution_prefer_codex_even_with_opposite_affinity():
    rows = [_row('codex', 9, True), _row('antigravity', 4, True)]
    for text, kind, agent in [('解释这段代码', 'code', 'codex'), ('修复这个函数', 'code', 'codex')]:
        jobs = m.jobs_of([dict(text=text, title=text, kind=kind, context='old')])
        result, = m.schedule(jobs, {'code':rows}, tools_only=True, load={}, affinity={'old':'codex'})
        assert result['agent'] == agent


def test_question_followed_by_ui_implementation_request_always_uses_codex():
    texts = [
        '现在为啥只能显示一个管理员？我想要多个管理员能够同时显示。尝试做一下',
        '为什么窗口不能并排？帮我做一下',
        '如何让多个对话同时显示？请实现一下',
    ]
    rows = [_row('antigravity', 9, True), _row('codex', 4, True)]
    for text in texts:
        mistaken = dict(text=text, title=text, kind='quick', context='', destination='qa', needs_code=False)
        for tasks in (m.fallback(text), [mistaken]):
            job, = m.jobs_of(tasks)
            assert (job['destination'], job['kind'], job['needs_code']) == ('execute', 'code', True), text
            assigned, = m.schedule([job], {'code':rows}, tools_only=True, load={}, affinity={})
            assert assigned['agent'] == 'codex'
    for text in ['为什么只能显示一个管理员？只解释，不要修改',
                 '我想要多个管理员能够同时显示，有什么建议？',
                 '如何让多个窗口同时显示？先不动手，只讨论方案']:
        assert m.destination(text, 'code') == 'qa', text


def test_semantic_plan_is_not_overridden_by_keyword_rules():
    text = '现在为啥只有一个管理员？尝试做一下'
    tasks = m._clean({'tasks':[{'parts':[1,2], 'kind':'serious', 'destination':'qa', 'needs_code':False}]}, set(), text)
    job, = m.jobs_of(tasks)
    assert job['destination'] == 'qa' and not job['needs_code']
    assigned, = m.schedule([job], {'serious':[_row('codex',9,True), _row('antigravity',4,True)]}, tools_only=True, load={}, affinity={})
    assert assigned['agent'] == 'codex'
    tasks = m._clean({'tasks':[{'parts':[1,2], 'kind':'code', 'destination':'execute', 'needs_code':True}]}, set(), text)
    job, = m.jobs_of(tasks)
    assert job['destination'] == 'execute' and job['needs_code']


def test_manager_uses_local_plan_without_astra_credentials(monkeypatch):
    from pga.llm import catalog
    monkeypatch.setattr(catalog, 'load', lambda:{'providers':{'deepseek':{'base_url':'https://api.deepseek.com', 'key_env':'DS', 'tiers':{1:'deepseek-chat'}}}})
    monkeypatch.setattr(catalog, 'get_key', lambda env:'test' if env=='DS' else '')
    result = asyncio.run(m.plan('尝试做一下'))
    assert result['planner'] == 'rules' and result['fallback']


def test_daily_source_edits_never_fall_back_to_a_text_only_agent():
    task = {'kind': 'code', 'text': '修复项目源码', 'destination': 'execute', 'context': '', 'needs_code': True}
    chat = _row('deepseek', 10, False)
    chosen, = m.schedule([task.copy()], {'code': [chat, _row('claude', 5, True)]}, tools_only=False, load={}, affinity={})
    assert chosen['agent'] == 'claude' and not chosen['fallback']
    blocked, = m.schedule([task.copy()], {'code': [chat]}, tools_only=False, load={}, affinity={})
    assert blocked['agent'] is None
