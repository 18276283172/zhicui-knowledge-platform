import base64
import copy
import io
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PIL import Image

from webui.ai_studio import AIStudio
from webui.kb_manager import KnowledgeBaseManager

A='a'*32;B='b'*32


def png():
    output=io.BytesIO();Image.new('RGB',(200,120),'white').save(output,format='PNG')
    return {'name':'test.png','data':base64.b64encode(output.getvalue()).decode()}


def plan(count=3):
    return {'questions':[{'question':f'线程池面试问题{i+1}？','focus':'并发原理','reference':'线程池复用线程 [1]'} for i in range(count)]}


def evaluation(followup='如何处理线程池排队？'):
    return {'scores':{'accuracy':4,'logic':3,'coverage':2},'strengths':['解释了复用'],'gaps':['需要补充队列限制'],
            'suggestion':'给出具体例子。','reference_answer':'线程池复用线程 [1]','follow_up':followup}


def vision():
    return {'description':'图1为线程池示意图。','answer':'## 图片观察\n线程进入队列【图1】。\n线程池复用线程 [1]','limitations':[]}


@pytest.fixture
def studio(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda x:[1.,2.,3.])
    manager.categories.mkdir(parents=True)
    path=manager.categories/'note.md'
    path.write_text('---\ntitle: 线程池面经\ncategory: 后端\n---\n\n## 正文\n线程池复用线程，通过有界队列控制任务积压。',encoding='utf-8')
    config=lambda:SimpleNamespace(api_key='isolated-test-key',api_base_url='https://api.deepseek.com/v1',api_model='deepseek-flash')
    return AIStudio(manager,config=config,complete=Mock(return_value=plan()))


def start(studio,actor=A,**kwargs):
    document=studio.manager.document('note.md')
    return studio.interview_start(actor,{'role':'Python 后端','count':3,'documents':[document],**kwargs})


def done(studio,job,actor=A):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        value=studio.get(actor,job['kind'],job['id'])
        if value['status']!='running' and (actor,job['kind']) not in studio.active:return value
        time.sleep(.01)
    raise AssertionError('Isolated job did not complete')


def test_preparation_is_grounded_private_and_hides_future_answers(studio):
    job=done(studio,start(studio))
    assert job['phase']=='question' and len(job['rounds'])==1
    assert '_plan' not in job and 'actor' not in job
    assert job['sources'][0]['document_id']=='note.md'
    prompt=studio.complete.call_args.args[0][-1]['content']
    assert '有界队列' in prompt
    assert studio.get(B,'interview')['items']==[]
    for operation in (lambda:studio.get(B,'interview',job['id']),lambda:studio.export(B,'interview',job['id']),lambda:studio.delete(B,'interview',job['id'])):
        with pytest.raises(ValueError):operation()


def test_interview_evaluation_followup_and_report_require_no_extra_generation(studio):
    job=done(studio,start(studio));studio.complete.return_value=evaluation()
    first_version=job['version']
    job=done(studio,studio.interview_answer(A,job['id'],first_version,'线程池复用线程。'))
    assert job['phase']=='review' and job['rounds'][0]['evaluation']['scores']['accuracy']==4
    with pytest.raises(RuntimeError,match='记录已更新'):studio.interview_answer(A,job['id'],first_version,'重复提交')
    job=studio.interview_next(A,job['id'],job['version'])
    assert job['rounds'][-1]['is_followup'] and job['rounds'][-1]['main_index']==1
    job=done(studio,studio.interview_answer(A,job['id'],job['version'],'设置有界队列。'))
    job=studio.interview_next(A,job['id'],job['version'])
    assert not job['rounds'][-1]['is_followup'] and job['rounds'][-1]['main_index']==2
    calls=studio.complete.call_count
    job=studio.interview_next(A,job['id'],job['version'],finish=True)
    assert job['status']=='completed' and job['report']['answered']==2
    assert job['report']['scores']=={'accuracy':4.,'logic':3.,'coverage':2.}
    assert studio.complete.call_count==calls
    assert '我的回答' in studio.export(A,'interview',job['id'])['data'].decode()


def test_failed_evaluation_preserves_answer_and_allows_explicit_retry(studio):
    job=done(studio,start(studio));studio.complete.side_effect=RuntimeError('API secret must never leak')
    job=done(studio,studio.interview_answer(A,job['id'],job['version'],'这是我的回答'))
    assert job['status']=='ready' and job['phase']=='question'
    assert job['rounds'][-1]['draft_answer']=='这是我的回答'
    assert 'secret' not in json.dumps(job)
    studio.complete.side_effect=None;studio.complete.return_value=evaluation('')
    job=done(studio,studio.interview_answer(A,job['id'],job['version'],'这是我的回答'))
    assert job['phase']=='review' and 'draft_answer' not in job['rounds'][-1]


def test_stale_documents_and_unsafe_paths_are_rejected(studio):
    document=studio.manager.document('note.md')
    studio.manager._path('note.md').write_text('changed',encoding='utf-8')
    with pytest.raises((RuntimeError,ValueError)):studio.interview_start(A,{'role':'后端','count':3,'documents':[document]})
    for actor,kind,identity in (('../outside','interview','a'*32),(A,'../outside','a'*32),(A,'vision','../outside')):
        with pytest.raises(ValueError):studio._path(actor,kind,identity)


@pytest.mark.parametrize('count',[0,2,9,True,'3'])
def test_invalid_question_count(studio,count):
    with pytest.raises(ValueError):start(studio,count=count)
    assert studio.complete.call_count==0


def test_no_kb_mode_and_empty_report_do_not_invent_performance(studio):
    job=done(studio,start(studio,use_kb=False))
    assert not job['sources'] and '未使用知识库' in job['scope']
    job=studio.interview_next(A,job['id'],job['version'],finish=True)
    assert job['report']['answered']==0 and all(v is None for v in job['report']['scores'].values())


def test_restart_recovers_interrupted_request_without_recalling_model(studio):
    job=done(studio,start(studio));record=studio._load(A,'interview',job['id']);record.update(status='running',phase='evaluating');studio._save(record)
    second=AIStudio(studio.manager,config=studio.config,complete=Mock())
    recovered=second.get(A,'interview',job['id'])
    assert recovered['status']=='ready' and '重启' in recovered['error']
    second.complete.assert_not_called()


def test_real_vision_sends_normalized_image_bytes_and_kb_sources(studio):
    studio.complete.return_value=vision()
    job=done(studio,studio.vision_start(A,{'question':'线程池怎么工作？','files':[png()]}))
    assert job['status']=='completed' and job['citations']['cited_ids']==[1]
    messages=studio.complete.call_args.args[0]
    blocks=messages[-1]['content']
    assert studio.complete.call_args.kwargs['vision'] is True
    url=next(block['image_url']['url'] for block in blocks if block['type']=='image_url')
    raw=base64.b64decode(url.split(',')[1]);assert raw.startswith(b'\xff\xd8')
    assert studio.image(A,job['id'],1)['data']==raw
    for action in (lambda:studio.image(B,job['id'],1),lambda:studio.export(B,'vision',job['id']),lambda:studio.delete(B,'vision',job['id'])):
        with pytest.raises(ValueError):action()
    studio.delete(A,'vision',job['id'])
    with pytest.raises(ValueError):studio.image(A,job['id'],1)


def test_ocr_mode_never_claims_to_send_visual_input(studio):
    studio.recognize=Mock(return_value={'blocks':[{'text':'线程池使用有界队列'}]})
    studio.complete.return_value=vision()
    job=done(studio,studio.vision_start(A,{'question':'解释图片文字','mode':'ocr','files':[png()]}))
    assert job['status']=='completed' and '线程池使用有界队列' in job['ocr_text']
    assert studio.complete.call_args.kwargs['vision'] is False
    assert isinstance(studio.complete.call_args.args[0][-1]['content'],str)
    assert '不能理解图形' in job['scope']


@pytest.mark.parametrize('files',[[],[png()]*4,[{'data':'not-base64'}],[{'data':base64.b64encode(b'<svg onload="evil()"/>').decode()}]])
def test_invalid_images_are_rejected_before_model_call(studio,files):
    with pytest.raises(ValueError):studio.vision_start(A,{'question':'解释图片','files':files})
    assert studio.complete.call_count==0


def test_image_metadata_is_stripped_and_dimensions_are_bounded():
    output=io.BytesIO();image=Image.new('RGB',(3000,1500),'white');exif=Image.Exif();exif[270]='PRIVATE-METADATA'
    image.save(output,format='JPEG',exif=exif)
    normalized=AIStudio.normalize_images([{'data':base64.b64encode(output.getvalue()).decode()}])
    raw,meta=normalized[0]
    assert meta['width']==2048 and b'PRIVATE-METADATA' not in raw


def test_unknown_citations_and_missing_kb_are_visible(studio):
    studio.complete.return_value={**vision(),'answer':'一般建议 [99]'}
    job=done(studio,studio.vision_start(A,{'question':'线程池','files':[png()]}))
    assert job['citations']['unknown_ids']==[99] and job['warnings']
    studio.complete.return_value=vision()
    job=done(studio,studio.vision_start(A,{'question':'unmatchedxyz','files':[png()]}))
    assert not job['sources'] and any('没有检索到' in value for value in job['warnings'])


def test_active_job_limit_and_busy_delete_do_not_duplicate_calls(studio):
    event=threading.Event()
    def blocked(*args,**kwargs):event.wait(4);return plan()
    studio.complete.side_effect=blocked
    try:
        first=start(studio)
        with pytest.raises(RuntimeError):start(studio)
        with pytest.raises(RuntimeError):studio.delete(A,'interview',first['id'])
        second=start(studio,B)
        with pytest.raises(RuntimeError):start(studio,'c'*32)
    finally:event.set()
    done(studio,first);done(studio,second,B)


def test_openai_request_uses_json_and_disables_automatic_retries(studio):
    response=SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop',message=SimpleNamespace(content=json.dumps(vision())))])
    client=Mock();client.chat.completions.create.return_value=response
    with patch('webui.ai_studio.OpenAI') as factory:
        factory.return_value.__enter__.return_value=client
        assert studio._complete([{'role':'user','content':'JSON'}],vision=True)['answer']
        assert factory.call_args.kwargs['max_retries']==0
        assert factory.call_args.kwargs['timeout']==90
        assert client.chat.completions.create.call_args.kwargs['response_format']=={'type':'json_object'}
