import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.models import SearchResult
from webui.pipeline_jobs import PipelineJobs
from webui.browser_worker import BrowserWorker


def ready(manager, job_id):
    for _ in range(300):
        job=manager.get(job_id)
        if job.get('finished_at'):
            return job
        time.sleep(.01)
    raise AssertionError('task never finished')


def test_preview_never_scrapes_or_writes_knowledge_base():
    browser=MagicMock()
    browser.search.return_value=[SearchResult('https://www.xiaohongshu.com/explore/one','one','Preview','Author')]
    manager=PipelineJobs(threading.Lock(),browser=browser)
    with patch('src.knowledge_base.builder.build_knowledge_base') as build:
        job=ready(manager,manager.start('keyword',1)['id'])
    assert job['status']=='awaiting_confirmation'
    assert job['documents']==[]
    assert job['stats']['found']==1
    browser.scrape.assert_not_called()
    build.assert_not_called()


def test_confirmation_rejects_arbitrary_post_ids_and_empty_selection():
    browser=MagicMock()
    browser.search.return_value=[SearchResult('https://www.xiaohongshu.com/explore/one','one','Preview','Author')]
    manager=PipelineJobs(threading.Lock(),browser=browser)
    job=ready(manager,manager.start('keyword',1)['id'])
    for selection in ([],['someone-else'],'one'):
        with pytest.raises(ValueError):
            manager.confirm(job['id'],selection)
    assert manager.get(job['id'])['status']=='awaiting_confirmation'
    browser.scrape.assert_not_called()


def test_preview_survives_restart_without_auto_import(tmp_path):
    browser=MagicMock()
    browser.search.return_value=[SearchResult('https://www.xiaohongshu.com/explore/one','one','Preview','Author')]
    storage=tmp_path/'jobs.json'
    manager=PipelineJobs(threading.Lock(),storage,browser)
    job=ready(manager,manager.start('keyword',1)['id'])
    restored=PipelineJobs(threading.Lock(),storage,browser)
    assert restored.get(job['id'])['status']=='awaiting_confirmation'
    assert restored.active_id is None
    browser.scrape.assert_not_called()


def test_empty_vector_collection_does_not_load_embedding_model():
    from src.kb_agent.rag_engine import semantic_search,image_search
    client=MagicMock()
    client.get_collection.return_value.count.return_value=0
    with patch('src.kb_agent.rag_engine.chromadb.PersistentClient',return_value=client), \
         patch('src.kb_agent.rag_engine._get_embedding') as embedding:
        assert semantic_search('empty')==[]
        assert image_search('empty')==[]
    embedding.assert_not_called()


def test_semantic_results_are_deduplicated_by_document():
    from src.kb_agent.rag_engine import semantic_search
    collection=MagicMock()
    collection.count.return_value=3
    collection.query.return_value={'ids':[['a0','a1','b0']], 'documents':[['A first','A second','B']],
        'metadatas':[[{'title':'A','path':'a.md'},{'title':'A','path':'a.md'},{'title':'B','path':'b.md'}]], 'distances':[[.1,.2,.3]]}
    client=MagicMock()
    client.get_collection.return_value=collection
    with patch('src.kb_agent.rag_engine.chromadb.PersistentClient',return_value=client), \
         patch('src.kb_agent.rag_engine._get_embedding',return_value=[.1]):
        results=semantic_search('query',top_k=2)
    assert [r['path'] for r in results]==['a.md','b.md']


def test_browser_cache_is_thread_owned_and_cannot_be_mutated_by_callers():
    browser=BrowserWorker(idle_seconds=1000)
    note=SearchResult('https://www.xiaohongshu.com/explore/one','one','Original','Author')
    owners=[]
    def find(*args,**kwargs):
        owners.append(threading.current_thread().name)
        return [note]
    with patch.object(browser,'_open'),patch.object(browser,'_close'), \
         patch('src.search.searcher.search_page',side_effect=find) as search:
        first=browser.search('keyword',1)
        first[0].title='Changed externally'
        second=browser.search('keyword',1)
        browser.close()
    assert second[0].title=='Original'
    assert search.call_count==1
    assert owners==['xhs-browser-owner']


def test_local_embedding_load_never_checks_remote_when_installed(tmp_path):
    from src.kb_agent import indexer
    model_dir=tmp_path/'output/models/models/iic--nlp_gte_sentence-embedding_chinese-small/snapshots/master'
    model_dir.mkdir(parents=True)
    (model_dir/'config.json').write_text('{}')
    (model_dir/'pytorch_model.bin').write_bytes(b'cached')
    model=MagicMock()
    model.get_sentence_embedding_dimension.return_value=512
    with patch.object(indexer,'_embedder',None), \
         patch('src.config.get_config',return_value=SimpleNamespace(project_root=tmp_path)), \
         patch('sentence_transformers.SentenceTransformer',return_value=model) as load, \
         patch('modelscope.snapshot_download') as download:
        assert indexer._get_embedder() is model
    download.assert_not_called()
    assert load.call_args.kwargs['local_files_only'] is True


def test_expired_preview_cache_refreshes_the_page():
    browser=BrowserWorker(idle_seconds=1000)
    old=SearchResult('https://www.xiaohongshu.com/explore/old','old','Old','Author')
    new=SearchResult('https://www.xiaohongshu.com/explore/new','new','New','Author')
    with patch.object(browser,'_open'),patch.object(browser,'_close'), \
         patch('webui.browser_worker.time.monotonic',side_effect=[0,46,46]), \
         patch('src.search.searcher.search_page',side_effect=[[old],[new]]) as search:
        assert browser.search('keyword',1)[0].post_id=='old'
        assert browser.search('keyword',1)[0].post_id=='new'
        browser.close()
    assert search.call_count==2
    assert all(call.kwargs['reuse'] is False for call in search.call_args_list)


def test_confirmation_api_passes_only_the_checked_note():
    import json
    from urllib.request import Request,urlopen
    from webui.server import APIHandler,AppServer
    browser=MagicMock()
    browser.search.return_value=[SearchResult('https://www.xiaohongshu.com/explore/one','one','One','Author'),
                                 SearchResult('https://www.xiaohongshu.com/explore/two','two','Two','Author')]
    browser.scrape.side_effect=RuntimeError('Stop isolated API validation before writing documents')
    manager=PipelineJobs(threading.Lock(),browser=browser)
    server=AppServer(('127.0.0.1',0),APIHandler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    try:
        with patch('webui.server._COLLECTION_JOBS',manager):
            def post(endpoint,payload):
                request=Request(base+endpoint,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
                with urlopen(request,timeout=2) as response:
                    return json.load(response)
            job=ready(manager,post('/api/collection',{'keyword':'keyword','count':2})['id'])
            confirmed=post('/api/collection/confirm',{'id':job['id'],'selected_ids':['two']})
            ready(manager,confirmed['id'])
    finally:
        server.shutdown()
        server.server_close()
    assert [note.post_id for note in browser.scrape.call_args.args[0]]==['two']
