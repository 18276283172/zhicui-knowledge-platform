import base64
import copy
import io
import json
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request,urlopen
from urllib.error import HTTPError

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject,DictionaryObject,NameObject
from webui.kb_manager import KnowledgeBaseManager,split_document
from webui.local_import import LocalImports,extract_file,content_hash,original_file,MAX_FILE
from src.kb_agent.chunking import local_chunks
from src.kb_agent.indexer import COLLECTION_NAME,_parse_md
from src.kb_agent import rag_engine
from src.knowledge_base.document_paths import document_paths
from src.kb_agent.evidence import build_sources
from webui.qa_sources import resolve_source
from webui import server as app


def upload(name,text):return {'name':name,'data':base64.b64encode(text.encode() if isinstance(text,str) else text).decode()}
def choose(session,title=None,category='本地资料',tags=None):return [{'id':i['id'],'title':title or i['title'],'category':category,'tags':tags or []} for i in session['items'] if i['status']!='error' and not i['duplicate']]
def wait(service,key):
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        state=service.get(key)
        if state['state']!='importing':return state
        time.sleep(.02)
    raise AssertionError('Import did not finish')

def docx_bytes():
    doc=Document();doc.add_heading('Word 文档',0);doc.add_paragraph('第一段文字。');table=doc.add_table(rows=1,cols=2);table.cell(0,0).text='项目';table.cell(0,1).text='数量';doc.add_paragraph('表格后的段落。');stream=io.BytesIO();doc.save(stream);return stream.getvalue()

def pdf_bytes(text='Sample local text',blank=False,encrypted=False):
    writer=PdfWriter();page=writer.add_blank_page(400,400)
    if not blank:
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
        stream=DecodedStreamObject();stream.set_data(('BT /F1 12 Tf 40 300 Td ('+text+') Tj ET').encode());page[NameObject('/Contents')]=writer._add_object(stream)
    if encrypted:writer.encrypt('password')
    stream=io.BytesIO();writer.write(stream);return stream.getvalue()


@pytest.fixture
def library(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda text:[float(sum(map(ord,text))%87+1),1.,0.])
    return manager,LocalImports(manager)


def test_text_encodings_and_markdown_title():
    for data in ['中文正文。'.encode('utf-8-sig'),'中文正文。'.encode('gb18030'),'中文正文。'.encode('utf-16')]:assert extract_file('a.txt',data)['body']=='中文正文。'
    result=extract_file('a.md',b'---\ntitle: "Given title"\npost_id: stolen\n---\n\n# Heading\n\nActual body')
    assert result['title']=='Given title' and 'post_id:' not in result['body']


def test_docx_paragraph_and_table_order():
    body=extract_file('test.docx',docx_bytes())['body']
    assert body.index('第一段')<body.index('项目 | 数量')<body.index('表格后的段落')


def test_pdf_text_and_page_numbers():
    result=extract_file('a.pdf',pdf_bytes())
    assert result['pages']==1 and '## 第 1 页' in result['body'] and 'Sample local text' in result['body']


@pytest.mark.parametrize('data,message',[(pdf_bytes(blank=True),'没有可提取的文字'),(pdf_bytes(encrypted=True),'已加密'),(b'%PDF-broken','无法解析')])
def test_pdf_empty_encrypted_or_broken(data,message):
    with pytest.raises(ValueError,match=message):extract_file('a.pdf',data)


@pytest.mark.parametrize('name,data',[('a.doc',b'old word'),('a.txt',b''),('a.txt',b'\0\1\2'),('a.txt',b'x'*(MAX_FILE+1)),('a.docx',b'not zip'),('a.pdf',b'not pdf')],ids=['old-doc','empty','binary','oversized','bad-docx','bad-pdf'])
def test_invalid_files_are_rejected(name,data):
    with pytest.raises(ValueError):extract_file(name,data)


def test_markdown_image_references_do_not_read_or_fetch_files():
    result=extract_file('a.md','文字\n\n![私密](C:/secret.png)\n\n<img src="https://example.com/track" onerror="alert(1)">\n\n![图片][ref]\n\n[ref]: https://example.com/image'.encode())
    assert '![' not in result['body'] and '<img' not in result['body'] and result['warnings']


def test_zip_expansion_limit():
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:archive.writestr('word/document.xml',b'x'*(60*1024*1024+1))
    with pytest.raises(ValueError,match='解压后过大'):extract_file('a.docx',stream.getvalue())


def test_preview_only_no_files_database_or_model(library):
    manager,service=library
    with patch.object(manager,'_client',side_effect=AssertionError('No vectors')),patch.object(manager,'embed',side_effect=AssertionError('No models')):
        preview=service.preview([upload('a.txt','测试本地资料。')])
    assert preview['state']=='preview' and preview['items'][0]['preview']=='测试本地资料。' and preview['items'][0]['characters']==7
    assert not manager.root.exists() and not manager.backups.exists()
    service.discard(preview['id']);assert not manager.root.exists()


def test_mixed_good_and_failed_previews(library):
    manager,service=library;preview=service.preview([upload('good.txt','有效内容'),upload('bad.doc',b'not supported')])
    assert preview['items'][0]['status']=='ready' and preview['items'][1]['status']=='error'
    assert '_data' not in json.dumps(preview,ensure_ascii=False) and 'file_hash' not in json.dumps(preview)


@pytest.mark.parametrize('files', [[],[upload('a.txt','x')]*11,[{'name':'../secret.txt','data':'eA=='}],[{'name':'a.txt','data':'**bad'}],[{'name':'a.txt','data':42}]])
def test_upload_validation(library,files):
    manager,service=library
    with pytest.raises(ValueError):service.preview(files)


def test_full_import_indexes_preserves_original_and_source(library):
    manager,service=library;text='中文本地资料。\n\n'+('长文背景内容。'*150)+'后半段独有短语：节奏训练。'
    preview=service.preview([upload('我的资料.txt',text)]);service.confirm(preview['id'],choose(preview,title='自定义标题',category='音乐学习',tags=['待学习']))
    done=wait(service,preview['id']);assert done['state']=='completed' and done['result']['imported']==1
    doc=manager.document(done['result']['documents'][0]['id']);assert doc['title']=='自定义标题' and doc['category']=='音乐学习' and doc['custom_tags']==['待学习'] and doc['source_name']=='我的资料.txt' and doc['source_type']=='local'
    assert doc['body']==text and original_file(manager,doc['id'])['data']==text.encode()
    collection=manager._client().get_collection(COLLECTION_NAME);rows=collection.get(include=['documents','metadatas'])
    assert len(rows['ids'])>2 and all(len(chunk)<=480 for chunk in rows['documents']) and any('后半段独有短语' in chunk for chunk in rows['documents'])
    graph=json.loads((manager.root/'graph_viz.json').read_text(encoding='utf-8'));assert any(n['name']=='自定义标题' for n in graph['nodes'])
    path=manager.categories/doc['id'];assert _parse_md(path)['chunks']==local_chunks(text)
    evidence=build_sources([{'path':str(path),'content':'后半段独有短语：节奏训练。'}],'后半段独有短语',manager.project_root)[0]
    assert evidence['source_type']=='local' and evidence['source_name']=='我的资料.txt' and resolve_source(manager,evidence)['located']


def test_duplicate_content_across_names_and_batches_skips_no_database(library):
    manager,service=library;first=service.preview([upload('one.txt','相同的正文。\r\n'),upload('two.txt','相同的正文。\n')])
    assert first['items'][1]['duplicate']['kind']=='batch'
    selections=[{'id':i['id'],'title':i['title'],'category':'本地资料','tags':[]} for i in first['items']]
    service.confirm(first['id'],selections);done=wait(service,first['id']);assert done['result']['imported']==1 and len(done['result']['skipped'])==1
    before={p:p.read_bytes() for p in manager.root.rglob('*') if p.is_file()};backups=list(manager.backups.iterdir())
    second=service.preview([upload('renamed.txt','相同的正文。')]);assert second['items'][0]['duplicate']['kind']=='existing'
    with patch.object(manager,'_client',side_effect=AssertionError('No database for duplicate')):
        service.confirm(second['id'],[{'id':second['items'][0]['id'],'title':'ignored','category':'other','tags':[]}]);result=wait(service,second['id'])
    assert result['state']=='completed' and result['result']['imported']==0 and list(manager.backups.iterdir())==backups
    assert before=={p:p.read_bytes() for p in manager.root.rglob('*') if p.is_file()}


def test_same_name_different_body_keeps_both(library):
    manager,service=library
    for content in ('第一份不同正文。','第二份不同正文。'):
        preview=service.preview([upload('same.txt',content)]);service.confirm(preview['id'],choose(preview));assert wait(service,preview['id'])['state']=='completed'
    assert manager.listing()['total']==2


def test_duplicate_rechecked_at_confirm(library):
    manager,service=library;p1=service.preview([upload('a.txt','共同正文。')]);p2=service.preview([upload('b.txt','共同正文。')])
    service.confirm(p1['id'],choose(p1));wait(service,p1['id']);service.confirm(p2['id'],choose(p2));done=wait(service,p2['id'])
    assert done['result']['imported']==0 and manager.listing()['total']==1


def test_idempotent_confirm_does_not_spawn_two_imports(library):
    manager,service=library;preview=service.preview([upload('a.txt','内容。')]);selection=choose(preview)
    service.confirm(preview['id'],selection);service.confirm(preview['id'],selection);done=wait(service,preview['id']);again=service.confirm(preview['id'],selection)
    assert again['state']=='completed' and done['result']['imported']==1 and manager.listing()['total']==1 and len(list(manager.backups.iterdir()))==1


def test_failed_embedding_restores_files_vectors_and_originals(library):
    manager,service=library;preview=service.preview([upload('existing.txt','原有正文。')]);service.confirm(preview['id'],choose(preview));wait(service,preview['id'])
    before={p:p.read_bytes() for p in manager.root.rglob('*') if p.is_file()};ids=manager._client().get_collection(COLLECTION_NAME).get()['ids']
    preview=service.preview([upload('new.txt','必须回滚的正文。')])
    with patch.object(manager,'embed',side_effect=RuntimeError('model failed')):
        service.confirm(preview['id'],choose(preview));done=wait(service,preview['id'])
    assert done['state']=='failed' and '已恢复' in done['failure_message'] and 'error' not in done
    assert before=={p:p.read_bytes() for p in manager.root.rglob('*') if p.is_file()} and ids==manager._client().get_collection(COLLECTION_NAME).get()['ids']
    service.confirm(preview['id'],choose(preview));assert wait(service,preview['id'])['state']=='completed'


def test_busy_library_fails_without_overwriting(library):
    manager,service=library;preview=service.preview([upload('a.txt','正文。')])
    with manager.lock:
        service.confirm(preview['id'],choose(preview));done=wait(service,preview['id'])
    assert done['state']=='failed' and '正在进行' in done['failure_message'] and not manager.categories.exists()


def test_expired_preview_must_be_selected_again(library):
    manager,service=library;preview=service.preview([upload('a.txt','正文。')]);service.sessions[preview['id']]['_touched']=0
    with pytest.raises(ValueError,match='过期'):service.confirm(preview['id'],choose(preview))


def test_long_chunks_cover_end_without_truncation():
    body=('中文资料。'*200)+'最终内容。';chunks=local_chunks(body)
    assert len(chunks)>2 and all(len(c)<=480 for c in chunks) and '最终内容。' in chunks[-1]
    assert chunks[0][-60:]==chunks[1][:60]


def test_keyword_search_local_body_and_sections(library):
    manager,service=library;preview=service.preview([upload('notes.md','# 资料\n\n## 图片\n\n节奏训练独有文字。')]);service.confirm(preview['id'],choose(preview));done=wait(service,preview['id'])
    with patch.object(rag_engine,'KB_DIR',manager.root):assert rag_engine.keyword_search('节奏训练')
    doc=done['result']['documents'][0];evidence=build_sources([{'path':str(manager.categories/doc['id'])}],'节奏训练',manager.project_root)
    assert any('节奏训练' in s['excerpt'] for s in evidence)


def test_original_survives_move_then_delete_and_clear_cleanup(library):
    manager,service=library;preview=service.preview([upload('a.txt','正文一。'),upload('b.txt','正文二。')]);service.confirm(preview['id'],choose(preview));done=wait(service,preview['id'])
    one,two=done['result']['documents'];moved=manager.edit(one['id'],one['revision'],'新标题','移动分类',manager.document(one['id'])['body'])['document']
    assert original_file(manager,moved['id'])['data']=='正文一。'.encode()
    manager.delete([moved]);assert len(list((manager.root/'sources/local').iterdir()))==1
    result=manager.clear('清空知识库');assert not list((manager.root/'sources/local').iterdir())
    assert len(list((Path(result['backup'])/'knowledge_base/sources/local').iterdir()))==1


def test_original_download_rejects_traversal(library):
    manager,service=library
    with pytest.raises(ValueError):original_file(manager,'../../secret.pdf')


def test_archived_markdown_never_becomes_a_second_document(library):
    manager,service=library;preview=service.preview([upload('original.md','---\ntitle: 原始标题\nkeywords: [节奏]\n---\n\n节奏训练文档的正文。')]);service.confirm(preview['id'],choose(preview));done=wait(service,preview['id'])
    assert len(list(manager.root.rglob('*.md')))>len(list(document_paths(manager.root)))==1
    with patch.object(rag_engine,'KB_DIR',manager.root):assert len(rag_engine.keyword_search('节奏'))==1
    graph=json.loads((manager.root/'graph_viz.json').read_text(encoding='utf-8'));assert len([n for n in graph['nodes'] if not n['id'].startswith(('kw:','ent:'))])==1
    from src.kb_agent import indexer
    with patch.object(indexer,'_get_embedding',manager.embed):
        indexer.build_index(kb_dir=manager.root,chroma_dir=manager.chroma,rebuild=True)
    rows=manager._client().get_collection(COLLECTION_NAME).get(include=['metadatas'])
    assert rows['metadatas'] and all('categories' in row['path'] and 'sources' not in row['path'] for row in rows['metadatas'])


def test_http_import_preview_confirm_progress_and_original(library):
    manager,service=library
    with patch.object(app,'PROJECT_ROOT',manager.project_root),patch.object(app,'_KB_MANAGER',manager),patch.object(app,'_LOCAL_IMPORTS',service):
        http=app.AppServer(('127.0.0.1',0),app.APIHandler);threading.Thread(target=http.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{http.server_port}'
        def post(action,body):return json.load(urlopen(Request(base+'/api/local-import/'+action,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})))
        try:
            preview=post('preview',{'files':[upload('a.txt','接口导入正文。')]});assert not manager.categories.exists()
            post('confirm',{'id':preview['id'],'selections':choose(preview)});done=wait(service,preview['id'])
            status=json.load(urlopen(base+'/api/local-import?id='+preview['id']));assert status['state']=='completed'
            from urllib.parse import quote
            response=urlopen(base+'/api/local-import/original?id='+quote(done['result']['documents'][0]['id']));assert response.read()=='接口导入正文。'.encode() and 'attachment' in response.headers['Content-Disposition']
            stored=next((manager.root/'sources/local').iterdir())
            with pytest.raises(HTTPError) as error:urlopen(base+'/'+stored.relative_to(manager.project_root).as_posix())
            assert error.value.code==404
            with pytest.raises(HTTPError) as error:post('preview',{'files':[]})
            assert error.value.code==400
            with pytest.raises(HTTPError) as error:urlopen(base+'/api/local-import?id=missing')
            assert error.value.code==404
        finally:http.shutdown();http.server_close()
