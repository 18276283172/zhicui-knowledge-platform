import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from src.models import XHSPost, ClassifiedPost, SearchResult
from src.knowledge_base.builder import build_knowledge_base
from src.knowledge_base.note_identity import existing_notes, note_id
from src.knowledge_base.import_guard import import_guard
from webui.pipeline_jobs import PipelineJobs

OLD='123456780000000000000001'
NEW='123456780000000000000002'


def classified(id=OLD,title='旧标题',category='原分类'):
    return ClassifiedPost(XHSPost('https://www.xiaohongshu.com/explore/'+id,id,title,'这是一篇有意义的笔记正文。'*12,'作者'),category,summary='摘要')


def legacy(root,id=OLD,title='手动编辑后的旧标题'):
    path=root/'categories/旧分类/legacy.md';path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(f'---\ntitle: "{title}"\nurl: "https://www.xiaohongshu.com/discovery/item/{id}?xsec_token=changing-token&source=web"\ncategory: "旧分类"\n---\n\n## 正文\n保留这段手动编辑内容。\n',encoding='utf-8')
    return path


def wait(manager,id):
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        result=manager.get(id)
        if result.get('finished_at') and manager.active_id!=id:return result
        time.sleep(.01)
    raise AssertionError('Task did not finish')


def search_result(id):
    return SearchResult('https://www.xiaohongshu.com/explore/'+id+'?xsec_token=different',id,'搜索新标题'+id[-1],'作者')


def fingerprint(root):
    return {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


@pytest.mark.parametrize('url',[f'https://www.xiaohongshu.com/explore/{OLD}?xsec_token=a',f'https://xiaohongshu.com/discovery/item/{OLD}/#anchor'])
def test_source_url_variants_identify_the_same_note(url):
    assert note_id(url=url)==OLD


@pytest.mark.parametrize('url',[f'https://example.com/explore/{OLD}',f'https://www.xiaohongshu.com.evil.test/explore/{OLD}','https://www.xiaohongshu.com/explore/../outside'])
def test_arbitrary_hosts_or_paths_do_not_identify_notes(url):
    assert note_id(url=url)==''


def test_legacy_url_metadata_is_recognized_without_migrating_old_files(tmp_path):
    path=legacy(tmp_path);before=path.read_bytes();known=existing_notes(tmp_path)
    assert known[OLD]['path']==path and known[OLD]['title']=='手动编辑后的旧标题'
    assert path.read_bytes()==before


def test_unknown_eight_character_suffix_is_never_used_as_full_identity(tmp_path):
    path=tmp_path/'categories/old/title_12345678.md';path.parent.mkdir(parents=True)
    path.write_text('---\ntitle: "Unknown"\n---\n同名文章正文。',encoding='utf-8')
    assert existing_notes(tmp_path)=={}
    build_knowledge_base([classified()],tmp_path)
    assert len(list((tmp_path/'categories').rglob('*.md')))==4 # 2 documents, 2 category indexes


def test_repeat_build_preserves_document_and_catalog_bytes(tmp_path):
    build_knowledge_base([classified()],tmp_path);before=fingerprint(tmp_path);report={}
    build_knowledge_base([classified(title='完全不同的新标题',category='新分类')],tmp_path,report)
    assert fingerprint(tmp_path)==before
    assert report['saved']==[] and report['skipped'][0]['post_id']==OLD


def test_legacy_note_stays_in_its_edited_category_and_body_is_preserved(tmp_path):
    path=legacy(tmp_path);before=path.read_bytes();report={}
    build_knowledge_base([classified(title='站点新标题',category='另一个分类')],tmp_path,report)
    assert path.read_bytes()==before and report['saved']==[]
    assert len([p for p in (tmp_path/'categories').rglob('*.md') if not p.name.startswith('_')])==1


def test_same_title_and_first_eight_id_characters_still_produce_two_documents(tmp_path):
    build_knowledge_base([classified(OLD,title='同名'),classified(NEW,title='同名')],tmp_path)
    documents=[p for p in (tmp_path/'categories').rglob('*.md') if not p.name.startswith('_')]
    assert len(documents)==2
    assert {note_id(p.stem.split('_')[-1]) for p in documents}=={OLD,NEW}
    assert len(existing_notes(tmp_path))==2


def test_duplicate_ids_in_one_batch_saved_once_and_metadata_counts_are_correct(tmp_path):
    report={};build_knowledge_base([classified(),classified(title='重复'),classified(NEW)],tmp_path,report)
    assert len(report['saved'])==2 and report['skipped'][0]['reason']=='duplicate_batch'
    assert json.loads((tmp_path/'metadata.json').read_text(encoding='utf-8'))['total_posts']==2


def test_appending_new_note_preserves_existing_note_and_full_catalog(tmp_path):
    build_knowledge_base([classified()],tmp_path);old_path=existing_notes(tmp_path)[OLD]['path'];before=old_path.read_bytes()
    build_knowledge_base([classified(NEW,category='新分类')],tmp_path)
    assert old_path.read_bytes()==before
    assert json.loads((tmp_path/'metadata.json').read_text(encoding='utf-8'))['total_posts']==2
    assert '原分类' in (tmp_path/'INDEX.md').read_text(encoding='utf-8')


def test_deleting_document_removes_it_from_dedup_inventory_and_permits_reimport(tmp_path):
    build_knowledge_base([classified()],tmp_path);existing_notes(tmp_path)[OLD]['path'].unlink()
    assert OLD not in existing_notes(tmp_path)
    report={};build_knowledge_base([classified(title='再采集')],tmp_path,report)
    assert len(report['saved'])==1 and report['skipped']==[]


def test_another_document_writer_is_rejected_before_overwriting_any_files(tmp_path):
    build_knowledge_base([classified()],tmp_path);before=fingerprint(tmp_path)
    with import_guard(tmp_path):
        with pytest.raises(RuntimeError,match='另一个进程'):build_knowledge_base([classified(NEW)],tmp_path)
    assert fingerprint(tmp_path)==before


def test_preview_defaults_are_based_on_current_files_and_refresh_after_deletion(tmp_path):
    root=tmp_path/'output/knowledge_base';path=legacy(root)
    browser=MagicMock();browser.search.return_value=[search_result(OLD),search_result(NEW),search_result(NEW)]
    manager=PipelineJobs(threading.Lock(),browser=browser,kb_lock=threading.Lock())
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path):
        job=wait(manager,manager.start('搜索',3)['id'])
        assert len(job['results'])==2 and job['stats']['repeated_results']==1
        assert job['stats']['existing']==1 and job['stats']['new']==1
        assert job['results'][0]['already_in_kb'] and not job['results'][1]['already_in_kb']
        assert job['results'][0]['existing_document']['path']==path.relative_to(tmp_path).as_posix()
        path.unlink();refreshed=manager.get(job['id'])
        assert refreshed['stats']['existing']==0 and refreshed['stats']['new']==2


def test_all_existing_confirmation_skips_browser_ocr_ai_and_index_even_without_key(tmp_path):
    legacy(tmp_path/'output/knowledge_base');browser=MagicMock();browser.search.return_value=[search_result(OLD)]
    manager=PipelineJobs(threading.Lock(),browser=browser,kb_lock=threading.Lock())
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path),patch('src.config.get_config',return_value=SimpleNamespace(api_key='')), \
         patch('src.classify.formatter.format_posts') as ai,patch('src.kb_agent.indexer.build_index') as index:
        preview=wait(manager,manager.start('搜索',1)['id'])
        result=wait(manager,manager.confirm(preview['id'],[OLD])['id'])
    assert result['status']=='completed' and result['stats']['saved']==0 and result['stats']['skipped_existing']==1
    browser.scrape.assert_not_called();ai.assert_not_called();index.assert_not_called()


def test_note_imported_after_preview_is_skipped_at_confirmation(tmp_path):
    browser=MagicMock();browser.search.return_value=[search_result(OLD)];manager=PipelineJobs(threading.Lock(),browser=browser,kb_lock=threading.Lock())
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path):
        preview=wait(manager,manager.start('搜索',1)['id']);assert not preview['results'][0]['already_in_kb']
        path=legacy(tmp_path/'output/knowledge_base');before=path.read_bytes()
        result=wait(manager,manager.confirm(preview['id'],[OLD])['id'])
    assert result['status']=='completed' and result['stats']['skipped_existing']==1
    assert path.read_bytes()==before;browser.scrape.assert_not_called()


def test_mixed_confirmation_scrapes_and_calls_ai_only_for_new_note(tmp_path):
    root=tmp_path/'output/knowledge_base';old_path=legacy(root);old_bytes=old_path.read_bytes()
    browser=MagicMock();browser.search.return_value=[search_result(OLD),search_result(NEW)]
    cp=classified(NEW,title='新笔记');browser.scrape.return_value=[cp.post,cp.post]
    manager=PipelineJobs(threading.Lock(),browser=browser,kb_lock=threading.Lock());graph=MagicMock();graph._export_from_files.return_value={'nodes':[],'edges':[]}
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path),patch('src.classify.formatter.format_posts',side_effect=lambda posts,**kw:posts) as format_ai, \
         patch('src.classify.classifier.classify_posts',return_value=[cp]) as classify_ai, \
         patch('src.knowledge_base.builder.build_knowledge_base',side_effect=lambda posts,**kw:build_knowledge_base(posts,root,**kw)), \
         patch('src.kb_agent.indexer.build_index',return_value={'chunks_added':1}) as index,patch('src.kb_agent.image_indexer.build_image_index'), \
         patch('src.knowledge_base.graph.KnowledgeGraph',return_value=graph),patch('src.knowledge_base.graph.GRAPH_JSON_PATH',root/'graph_viz.json'):
        preview=wait(manager,manager.start('混合',2)['id']);result=wait(manager,manager.confirm(preview['id'],[OLD,NEW])['id'])
    assert result['status']=='completed',result
    assert result['stats']['saved']==1 and result['stats']['skipped_existing']==1 and result['stats']['confirmed']==2
    assert result['stats']['scraped']==1
    assert [item.post_id for item in browser.scrape.call_args.args[0]]==[NEW]
    assert len(format_ai.call_args.args[0])==len(classify_ai.call_args.args[0])==1
    assert len(index.call_args.kwargs['refresh_paths'])==1
    assert old_path.read_bytes()==old_bytes and len(existing_notes(root))==2


def test_saving_rechecks_notes_written_by_another_process_during_ai_work(tmp_path):
    root=tmp_path/'output/knowledge_base';cp=classified(NEW);browser=MagicMock();browser.search.return_value=[search_result(NEW)];browser.scrape.return_value=[cp.post]
    manager=PipelineJobs(threading.Lock(),browser=browser,kb_lock=threading.Lock())
    def classify(*args,**kwargs):legacy(root,id=NEW,title='另一进程已保存');return [cp]
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path),patch('src.classify.formatter.format_posts',side_effect=lambda posts,**kw:posts), \
         patch('src.classify.classifier.classify_posts',side_effect=classify), \
         patch('src.knowledge_base.builder.build_knowledge_base',side_effect=lambda posts,**kw:build_knowledge_base(posts,root,**kw)), \
         patch('src.kb_agent.indexer.build_index') as index:
        preview=wait(manager,manager.start('竞争',1)['id']);result=wait(manager,manager.confirm(preview['id'],[NEW])['id'])
    assert result['status']=='completed' and result['stats']['saved']==0 and result['stats']['skipped_existing']==1
    assert existing_notes(root)[NEW]['title']=='另一进程已保存';index.assert_not_called()


def test_preview_refresh_does_not_deadlock_or_claim_freshness_during_kb_mutation(tmp_path):
    browser=MagicMock();browser.search.return_value=[search_result(OLD)];lock=threading.Lock();manager=PipelineJobs(threading.Lock(),browser=browser,kb_lock=lock)
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path):
        preview=wait(manager,manager.start('搜索',1)['id']);lock.acquire()
        try:assert manager.get(preview['id'])['inventory_pending']
        finally:lock.release()


def test_retry_partial_mixed_task_repairs_new_documents_and_preserves_skipped_notes(tmp_path):
    from tests.test_task_management import historical
    root=tmp_path/'output/knowledge_base';legacy(root)
    manager=PipelineJobs(threading.Lock())
    manager.jobs['old']=historical('partial','import',selected_ids=[OLD,NEW],skipped_documents=[{'post_id':OLD}],documents=[{'post_id':NEW,'path':'new.md'}])
    with patch('webui.pipeline_jobs.PROJECT_ROOT',tmp_path),patch.object(manager,'_repair',side_effect=lambda id:manager.update(id,status='completed')) as repair,patch.object(manager,'_execute') as execute:
        result=wait(manager,manager.retry('old')['id'])
    assert result['retry_kind']=='repair' and result['documents'][0]['post_id']==NEW
    repair.assert_called_once();execute.assert_not_called()


def test_unknown_existing_file_at_target_name_is_preserved(tmp_path):
    path=tmp_path/f'categories/原分类/旧标题_{OLD}.md';path.parent.mkdir(parents=True)
    path.write_text('用户已有文档，缺少来源信息。',encoding='utf-8');before=path.read_bytes()
    with pytest.raises(RuntimeError,match='保留原文档'):build_knowledge_base([classified()],tmp_path)
    assert path.read_bytes()==before


def test_cli_run_filters_existing_notes_and_cross_keyword_duplicates_before_scraping(tmp_path):
    from argparse import Namespace
    from src.cli import cmd_run
    legacy(tmp_path/'output/knowledge_base');cp=classified(NEW)
    config=SimpleNamespace(llm_max_workers=1,scrape_max_concurrent=1,project_root=tmp_path,image_search_enabled=False)
    with patch('src.cli.get_config',return_value=config),patch('src.cli.add_file_handler'), \
         patch('src.search.searcher.search_batch',return_value={'one':[search_result(OLD),search_result(NEW)],'two':[search_result(NEW)]}), \
         patch('src.scrape.scraper.scrape_posts_parallel',return_value=[cp.post]) as scrape, \
         patch('src.classify.formatter.format_content',side_effect=lambda post:post),patch('src.classify.classifier.classify_post',return_value=cp), \
         patch('src.knowledge_base.builder.build_knowledge_base',return_value=tmp_path/'output/knowledge_base'),patch('src.knowledge_base.graph.KnowledgeGraph'):
        cmd_run(Namespace(keywords='one,two',count=2,no_headless=False,no_resume=False))
    assert scrape.call_args.args[0]==[search_result(NEW).url]


def test_relative_index_path_and_absolute_manager_path_share_live_vector_store(tmp_path,monkeypatch):
    from webui.kb_manager import KnowledgeBaseManager
    from src.kb_agent.indexer import build_index,COLLECTION_NAME
    from src.kb_agent.rag_engine import semantic_search
    monkeypatch.chdir(tmp_path)
    root=tmp_path/'output/knowledge_base';old=legacy(root)
    embedding=lambda text:[1.,float(len(text)%7),.5]
    manager=KnowledgeBaseManager(tmp_path,embed=embedding)
    manager._index_document(manager._client(),old)
    report={}
    with patch('src.config.Config.load_categories',return_value={}):
        build_knowledge_base([classified(NEW)],root,report)
    with patch('src.kb_agent.indexer._get_embedding',side_effect=embedding):
        build_index(kb_dir=root,chroma_dir=Path('output/chroma_db'),refresh_paths=[report['saved'][0]['path']])
    collection=manager._client().get_collection(COLLECTION_NAME)
    stored=collection.get(include=['metadatas','embeddings'])
    assert len(stored['ids'])==collection.count() and collection.count()>=2
    assert len({meta['url'].split('?')[0] for meta in stored['metadatas']})==2
    with patch('src.kb_agent.rag_engine.CHROMA_DIR',Path('output/chroma_db')),patch('src.kb_agent.rag_engine._get_embedding',side_effect=embedding):
        assert len(semantic_search('音乐',top_k=2))==2
