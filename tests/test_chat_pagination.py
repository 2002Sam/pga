from datetime import datetime, timezone, timedelta
from uuid import UUID

import pytest
from pga.api.app import create_app
from pga.chats import ChatError, page_of_runs
from pga.db.models import AgentRun


def test_pages_preserve_versions_and_ties_without_repeating_questions(rt, user, monkeypatch):
    feed = 'chat:summary-12345678901234567890-execute'
    stamp = datetime(2026, 11, 26, tzinfo=timezone.utc)
    rows = []
    for i in range(55):
        row = AgentRun(id=UUID(int=i+1), user_id=user.id, workflow='ask', pattern='single', step='workflow',
                       agent='test', adapter='pool', status='SUCCEEDED', prompt=f'question {i}', output=f'answer {i}',
                       started_at=stamp+timedelta(seconds=i//2), finished_at=stamp+timedelta(seconds=i//2),
                       data={'conversation':f'chat:mt-12345678901234567890-execute-{i+1:032x}'})
        rows.append(row)
    alt = AgentRun(user_id=user.id, workflow='ask', pattern='single', step='workflow', agent='test', adapter='pool',
                   status='SUCCEEDED', prompt='question 40', output='replacement', started_at=stamp+timedelta(days=1),
                   finished_at=stamp+timedelta(days=1), data={'conversation':rows[40].data['conversation'], 'regen_of':str(rows[40].id)})
    child=AgentRun(user_id=user.id,parent_id=alt.id,workflow='ask',pattern='single',step='run',agent='test',
                   adapter='codex_local',status='SUCCEEDED',prompt='question 40',output='replacement',
                   started_at=stamp,finished_at=stamp,data={'thread':'fake-thread'})
    rt.session.add_all([*rows,alt]);rt.session.flush();child.parent_id=alt.id;rt.session.add(child);rt.session.commit()
    monkeypatch.setattr('pga.api.app.run_steps', lambda *args: pytest.fail('History pages must not scan transcripts'))
    endpoint=next(r.endpoint for r in create_app().routes if getattr(r,'name',None)=='chats_one')
    page=endpoint(user.id,feed,rt,limit=20)
    assert len([t for t in page['turns'] if t['role']=='user'])==20
    assert page['qa_count']==55 and page['pagination']['has_more']
    answer=next(t for t in page['turns'] if t['role']=='agent' and t['run']==str(rows[40].id))
    assert answer['text']=='replacement' and len(answer['versions'])==2
    assert answer['how']['detail_run']==str(child.id)
    ids=[]
    while True:
        ids[0:0]=[t['run'] for t in page['turns'] if t['role']=='user']
        if not page['pagination']['has_more']:break
        page=endpoint(user.id,feed,rt,limit=20,before=page['pagination']['before'])
    assert ids==[str(r.id) for r in rows]
    with pytest.raises(ChatError):page_of_runs(rt,user.id,'chat:unrelated',20,str(rows[0].id))
    with pytest.raises(ChatError):page_of_runs(rt,user.id,feed,20,'not-a-cursor')
    empty=endpoint(user.id,'chat:empty',rt,limit=20)
    assert empty['turns']==[] and not empty['pagination']['has_more']
