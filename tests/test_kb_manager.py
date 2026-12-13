import json
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from webui.kb_manager import KnowledgeBaseManager
from src.kb_agent.indexer import COLLECTION_NAME
from src.kb_agent.image_indexer import IMAGE_COLLECTION


def embedding(text):
    return [float(sum(map(ord,text))%91+1),1.,0.]


@pytest.fixture
def manager(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=embedding)
    directory=manager.categories/'原分类'
    directory.mkdir(parents=True)
    (manager.root/'images').mkdir()
    for i in (1,2):
        path=directory/f'Note{i}_post{i}.md'
        path.write_text(f'---\ntitle: "笔记{i}"\ncategory: "原分类"\nurl: "https://www.xiaohongshu.com/explore/post{i}"\nkeywords: [音乐,学习]\n---\n\n# 笔记{i}\n\n## 摘要\n这是笔记{i}的内容摘要。\n\n## 正文\n这是笔记{i}的详细内容，足够长以建立图片内容索引用于测试更新和删除。\n\n## 图片\n![图](../../images/post{i}_00.jpg)\n',encoding='utf-8')
        (manager.root/'images'/f'post{i}_00.jpg').write_bytes(b'original-image')
        manager._index_document(manager._client(),path)
    manager._refresh()
    return manager


def test_listing_excludes_catalogs_and_filters_category_and_query(manager):
    listing=manager.listing()
    assert listing['stats']['documents']==2
    assert len(listing['items'])==2
    assert manager.listing(query='笔记1')['total']==1
    assert manager.listing(category='不存在')['total']==0
    assert manager.listing(page_size=1)['pages']==2


def test_edit_updates_document_category_vectors_and_graph(manager):
    original=manager.listing(query='笔记1')['items'][0]
    body=manager.document(original['id'])['body']+'\n\n## 新内容\n新增指挥与音乐知识。'
    result=manager.edit(original['id'],original['revision'],'带 "引号" 的标题','新分类',body)
    doc=result['document']
    assert doc['category']=='新分类' and doc['title']=='带 "引号" 的标题'
    assert manager.listing()['stats']['documents']==2
    assert not (manager.categories/original['id']).exists()
    assert (Path(result['backup'])/'knowledge_base/categories'/original['id']).exists()
    text=manager._client().get_collection(COLLECTION_NAME).get(include=['documents','metadatas'])
    affected=[m for m in text['metadatas'] if m['url'].endswith('post1')]
    assert affected and all(m['category']=='新分类' and m['title']==doc['title'] for m in affected)
    assert any('新增指挥' in d for d in text['documents'])
    graph=json.loads((manager.root/'graph_viz.json').read_text(encoding='utf-8'))
    assert any(n['name']==doc['title'] for n in graph['nodes'])
    images=manager._client().get_collection(IMAGE_COLLECTION).get(include=['metadatas'])
    assert next(m for m in images['metadatas'] if m['url'].endswith('post1'))['post_title']==doc['title']


def test_deleting_a_note_removes_its_vectors_but_keeps_other_note(manager):
    first=manager.listing(query='笔记1')['items'][0]
    result=manager.delete([first])
    assert result['deleted']==1
    assert manager.listing()['stats']['documents']==1
    text=manager._client().get_collection(COLLECTION_NAME).get(include=['metadatas'])
    assert text['metadatas'] and all(m['url'].endswith('post2') for m in text['metadatas'])
    assert manager._client().get_collection(IMAGE_COLLECTION).get()['ids']==['post2_00']
    graph=json.loads((manager.root/'graph_viz.json').read_text(encoding='utf-8'))
    assert not any(n['id']=='post1' for n in graph['nodes'])


def test_bulk_delete_is_all_or_nothing_on_stale_revision(manager):
    selected=manager.listing()['items']
    selected[0]['revision']='stale'
    with pytest.raises(RuntimeError,match='已经被修改'):
        manager.delete(selected)
    assert manager.listing()['stats']['documents']==2
    assert manager._client().get_collection(IMAGE_COLLECTION).count()==2


def test_failed_embedding_rolls_back_files_and_vector_rows(manager):
    first=manager.listing(query='笔记1')['items'][0]
    raw=(manager.categories/first['id']).read_bytes()
    ids=manager._client().get_collection(COLLECTION_NAME).get()['ids']
    with patch.object(manager,'embed',side_effect=RuntimeError('local embedding unavailable')):
        with pytest.raises(RuntimeError,match='已恢复'):
            manager.edit(first['id'],first['revision'],'新标题','新分类','新的正文内容')
    assert (manager.categories/first['id']).read_bytes()==raw
    assert set(manager._client().get_collection(COLLECTION_NAME).get()['ids'])==set(ids)
    assert not list((manager.categories/'新分类').glob('*.md'))


def test_clear_requires_confirmation_and_clears_docs_images_vectors_graph(manager):
    with pytest.raises(ValueError):
        manager.clear('yes')
    result=manager.clear('清空知识库')
    assert result['deleted']==2
    assert manager.listing()['stats']['documents']==0
    assert not list((manager.root/'images').iterdir())
    assert manager._client().get_collection(COLLECTION_NAME).count()==0
    assert manager._client().get_collection(IMAGE_COLLECTION).count()==0
    assert json.loads((manager.root/'graph_viz.json').read_text(encoding='utf-8'))=={'nodes':[],'edges':[]}
    assert len(list((Path(result['backup'])/'knowledge_base/images').iterdir()))==2


@pytest.mark.parametrize('document_id',['../metadata.json','../../../../.env','/absolute/path.md','原分类/_index.md'])
def test_document_path_traversal_and_catalog_edits_are_rejected(manager,document_id):
    with pytest.raises(ValueError):
        manager.document(document_id)


def test_mutations_refuse_to_run_during_import(manager):
    with manager.lock:
        with pytest.raises(RuntimeError,match='采集入库'):
            manager.clear('清空知识库')


def test_shared_image_index_remains_when_one_referencing_document_is_deleted(manager):
    second=manager.categories/'原分类/Note2_post2.md'
    second.write_text(second.read_text(encoding='utf-8')+'\n![共享图](../../images/post1_00.jpg)\n',encoding='utf-8')
    first=manager.listing(query='笔记1')['items'][0]
    manager.delete([first])
    assert 'post1_00' in manager._client().get_collection(IMAGE_COLLECTION).get()['ids']


def test_import_job_reserves_the_shared_knowledge_base_lock(manager):
    from webui.pipeline_jobs import PipelineJobs
    started,release=threading.Event(),threading.Event()
    jobs=PipelineJobs(threading.Lock(),kb_lock=manager.lock)
    jobs.jobs['import']={'id':'import','phase':'import','logs':[],'warnings':[],'status':'queued'}
    def execute(job_id):
        started.set();release.wait(3)
    with patch.object(jobs,'_execute',side_effect=execute):
        thread=threading.Thread(target=jobs._run,args=('import',))
        thread.start()
        assert started.wait(1)
        try:
            with pytest.raises(RuntimeError,match='采集入库'):
                manager.clear('清空知识库')
        finally:
            release.set();thread.join(2)
    assert not manager.lock.locked()
    assert manager.listing()['stats']['documents']==2


def test_http_retrieval_refuses_to_read_during_a_management_update(manager):
    from webui import server as app
    from urllib.error import HTTPError
    from urllib.request import urlopen
    server=app.AppServer(('127.0.0.1',0),app.APIHandler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with patch.object(app,'_KB_LOCK',manager.lock),patch.object(app.APIHandler,'_run_search') as search:
            with manager.lock:
                with pytest.raises(HTTPError) as error:
                    urlopen(f'http://127.0.0.1:{server.server_port}/api/search?query=example',timeout=2)
                assert error.value.code==409
                assert '正在更新' in json.load(error.value)['error']
            search.assert_not_called()
    finally:
        server.shutdown();server.server_close()
