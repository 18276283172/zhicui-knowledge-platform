import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from src.kb_agent.graph_retrieval import GraphRetrieval,graph_context
from src.kb_agent import qa


@pytest.fixture
def graph(tmp_path):
    folder=tmp_path/'output/knowledge_base/categories/技术';folder.mkdir(parents=True)
    for identity,keywords,body in [('a',['RAG'],'先构建小型原型。'),('b',['RAG'],'用评测集比较检索效果。'),('c',['其他'],'其他主题正文。')]:
        (folder/f'note_{identity}.md').write_text(f'---\ntitle: 资料{identity}\ncategory: 技术\nkeywords: {json.dumps(keywords)}\nentities: ["评测"]\n---\n\n## 正文\n\n{body}\n',encoding='utf-8')
    file=tmp_path/'output/knowledge_base/graph_viz.json'
    file.write_text(json.dumps({'nodes':[{'id':x} for x in ['a','b','c','kw:RAG','ent:评测']], 'edges':[
        {'source':'a','target':'kw:RAG','type':'keyword'},{'source':'b','target':'kw:RAG','type':'keyword'},
        {'source':'b','target':'ent:评测','type':'entity'},{'source':'c','target':'ent:评测','type':'entity'}]}),encoding='utf-8')
    return SimpleNamespace(root=tmp_path,folder=folder,file=file,engine=GraphRetrieval(tmp_path),base=[{'path':str(folder/'note_a.md'),'content':'先构建小型原型。','score':.8}])


def test_actual_expansion_paths_and_bound(graph):
    result,info=graph.engine.expand('RAG怎么实践',graph.base,3)
    assert len(result)==2 and result[1]['path'].endswith('note_b.md')
    assert info['paths'][0]['nodes'][1]['label']=='RAG'
    assert len(info['paths'][0]['nodes'])==3
    assert not any(item['path'].endswith('note_c.md') for item in result),'expansion should be bounded to one shared concept'
    assert len(graph.engine.expand('RAG',graph.base,1)[0])==1


def test_stale_edges_removed_and_cache_invalidates(graph):
    graph.engine.expand('RAG',graph.base)
    b=graph.folder/'note_b.md';b.write_text(b.read_text(encoding='utf-8').replace('["RAG"]','["修改关键词"]'),encoding='utf-8')
    result,info=graph.engine.expand('RAG',graph.base)
    assert result==graph.base and not info['paths']
    b.unlink();assert graph.engine.expand('RAG',graph.base)[0]==graph.base


@pytest.mark.parametrize('kind',['missing','invalid','wrong_shape'])
def test_graph_fallback(graph,kind):
    if kind=='missing':graph.file.unlink()
    elif kind=='invalid':graph.file.write_text('bad')
    else:graph.file.write_text('{}')
    result,info=graph.engine.expand('RAG',graph.base)
    assert result==graph.base and info['status']=='unavailable'


def test_concept_lookup_without_base(graph):
    result,info=graph.engine.expand('RAG',[],5)
    assert len(result)==2 and all(len(path['nodes'])==2 for path in info['paths'])


def test_ambiguous_legacy_identity_skipped(graph):
    folder=graph.folder.parent/'其他';folder.mkdir();(folder/'other_a.md').write_text((graph.folder/'note_a.md').read_text(encoding='utf-8'),encoding='utf-8')
    result,info=graph.engine.expand('RAG',graph.base)
    assert not info['paths'] and len(result)==1


def test_entity_and_similar_relations(graph):
    base=[{'path':str(graph.folder/'note_b.md')}]
    result,info=graph.engine.expand('评测',base,3)
    assert any(path['nodes'][1]['kind']=='entity' for path in info['paths'])
    data=json.loads(graph.file.read_text());data['edges']=[{'source':'a','target':'c','type':'similar'}];graph.file.write_text(json.dumps(data))
    result,info=graph.engine.expand('问题',graph.base)
    assert info['paths'][0]['relations']==['图谱中的相似关系']


def test_context_paths_only_include_actual_source_and_citations(graph):
    _,info=graph.engine.expand('RAG',graph.base)
    assert graph_context(info,[])['paths']==[]
    source={'document_id':'技术/note_b.md','citation_id':2,'cited':True}
    context=graph_context(info,[source]);assert context['paths'][0]['citation_ids']==[2] and context['paths'][0]['cited']
    assert 'citation_ids' not in info['paths'][0], 'do not mutate cached data'


def test_graph_answer_sends_related_original_to_model(graph,monkeypatch):
    config=SimpleNamespace(project_root=graph.root,api_key='test',api_base_url='https://test.invalid',api_model='test',api_provider='deepseek')
    monkeypatch.setattr(qa,'get_config',lambda:config)
    search=MagicMock(return_value=graph.base);monkeypatch.setattr(qa,'_search_by_method',search)
    client=MagicMock();client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='先做原型 [1]，再进行评测 [2]。'))])
    monkeypatch.setattr(qa,'OpenAI',MagicMock(return_value=client))
    data=qa.answer_question('RAG实践',top_k=3,method='graph',rewrite=False,project_root=graph.root)
    assert search.call_args.args[2]=='rrf'
    assert len(data['sources'])==2 and data['sources'][1]['retrieval_origin']=='graph'
    assert data['graph']['paths'][0]['cited']
    prompt=client.chat.completions.create.call_args.kwargs['messages'][1]['content']
    assert '用评测集比较检索效果' in prompt
    assert data['citations']['cited_ids']==[1,2]


def test_empty_answer_still_explains_graph_fallback(graph,monkeypatch):
    graph.file.unlink()
    monkeypatch.setattr(qa,'_search_by_method',lambda *a:[])
    data=qa.answer_question('不存在',method='graph',rewrite=False,project_root=graph.root)
    assert not data['sources'] and data['graph']['status']=='unavailable'
