import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.request import Request, urlopen

import pytest
from src.models import SearchResult
from src.task_control import TaskControl, TaskCancelled, check_cancelled, control_scope, controlled_sleep, controlled_batch
from webui.pipeline_jobs import PipelineJobs, STAGES


def finished(manager, job_id):
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        job=manager.get(job_id)
        if job.get('finished_at') and manager.active_id!=job_id:
            return job
        time.sleep(.01)
    raise AssertionError('Job did not release its resources')


def historical(status='failed',phase='search',**values):
    result={'id':'old','keyword':'排球少年','count':2,'requested_count':2,'status':status,'phase':phase,
        'stage':0,'stages':STAGES,'logs':['old log'],'warnings':[],'results':[], 'documents':[],
        'stats':{},'failure':'old failure','selected_ids':[], 'started_at':100,'finished_at':110}
    result.update(values)
    return result


def preview(manager):
    note=SearchResult('https://www.xiaohongshu.com/explore/one','one','预览笔记','作者')
    with patch.object(manager,'_execute',side_effect=lambda id:manager.update(id,status='awaiting_confirmation',results=[asdict(note)])):
        return finished(manager,manager.start('预览关键词',1)['id'])


def test_cancel_running_waits_for_current_request_before_allowing_another_job(tmp_path):
    manager=PipelineJobs(threading.Lock(),tmp_path/'jobs.json')
    entered,release=threading.Event(),threading.Event()
    def work(id):
        manager.stage(id,0);entered.set();release.wait(3);check_cancelled()
        pytest.fail('cancelled task continued')
    with patch.object(manager,'_execute',side_effect=work):
        job=manager.start('one',1);assert entered.wait(1)
        assert manager.cancel(job['id'])['status']=='cancelling'
        with pytest.raises(RuntimeError):manager.start('two',1)
        assert manager.active_id==job['id']
        release.set();result=finished(manager,job['id'])
    assert result['status']=='cancelled' and result['failure']==''
    assert not manager.controls
    restored=PipelineJobs(threading.Lock(),tmp_path/'jobs.json')
    assert restored.get(job['id'])['status']=='cancelled'


def test_cancel_preview_blocks_confirmation_and_preserves_original_results():
    manager=PipelineJobs(threading.Lock());job=preview(manager)
    assert manager.cancel(job['id'])['status']=='cancelled'
    with pytest.raises(ValueError):manager.confirm(job['id'],['one'])
    assert manager.get(job['id'])['results']==[{key:value for key,value in item.items() if key in SearchResult.__dataclass_fields__} for item in job['results']]
    assert manager.get(job['id'])['can_retry']


def test_cancellation_interrupts_sleep_without_waiting_full_delay():
    manager=PipelineJobs(threading.Lock());entered=threading.Event()
    def work(id):manager.stage(id,0);entered.set();controlled_sleep(30)
    with patch.object(manager,'_execute',side_effect=work):
        job=manager.start('one',1);assert entered.wait(1);started=time.monotonic()
        manager.cancel(job['id']);assert finished(manager,job['id'])['status']=='cancelled'
    assert time.monotonic()-started<1


def test_cancel_waiting_for_kb_lock_does_not_release_another_owners_lock():
    kb_lock=threading.Lock();kb_lock.acquire()
    manager=PipelineJobs(threading.Lock(),kb_lock=kb_lock)
    job=preview(manager)
    try:
        with patch.object(manager,'_execute') as execute:
            manager.confirm(job['id'],['one']);manager.cancel(job['id'])
            assert finished(manager,job['id'])['status']=='cancelled'
        execute.assert_not_called();assert kb_lock.locked()
    finally:kb_lock.release()


def test_cancel_refused_once_commit_starts_and_documents_remain_saved():
    manager=PipelineJobs(threading.Lock());entered,release=threading.Event(),threading.Event()
    def work(id):
        manager._begin_commit(id);manager.stage(id,4);entered.set();release.wait(3)
        manager.update(id,status='completed',documents=[{'post_id':'one','path':'safe.md'}])
    with patch.object(manager,'_execute',side_effect=work):
        job=manager.start('one',1);assert entered.wait(1)
        try:
            assert not manager.get(job['id'])['can_cancel']
            with pytest.raises(RuntimeError,match='入库'):manager.cancel(job['id'])
        finally:release.set()
        result=finished(manager,job['id'])
    assert result['status']=='completed' and len(result['documents'])==1


def test_search_retry_creates_new_preview_without_automatic_import():
    browser=MagicMock();browser.search.return_value=[SearchResult('https://www.xiaohongshu.com/explore/one','one','标题','作者')]
    manager=PipelineJobs(threading.Lock(),browser=browser);manager.jobs['old']=historical()
    result=finished(manager,manager.retry('old')['id'])
    assert result['status']=='awaiting_confirmation' and result['phase']=='search'
    assert result['parent_id']=='old' and result['selected_ids']==[]
    assert manager.get('old')['logs']==['old log'];browser.scrape.assert_not_called()


def test_retry_import_processes_only_confirmed_unsaved_posts():
    manager=PipelineJobs(threading.Lock())
    manager.jobs['old']=historical('partial','import',results=[{'post_id':'one'},{'post_id':'two'},{'post_id':'three'}],
        selected_ids=['one','two'],documents=[{'post_id':'one','path':'saved.md'}])
    def work(id):manager.update(id,status='completed')
    with patch.object(manager,'_execute',side_effect=work):
        result=finished(manager,manager.retry('old')['id'])
    assert result['retry_kind']=='missing' and result['selected_ids']==['two']
    assert result['count']==1 and result['requested_count']==2
    assert manager.get('old')['documents'][0]['path']=='saved.md'


def test_retry_saved_documents_repairs_indices_without_scraping_or_ai(tmp_path):
    root=tmp_path/'output/knowledge_base';path=root/'categories/music/one.md';path.parent.mkdir(parents=True);path.write_text('saved content')
    browser=MagicMock();manager=PipelineJobs(threading.Lock(),browser=browser)
    manager.jobs['old']=historical('failed','import',selected_ids=['one'],documents=[{'post_id':'one','path':path.relative_to(tmp_path).as_posix()}])
    graph=MagicMock();graph._export_from_files.return_value={'nodes':[],'edges':[]}
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path),patch('src.kb_agent.indexer.build_index',return_value={'chunks_added':1}) as index, \
         patch('src.kb_agent.image_indexer.build_image_index'),patch('src.knowledge_base.graph.KnowledgeGraph',return_value=graph), \
         patch('src.knowledge_base.graph.GRAPH_JSON_PATH',root/'graph_viz.json'),patch('src.classify.formatter.format_posts') as ai:
        result=finished(manager,manager.retry('old')['id'])
    assert result['status']=='completed' and result['retry_kind']=='repair'
    assert index.call_args.kwargs['refresh_paths']==[path]
    browser.search.assert_not_called();browser.scrape.assert_not_called();ai.assert_not_called()
    assert path.read_text()=='saved content'


def test_repair_rejects_paths_outside_kb_and_keeps_external_file(tmp_path):
    external=tmp_path/'outside.md';external.write_text('do not change')
    manager=PipelineJobs(threading.Lock());manager.jobs['old']=historical('failed','import',selected_ids=['one'],documents=[{'post_id':'one','path':'outside.md'}])
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path),patch('src.kb_agent.indexer.build_index') as index:
        result=finished(manager,manager.retry('old')['id'])
    assert result['status']=='failed';index.assert_not_called();assert external.read_text()=='do not change'


def test_again_search_completed_task_requires_fresh_confirmation():
    browser=MagicMock();browser.search.return_value=[SearchResult('https://www.xiaohongshu.com/explore/new','new','新笔记','作者')]
    manager=PipelineJobs(threading.Lock(),browser=browser);manager.jobs['old']=historical('completed','import',selected_ids=['one'],documents=[{'post_id':'one'}])
    result=finished(manager,manager.retry('old',mode='search')['id'])
    assert result['phase']=='search' and result['status']=='awaiting_confirmation' and result['documents']==[]
    browser.scrape.assert_not_called()


def test_restart_recovers_running_and_cancelling_and_preserves_preview(tmp_path):
    storage=tmp_path/'jobs.json';storage.write_text(json.dumps({status:historical(status,id=status) for status in ['running','cancelling','awaiting_confirmation']}))
    manager=PipelineJobs(threading.Lock(),storage)
    assert manager.get('running')['status']=='failed'
    assert manager.get('cancelling')['status']=='cancelled'
    assert manager.get('awaiting_confirmation')['status']=='awaiting_confirmation'
    assert manager.active_id is None
    assert json.loads(storage.read_text(encoding='utf-8'))['running']['status']=='failed'


def test_history_filters_paginates_and_does_not_send_full_notes_or_logs():
    manager=PipelineJobs(threading.Lock())
    for i in range(25):manager.jobs[str(i)]=historical('failed' if i%2 else 'completed',id=str(i),keyword='排球 '+str(i))
    result=manager.history('排球','failed',page=2,page_size=5)
    assert result['total']==12 and result['pages']==3 and len(result['items'])==5
    assert [item['id'] for item in result['items']]==['13','11','9','7','5']
    assert all('logs' not in item and 'results' not in item for item in result['items'])


def test_retry_history_is_bounded_to_200_entries():
    manager=PipelineJobs(threading.Lock())
    for i in range(200):manager.jobs[str(i)]=historical(id=str(i))
    with patch.object(manager,'_execute',side_effect=lambda id:manager.update(id,status='completed')):
        result=finished(manager,manager.retry('199')['id'])
    assert len(manager.jobs)==200 and '199' in manager.jobs and '0' not in manager.jobs
    assert result['parent_id']=='199'


def test_controlled_batch_preserves_order_and_reports_progress():
    progress=[];control=TaskControl(lambda *args:progress.append(args))
    with control_scope(control):results=controlled_batch([3,1,2],lambda i:i*2,2,'分类',lambda i:i)
    assert results==[6,2,4] and progress[-1]==('分类',3,3)


def test_batch_cancel_does_not_start_queued_api_calls_and_drains_current_call():
    entered,release=threading.Event(),threading.Event();calls=[];control=TaskControl()
    def request(item):calls.append(item);entered.set();release.wait(3);return item
    def batch():
        with control_scope(control):return controlled_batch(list(range(20)),request,1,'AI',lambda i:i)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(batch);assert entered.wait(1);control.event.set()
        assert not future.done();release.set()
        with pytest.raises(TaskCancelled):future.result(timeout=2)
    assert calls==[0]


def test_browser_owner_receives_control_and_recovers_after_cancellation():
    from webui.browser_worker import BrowserWorker
    worker=BrowserWorker(idle_seconds=1000);control=TaskControl();entered=threading.Event()
    def search(*args,**kwargs):entered.set();controlled_sleep(30)
    with patch.object(worker,'_open'),patch.object(worker,'_close') as close,patch('src.search.searcher.search_page',side_effect=search):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(worker.search,'one',1,control=control);assert entered.wait(1);control.event.set()
            with pytest.raises(TaskCancelled):future.result(timeout=2)
        assert close.called
        with patch('src.search.searcher.search_page',return_value=[]) as retry:
            assert worker.search('two',1)==[];retry.assert_called_once()


def test_task_apis_cancel_retry_and_history_are_nonblocking(tmp_path):
    from webui import server as app
    manager=PipelineJobs(threading.Lock(),tmp_path/'jobs.json');entered=threading.Event()
    def work(id):manager.stage(id,0);entered.set();controlled_sleep(30)
    http=app.AppServer(('127.0.0.1',0),app.APIHandler);threading.Thread(target=http.serve_forever,daemon=True).start()
    base=f'http://127.0.0.1:{http.server_port}'
    def post(path,payload):
        with urlopen(Request(base+path,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'}),timeout=2) as response:return json.load(response)
    try:
        with patch.object(app,'_COLLECTION_JOBS',manager),patch.object(manager,'_execute',side_effect=work):
            job=post('/api/collection',{'keyword':'test','count':2});assert entered.wait(1)
            with urlopen(base+'/api/tasks?status=active',timeout=2) as response:assert json.load(response)['total']==1
            assert post('/api/tasks/cancel',{'id':job['id']})['status'] in ('cancelling','cancelled')
            assert finished(manager,job['id'])['status']=='cancelled'
        with patch.object(app,'_COLLECTION_JOBS',manager),patch.object(manager,'_execute',side_effect=lambda id:manager.update(id,status='awaiting_confirmation')):
            retry=post('/api/tasks/retry',{'id':job['id'],'mode':'search'})
            assert finished(manager,retry['id'])['status']=='awaiting_confirmation'
            assert manager.get(retry['id'])['parent_id']==job['id']
    finally:http.shutdown();http.server_close()


def test_repeated_retry_skips_documents_saved_by_previous_attempt():
    manager=PipelineJobs(threading.Lock())
    manager.jobs['old']=historical('partial','import',selected_ids=['one','two'],documents=[{'post_id':'one','path':'one.md'}])
    manager.jobs['child']=historical('completed','import',id='child',parent_id='old',selected_ids=['two'],documents=[{'post_id':'two','path':'two.md'}])
    with patch.object(manager,'_repair',side_effect=lambda id:manager.update(id,status='completed')) as repair,patch.object(manager,'_execute') as execute:
        result=finished(manager,manager.retry('old')['id'])
    assert result['retry_kind']=='repair' and len(result['documents'])==2
    repair.assert_called_once();execute.assert_not_called()
