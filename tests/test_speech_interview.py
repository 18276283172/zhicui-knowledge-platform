import base64
import io
import json
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from unittest.mock import patch

import numpy as np
import pytest

from webui.accounts import AccessError,Accounts
from webui.speech_interview import SpeechInterview,MAX_BYTES
from webui.collaboration import make_handler
from tests.test_collaboration import Client
from tests.test_ai_studio import studio,start,done,evaluation,A

AUTH={'user_id':'a'*32,'workspace':'p'+'a'*32}
OTHER={'user_id':'b'*32,'workspace':'p'+'b'*32}
JOB={'id':'c'*32,'version':2,'status':'ready','phase':'question','rounds':[{'index':1}]}

def wav(seconds=1,rate=16000,channels=1,width=2,silent=False):
    data=io.BytesIO()
    with wave.open(data,'wb') as stream:
        stream.setnchannels(channels);stream.setsampwidth(width);stream.setframerate(rate)
        values=np.zeros(int(seconds*rate)*channels,dtype='<i2') if silent else (np.sin(np.arange(int(seconds*rate)*channels)*.15)*12000).astype('<i2')
        stream.writeframes(values.tobytes())
    return base64.b64encode(data.getvalue()).decode()

def wait(service,auth,job):
    for _ in range(200):
        result=service.get(auth,job['id'])
        if result['status']!='running':return result
        time.sleep(.01)
    raise AssertionError('Speech fixture did not finish')

def test_local_task_no_audio_saved_manual_confirmation_and_ownership(tmp_path):
    service=SpeechInterview(tmp_path,decode=lambda samples:'线程池复用线程。')
    result=wait(service,AUTH,service.start(AUTH,JOB,wav()))
    assert result['status']=='completed' and result['text']=='线程池复用线程。'
    assert result['seconds']==1 and result['version']==2 and result['round_index']==1
    assert not any(k in result for k in ('_user','_workspace','audio','samples','model_dir'))
    assert not list(tmp_path.rglob('*'))
    with pytest.raises(AccessError) as e:service.get(OTHER,result['id'])
    assert e.value.status==404
    with pytest.raises(AccessError):service.get({**AUTH,'workspace':'t'+'d'*32},result['id'])
    with pytest.raises(AccessError):service.discard(OTHER,result['id'])
    service.discard(AUTH,result['id'])
    with pytest.raises(AccessError):service.get(AUTH,result['id'])

@pytest.mark.parametrize('payload',[None,'','@@@',base64.b64encode(b'not wave').decode(),wav(seconds=.5),wav(rate=8000),wav(channels=2),wav(silent=True),wav(width=1)],ids=['null','empty','base64','not-wav','short','sample-rate','stereo','silence','sample-width'])
def test_reject_invalid_silent_or_unsupported_audio(payload):
    with pytest.raises(AccessError):SpeechInterview.audio(payload)

def test_truncated_excessive_and_clipped_audio():
    raw=base64.b64decode(wav())[:-10]
    with pytest.raises(AccessError,match='不完整'):SpeechInterview.audio(base64.b64encode(raw).decode())
    with pytest.raises(AccessError) as e:SpeechInterview.audio('a'*(MAX_BYTES*2))
    assert e.value.status==413
    data=io.BytesIO()
    with wave.open(data,'wb') as s:
        s.setparams((1,2,16000,0,'NONE','not compressed'));s.writeframes(np.full(16000,32767,dtype='<i2').tobytes())
    _,meta=SpeechInterview.audio(base64.b64encode(data.getvalue()).decode())
    assert '削波' in meta['warning']

def test_single_model_admission_discard_during_inference_and_ttl(tmp_path):
    gate=threading.Event();clock=[1000.]
    def decode(samples):gate.wait(2);return '转写完成'
    service=SpeechInterview(tmp_path,decode=decode,clock=lambda:clock[0])
    job=service.start(AUTH,JOB,wav())
    try:
        with pytest.raises(AccessError) as e:service.start(OTHER,JOB,wav())
        assert e.value.status==409
        service.discard(AUTH,job['id'])
        assert service.busy
    finally:gate.set()
    for _ in range(100):
        if not service.busy:break
        time.sleep(.01)
    assert not service.busy and not service.jobs
    clock[0]+=4;result=wait(service,AUTH,service.start(AUTH,JOB,wav()))
    clock[0]+=601
    with pytest.raises(AccessError):service.get(AUTH,result['id'])
    assert not service.jobs

def test_validation_failure_releases_slot_and_rapid_retry_limited(tmp_path):
    service=SpeechInterview(tmp_path,decode=lambda s:'有效回答')
    with pytest.raises(AccessError):service.start(AUTH,JOB,wav(silent=True))
    assert not service.busy
    wait(service,AUTH,service.start(AUTH,JOB,wav()))
    with pytest.raises(AccessError) as e:service.start(AUTH,JOB,wav())
    assert e.value.status==429
    with pytest.raises(AccessError):service.start(OTHER,{**JOB,'phase':'review'},wav())

@pytest.mark.parametrize('value',['',None,'x'*6001])
def test_invalid_transcript_and_internal_exceptions_do_not_leak(tmp_path,value):
    service=SpeechInterview(tmp_path,decode=lambda s:value)
    result=wait(service,AUTH,service.start(AUTH,JOB,wav()))
    assert result['status']=='failed' and not result['text'] and not service.busy
    service=SpeechInterview(tmp_path,decode=lambda s:(_ for _ in ()).throw(RuntimeError('private-secret')))
    result=wait(service,AUTH,service.start(AUTH,JOB,wav()))
    assert 'private-secret' not in json.dumps(result)

def test_options_missing_model_disabled_and_text_fallback(tmp_path,monkeypatch):
    monkeypatch.delenv('ZC_SPEECH_MODEL_DIR',raising=False)
    assert not SpeechInterview(tmp_path).options()['available']
    monkeypatch.setenv('ZC_SPEECH_ENABLED','0')
    service=SpeechInterview(tmp_path,decode=lambda s:'回答')
    assert not service.options()['available']
    with pytest.raises(AccessError) as e:service.start(AUTH,JOB,wav())
    assert e.value.status==503


def test_private_question_reading_cache_limits_and_sanitized_failure(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    tts=tmp_path/'tts';tts.mkdir()
    for name in ('model.onnx','lexicon.txt','tokens.txt','date.fst','phone.fst','number.fst'):(tts/name).write_bytes(b'fixture')
    monkeypatch.setenv('ZC_TTS_MODEL_DIR',str(tts))
    service=SpeechInterview(tmp_path,decode=lambda s:'转写')
    engine=Mock();engine.generate.return_value=SimpleNamespace(samples=np.ones(8000)*.1,sample_rate=8000)
    job={**JOB,'rounds':[{'question':'请介绍线程池。'}]}
    with patch('sherpa_onnx.OfflineTts',return_value=engine):
        raw=service.read(AUTH,job);assert raw.startswith(b'RIFF')
        assert service.read(AUTH,job)==raw and engine.generate.call_count==1
        service.read(OTHER,job);assert engine.generate.call_count==2
        for i in range(9):service.read(AUTH,{**job,'version':i+10})
        assert len(service.read_cache)<=8
        engine.generate.side_effect=RuntimeError('private error secret')
        with pytest.raises(AccessError) as e:service.read(AUTH,{**job,'version':99})
        assert e.value.status==503 and 'secret' not in str(e.value)
        assert service.tts_lock.acquire(blocking=False);service.tts_lock.release()
    with pytest.raises(AccessError):service.read(AUTH,{**job,'rounds':[]})

def test_confirmed_voice_answer_report_and_export(studio):
    job=done(studio,start(studio));studio.complete.return_value=evaluation('')
    job=done(studio,studio.interview_answer(A,job['id'],job['version'],'线程池复用线程。',{'mode':'voice','seconds':30.25,'edited':True,'audio':'not retained'}))
    assert job['rounds'][0]['delivery']=={'mode':'voice','seconds':30.25,'edited':True}
    job=studio.interview_next(A,job['id'],job['version'],finish=True)
    assert job['report']['voice_rounds']==1 and job['report']['voice_seconds']==30.25
    assert '录音不保存' in studio.export(A,'interview',job['id'])['data'].decode()
    assert 'not retained' not in json.dumps(job)

@pytest.mark.parametrize('delivery',[{},True,{'mode':'voice','seconds':0},{'mode':'voice','seconds':181},{'mode':'voice','seconds':float('nan')},{'mode':'voice','seconds':True},{'mode':'voice','seconds':10,'edited':'yes'}])
def test_invalid_voice_delivery_does_not_trigger_model(studio,delivery):
    job=done(studio,start(studio));count=studio.complete.call_count
    with pytest.raises(ValueError):studio.interview_answer(A,job['id'],job['version'],'回答',delivery)
    assert studio.complete.call_count==count

def test_gateway_auth_csrf_actor_override_scope_and_version(tmp_path):
    observed=[];owners={}
    class Worker(BaseHTTPRequestHandler):
        def do_GET(self):
            actor=self.headers.get('X-Zhicui-Actor');observed.append(actor)
            data={**JOB} if actor in owners else {'error':'记录不存在'}
            raw=json.dumps(data).encode();self.send_response(200 if actor in owners else 404);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    private=ThreadingHTTPServer(('127.0.0.1',0),Worker);threading.Thread(target=private.serve_forever,daemon=True).start()
    class Workers:
        def get(self,scope):return {'port':private.server_port,'secret':'fixture-secret'}
    service=SpeechInterview(tmp_path,decode=lambda s:'确认后的文字回答')
    accounts=Accounts(tmp_path);app=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,Workers(),speech_service=service));threading.Thread(target=app.serve_forever,daemon=True).start()
    try:
        url='http://127.0.0.1:'+str(app.server_port);a,b,anon=Client(url),Client(url),Client(url)
        assert anon.request('/api/interview/speech/options')[0]==401
        assert anon.request('/api/interview/speech/start',{})[0]==401
        a.register('alice');b.register('bobby');owners[a.state['user']['id']]=True
        body={'id':JOB['id'],'version':2,'audio':wav()}
        assert a.request('/api/interview/speech/start',body,{'X-CSRF-Token':'bad'})[0]==403
        assert b.request('/api/interview/speech/start',body,{'X-Zhicui-Actor':a.state['user']['id']})[0]==404
        assert observed[-1]==b.state['user']['id']
        assert a.request('/api/interview/speech/start',{**body,'version':1})[0]==409
        status,job=a.request('/api/interview/speech/start',body);assert status==200
        result=wait(service,{'user_id':a.state['user']['id'],'workspace':a.state['workspace']['id']},job)
        assert b.request('/api/interview/speech/jobs?id='+job['id'])[0]==404
        assert b.request('/api/interview/speech/discard',{'id':job['id']})[0]==404
        assert a.request('/api/interview/speech/jobs?id='+job['id'])[1]['text']==result['text']
        with patch.object(service,'read',return_value=b'RIFF-private-fixture') as read:
            status,data=a.request('/api/interview/speech/read',{'id':JOB['id'],'version':2,'text':'不应朗读客户端的任意内容'})
            assert status==200 and data==b'RIFF-private-fixture'
            assert read.call_args.args[0]['user_id']==a.state['user']['id']
            assert 'text' not in read.call_args.args[1]
            assert b.request('/api/interview/speech/read',{'id':JOB['id'],'version':2})[0]==404
        _,team=a.request('/api/teams/create',{'name':'研究组'});wid=team['workspace']['id']
        _,invite=a.request('/api/teams/invite',{'workspace':wid,'role':'viewer'});b.request('/api/teams/accept',{'code':invite['code']});b.request('/api/workspaces/switch',{'workspace':wid});b.state['workspace']['id']=wid
        assert b.request('/api/interview/speech/start',body)[0]==403
    finally:app.shutdown();app.server_close();private.shutdown();private.server_close()
