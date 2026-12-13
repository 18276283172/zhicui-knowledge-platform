import hashlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest
from src.kb_agent.evidence import build_sources, citation_info
from src.kb_agent import qa
from webui.kb_manager import KnowledgeBaseManager
from webui.qa_sources import resolve_source
from webui import server as app


@pytest.fixture
def library(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda text: (_ for _ in ()).throw(AssertionError('No model')))
    folder=manager.categories/'学习';folder.mkdir(parents=True)
    path=folder/'note.md'
    path.write_text('---\ntitle: "Python 学习笔记"\ncategory: 学习\npost_id: post123\nurl: https://www.xiaohongshu.com/explore/post123\n---\n\n# Python 学习笔记\n\n## 正文\n\n先按慢速练习，再逐渐提速。\n\n练习时注意 **节奏** 和休息。\n\n## 原文链接\n\nhttps://www.xiaohongshu.com/explore/post123\n',encoding='utf-8')
    return manager,path


def sources_for(manager,path,query='慢速练习'):
    return build_sources([{'path':str(path),'title':'WRONG lowercased title','score':.7,'content':'先按慢速练习，再逐渐提速。'}],query,manager.project_root)


def test_sources_are_exact_numbered_body_passages(library):
    manager,path=library;sources=sources_for(manager,path);doc=manager.document('学习/note.md')
    assert len(sources)==2 and [s['citation_id'] for s in sources]==[1,2]
    for s in sources:
        assert s['title']=='Python 学习笔记' and s['document_id']==doc['id'] and s['revision']==doc['revision']
        assert s['excerpt'] in '\n'.join(doc['body'].splitlines()[s['start_line']-1:s['end_line']])
        assert len(s['excerpt'])<=1100 and 'url:' not in s['excerpt'] and not s['excerpt'].startswith('https:')
        assert s['body_revision']==hashlib.sha256(doc['body'].encode()).hexdigest()


def test_finds_late_relevant_passage_not_first_2000_chars(library):
    manager,path=library
    path.write_text('## 正文\n\n'+'无关介绍。'*600+'\n\n## 图片提取文字\n\n正确练习方式：慢速练习然后提速。',encoding='utf-8')
    result=sources_for(manager,path)
    assert result[0]['excerpt']=='正确练习方式：慢速练习然后提速。' and result[0]['section']=='图片提取文字'


def test_large_paragraph_window_and_crlf_coordinates(library):
    manager,path=library
    path.write_bytes(('---\r\ntitle: 标题\r\n---\r\n\r\n## 正文\r\n\r\n'+'开头'*1500+'慢速练习'+'结尾'*1500).encode())
    s=sources_for(manager,path)[0];assert len(s['excerpt'])==1100 and '慢速练习' in s['excerpt']
    assert resolve_source(manager,s)['located']


def test_scope_and_duplicate_paths(library,tmp_path):
    manager,path=library;outside=tmp_path/'secret.md';outside.write_text('secret',encoding='utf-8')
    hidden=path.parent/'.private.md';hidden.write_text('secret',encoding='utf-8')
    index=path.parent/'_index.md';index.write_text('secret',encoding='utf-8')
    docs=[{'path':str(p)} for p in [outside,hidden,index,path,path]]
    result=build_sources(docs,'练习',manager.project_root)
    assert len(result)==2 and all(s['document_id']=='学习/note.md' for s in result)


def test_missing_or_empty_documents_are_not_invented(library):
    manager,path=library
    assert build_sources([{'path':'missing.md','content':'fabricated'}],'x',manager.project_root)==[]
    path.write_text('# 只有标题\n\n## 图片\n\n![image](x.png)',encoding='utf-8');assert sources_for(manager,path)==[]


def test_same_basename_has_distinct_ids(library):
    manager,path=library;other=manager.categories/'音乐'/path.name;other.parent.mkdir();other.write_text('## 正文\n\n另一篇原文。',encoding='utf-8')
    result=build_sources([{'path':str(path)},{'path':str(other)}],'练习',manager.project_root)
    assert {s['document_id'] for s in result}=={'学习/note.md','音乐/note.md'}


def test_citation_number_validation(library):
    manager,path=library;sources=sources_for(manager,path)
    assert citation_info('要点 [1][2]，更多 [1, 99]。',sources)=={'cited_ids':[1,2],'unknown_ids':[99]}
    assert all(s['cited'] for s in sources)


def test_code_and_markdown_links_are_not_citations(library):
    manager,path=library;sources=sources_for(manager,path)
    result=citation_info('真实引用 [1]。\n\n`array[99]`\n\n```python\narray[98]\n```\n\n~~~text\narray[97]\n~~~\n\n[96](https://example.com)',sources)
    assert result=={'cited_ids':[1],'unknown_ids':[]}


def test_answer_prompt_uses_exact_returned_excerpts(library):
    manager,path=library;client=MagicMock();client.chat.completions.create.return_value.choices=[SimpleNamespace(message=SimpleNamespace(content='先慢速 [1]，注意节奏 [2]。'))]
    config=SimpleNamespace(api_key='test',api_base_url='https://example.invalid',api_model='test',api_provider='test',project_root=manager.project_root)
    with patch.object(qa,'get_config',return_value=config),patch.object(qa,'_search_by_method',return_value=[{'path':str(path),'score':.9}]),patch.object(qa,'OpenAI',return_value=client):
        result=qa.answer_question('怎么练习',rewrite=False)
    messages=client.chat.completions.create.call_args.kwargs['messages']
    for s in result['sources']:assert f"### [{s['citation_id']}] {s['title']} · {s['section']}\n{s['excerpt']}" in messages[1]['content']
    assert '不得编造编号' in messages[0]['content'] and result['citations']['cited_ids']==[1,2]


@pytest.mark.parametrize('docs',[[],[{'path':'missing.md','content':'Do not trust this'}]])
def test_missing_evidence_skips_llm(library,docs):
    manager,path=library
    with patch.object(qa,'get_config',return_value=SimpleNamespace(project_root=manager.project_root)),patch.object(qa,'_search_by_method',return_value=docs),patch.object(qa,'OpenAI',side_effect=AssertionError('No LLM without evidence')):
        assert not qa.answer_question('question',rewrite=False)['sources']


def test_resolve_exact_and_no_writes_or_models(library):
    manager,path=library;s=sources_for(manager,path)[0];before=path.read_bytes()
    with patch.object(manager,'_client',side_effect=AssertionError('No database')):
        data=resolve_source(manager,s)
    assert data['located'] and not data['changed'] and data['location']=={'start_line':s['start_line'],'end_line':s['end_line']}
    assert path.read_bytes()==before and not manager.backups.exists()


def test_metadata_change_keeps_location(library):
    manager,path=library;s=sources_for(manager,path)[0]
    path.write_text(path.read_text(encoding='utf-8').replace('category: 学习','category: 学习\nfavorite: true'),encoding='utf-8')
    data=resolve_source(manager,s);assert data['located'] and data['changed'] and data['document']['favorite']


def test_body_prepend_relocates_unique_quote(library):
    manager,path=library;s=sources_for(manager,path)[0]
    path.write_text(path.read_text(encoding='utf-8').replace('## 正文','新增说明。\n\n## 正文'),encoding='utf-8')
    data=resolve_source(manager,s);assert data['located'] and data['changed'] and data['location']['start_line']==s['start_line']+2


@pytest.mark.parametrize('replacement',['原句已经删除。','先按慢速练习，再逐渐提速。\n\n先按慢速练习，再逐渐提速。'])
def test_removed_or_ambiguous_quote_does_not_guess(library,replacement):
    manager,path=library;s=sources_for(manager,path)[0];path.write_text(path.read_text(encoding='utf-8').replace(s['excerpt'],replacement),encoding='utf-8')
    data=resolve_source(manager,s);assert not data['located'] and data['location'] is None and '无法可靠定位' in data['message']


def test_category_move_follows_full_identity(library):
    manager,path=library;s=sources_for(manager,path)[0];target=manager.categories/'音乐'/'moved.md';target.parent.mkdir();path.rename(target)
    data=resolve_source(manager,s);assert data['located'] and data['moved'] and data['document']['id']=='音乐/moved.md'


def test_replaced_old_path_never_opens_different_note(library):
    manager,path=library;s=sources_for(manager,path)[0];path.write_text(path.read_text(encoding='utf-8').replace('post123','other456'),encoding='utf-8')
    with pytest.raises(ValueError,match='已删除或移动'):resolve_source(manager,s)


def test_deleted_source_retains_snapshot(library):
    manager,path=library;s=sources_for(manager,path)[0];path.unlink()
    with pytest.raises(ValueError,match='原引用片段仍可核对'):resolve_source(manager,s)
    assert s['excerpt']=='先按慢速练习，再逐渐提速。'


@pytest.mark.parametrize('changes',[{'document_id':'../secret.md'},{'document_id':'.hidden/note.md'},{'start_line':0},{'end_line':-1},{'start_line':True},{'excerpt':'x'*2001},{'document_id':'C:/Windows/secret.md'}])
def test_invalid_sources_rejected(library,changes):
    manager,path=library;s=sources_for(manager,path)[0];s.update(changes)
    with pytest.raises(ValueError):resolve_source(manager,s)


def test_busy_library(library):
    manager,path=library;s=sources_for(manager,path)[0];manager.lock.acquire()
    try:
        with pytest.raises(RuntimeError,match='正在更新'):resolve_source(manager,s)
    finally:manager.lock.release()


def test_http_source_and_answer_metadata(library):
    manager,path=library;sources=sources_for(manager,path)
    with patch.object(app,'PROJECT_ROOT',manager.project_root),patch.object(app,'_KB_MANAGER',manager),patch.object(qa,'answer_question',return_value={'answer':'要点 [1]','sources':sources,'citations':{'cited_ids':[1],'unknown_ids':[]}}) as ask:
        http=app.AppServer(('127.0.0.1',0),app.APIHandler);threading.Thread(target=http.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{http.server_port}'
        try:
            answer=json.load(urlopen(base+'/api/ask?question=test'))
            assert answer['sources'][0]['excerpt']==sources[0]['excerpt'] and 'path' not in answer['sources'][0]
            assert ask.call_args.kwargs['project_root']==manager.project_root
            def request(source):return Request(base+'/api/qa/source',data=json.dumps({'source':source}).encode(),headers={'Content-Type':'application/json'})
            assert json.load(urlopen(request(sources[0])))['located']
            with pytest.raises(HTTPError) as error:urlopen(request({'excerpt':'bad'}))
            assert error.value.code==400
            manager.lock.acquire()
            try:
                with pytest.raises(HTTPError) as error:urlopen(request(sources[0]))
                assert error.value.code==409
            finally:manager.lock.release()
        finally:http.shutdown();http.server_close()
