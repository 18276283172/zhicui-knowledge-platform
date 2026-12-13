import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from webui.ai_studio import AIStudio
from webui.kb_manager import KnowledgeBaseManager
from webui.learning_cards import LearningCards

A='a'*32
B='b'*32


@pytest.fixture
def cards(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda text:[1.,2.,3.])
    manager.categories.mkdir(parents=True)
    (manager.categories/'note.md').write_text('---\ntitle: 线程池面经\ncategory: 后端\n---\n\n## 正文\n线程池复用线程，通过有界队列控制任务积压。',encoding='utf-8')
    complete=Mock(return_value={'cards':[{'question':'线程池有什么作用？','answer':'复用线程 [1]','source_ids':[1]},
                                        {'question':'如何控制积压？','answer':'使用有界队列。','source_ids':[1]}]})
    studio=AIStudio(manager,config=lambda:SimpleNamespace(api_key='test-key'),complete=complete)
    engine=LearningCards(studio,clock=lambda:datetime(2026,10,11,1,tzinfo=timezone.utc))
    return engine


def preview(engine,actor=A,**params):
    value=engine.generate(actor,{'title':'线程池复习','documents':[engine.studio.manager.document('note.md')],**params})
    deadline=time.monotonic()+3
    while actor in engine.active and time.monotonic()<deadline:time.sleep(.01)
    assert actor not in engine.active
    return engine.get(actor,value['id'])


def confirm(engine,value,actor=A):
    return engine.mutate(actor,'confirm',{'id':value['id'],'version':value['version'],'cards':[c['id'] for c in value['cards']]})


def rate(engine,value,grade,**params):
    return engine.mutate(A,'review',{'id':value['id'],'version':value['version'],'card':value['cards'][0]['id'],'grade':grade,**params})


def test_generation_requires_confirmation_and_keeps_source_snapshots(cards):
    value=preview(cards)
    assert value['status']=='preview' and len(value['cards'])==2
    assert cards.get(A)['stats']['total']==0
    assert cards.get(B)['items']==[]
    assert '有界队列' in cards.studio.complete.call_args.args[0][-1]['content']
    value=confirm(cards,value)
    assert value['status']=='ready' and cards.get(A)['stats']['due']==2
    assert len(cards.get(A)['upcoming'])==7 and cards.get(A)['upcoming'][0]['count']==2
    assert value['sources'][0]['document_id']=='note.md'
    with pytest.raises(RuntimeError):confirm(cards,value)


@pytest.mark.parametrize('grade,minutes,step',[('again',10,0),('hard',1440,0),('good',1440,1),('easy',4320,2)])
def test_grades_schedule_actual_due_dates(cards,grade,minutes,step):
    value=rate(cards,confirm(cards,preview(cards)),grade)
    card=value['cards'][0]
    assert datetime.fromisoformat(card['due_at'])==cards.clock()+timedelta(minutes=minutes)
    assert card['step']==step and card['reviews']==1
    assert card['lapses']==(1 if grade=='again' else 0)
    assert sum(d['count'] for d in cards.get(A)['upcoming'])==2
    assert cards.get(A)['stats']=={'total':2,'due':1,'reviewed_today':1,'reviews_today':1,'streak':1}
    with pytest.raises(RuntimeError,match='尚未到'):rate(cards,value,'good')


def test_two_concurrent_ratings_record_once(cards):
    value=confirm(cards,preview(cards))
    def work(_):
        try:rate(cards,value,'good');return True
        except RuntimeError:return False
    with ThreadPoolExecutor(max_workers=2) as pool:assert sum(pool.map(work,range(2)))==1
    assert cards.get(A)['stats']['reviews_today']==1


def test_review_progression_and_china_day_streak(cards):
    value=confirm(cards,preview(cards));value=rate(cards,value,'good')
    cards.clock=lambda:datetime(2026,10,12,1,tzinfo=timezone.utc)
    value=rate(cards,value,'good')
    assert datetime.fromisoformat(value['cards'][0]['due_at'])==cards.clock()+timedelta(days=3)
    assert cards.get(A)['stats']['streak']==2
    cards.clock=lambda:datetime(2026,10,12,17,tzinfo=timezone.utc)
    assert cards.get(A)['stats']['reviews_today']==0
    assert cards.get(A)['stats']['streak']==2
    cards.clock=lambda:datetime(2026,10,14,1,tzinfo=timezone.utc)
    assert cards.get(A)['stats']['streak']==0


def test_actor_and_workspace_isolation_export_and_delete(cards,tmp_path):
    value=confirm(cards,preview(cards))
    for op in (lambda:cards.get(B,value['id']),lambda:cards.export(B,value['id']),
               lambda:cards.mutate(B,'delete',{'id':value['id'],'version':value['version']})):
        with pytest.raises(ValueError):op()
    other=LearningCards(AIStudio(KnowledgeBaseManager(tmp_path/'other')))
    assert other.get(A)['items']==[]
    assert '有界队列' in cards.export(A,value['id'])['data'].decode()
    value=rate(cards,value,'good')
    cards.mutate(A,'delete',{'id':value['id'],'version':value['version']})
    assert cards.get(A)['items']==[] and cards.get(A)['stats']['reviews_today']==0
    assert cards.studio.manager.document('note.md')


def test_stale_preview_duplicate_filter_and_duplicate_versions(cards):
    first=confirm(cards,preview(cards));second=preview(cards)
    with pytest.raises(RuntimeError,match='重复'):confirm(cards,second)
    with pytest.raises(RuntimeError,match='已更新'):rate(cards,{**first,'version':True},'good')
    (cards.studio.manager.categories/'note.md').write_text('new content',encoding='utf-8')
    with pytest.raises(RuntimeError,match='变化'):confirm(cards,second)


def test_edit_suspend_and_resume_preserve_sources(cards):
    value=confirm(cards,preview(cards));sources=copy.deepcopy(value['sources'])
    value=cards.mutate(A,'edit',{'id':value['id'],'version':value['version'],'card':value['cards'][0]['id'],
                              'question':'个人补充问题','answer':'自己补充的答案'})
    assert value['cards'][0]['edited'] and value['sources']==sources
    value=cards.mutate(A,'suspend',{'id':value['id'],'version':value['version'],'card':value['cards'][0]['id'],'suspended':True})
    assert cards.get(A)['stats']['due']==1
    with pytest.raises(RuntimeError):rate(cards,value,'easy')
    value=cards.mutate(A,'suspend',{'id':value['id'],'version':value['version'],'card':value['cards'][0]['id'],'suspended':False})
    assert cards.get(A)['stats']['due']==2


@pytest.mark.parametrize('output',[{'cards':[]},{'cards':[{'question':'q','answer':'a','source_ids':[999]}]},
    {'cards':[{'question':'q','answer':'a [999]','source_ids':[1]}]},
    {'cards':[{'question':'q','answer':'a','source_ids':[True]}]}, {'cards':'bad'}])
def test_bad_generation_fails_without_partial_or_unverified_cards(cards,output):
    cards.studio.complete.return_value=output
    value=preview(cards)
    assert value['status']=='failed' and not value['cards']
    assert cards.get(A)['stats']['total']==0


def test_failure_sanitized_and_restart_does_not_call_model(cards):
    cards.studio.complete.side_effect=RuntimeError('sk-secret-key')
    value=preview(cards)
    assert 'secret' not in value['error']
    with cards.lock:
        from contextlib import closing
        with closing(cards._db()) as db, db:
            value['status']='running';cards._save(db,A,value)
    second=LearningCards(cards.studio)
    assert second.get(A,value['id'])['status']=='failed'
    assert cards.studio.complete.call_count==1


def test_active_generation_rejected_until_complete(cards):
    started=threading.Event();release=threading.Event()
    def block(*args):started.set();release.wait(2);return {'cards':[]}
    cards.studio.complete.side_effect=block
    cards.generate(A,{'title':'thread','documents':[cards.studio.manager.document('note.md')]})
    assert started.wait(1)
    try:
        with pytest.raises(RuntimeError,match='繁忙|生成'):preview(cards)
    finally:release.set()


def test_interview_gaps_are_grounded_and_same_actor_only(cards):
    record={'id':'c'*32,'actor':A,'kind':'interview','status':'completed','title':'面试','rounds':[
        {'evaluation':{'gaps':['补充有界队列限制']}}], 'sources':cards.studio._sources('线程',[cards.studio.manager.document('note.md')])}
    cards.studio._save(record)
    value=preview(cards,interview_id=record['id'])
    assert value['origin']=='面试薄弱点' and '补充有界队列限制' in cards.studio.complete.call_args.args[0][-1]['content']
    with pytest.raises(ValueError):preview(cards,actor=B,interview_id=record['id'])
    record['sources']=[];cards.studio._save(record)
    with pytest.raises(ValueError,match='来源'):preview(cards,interview_id=record['id'])


@pytest.mark.parametrize('count',[True,0,13,'6'])
def test_input_validation_before_model_call(cards,count):
    with pytest.raises(ValueError):preview(cards,count=count)
    cards.studio.complete.assert_not_called()


def test_rejects_traversal_and_symlink(cards,tmp_path):
    with pytest.raises(ValueError):cards.get('../escape')
    with pytest.raises(ValueError):cards.get(A,'../escape')
    outside=tmp_path/'outside';outside.mkdir()
    try:cards.root.symlink_to(outside,target_is_directory=True)
    except OSError:pytest.skip('Windows symlink privilege unavailable')
    with pytest.raises(ValueError):cards.get(A)
