import copy
import io
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from docx import Document
from webui.kb_manager import KnowledgeBaseManager
from webui.research_reports import ResearchReports
from webui import evidence_checks as checks
from src.kb_agent.evidence import build_sources
from src.kb_agent import qa


@pytest.fixture
def setup(tmp_path,monkeypatch):
    manager=KnowledgeBaseManager(tmp_path);folder=manager.categories/'学习';folder.mkdir(parents=True)
    paths=[]
    bodies=['新手必须先学完理论，才能开始项目实践。','新手可以从小项目入手，在实践中逐步补充理论知识。','有编程基础的学习者可以先做项目，不熟悉编程时应先补充基础。']
    for index,body in enumerate(bodies):
        path=folder/f'note_{index}.md';path.write_text(f'---\ntitle: 学习观点{index}\ncategory: 学习\nkeywords: [学习]\n---\n\n## 正文\n\n{body}\n',encoding='utf-8');paths.append(path)
    sources=build_sources([{'path':str(paths[0])}],'新手学习',tmp_path)
    answer='新手必须先学完理论才能开始实践 [1]。\n\n每天学习十小时能提高成绩 [99]。\n\n有编程基础的人可以项目驱动学习。'
    quotes=answer.split('\n\n')
    extracted={'claims':[{'quote':quote} for quote in quotes]}
    reviewed={'reviews':[
        {'claim_id':'c1','analysis':'资料分别建议理论优先与项目优先，需要核对对象和条件。','evidence':[
            {'source_id':1,'stance':'support','quote':bodies[0],'rationale':'提出理论优先的顺序。','conditions':''},
            {'source_id':2,'stance':'contradict','quote':bodies[1],'rationale':'允许先开始项目，反对必须先学完理论。','conditions':''}]},
        {'claim_id':'c2','analysis':'给定资料没有每日十小时的效果证据。','evidence':[]},
        {'claim_id':'c3','analysis':'原文限定了编程基础。','evidence':[
            {'source_id':3,'stance':'conditional','quote':bodies[2],'rationale':'要求先具备编程基础。','conditions':'已有编程基础'}]}]}
    config=SimpleNamespace(api_key='test-secret',api_base_url='https://test.invalid',api_model='test-model',api_provider='deepseek')
    monkeypatch.setattr(checks,'get_config',lambda:config)
    client=MagicMock()
    def create(**kwargs):
        payload=extracted if kwargs['messages'][0]['content']==checks.EXTRACT_SYSTEM else reviewed
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload,ensure_ascii=False)),finish_reason='stop')])
    client.chat.completions.create.side_effect=create
    factory=MagicMock(return_value=client);monkeypatch.setattr(checks,'OpenAI',factory)
    search=MagicMock(return_value=[{'path':str(path)} for path in paths[1:]]);monkeypatch.setattr(qa,'_search_by_method',search)
    reports=ResearchReports(manager);service=checks.EvidenceChecks(manager,reports)
    context_id=service.offer('新手如何学习',{'answer':answer,'sources':sources})
    return SimpleNamespace(manager=manager,reports=reports,service=service,paths=paths,bodies=bodies,sources=sources,answer=answer,quotes=quotes,
                           extracted=extracted,reviewed=reviewed,client=client,factory=factory,search=search,config=config,context_id=context_id)


def completed(service,identity):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        job=service.get(identity)
        if job['status']!='running':return job
        time.sleep(.01)
    raise AssertionError('worker did not complete')


def start(s,related=True):
    context=s.service.context(s.context_id)
    return completed(s.service,s.service.start(context['id'],related)['id'])


def test_offers_are_read_only_and_server_issued(setup):
    s=setup;assert not s.service.root.exists()
    with pytest.raises(ValueError):s.service.context('b'*32)
    with pytest.raises(ValueError):s.service.start(s.context_id)
    context=s.service.context(s.context_id);assert context['answer']==s.answer
    assert 'path' not in context['sources'][0]
    s.factory.assert_not_called()
    other=checks.EvidenceChecks(s.manager,s.reports)
    assert other.context(s.context_id)['sources'][0]['excerpt']==s.bodies[0]


def test_full_check_conflict_conditions_insufficiency(setup):
    s=setup;job=start(s)
    assert job['status']=='completed'
    assert [claim['status'] for claim in job['claims']]==['disputed','insufficient','conditional']
    assert job['summary']['total']==3 and job['summary']['disputed']==1
    assert job['comparisons'][0]['kind']=='疑似观点冲突'
    assert job['claims'][1]['unknown_citation_ids']==[99]
    assert job['claims'][2]['original_citation_ids']==[]
    assert job['claims'][0]['supporting_documents']==1
    assert job['model_calls']==2 and s.client.chat.completions.create.call_count==2
    assert s.factory.call_args.kwargs['max_retries']==0
    prompt=json.loads(s.client.chat.completions.create.call_args.kwargs['messages'][1]['content'])
    assert len(prompt['sources'])==3 and prompt['sources'][1]['excerpt']==s.bodies[1]
    assert all('path' not in source for source in job['sources'])
    assert 'test-secret' not in json.dumps(job)
    assert 'confidence' not in str(job.keys())
    assert s.service.get()['checks'][0]['id']==job['id']


def test_original_only_does_not_search(setup):
    s=setup;job=start(s,False)
    assert job['status']=='completed' and len(job['sources'])==1
    s.search.assert_not_called()
    assert job['claims'][0]['status']=='supported'
    assert any('仅核对原始' in warning for warning in job['warnings'])
    assert job['claims'][2]['status']=='insufficient'


def test_busy_kb_falls_back_without_holding_lock_during_llm(setup):
    s=setup;s.service.context(s.context_id);s.manager.lock.acquire()
    try:job=completed(s.service,s.service.start(s.context_id)['id'])
    finally:s.manager.lock.release()
    assert job['status']=='completed' and len(job['sources'])==1
    assert any('知识库正在更新' in warning for warning in job['warnings'])


def test_worker_snapshot_concurrency_and_lock_release(setup):
    s=setup;entered=threading.Event();release=threading.Event();original=s.client.chat.completions.create.side_effect
    def create(**kwargs):
        assert s.manager.lock.acquire(False);s.manager.lock.release()
        if kwargs['messages'][0]['content']==checks.EXTRACT_SYSTEM:entered.set();assert release.wait(3)
        return original(**kwargs)
    s.client.chat.completions.create.side_effect=create;s.service.context(s.context_id)
    job=s.service.start(s.context_id);assert entered.wait(3)
    try:
        with pytest.raises(RuntimeError,match='已有核验'):s.service.start(s.context_id)
        s.paths[0].unlink()
    finally:release.set()
    job=completed(s.service,job['id']);assert job['status']=='completed'
    assert job['sources'][0]['excerpt']==s.bodies[0]
    assert checks.EvidenceChecks(s.manager,s.reports).get(job['id'])['answer']==s.answer


@pytest.mark.parametrize('kind',['unknown_id','invented_quote','short_quote','bad_type','duplicate','missing_condition','bad_stance'])
def test_invalid_evidence_is_never_accepted(setup,kind):
    s=setup;s.reviewed['reviews']=s.reviewed['reviews'][:1];proposal=s.reviewed['reviews'][0]['evidence'][0]
    s.reviewed['reviews'][0]['evidence']=[proposal]
    if kind=='unknown_id':proposal['source_id']=999
    elif kind=='invented_quote':proposal['quote']='模型编造出来而原文中不存在的句子。'
    elif kind=='short_quote':proposal['quote']='新手'
    elif kind=='bad_type':proposal['source_id']=True
    elif kind=='duplicate':s.reviewed['reviews'][0]['evidence'].append(copy.deepcopy(proposal))
    elif kind=='missing_condition':proposal['stance']='conditional'
    else:proposal['stance']='verified_true'
    job=start(s,False);assert job['status']=='completed'
    assert len(job['claims'][0]['evidence'])==(1 if kind=='duplicate' else 0)
    assert job['warnings']
    if kind!='duplicate':assert job['claims'][0]['status']=='insufficient' and job['claims'][0]['unsupported_citation_ids']==[1]


@pytest.mark.parametrize('kind',['missing_quote','duplicate','too_many','non_json','empty','truncated'])
def test_extraction_failure_never_calls_review_model(setup,kind):
    s=setup
    if kind=='missing_quote':s.extracted['claims']=[{'quote':'原回答没有说过这个结论。'}]
    elif kind=='duplicate':s.answer+=s.quotes[0];s.context_id=s.service.offer('重复原句',{'answer':s.answer,'sources':s.sources});s.extracted['claims']=[{'quote':s.quotes[0]}]
    elif kind=='too_many':s.extracted['claims']*=3
    elif kind=='empty':s.extracted['claims']=[]
    else:
        s.client.chat.completions.create.side_effect=None
        s.client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='bad' if kind=='non_json' else '{}'),finish_reason='length' if kind=='truncated' else 'stop')])
    job=start(s);assert job['status']=='failed' and job['failure_message']
    assert s.client.chat.completions.create.call_count==1 and not job['claims']
    s.search.assert_not_called()
    with pytest.raises(ValueError):s.service.export(job['id'])


@pytest.mark.parametrize('error',[RuntimeError('test-secret exposed'),ValueError('test-secret exposed')])
def test_model_errors_redacted_and_not_retried(setup,error):
    s=setup;s.client.chat.completions.create.side_effect=error
    job=start(s);assert job['status']=='failed' and 'test-secret' not in str(job)
    assert s.client.chat.completions.create.call_count==1 and s.service.active is None


def test_json_fences_and_schema_validation(setup):
    s=setup;assert checks._json_response('```json\n{"claims":[]}\n```')=={'claims':[]}
    with pytest.raises(ValueError):checks._json_response('[]')
    s.reviewed['reviews'].append(copy.deepcopy(s.reviewed['reviews'][0]));job=start(s)
    assert job['status']=='failed' and '重复返回' in job['failure_message']


def test_missing_review_is_explicitly_insufficient(setup):
    s=setup;s.reviewed['reviews']=[];job=start(s)
    assert all(claim['status']=='insufficient' for claim in job['claims'])
    assert all('未返回' in claim['analysis'] for claim in job['claims'])


def test_same_document_not_counted_as_independent_support(setup):
    s=setup;source=copy.deepcopy(s.sources[0]);source['citation_id']=2
    claim=checks.extract_claims(s.answer,s.extracted,s.sources)[0][:1]
    proposal={'source_id':1,'stance':'support','quote':s.bodies[0],'rationale':'顺序','conditions':''}
    payload={'reviews':[{'claim_id':'c1','evidence':[proposal,{**proposal,'source_id':2}]}]}
    result,_,_=checks.validate_reviews(claim,[s.sources[0],source],payload)
    assert len(result[0]['evidence'])==2 and result[0]['supporting_documents']==1
    source['excerpt']=s.bodies[1];source['revision']='new';payload['reviews'][0]['evidence'][1].update(quote=s.bodies[1],stance='contradict')
    result,comparisons,_=checks.validate_reviews(claim,[s.sources[0],source],payload)
    assert comparisons[0]['kind']=='版本差异'


def test_conditional_comparison_does_not_claim_conflict(setup):
    s=setup;job=start(s)
    claim=checks.extract_claims(s.answer,s.extracted,s.sources)[0][2]
    payload={'reviews':[{'claim_id':'c3','evidence':[
        {'source_id':1,'stance':'conditional','quote':s.bodies[0],'rationale':'新手理论优先','conditions':'新手'},
        {'source_id':3,'stance':'conditional','quote':s.bodies[2],'rationale':'编程基础','conditions':'已有编程基础'}]}]}
    _,comparison,_=checks.validate_reviews([claim],job['sources'],payload)
    assert comparison[0]['kind']=='适用条件差异（待核对）'


def test_report_context_export_and_version_guard(setup):
    s=setup;identity='f'*32
    report={'id':identity,'topic':'研究报告','status':'completed','answer':s.answer,'sources':s.sources,'documents':[{'id':'学习/note_0.md'}],
            'created_at':'2026','completed_at':'2026','scope':'片段综述','warnings':[]}
    s.reports._save(report)
    context=s.service.context(report_id=identity)
    assert s.service.context(report_id=identity)['id']==context['id']
    job=completed(s.service,s.service.start(context['id'])['id'])
    assert s.service.latest_report(identity)['id']==job['id']
    assert json.loads(s.reports.export(identity,'json',verification=job)['data'])['verification']['comparisons']
    markdown=s.reports.export(identity,'markdown',verification=job)['data'].decode()
    assert 'AI 证据核验' in markdown and '核验片段 V2' in markdown and s.bodies[1] in markdown
    word=Document(io.BytesIO(s.reports.export(identity,'docx',verification=job)['data']))
    assert 'AI 证据核验' in '\n'.join(p.text for p in word.paragraphs)
    wrong=copy.deepcopy(job);wrong['answer']='changed'
    with pytest.raises(ValueError):s.reports.export(identity,'json',verification=wrong)
    assert '疑似观点冲突' in s.service.export(job['id'])['data'].decode()
    assert json.loads(s.service.export(job['id'],'json')['data'])['sources']==job['sources']
    with pytest.raises(ValueError):s.service.export(job['id'],'docx')


def test_restart_marks_running_as_interrupted(setup):
    s=setup;s.service._save('jobs',{'id':'d'*32,'status':'running','created_at':'2026','context_id':s.context_id})
    other=checks.EvidenceChecks(s.manager,s.reports)
    assert other.get('d'*32)['status']=='failed'
    s.factory.assert_not_called()


@pytest.mark.parametrize('identity',['../outside',None,'a'*31,3])
def test_invalid_ids_and_options(setup,identity):
    s=setup
    with pytest.raises(ValueError):s.service.context(identity)
    with pytest.raises(ValueError):s.service.start(identity)
    s.service.context(s.context_id)
    with pytest.raises(ValueError):s.service.start(s.context_id,'yes')
    s.config.api_key=''
    with pytest.raises(ValueError):s.service.start(s.context_id)
    s.factory.assert_not_called()


def test_offers_bounded_without_disk_writes(setup):
    s=setup
    for i in range(105):s.service.offer(str(i),{'answer':s.answer,'sources':s.sources})
    assert len(s.service.offers)==100 and not s.service.root.exists()
    with pytest.raises(ValueError,match='过期'):s.service.context(s.context_id)


def test_quotation_cannot_drop_negation_or_scope(setup):
    s=setup;claim=checks.extract_claims(s.answer,s.extracted,s.sources)[0][:1]
    source=copy.deepcopy(s.sources[0]);source['excerpt']='并非所有新手都要学完理论才能实践。'
    payload={'reviews':[{'claim_id':'c1','evidence':[{'source_id':1,'stance':'support','quote':'所有新手都要学完理论才能实践。','rationale':'错误截断否定','conditions':''}]}]}
    result,_,invalid=checks.validate_reviews(claim,[source],payload)
    assert result[0]['status']=='insufficient' and invalid==1
    assert checks._complete_quote('第一句。所有新手都要学完理论才能实践。','所有新手都要学完理论才能实践。')
    assert checks._complete_quote('**所有新手都要学完理论才能实践。**','所有新手都要学完理论才能实践。')
    assert not checks._complete_quote('所有新手都要学完理论才能实践的观点存在争议。','所有新手都要学完理论才能实践')


def test_local_only_api_and_disconnect_are_handled():
    from urllib.parse import urlparse
    from webui.server import APIHandler
    fake=SimpleNamespace(client_address=('192.0.2.5',1234),_json=MagicMock())
    APIHandler._handle_api_post(fake,urlparse('/api/evidence/context'),{'context_id':'a'*32})
    assert fake._json.call_args.args[1]==403
    fake._json.reset_mock();APIHandler._handle_api_get(fake,urlparse('/api/evidence'))
    assert fake._json.call_args.args[1]==403
    disconnected=MagicMock();disconnected.wfile.write.side_effect=ConnectionAbortedError()
    APIHandler._json(disconnected,{'status':'running'})
    assert disconnected.close_connection is True


def test_extraction_cannot_remove_answer_negation(setup):
    s=setup;answer='并非所有新手都要学完理论才能实践。'
    with pytest.raises(ValueError,match='未提取到'):checks.extract_claims(answer,{'claims':[{'quote':'所有新手都要学完理论才能实践。'}]},s.sources)


def test_candidate_selection_preserves_formatted_list_conditions_and_offsets(setup):
    answer='## 岗位建议\n\n- **适用条件：**只有具备编程基础的人才适合先做项目 [1]。\n- 并非所有人都要先学完理论。\n\n1. 每天回顾自己尚未掌握的知识点。\n2. 用模拟面试检查表达。'
    candidates=checks.claim_candidates(answer)
    assert len(candidates)==4
    claims,skipped=checks.extract_claims(answer,{'claims':[{'candidate_id':c['candidate_id']} for c in candidates]},setup.sources)
    assert skipped==0 and len(claims)==4
    assert '**适用条件：**只有具备编程基础' in claims[0]['text']
    assert '并非所有人' in claims[1]['text']
    assert all(answer[c['start_offset']:c['end_offset']]==c['text'] for c in claims)
    assert all(c['section']=='岗位建议' for c in claims)
    assert claims[0]['original_citation_ids']==[1]


@pytest.mark.parametrize('prefix',['- ','* ','1. ','2) ','3、 '])
def test_legacy_quotes_match_later_markdown_items_without_weakening_negation(setup,prefix):
    answer='前面还有说明。\n'+prefix+'只有具备编程基础的人才适合先做项目。'
    quote='只有具备编程基础的人才适合先做项目。'
    claims,_=checks.extract_claims(answer,{'claims':[{'quote':quote}]},setup.sources)
    assert len(claims)==1 and claims[0]['text']==quote
    assert not checks._complete_quote('前文。\n'+prefix+'并非所有人都要先学完理论。','所有人都要先学完理论。')


def test_candidates_exclude_code_and_heading_and_keep_paragraph_continuations():
    answer='## 这是标题\n\n```text\n不应把代码中的文字当成结论。\n```\n\n    不应把缩进代码当成结论。\n\n- 必须保留适用条件：\n  仅对具备编程基础的学习者适用。\n\n| 方法 | 条件 |\n| --- | --- |\n| 项目驱动 | 需要编程基础 |'
    candidates=checks.claim_candidates(answer)
    assert len(candidates)==2
    assert candidates[0]['text']=='- 必须保留适用条件：\n  仅对具备编程基础的学习者适用。'
    assert '| 方法 | 条件 |' in candidates[1]['text']
    assert all('代码' not in c['text'] and '这是标题' not in c['text'] for c in candidates)


def test_oversized_candidate_is_not_split_from_its_later_condition():
    answer='- 建议如下：'+'完整说明。'*100+'\n  但上述建议仅适用于具备编程基础的学习者。\n\n- 每天检查自己的薄弱知识点。'
    candidates=checks.claim_candidates(answer)
    assert len(candidates)==1
    assert candidates[0]['text']=='- 每天检查自己的薄弱知识点。'


@pytest.mark.parametrize('identity',['p999',1,None,{'id':'p1'}])
def test_invalid_candidate_ids_do_not_fall_back_to_invented_quotes(setup,identity):
    with pytest.raises(ValueError,match='未提取到'):
        checks.extract_claims(setup.answer,{'claims':[{'candidate_id':identity,'quote':setup.quotes[0]}]},setup.sources)


def test_candidate_model_flow_uses_two_calls_and_original_blocks(setup):
    s=setup
    answer='## 新手学习\n\n- 新手必须先学完理论才能开始实践 [1]。\n- 没有提供每天十小时能提高成绩的证据。'
    context_id=s.service.offer('列表格式回归',{'answer':answer,'sources':s.sources})
    s.service.context(context_id)
    s.extracted.clear();s.extracted.update({'claims':[{'candidate_id':'p1'},{'candidate_id':'p2'}]})
    s.reviewed.clear();s.reviewed.update({'reviews':[{'claim_id':'c1','analysis':'核对限定条件。','evidence':[]},{'claim_id':'c2','analysis':'资料不足。','evidence':[]}]})
    job=completed(s.service,s.service.start(context_id,False)['id'])
    assert job['status']=='completed' and job['model_calls']==2
    calls=s.client.chat.completions.create.call_args_list
    extraction=json.loads(calls[0].kwargs['messages'][1]['content'])
    assert extraction['candidates'][0]['candidate_id']=='p1'
    review=json.loads(calls[1].kwargs['messages'][1]['content'])
    assert review['claims'][0]['text']==checks.claim_candidates(answer)[0]['text']
    assert review['claims'][0]['section']=='新手学习'
    assert all(answer[c['start_offset']:c['end_offset']]==c['text'] for c in job['claims'])


def test_completed_result_remains_exportable_when_final_save_fails(setup,monkeypatch):
    s=setup;save=s.service._save
    def failing(group,value):
        if value.get('status')=='completed':raise OSError('disk full')
        return save(group,value)
    monkeypatch.setattr(s.service,'_save',failing)
    job=start(s);assert job['status']=='completed' and not job['persisted']
    assert any('重启会丢失' in warning for warning in job['warnings'])
    assert len(s.service.get()['checks'])==1
    assert json.loads(s.service.export(job['id'],'json')['data'])['persisted'] is False
    assert s.service.active is None


def test_supplement_does_not_reuse_invalid_original_reference_ids(setup):
    s=setup;answer=s.answer.replace('[99]','[2]');claims,_=checks.extract_claims(answer,{'claims':[{'quote':quote} for quote in answer.split('\n\n')]},s.sources)
    job={'sources':copy.deepcopy(s.sources),'warnings':[]};s.service._supplement(job,claims)
    assert [source['citation_id'] for source in job['sources']]==[1,3,4]
    s.factory.assert_not_called()
