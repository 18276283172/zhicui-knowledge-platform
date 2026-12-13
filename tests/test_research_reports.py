import io
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from docx import Document
from webui.kb_manager import KnowledgeBaseManager
from webui import research_reports as reports
from src.kb_agent import qa


@pytest.fixture
def setup(tmp_path, monkeypatch):
    manager = KnowledgeBaseManager(tmp_path)
    folder = manager.categories / '研究'; folder.mkdir(parents=True)
    a = folder/'note_a.md'; b = folder/'note_b.md'
    a.write_text('---\ntitle: 学习路径\ncategory: 研究\nkeywords: [RAG]\n---\n\n## 正文\n\n从小项目开始学习检索增强生成。\n\n以召回率衡量检索效果。\n', encoding='utf-8')
    b.write_text('---\ntitle: 实践方法\ncategory: 研究\nsource_type: local\n---\n\n## 操作\n\n先建立评测集，再比较检索方案。\n', encoding='utf-8')
    selections = [{key: manager._read(p)[key] for key in ('id','revision')} for p in (a,b)]
    config = SimpleNamespace(api_key='test-secret', api_base_url='https://test.invalid/v1', api_model='test-model', api_provider='deepseek')
    monkeypatch.setattr(reports, 'get_config', lambda: config)
    client = MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='## 核心发现\n先建立评测集 [3]。小项目适合起步 [1]。'), finish_reason='stop')])
    factory = MagicMock(return_value=client); monkeypatch.setattr(reports,'OpenAI',factory)
    return SimpleNamespace(manager=manager,service=reports.ResearchReports(manager),selected=selections,a=a,b=b,client=client,factory=factory,config=config)


def completed(service, identity):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        job=service.get(identity)
        if job['status']!='running':return job
        time.sleep(.01)
    raise AssertionError('worker did not complete')


def test_grounded_snapshot_releases_kb_lock(setup):
    s=setup; entered=threading.Event();release=threading.Event()
    response=s.client.chat.completions.create.return_value
    def create(**kwargs):
        assert s.manager.lock.acquire(False), 'LLM must not hold KB lock'
        s.manager.lock.release();entered.set();assert release.wait(3);return response
    s.client.chat.completions.create.side_effect=create
    job=s.service.start('RAG 学习',s.selected)
    assert entered.wait(3)
    try:
        with pytest.raises(RuntimeError,match='已有报告'):s.service.start('第二份',s.selected)
        s.a.write_text('changed',encoding='utf-8');s.b.unlink()
    finally:release.set()
    job=completed(s.service,job['id']);assert job['status']=='completed'
    assert len(job['documents'])==2 and len(job['sources'])==3
    assert job['citations']['cited_ids']==[] and job['report_text']=='## 核心发现\n先建立评测集。小项目适合起步。'
    assert job['sources'][0]['excerpt']=='从小项目开始学习检索增强生成。'
    prompt=s.client.chat.completions.create.call_args.kwargs['messages'][1]['content']
    assert '先建立评测集' in prompt and 'changed' not in prompt
    assert 'test-secret' not in json.dumps(job)
    assert all('path' not in source for source in job['sources'])
    assert s.factory.call_args.kwargs['max_retries']==0


@pytest.mark.parametrize('topic', ['', ' '*4, 'x'*151, None, 3])
def test_invalid_topic(setup,topic):
    with pytest.raises(ValueError):setup.service.start(topic,setup.selected)
    setup.factory.assert_not_called()


@pytest.mark.parametrize('kind',['stale','duplicate','traversal','empty','too_many','no_body'])
def test_invalid_selection_never_calls_model(setup,kind):
    s=setup;selected=list(s.selected)
    if kind=='stale':s.a.write_text('modified',encoding='utf-8')
    elif kind=='duplicate':selected=[selected[0],selected[0]]
    elif kind=='traversal':selected=[{'id':'../../outside.md','revision':'bad'}]
    elif kind=='empty':selected=[]
    elif kind=='too_many':selected=selected*7
    else:
        s.a.write_text('---\ntitle: 空白\n---\n\n# 空白\n',encoding='utf-8');selected=[{key:s.manager._read(s.a)[key] for key in ('id','revision')}]
    with pytest.raises(ValueError):s.service.start('主题',selected)
    s.factory.assert_not_called()


def test_kb_busy_and_missing_key(setup):
    s=setup;s.manager.lock.acquire()
    try:
        with pytest.raises(RuntimeError,match='正在更新'):s.service.start('主题',s.selected)
        with pytest.raises(RuntimeError):s.service.preview('主题')
    finally:s.manager.lock.release()
    s.config.api_key=''
    with pytest.raises(ValueError,match='API Key'):s.service.start('主题',s.selected)


def test_history_exports_and_restart(setup):
    s=setup;job=completed(s.service,s.service.start('RAG/实践：对比',s.selected)['id'])
    other=reports.ResearchReports(s.manager)
    assert other.get()['reports'][0]['topic']==job['topic']
    md=other.export(job['id'],'markdown');assert '原文快照' not in md['data'].decode() and '[1]' not in md['data'].decode();assert '/' not in md['filename']
    word=Document(io.BytesIO(other.export(job['id'],'docx')['data']))
    assert '先建立评测集' in '\n'.join(p.text for p in word.paragraphs)
    assert json.loads(other.export(job['id'],'json')['data'])['sources']==job['sources']
    assert all(p.parent==s.service.root for p in s.service.root.glob('*'))
    assert not (s.manager.root/'research_reports').exists()
    with pytest.raises(ValueError):other.export(job['id'],'exe')
    with pytest.raises(ValueError):other.get('../../secret')


def test_restart_marks_interrupted_without_model(setup):
    s=setup;job={'id':'a'*32,'status':'running','topic':'旧任务','created_at':'2020','documents':[]}
    s.service._save(job);other=reports.ResearchReports(s.manager)
    assert other.get(job['id'])['status']=='failed'
    with pytest.raises(ValueError):other.export(job['id'])
    s.factory.assert_not_called()


@pytest.mark.parametrize('kind',['network','empty','unknown','uncited','length'])
def test_failure_and_citation_warnings(setup,kind):
    s=setup;choice=s.client.chat.completions.create.return_value.choices[0]
    if kind=='network':s.client.chat.completions.create.side_effect=RuntimeError('contains test-secret')
    elif kind=='empty':choice.message.content=''
    elif kind=='unknown':choice.message.content='结论 [99]'
    elif kind=='uncited':choice.message.content='没有引用'
    else:choice.finish_reason='length'
    job=completed(s.service,s.service.start('主题',s.selected)['id'])
    if kind in ('network','empty'):
        assert job['status']=='failed' and job['failure_message'] and 'test-secret' not in str(job)
    else:
        assert job['status']=='completed'
        assert bool(job['warnings'])==(kind=='length')
        assert '[99]' not in job['answer']
    assert s.service.active is None and s.client.chat.completions.create.call_count==1


def test_preview_deduplicates_and_does_not_call_llm(setup,monkeypatch):
    s=setup
    monkeypatch.setattr(qa,'_search_by_method',lambda *a:[{'path':str(s.a)},{'path':str(s.a)},{'path':'../../bad.md'},{'path':str(s.b)}])
    data=s.service.preview('主题','keyword')
    assert [doc['id'] for doc in data['documents']]==[item['id'] for item in s.selected]
    assert data['documents'][0]['revision']==s.selected[0]['revision']
    s.factory.assert_not_called()
    with pytest.raises(ValueError):s.service.preview('主题','invalid')


def test_report_path_symlink_is_rejected(setup,tmp_path):
    s=setup;s.service.root.mkdir(parents=True);outside=tmp_path/'elsewhere.json';outside.write_text('{}')
    link=s.service.root/('b'*32+'.json')
    try:link.symlink_to(outside)
    except OSError:pytest.skip('Windows symlink privilege unavailable')
    with pytest.raises(ValueError):s.service.get('b'*32)


def test_word_preserves_table_bold_list_and_quotes(setup):
    s=setup
    s.client.chat.completions.create.return_value.choices[0].message.content='## 对照\n\n| 资料 | 观点 |\n| --- | --- |\n| 原型 [1] | **先动手** |\n\n- **小项目**起步 [1]\n\n1. 建立评测 [3]\n\n> 保留的分析摘录'
    job=completed(s.service,s.service.start('对照',s.selected)['id'])
    word=Document(io.BytesIO(s.service.export(job['id'],'docx')['data']))
    assert len(word.tables)==1 and word.tables[0].cell(1,1).text=='先动手'
    assert any(run.bold for run in word.tables[0].cell(1,1).paragraphs[0].runs)
    assert any(p.style.name=='List Bullet' for p in word.paragraphs)
    assert any(p.style.name=='List Number' for p in word.paragraphs)
    assert any(p.style.name=='Quote' and '保留的分析摘录' in p.text for p in word.paragraphs)


def test_historical_report_presentation_does_not_rewrite_snapshots(setup):
    s=setup
    job=completed(s.service,s.service.start('旧报告',s.selected)['id'])
    job.pop('report_text');job.pop('report_warnings')
    job['answer']='## 旧报告\n结论【1】和 [2, 3]。\n\n1. 学习 2026 年案例。\n\n`a[1]`'
    job['warnings']=['模型未标注有效引用；请逐项核对下方参考片段。','报告达到输出长度上限，内容可能不完整。']
    s.service._save(job);original=s.service._path(job['id']).read_bytes()
    view=s.service.get(job['id'])
    assert '【1】' not in view['report_text'] and '[2, 3]' not in view['report_text']
    assert '1. 学习 2026' in view['report_text'] and '`a[1]`' in view['report_text']
    assert len(view['report_warnings'])==1 and view['sources']==job['sources']
    for format in ['markdown','docx','json']:s.service.export(job['id'],format)
    assert s.service._path(job['id']).read_bytes()==original
    assert view['answer']==job['answer']
    exported=json.loads(s.service.export(job['id'],'json')['data'])
    assert exported['answer']==view['report_text'] and exported['warnings']==view['report_warnings']
    assert s.client.chat.completions.create.call_count==1


def test_citation_removal_preserves_code_links_and_numbers():
    value='发现[1]，结论【2】【3】；比较［1，2］。\n\n1. 使用 3 个样本。\n\n```python\na = [1]\n```\n\n`items[2]` 与 [文档](https://example.com/guide)'
    cleaned=reports.report_text(value)
    assert cleaned.startswith('发现，结论；比较。')
    assert '1. 使用 3 个样本。' in cleaned and 'a = [1]' in cleaned and '`items[2]`' in cleaned
    assert '[文档](https://example.com/guide)' in cleaned
