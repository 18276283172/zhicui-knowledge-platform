import json,threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock,patch
from urllib.request import Request,urlopen
from urllib.error import HTTPError

import pytest
from src.kb_agent import indexer,qa
from webui import server as app
from webui.kb_manager import KnowledgeBaseManager
from webui.research_reports import ResearchReports


@pytest.fixture
def setup(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda _:pytest.fail('No embedding needed'))
    folder=manager.categories/'测试';folder.mkdir(parents=True);note=folder/'fixture.md'
    note.write_text('---\ntitle: 人工测试资料\ncategory: 测试\npost_id: fixture001\n---\n\n## 正文\n\n每天进行十分钟节拍器练习，训练目标是保持节奏稳定。',encoding='utf-8')
    cfg=SimpleNamespace(api_key='test',api_base_url='https://example.invalid',api_model='test',api_provider='test',project_root=tmp_path)
    return SimpleNamespace(manager=manager,note=note,config=cfg)


def test_model_status_is_nonblocking_while_loader_holds_lock(monkeypatch):
    monkeypatch.setattr(indexer,'_embedder',None);monkeypatch.setattr(indexer,'_embedder_state',{'state':'loading','error_type':None})
    with indexer._embedder_lock:
        assert indexer.embedding_status()=={'state':'loading','error_type':None}


@pytest.mark.parametrize('state',['loading','failed'])
@pytest.mark.parametrize('method',['graph','rrf','semantic','semantic+rerank','rrf+rerank'])
def test_loading_or_failed_vector_model_uses_keyword_fallback(state,method):
    with patch.object(indexer,'embedding_status',return_value={'state':state}):
        effective,notice=app.retrieval_mode(method)
    assert effective=='keyword' and '关键词' in notice


def test_ready_model_preserves_requested_method():
    with patch.object(indexer,'embedding_status',return_value={'state':'ready'}):
        assert app.retrieval_mode('graph')==('graph','')


def test_remote_model_runs_without_kb_lock_and_keeps_immutable_source(setup):
    s=setup;client=MagicMock()
    def generate(**kwargs):
        assert not s.manager.lock.locked(),'Remote generation must release KB lock'
        s.manager.document('测试/fixture.md')
        assert '十分钟节拍器练习' in kwargs['messages'][1]['content']
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='保持节奏稳定 [1]。'))])
    client.chat.completions.create.side_effect=generate
    with patch.object(qa,'get_config',return_value=s.config),patch.object(qa,'_search_by_method',return_value=[{'path':str(s.note)}]),patch.object(qa,'OpenAI',return_value=client) as factory:
        result=qa.answer_question('怎么练习',rewrite=False,project_root=s.manager.project_root,knowledge_lock=s.manager.lock)
    assert result['sources'] and factory.call_args.kwargs['max_retries']==0
    assert factory.call_args.kwargs['timeout']==45 and not s.manager.lock.locked()


def test_busy_kb_does_not_start_model(setup):
    s=setup
    with s.manager.lock,patch.object(qa,'OpenAI') as client:
        with pytest.raises(RuntimeError,match='正在更新'):
            qa.answer_question('问答',rewrite=False,knowledge_lock=s.manager.lock)
    client.assert_not_called()


def test_empty_evidence_releases_lock_without_generation(setup):
    s=setup
    with patch.object(qa,'get_config',return_value=s.config),patch.object(qa,'_search_by_method',return_value=[]),patch.object(qa,'OpenAI') as client:
        result=qa.answer_question('问答',rewrite=False,knowledge_lock=s.manager.lock)
    assert not result['sources'] and not s.manager.lock.locked();client.assert_not_called()


def test_model_error_keeps_source_and_releases_lock(setup):
    s=setup;client=MagicMock();client.chat.completions.create.side_effect=RuntimeError('model unavailable')
    with patch.object(qa,'get_config',return_value=s.config),patch.object(qa,'_search_by_method',return_value=[{'path':str(s.note)}]),patch.object(qa,'OpenAI',return_value=client):
        result=qa.answer_question('练习',rewrite=False,project_root=s.manager.project_root,knowledge_lock=s.manager.lock)
    assert 'LLM 调用失败' in result['answer'] and result['sources'] and not s.manager.lock.locked()


def test_search_can_run_while_qa_generation_is_waiting(setup):
    s=setup;started=threading.Event();release=threading.Event();client=MagicMock();results=[]
    def generate(**kwargs):
        started.set();release.wait(3)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='测试回答 [1]。'))])
    client.chat.completions.create.side_effect=generate
    with patch.object(qa,'get_config',return_value=s.config),patch.object(qa,'_search_by_method',return_value=[{'path':str(s.note)}]),patch.object(qa,'OpenAI',return_value=client):
        worker=threading.Thread(target=lambda:results.append(qa.answer_question('练习',rewrite=False,project_root=s.manager.project_root,knowledge_lock=s.manager.lock)))
        worker.start();assert started.wait(2)
        assert ResearchReports(s.manager).preview('练习','keyword')['documents']
        release.set();worker.join(3)
    assert results and not s.manager.lock.locked()


def test_http_runtime_and_keyword_fallback_notice(setup):
    s=setup;research=MagicMock();research.preview.return_value={'documents':[],'message':'未找到资料。'}
    with patch.object(app,'_RESEARCH',research),patch.object(app,'_KB_LOCK',s.manager.lock),patch.object(indexer,'embedding_status',return_value={'state':'loading','error_type':None}),patch.object(qa,'answer_question',return_value={'answer':'测试','sources':[]}) as answer:
        http=app.AppServer(('127.0.0.1',0),app.APIHandler);threading.Thread(target=http.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{http.server_port}'
        try:
            assert json.load(urlopen(base+'/api/runtime/status'))['embedding']['state']=='loading'
            data=json.load(urlopen(Request(base+'/api/research/preview',data=json.dumps({'topic':'测试','method':'rrf'}).encode(),headers={'Content-Type':'application/json'})))
            assert data['method']=='keyword' and '初始化' in data['notice']
            research.preview.assert_called_once_with('测试','keyword')
            result=json.load(urlopen(base+'/api/ask?question=test&method=graph'))
            assert result['method']=='keyword' and result['requested_method']=='graph' and result['notice']
            assert answer.call_args.kwargs['knowledge_lock'] is s.manager.lock
        finally:http.shutdown();http.server_close()
