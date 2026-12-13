import copy
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from webui.ai_studio import AIStudio
from webui.kb_manager import KnowledgeBaseManager
from webui.learning_cards import LearningCards
from webui.goal_planner import GoalPlanner
from webui.evaluation_center import EvaluationCenter

A='a'*32;B='b'*32


def plan(messages):
    prompt=messages[-1]['content']
    budgets=json.loads(re.search(r'对应预算：(\{.*?\})',prompt).group(1))
    return {'knowledge':[{'title':'线程池','source_ids':[1]},{'title':'数据库','source_ids':[]}],
            'keywords':['线程池面经','数据库实践','Python 面试'],
            'days':[{'day':int(day),'focus':'并发准备','tasks':[
                {'title':'阅读线程池资料','kind':'read','minutes':min(10,budget),'instruction':'解释复用线程的意义','source_ids':[1]},
                *([{'title':'复习与面试','kind':'interview','minutes':min(10,budget-10),'instruction':'用项目例子回答','source_ids':[1]}] if budget>=15 else [])]} for day,budget in budgets.items()],
            'reason':'根据已有资料与本人薄弱点安排，待补充数据库资料。'}


@pytest.fixture
def tools(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda s:[1.,2.,3.]);manager.categories.mkdir(parents=True)
    for name,title in [('note.md','线程池'),('other.md','数据库')]:
        (manager.categories/name).write_text(f'---\ntitle: {title}\nsource_type: manual\nkeywords: ["{title}"]\n---\n\n## 正文\n{title}的原文学习资料，包含原理与实践说明。',encoding='utf-8')
    studio=AIStudio(manager,config=lambda:SimpleNamespace(api_key='isolated-key'),complete=Mock(side_effect=plan))
    goals=GoalPlanner(studio,LearningCards(studio))
    return goals,EvaluationCenter(manager),studio


def wait(engine,record,actor=A):
    deadline=time.monotonic()+4
    while actor in engine.active and time.monotonic()<deadline:time.sleep(.01)
    assert actor not in engine.active
    return engine.get(actor,record['id'])


def start(tools,**extra):
    goals,_,studio=tools
    return wait(goals,goals.start(A,{'goal':'准备线程池面试','days':3,'minutes':30,'documents':[studio.manager.document('note.md')],**extra}))


def suite(tools,query='线程池'):
    _,evaluation,studio=tools
    return evaluation.suite(A,{'title':'人工标注测试','cases':[{'query':query,'documents':[studio.manager.document('note.md')]}]})


def test_goal_plan_has_budgeted_tasks_and_real_empty_activity(tools):
    value=start(tools);goals,_,studio=tools
    assert value['status']=='ready' and len(value['days'])==3
    assert all(sum(t['minutes'] for t in d['tasks'])<=30 for d in value['days'])
    assert value['activity']['answered_rounds']==0 and value['activity']['learning']['total']==0
    assert value['knowledge'][1]['source_ids']==[]
    assert '原文学习资料' in studio.complete.call_args.args[0][-1]['content']
    assert goals.get(B)['items']==[]
    assert '原文依据' in goals.export(A,value['id'])['data'].decode()


def test_adaptation_preserves_completed_tasks_and_reads_new_interview_gaps(tools):
    value=start(tools);goals,_,studio=tools
    task=value['days'][0]['tasks'][0]
    value=goals.mutate(A,'check',{'id':value['id'],'version':value['version'],'task':task['id'],'done':True})
    completed=copy.deepcopy(value['days'][0]['tasks'][0])
    studio._save({'id':'c'*32,'actor':A,'kind':'interview','status':'completed','title':'面试','rounds':[{'evaluation':{'gaps':['补充队列满时的拒绝策略']}}]})
    value=wait(goals,goals.mutate(A,'adapt',{'id':value['id'],'version':value['version']}))
    assert value['status']=='ready' and value['days'][0]['tasks'][0]==completed
    assert len(value['adjustments'])==1
    assert '补充队列满时的拒绝策略' in studio.complete.call_args.args[0][-1]['content']
    assert value['activity']['answered_rounds']==1


def test_failed_adjustment_keeps_previous_tasks_and_sanitizes_error(tools):
    value=start(tools);goals,_,studio=tools;days=copy.deepcopy(value['days'])
    studio.complete.side_effect=RuntimeError('sk-secret-key')
    value=wait(goals,goals.mutate(A,'adapt',{'id':value['id'],'version':value['version']}))
    assert value['status']=='ready' and value['days']==days and 'secret' not in value['error']


@pytest.mark.parametrize('params',[{'days':True},{'days':2},{'days':15},{'minutes':False},{'minutes':14},{'minutes':181}])
def test_invalid_goal_settings_never_call_model(tools,params):
    with pytest.raises(ValueError):start(tools,**params)
    tools[2].complete.assert_not_called()


@pytest.mark.parametrize('bad',['source','budget','missing_day'])
def test_invalid_model_plan_is_not_published(tools,bad):
    def output(messages):
        value=plan(messages)
        if bad=='source':value['days'][0]['tasks'][0]['source_ids']=[999]
        if bad=='budget':value['days'][0]['tasks'][0]['minutes']=180
        if bad=='missing_day':value['days'].pop()
        return value
    tools[2].complete.side_effect=output
    value=start(tools)
    assert value['status']=='failed' and not value['days']


def test_version_protects_manual_progress_and_two_windows(tools):
    value=start(tools);goals=tools[0]
    def toggle(_):
        try:goals.mutate(A,'check',{'id':value['id'],'version':value['version'],'task':value['days'][0]['tasks'][0]['id'],'done':True});return 1
        except RuntimeError:return 0
    with ThreadPoolExecutor(max_workers=2) as pool:assert sum(pool.map(toggle,range(2)))==1
    with pytest.raises(RuntimeError):goals.mutate(A,'adapt',{'id':value['id'],'version':True})
    with pytest.raises(ValueError):goals.get(B,value['id'])


def test_restart_recovers_plan_without_extra_model_calls(tools):
    value=start(tools);goals,_,studio=tools
    with goals.lock,goals.db() as db:
        value['status']='running';goals.save(db,A,value)
    second=GoalPlanner(studio,goals.learning)
    assert second.get(A,value['id'])['status']=='ready'
    assert studio.complete.call_count==1


def test_evaluation_measures_rank_recall_and_source_location(tools):
    _,evaluation,studio=tools
    evaluation.availability=lambda m:''
    evaluation.search=lambda q,k,m:[{'path':str(studio.manager.categories/name),'content':''} for name in (['other.md','note.md'] if m=='keyword' else ['note.md','other.md'])]
    value=suite(tools)
    run=wait(evaluation,evaluation.run(A,{'id':value['id'],'version':1,'methods':['keyword','rrf','graph'],'k':2,'repeat':2}))
    assert run['status']=='completed' and len(run['samples'])==6
    assert len(run['warmups'])==3 and all(w['status']=='ok' for w in run['warmups'])
    assert run['metrics']['keyword']['mrr']==.5 and run['metrics']['rrf']['mrr']==1
    assert run['metrics']['keyword']['recall']==1 and run['metrics']['keyword']['precision']==.5
    assert run['metrics']['keyword']['source_location_rate']==1
    assert all(s['latency_ms']>=0 for s in run['samples'])
    assert all(s['sources'] for s in run['samples'])
    studio.complete.assert_not_called()


def test_unavailable_methods_have_null_metrics_not_fabricated_zeroes(tools):
    _,evaluation,studio=tools;evaluation.availability=lambda m:'模型未就绪' if m!='keyword' else ''
    evaluation.search=lambda *args:[]
    value=suite(tools);run=wait(evaluation,evaluation.run(A,{'id':value['id'],'version':1,'repeat':1}))
    assert run['metrics']['keyword']['hit']==0 and run['metrics']['keyword']['source_location_rate'] is None
    assert run['metrics']['rrf']['hit'] is None and run['metrics']['rrf']['valid']==0
    assert run['samples'][1]['status']=='skipped'


def test_changed_ground_truth_is_rejected_before_search(tools):
    _,evaluation,studio=tools;value=suite(tools);evaluation.search=Mock()
    (studio.manager.categories/'note.md').write_text('changed',encoding='utf-8')
    with pytest.raises(ValueError):evaluation.run(A,{'id':value['id'],'version':1})
    evaluation.search.assert_not_called()


def test_mid_run_corpus_change_invalidates_all_metrics(tools):
    _,evaluation,studio=tools;value=suite(tools);evaluation.availability=lambda m:''
    def search(*args):
        (studio.manager.categories/'other.md').write_text('changed',encoding='utf-8');return []
    evaluation.search=search
    run=wait(evaluation,evaluation.run(A,{'id':value['id'],'version':1,'methods':['keyword'],'repeat':1}))
    assert run['status']=='invalid' and run['metrics']['keyword']['hit'] is None


def test_failed_and_out_of_scope_search_is_visible_and_excluded(tools,tmp_path):
    _,evaluation,_=tools;value=suite(tools);evaluation.availability=lambda m:''
    evaluation.search=lambda *args:[{'path':str(tmp_path/'outside.md')}]
    run=wait(evaluation,evaluation.run(A,{'id':value['id'],'version':1,'methods':['keyword'],'repeat':1}))
    assert run['metrics']['keyword']['errors']==1 and run['metrics']['keyword']['mean_ms'] is None
    assert run['samples'][0]['status']=='error'


def test_exports_isolation_and_csv_formula_protection(tools):
    _,evaluation,_=tools;value=suite(tools,query='=1+1');evaluation.availability=lambda m:'';evaluation.search=lambda *args:[]
    run=wait(evaluation,evaluation.run(A,{'id':value['id'],'version':1,'methods':['keyword'],'repeat':1}))
    assert "'=1+1" in evaluation.export(A,run['id'],'csv')['data'].decode()
    assert json.loads(evaluation.export(A,run['id'])['data'])['corpus']['sha256']
    for op in (lambda:evaluation.get(B,value['id']),lambda:evaluation.export(B,run['id']),lambda:evaluation.delete(B,{'id':value['id'],'version':1})):
        with pytest.raises(ValueError):op()


@pytest.mark.parametrize('params',[{'methods':['keyword','keyword']},{'methods':['fake']},{'k':True},{'k':11},{'repeat':0},{'repeat':4}])
def test_evaluation_configuration_validation(tools,params):
    value=suite(tools)
    with pytest.raises(ValueError):tools[1].run(A,{'id':value['id'],'version':1,**params})


def test_readiness_reports_each_method_without_search_or_writes(tools):
    _,evaluation,studio=tools
    evaluation.availability=lambda method:'语义模型未就绪' if method!='keyword' else ''
    evaluation.search=Mock()
    before=list(evaluation.root.rglob('*'))
    value=evaluation.readiness(A)
    assert value['documents']==2 and value['llm_calls']==0
    assert [(m['id'],m['ready']) for m in value['methods']]==[('keyword',True),('rrf',False),('graph',False)]
    assert value['methods'][1]['reason']=='语义模型未就绪'
    assert list(evaluation.root.rglob('*'))==before
    evaluation.search.assert_not_called();studio.complete.assert_not_called()
    with pytest.raises(ValueError):evaluation.readiness('../outside')


def test_readiness_empty_corpus_does_not_check_or_load_models(tools):
    _,evaluation,studio=tools
    for path in studio.manager.categories.glob('*.md'):path.unlink()
    evaluation.availability=Mock(side_effect=AssertionError('must not load'))
    value=evaluation.readiness(A)
    assert value['documents']==0 and all(not method['ready'] for method in value['methods'])
    evaluation.availability.assert_not_called()


def test_readiness_errors_do_not_expose_internal_details(tools):
    evaluation=tools[1];evaluation.availability=Mock(side_effect=RuntimeError('private configuration'))
    value=evaluation.readiness(A)
    assert all(not method['ready'] and 'private' not in method['reason'] for method in value['methods'])


def test_database_quota_and_unsafe_identifiers(tools):
    goals=tools[0]
    for actor,rid in (('../outside',None),(A,'../outside')):
        with pytest.raises(ValueError):goals.get(actor,rid)
    with goals.lock,goals.db() as db:
        for i in range(40):
            value=goals.fresh('saved');value['status']='ready';goals.save(db,A,value)
    with pytest.raises(RuntimeError,match='40'):start(tools)
    tools[2].complete.assert_not_called()
