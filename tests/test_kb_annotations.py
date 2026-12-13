import csv
import io
import json
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from webui.kb_annotations import normalize_tags, patch_document
from webui.kb_manager import KnowledgeBaseManager, split_document
from webui.kb_tools import compare_notes, export_notes
from webui import server as app
from src.knowledge_base.import_guard import import_guard


@pytest.fixture
def library(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda text:[1.,0.,0.])
    category=manager.categories/'学习';category.mkdir(parents=True)
    for index in (1,2,3):
        (category/f'note{index}.md').write_text(f'---\ntitle: "笔记{index}"\ncategory: "学习"\npost_id: "post{index}"\nurl: "https://www.xiaohongshu.com/explore/post{index}"\ntags: [AI标签]\nkeywords: [音乐, 学习]\n---\n\n# 笔记{index}\n\n## 摘要\n摘要{index}\n\n## 正文\n原始正文{index}。\n',encoding='utf-8')
    return manager


def selected(manager,count=1):
    return [manager.document(f'学习/note{index}.md') for index in range(1,count+1)]


def raw_files(manager):
    return {p:p.read_bytes() for p in manager.categories.rglob('*.md')}


def test_favorite_and_tags_persist_without_loading_ai_or_vectors(library):
    original=selected(library)[0];raw=(library.categories/original['id']).read_text(encoding='utf-8')
    with patch.object(library,'_client',side_effect=AssertionError('no vectors')),patch.object(library,'embed',side_effect=AssertionError('no embedding')):
        result=library.organize([original],favorite=True,tags=[' 待学习 ','Python','python'],tag_action='add')
    doc=result['documents'][0];assert doc['favorite'] and doc['custom_tags']==['待学习','Python']
    assert doc['revision']!=original['revision']
    stored=(library.categories/original['id']).read_text(encoding='utf-8');meta,body,_=split_document(stored)
    assert split_document(raw)[1]==body and meta['tags']==['AI标签'] and meta['keywords']==['音乐','学习']
    assert (Path(result['backup'])/'knowledge_base/categories'/original['id']).read_text(encoding='utf-8')==raw
    reloaded=KnowledgeBaseManager(library.project_root).document(original['id']);assert reloaded['favorite'] and reloaded['custom_tags']==doc['custom_tags']


def test_combined_filters_counts_and_tag_search(library):
    library.organize(selected(library,2),favorite=True,tags=['面试'],tag_action='add')
    library.organize(selected(library,1),tags=['待学习'],tag_action='add')
    assert library.listing(favorite='true')['total']==2
    assert library.listing(favorite='false')['total']==1
    filtered=library.listing(category='学习',favorite='true',tag='待学习',query='笔记1')
    assert filtered['total']==1 and filtered['stats']['favorites']==2
    assert library.listing(query='面试')['total']==2
    assert library.listing()['tags']==[{'name':'待学习','count':1},{'name':'面试','count':2}]


def test_add_remove_replace_clear_and_noop(library):
    library.organize(selected(library,2),tags=['Python','待学习'],tag_action='add')
    library.organize(selected(library,1),tags=['PYTHON'],tag_action='remove')
    assert selected(library)[0]['custom_tags']==['待学习']
    library.organize(selected(library,2),tags=['资料'],tag_action='replace')
    assert all(doc['custom_tags']==['资料'] for doc in selected(library,2))
    before=raw_files(library);backups=len(list(library.backups.iterdir()))
    result=library.organize(selected(library,2),tags=['资料'],tag_action='add')
    assert result['updated']==0 and raw_files(library)==before and len(list(library.backups.iterdir()))==backups
    library.organize(selected(library,2),tag_action='clear')
    assert all(doc['custom_tags']==[] for doc in selected(library,2))


def test_stale_selection_is_rejected_before_any_write_or_backup(library):
    docs=selected(library,2);docs[1]['revision']='old';before=raw_files(library)
    with pytest.raises(ValueError,match='已被修改') as conflict:library.organize(docs,favorite=True)
    assert conflict.value.document_id==docs[1]['id'] and raw_files(library)==before and not library.backups.exists()


@pytest.mark.parametrize('changes',[{'favorite':'true'},{'tag_action':'bad'},{'tags':'one','tag_action':'add'},{'tags':[''],'tag_action':'add'},{'tags':['x'*31],'tag_action':'add'},{'tags':['line\nbreak'],'tag_action':'add'},{'tags':['a,b'],'tag_action':'add'},{'tags':[str(i) for i in range(21)],'tag_action':'replace'},{}])
def test_invalid_changes_never_modify_notes(library,changes):
    before=raw_files(library)
    with pytest.raises(ValueError):library.organize(selected(library),**changes)
    assert raw_files(library)==before


def test_repeated_or_outside_paths_are_rejected(library):
    before=raw_files(library);doc=selected(library)[0]
    for documents in [[doc,doc],[{'id':'../../.env','revision':'anything'}],[],[doc]*101]:
        with pytest.raises(ValueError):library.organize(documents,favorite=True)
    assert raw_files(library)==before


def test_busy_shared_and_process_locks_do_not_allow_annotation_writes(library):
    docs=selected(library);before=raw_files(library)
    with library.lock:
        with pytest.raises(RuntimeError,match='正在更新'):library.organize(docs,favorite=True)
        assert library.lock.locked()
    with import_guard(library.root):
        with pytest.raises(RuntimeError,match='另一个进程'):library.organize(docs,favorite=True)
    assert not library.lock.locked() and raw_files(library)==before


def test_second_write_failure_rolls_back_first_document(library):
    import webui.kb_annotations as annotations
    before=raw_files(library);write=annotations._atomic_write;calls=[]
    def fail_second(path,content):
        calls.append(path)
        if len(calls)==2:raise OSError('disk failure')
        return write(path,content)
    with patch.object(annotations,'_atomic_write',side_effect=fail_second):
        with pytest.raises(RuntimeError,match='已恢复'):library.organize(selected(library,2),favorite=True)
    assert raw_files(library)==before and not library.lock.locked()
    operation=next(library.backups.rglob('operation.json'));assert json.loads(operation.read_text(encoding='utf-8'))['status']=='rolled_back'
    assert not list(library.categories.rglob('*.organizing-*'))


def test_multiline_and_quoted_fields_and_crlf_body_are_preserved():
    raw='---\r\ntitle: "Original"\r\n"custom_tags":\r\n  - old\r\nkeywords: [a, b]\r\nfavorite: false\r\ndescription: |\r\n  keep this text\r\n---\r\n\r\n# Body\r\nKeep bytes.\r\n'
    updated=patch_document(raw,True,['new']);meta,body,_=split_document(updated)
    assert meta['favorite'] and meta['custom_tags']==['new'] and meta['description']=='keep this text\n'
    assert 'keywords: [a, b]\r\n' in updated and updated.endswith('\r\n\r\n# Body\r\nKeep bytes.\r\n')


def test_tag_limit_is_checked_before_any_bulk_write(library):
    library.organize(selected(library),tags=[str(i) for i in range(20)],tag_action='replace')
    before=raw_files(library)
    with pytest.raises(ValueError,match='最多'):library.organize(selected(library,2),tags=['extra'],tag_action='add')
    assert raw_files(library)==before


def test_edit_move_preserves_favorites_and_tags(library):
    library.organize(selected(library),favorite=True,tags=['待学习'],tag_action='replace');doc=selected(library)[0]
    result=library.edit(doc['id'],doc['revision'],'改名后','新分类',library.document(doc['id'])['body'])
    assert result['document']['favorite'] and result['document']['custom_tags']==['待学习']
    assert split_document((library.categories/result['document']['id']).read_text(encoding='utf-8'))[0]['tags']==['AI标签']


def test_comparison_json_csv_and_markdown_keep_annotations(library):
    library.organize(selected(library),favorite=True,tags=['资料'],tag_action='add');docs=selected(library,2)
    compared=compare_notes(library,docs)['documents'];assert compared[0]['favorite'] and compared[0]['custom_tags']==['资料']
    exported=json.loads(export_notes(library,docs,'json')['data']);assert exported['documents'][0]['favorite']
    rows=list(csv.DictReader(io.StringIO(export_notes(library,docs,'csv')['data'].decode('utf-8-sig'))))
    assert rows[0]['收藏']=='是' and rows[1]['收藏']=='否' and json.loads(rows[0]['自定义标签'])==['资料']
    with zipfile.ZipFile(io.BytesIO(export_notes(library,docs,'markdown')['data'])) as zipped:
        meta=split_document(zipped.read('categories/'+docs[0]['id']).decode('utf-8'))[0];assert meta['favorite'] and meta['custom_tags']==['资料']


def test_http_organize_filter_conflict_and_busy_status(library):
    with patch.object(app,'PROJECT_ROOT',library.project_root),patch.object(app,'_KB_MANAGER',library):
        http=app.AppServer(('127.0.0.1',0),app.APIHandler);threading.Thread(target=http.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{http.server_port}'
        try:
            payload={'documents':selected(library),'favorite':True,'tags':['Study'],'tag_action':'add'}
            def request(body):return Request(base+'/api/kb/organize',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
            with urlopen(request(payload)) as response:assert json.load(response)['updated']==1
            with urlopen(base+'/api/kb?favorite=true&tag=study') as response:assert json.load(response)['total']==1
            with pytest.raises(HTTPError) as conflict:urlopen(request(payload))
            assert conflict.value.code==400 and json.load(conflict.value)['document_id']=='学习/note1.md'
            payload['documents']=selected(library)
            with library.lock:
                with pytest.raises(HTTPError) as busy:urlopen(request(payload))
                assert busy.value.code==409
            payload['favorite']='bad'
            with pytest.raises(HTTPError) as invalid:urlopen(request(payload))
            assert invalid.value.code==400
        finally:http.shutdown();http.server_close()


def test_shared_yaml_alias_is_rejected_without_corrupting_other_metadata(library):
    path=library.categories/'学习/note1.md'
    raw=path.read_text(encoding='utf-8').replace('tags: [AI标签]', 'favorite: &star true\nother_field: *star\ntags: [AI标签]')
    path.write_text(raw,encoding='utf-8');before=raw_files(library)
    with pytest.raises(ValueError,match='YAML'):
        library.organize(selected(library),favorite=False)
    assert raw_files(library)==before and not library.backups.exists()
