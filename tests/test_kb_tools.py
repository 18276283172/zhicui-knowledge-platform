import csv
import hashlib
import io
import json
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,urlopen

import pytest
from webui.kb_manager import KnowledgeBaseManager
from webui.kb_tools import compare_notes,export_notes


@pytest.fixture
def library(tmp_path):
    manager=KnowledgeBaseManager(tmp_path)
    (manager.root/'images').mkdir(parents=True)
    (manager.root/'images/shared.png').write_bytes(b'PNG-test-bytes')
    (manager.categories/'分类').mkdir(parents=True)
    for index in (1,2,3,4,5):
        path=manager.categories/f'分类/note{index}.md'
        title='笔记'+str(index)
        path.write_text('---\npost_id: "note'+str(index)+'"\ntitle: '+json.dumps(title,ensure_ascii=False)+'\ncategory: "分类"\nauthor: "作者"\nurl: "https://www.xiaohongshu.com/explore/note'+str(index)+'"\nkeywords: [音乐, 学习]\ntags: [长笛]\npublish_time: 2026-10-09\n---\n\n# '+title+'\n\n## 摘要\n'+'完整摘要'*80+'\n\n## 正文\n共同的一行\n不同内容'+str(index)+'\n## 图片\n![共用图片](../../images/shared.png)\n',encoding='utf-8')
    return manager


def selected(manager,count=2):
    return [{'id':f'分类/note{i}.md','revision':manager.document(f'分类/note{i}.md')['revision']} for i in range(1,count+1)]


def fingerprint(root):
    return {p.relative_to(root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


def test_compare_returns_full_summary_metadata_and_marks_differing_lines(library):
    result=compare_notes(library,selected(library));docs=result['documents']
    assert len(docs)==2 and result['baseline_id']=='分类/note1.md'
    assert len(docs[0]['summary'])>220 and docs[0]['keywords']==['音乐','学习']
    assert docs[0]['metadata']['publish_time']=='2026-10-09'
    assert docs[1]['difference']['added_lines']==docs[1]['difference']['removed_lines']==2
    assert [line['text'] for line in docs[1]['lines'] if line['changed']]==['# 笔记2','不同内容2']
    assert not next(line for line in docs[0]['lines'] if line['text']=='共同的一行')['changed']


def test_identical_bodies_have_no_differences(library):
    first=library.categories/'分类/note1.md';second=library.categories/'分类/note2.md'
    second.write_bytes(first.read_bytes())
    docs=compare_notes(library,selected(library))['documents']
    assert docs[1]['difference']['line_match_percent']==100
    assert not any(line['changed'] for doc in docs for line in doc['lines'])


@pytest.mark.parametrize('format',['markdown','json','csv'])
def test_tools_are_read_only_and_do_not_open_models_or_vector_db(library,format):
    before=fingerprint(library.project_root)
    with patch.object(library,'_client',side_effect=AssertionError('no vector database needed')),patch.object(library,'embed',side_effect=AssertionError('no embedding needed')):
        compare_notes(library,selected(library))
        result=export_notes(library,selected(library),format)
        assert result['data']
    assert before==fingerprint(library.project_root)


@pytest.mark.parametrize('operation',[compare_notes,export_notes])
def test_stale_revisions_fail_without_returning_changed_content(library,operation):
    selection=selected(library);path=library.categories/selection[1]['id'];path.write_text(path.read_text(encoding='utf-8')+'\n更新',encoding='utf-8')
    with pytest.raises(ValueError,match='重新勾选'):operation(library,selection)


@pytest.mark.parametrize('id',['../../.env','/absolute/file.md','分类/_index.md','.env'])
def test_export_and_compare_reject_paths_outside_documents(library,id):
    selection=selected(library);selection[0]['id']=id
    with pytest.raises(ValueError):export_notes(library,selection)
    with pytest.raises(ValueError):compare_notes(library,selection)


def test_selection_validation_and_duplicate_documents(library):
    for selection in (None,[],[None],selected(library,1)*2):
        with pytest.raises(ValueError):export_notes(library,selection)
    with pytest.raises(ValueError):compare_notes(library,selected(library,1))
    with pytest.raises(ValueError):compare_notes(library,selected(library,5))
    with pytest.raises(ValueError):export_notes(library,selected(library,1)*101)


def test_deleted_notes_fail_as_a_whole(library):
    selection=selected(library);(library.categories/selection[1]['id']).unlink()
    with pytest.raises(ValueError,match='不存在'):export_notes(library,selection)


def test_markdown_zip_preserves_frontmatter_contains_portable_shared_image_once(library):
    result=export_notes(library,selected(library))
    assert result['mime']=='application/zip' and result['images']==1 and result['missing_images']==0
    with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
        assert archive.namelist().count('images/shared.png')==1
        assert 'INDEX.md' in archive.namelist() and 'README.md' in archive.namelist()
        assert archive.read('images/shared.png')==b'PNG-test-bytes'
        assert archive.read('categories/分类/note1.md').decode('utf-8')==(library.categories/'分类/note1.md').read_text(encoding='utf-8')


def test_root_relative_images_become_portable_and_missing_images_are_reported(library):
    path=library.categories/'分类/note1.md';path.write_text(path.read_text(encoding='utf-8').replace('../../images/shared.png','/images/shared.png')+'\n![Missing](../../images/missing.png)\n',encoding='utf-8')
    result=export_notes(library,selected(library))
    with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
        body=archive.read('categories/分类/note1.md').decode('utf-8')
        assert '](../../images/shared.png)' in body
        assert 'missing.png' in archive.read('README.md').decode('utf-8')
    assert result['missing_images']==1


def test_export_without_images_does_not_include_binary_files(library):
    result=export_notes(library,selected(library),include_images=False)
    with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
        assert not any(name.startswith('images/') for name in archive.namelist())
    assert result['images']==0


def test_image_references_cannot_export_other_project_files_and_remote_urls_are_not_fetched(library):
    secret=library.project_root/'.env';secret.write_text('SENTINEL_SECRET',encoding='utf-8')
    path=library.categories/'分类/note1.md'
    path.write_text(path.read_text(encoding='utf-8')+'\n![Other](../../../../.env)\n![Remote](https://example.com/a.png)\n',encoding='utf-8')
    result=export_notes(library,selected(library))
    with zipfile.ZipFile(io.BytesIO(result['data'])) as archive:
        assert all(b'SENTINEL_SECRET' not in archive.read(name) for name in archive.namelist())
    assert result['images']==1 and result['missing_images']==1


def test_json_includes_complete_raw_markdown_body_and_serializable_metadata(library):
    result=export_notes(library,selected(library),'json');data=json.loads(result['data'])
    assert data['schema_version']==1 and len(data['documents'])==2
    document=data['documents'][0]
    assert len(document['summary'])>220 and document['post_id']=='note1'
    assert document['markdown']==(library.categories/'分类/note1.md').read_text(encoding='utf-8')
    assert document['metadata']['publish_time']=='2026-10-09'


def test_csv_is_utf8_bom_preserves_newlines_and_neutralizes_formulas(library):
    path=library.categories/'分类/note1.md'
    path.write_text(path.read_text(encoding='utf-8').replace('title: "笔记1"','title: "=SUM(1,1)"').replace('author: "作者"','author: "  @formula"'),encoding='utf-8')
    result=export_notes(library,selected(library),'csv');assert result['data'].startswith(b'\xef\xbb\xbf')
    rows=list(csv.reader(io.StringIO(result['data'].decode('utf-8-sig'))))
    assert len(rows)==3 and rows[1][0]=="'=SUM(1,1)" and rows[1][2]=="'  @formula"
    assert '共同的一行\n不同内容1' in rows[1][7] and len(rows[1][6])>220


@pytest.mark.parametrize('operation',[compare_notes,export_notes])
def test_busy_kb_is_rejected_and_lock_is_not_stolen(library,operation):
    selection=selected(library)
    with library.lock:
        with pytest.raises(RuntimeError,match='正在更新'):operation(library,selection)
        assert library.lock.locked()


def test_invalid_format_and_large_content_are_rejected_and_release_lock(library):
    with pytest.raises(ValueError):export_notes(library,selected(library),'exe')
    path=library.categories/'分类/note1.md';path.write_text('long '*41000,encoding='utf-8')
    with pytest.raises(ValueError,match='长文'):compare_notes(library,selected(library))
    assert not library.lock.locked()
    with patch('webui.kb_tools.MAX_DOCUMENT_BYTES',100):
        with pytest.raises(ValueError,match='过大'):export_notes(library,selected(library))
    assert not library.lock.locked()


def test_image_size_limit_is_checked_before_download_response(library):
    with patch('webui.kb_tools.MAX_EXPORT_BYTES',10):
        with pytest.raises(ValueError,match='64 MB'):export_notes(library,selected(library))
    assert not library.lock.locked()


def test_compare_supports_four_notes_in_selection_order(library):
    selection=list(reversed(selected(library,4)))
    result=compare_notes(library,selection)
    assert result['baseline_id']==selection[0]['id']
    assert [doc['id'] for doc in result['documents']]==[doc['id'] for doc in selection]


def test_http_comparison_and_download_headers_and_validation(library):
    from webui import server as app
    http=app.AppServer(('127.0.0.1',0),app.APIHandler);threading.Thread(target=http.serve_forever,daemon=True).start()
    base=f'http://127.0.0.1:{http.server_port}'
    def request(path,payload):return Request(base+path,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
    try:
        with patch.object(app,'_KB_MANAGER',library):
            with urlopen(request('/api/kb/compare',{'documents':selected(library)}),timeout=3) as response:
                assert len(json.load(response)['documents'])==2
            with urlopen(request('/api/kb/export',{'documents':selected(library),'format':'markdown'}),timeout=3) as response:
                assert response.headers['Content-Type']=='application/zip'
                assert "filename*=UTF-8''" in response.headers['Content-Disposition']
                data=response.read();assert int(response.headers['Content-Length'])==len(data)
                assert response.headers['X-Export-documents']=='2'
                assert zipfile.is_zipfile(io.BytesIO(data))
            with pytest.raises(HTTPError) as error:urlopen(request('/api/kb/export',{'documents':[]}),timeout=3)
            assert error.value.code==400
            selection=selected(library)
            with library.lock:
                with pytest.raises(HTTPError) as error:urlopen(request('/api/kb/compare',{'documents':selection}),timeout=3)
                assert error.value.code==409
    finally:http.shutdown();http.server_close()
