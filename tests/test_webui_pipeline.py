import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.request import Request, urlopen

import pytest

from src.models import SearchResult, XHSPost, ClassifiedPost
from webui.pipeline_jobs import PipelineJobs, refresh_catalog
from webui.server import APIHandler, AppServer


def wait_finished(manager, job_id):
    for _ in range(300):
        job = manager.get(job_id)
        if job.get('finished_at'):
            return job
        time.sleep(.01)
    raise AssertionError('job did not finish')


def test_full_pipeline_preserves_old_docs_and_returns_readable_documents(tmp_path):
    from src.knowledge_base.builder import build_knowledge_base
    kb = tmp_path / 'output/knowledge_base'
    old = kb / 'categories/old/old.md'
    old.parent.mkdir(parents=True)
    old.write_text('---\ntitle: "Existing"\ncategory: "old"\n---\n\n## 正文\nKeep this content.', encoding='utf-8')
    post = XHSPost('https://www.xiaohongshu.com/explore/abc', 'abc', 'New note', 'A' * 120, 'Author', ocr_text='OCR content')
    result = SearchResult(post.url, post.post_id, post.title, post.author_name)
    classified = ClassifiedPost(post, 'new', summary='New summary')
    manager = PipelineJobs(threading.Lock())
    graph = MagicMock()
    graph._export_from_files.return_value = {'nodes': [], 'edges': []}
    with patch('webui.pipeline_jobs.PROJECT_ROOT', tmp_path), \
         patch('src.search.searcher.search', return_value=[result]), \
         patch('src.scrape.scraper.scrape_from_results', return_value=[post]) as scrape, \
         patch('src.classify.formatter.format_posts', return_value=[post]), \
         patch('src.classify.classifier.classify_posts', return_value=[classified]), \
         patch('src.knowledge_base.builder.build_knowledge_base', side_effect=lambda posts, **kwargs: build_knowledge_base(posts, kb, **kwargs)), \
         patch('src.kb_agent.indexer.build_index', return_value={'chunks_added': 4}) as index, \
         patch('src.kb_agent.image_indexer.build_image_index', return_value=1), \
         patch('src.knowledge_base.graph.KnowledgeGraph', return_value=graph), \
         patch('src.knowledge_base.graph.GRAPH_JSON_PATH', kb / 'graph_viz.json'):
        preview = wait_finished(manager, manager.start('keyword', 1)['id'])
        assert preview['status'] == 'awaiting_confirmation'
        scrape.assert_not_called()
        job = wait_finished(manager, manager.confirm(preview['id'], ['abc'])['id'])
    assert job['status'] == 'completed', job
    assert job['documents'][0]['category'] == 'new'
    assert (tmp_path / job['documents'][0]['path']).is_file()
    assert 'Keep this content.' in old.read_text(encoding='utf-8')
    assert json.loads((kb / 'metadata.json').read_text(encoding='utf-8'))['total_posts'] == 2
    assert 'Existing' in (kb / 'INDEX.md').read_text(encoding='utf-8')
    assert index.call_args.kwargs['refresh_paths']
    assert scrape.call_args.kwargs['resume'] is False
    assert manager.active_id is None


def test_browser_failure_is_visible_and_lock_is_released():
    manager = PipelineJobs(threading.Lock())
    with patch('src.search.searcher.search', side_effect=RuntimeError('requires login')):
        job = wait_finished(manager, manager.start('keyword', 1)['id'])
    assert job['status'] == 'failed'
    assert 'requires login' in job['failure']
    assert not manager.browser_lock.locked()


def test_background_job_endpoint_and_duplicate_protection():
    manager = PipelineJobs(threading.Lock())
    started, release = threading.Event(), threading.Event()
    def slow_execute(job_id):
        manager.stage(job_id, 0)
        started.set()
        release.wait(3)
        manager.update(job_id, status='completed')
    server = AppServer(('127.0.0.1', 0), APIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with patch('webui.server._COLLECTION_JOBS', manager), patch.object(manager, '_execute', side_effect=slow_execute):
            request = Request(base + '/api/collection', data=b'{"keyword":"test","count":1}', headers={'Content-Type':'application/json'})
            with urlopen(request, timeout=2) as response:
                job = json.load(response)
            assert started.wait(1)
            with pytest.raises(RuntimeError, match='正在运行'):
                manager.start('another', 1)
            with urlopen(base + '/api/collection?id=' + job['id'], timeout=1) as response:
                assert json.load(response)['status'] == 'running'
            with urlopen(base + '/', timeout=1) as response:
                assert response.status == 200
            release.set()
            assert wait_finished(manager, job['id'])['status'] == 'completed'
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_job_errors_redact_api_key():
    manager = PipelineJobs(threading.Lock())
    with patch('src.config.get_config', return_value=SimpleNamespace(api_key='secret-key')), \
         patch.object(manager, '_execute', side_effect=RuntimeError('bad secret-key')):
        job = wait_finished(manager, manager.start('keyword', 1)['id'])
    assert 'secret-key' not in json.dumps(job)
    assert '[API key]' in job['failure']


def test_refresh_only_replaces_affected_vector_chunks(tmp_path):
    from src.kb_agent.indexer import build_index
    document = tmp_path / 'updated.md'
    document.write_text('---\ntitle: "Updated"\n---\n\n## 正文\nNew version', encoding='utf-8')
    collection = MagicMock()
    collection.count.return_value = 3
    collection.get.return_value = {'ids': ['updated_0', 'updated_1', 'unrelated_0']}
    client = MagicMock()
    client.get_or_create_collection.return_value = collection
    with patch('src.kb_agent.indexer.chromadb.PersistentClient', return_value=client), \
         patch('src.kb_agent.indexer._get_embedding', return_value=[.1]):
        build_index(tmp_path, tmp_path / 'chroma', refresh_paths=[document])
    deleted = collection.delete.call_args.kwargs['ids']
    assert set(deleted) == {'updated_0', 'updated_1'}
    client.delete_collection.assert_not_called()


def test_incremental_image_index_skips_unchanged_images(tmp_path):
    from src.kb_agent.image_indexer import build_image_index, _extract_images, _parse_md
    text = '---\ntitle: "Existing"\nurl: "https://example.com"\ncategory: "old"\n---\n\n## 正文\n' + 'content ' * 20 + '\n## 图片\n![pic](../../images/photo.jpg)'
    (tmp_path / 'post.md').write_text(text, encoding='utf-8')
    context = _extract_images(_parse_md(text)[1])[0][1]
    collection = MagicMock()
    collection.get.return_value = {'ids':['photo'], 'documents':[context], 'metadatas':[{'url':'https://example.com','category':'old'}]}
    client = MagicMock()
    client.get_or_create_collection.return_value = collection
    with patch('src.kb_agent.image_indexer.chromadb.PersistentClient', return_value=client):
        assert build_image_index(tmp_path, tmp_path / 'chroma', incremental=True) == 0
    client.delete_collection.assert_not_called()
    collection.upsert.assert_not_called()


def test_completed_task_restores_after_restart(tmp_path):
    storage = tmp_path / 'jobs.json'
    manager = PipelineJobs(threading.Lock(), storage)
    with patch.object(manager, '_execute', side_effect=lambda job_id: manager.update(job_id, status='completed')):
        job = wait_finished(manager, manager.start('keyword', 1)['id'])
    restored = PipelineJobs(threading.Lock(), storage)
    assert restored.get()['id'] == job['id']
    assert restored.get()['status'] == 'completed'


def test_interrupted_task_is_not_restored_as_forever_running(tmp_path):
    storage = tmp_path / 'jobs.json'
    storage.write_text(json.dumps({'test':{'id':'test','status':'running','documents':[]}}), encoding='utf-8')
    restored = PipelineJobs(threading.Lock(), storage)
    assert restored.active_id is None
    assert restored.get()['status'] == 'failed'
    assert '中断' in restored.get()['failure']
