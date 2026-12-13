"""One shared, CPU-only ASR model with short-lived, account-scoped transcripts.

Audio is decoded in memory, never saved, logged, or sent to a model provider.
The caller must separately confirm the transcript as an ordinary interview answer.
"""
import base64
import importlib.util
import io
import os
import re
import threading
import time
import uuid
import wave
from pathlib import Path

from webui.accounts import AccessError

ID=re.compile(r'[a-f0-9]{32}')
MAX_SECONDS=180
MAX_BYTES=MAX_SECONDS*16000*2+4096


class SpeechInterview:
    def __init__(self,root,decode=None,clock=time.monotonic):
        self.model_dir=Path(os.getenv('ZC_SPEECH_MODEL_DIR') or Path(root)/'models/voice/sensevoice-int8-20250909')
        self.decode=decode or self._decode
        self.injected=decode is not None
        self.clock=clock;self.lock=threading.RLock();self.jobs={};self.last_start={}
        self.busy=False;self.recognizer=None
        self.tts_dir=Path(os.getenv('ZC_TTS_MODEL_DIR') or Path(root)/'models/voice/chinese-tts')
        self.tts=None;self.tts_lock=threading.Lock();self.read_cache={}

    @staticmethod
    def identity(value):
        if not isinstance(value,str) or not ID.fullmatch(value):
            raise AccessError('语音任务不存在。',404)
        return value

    def options(self):
        installed=self.injected or importlib.util.find_spec('sherpa_onnx') is not None
        files=self.injected or all((self.model_dir/name).is_file() for name in ('model.int8.onnx','tokens.txt'))
        enabled=os.getenv('ZC_SPEECH_ENABLED','1')!='0'
        return {'available':bool(installed and files and enabled),'max_seconds':MAX_SECONDS,
                'tts_available':bool(installed and all((self.tts_dir/n).is_file() for n in ('model.onnx','lexicon.txt','tokens.txt','date.fst','phone.fst','number.fst'))),
                'model':'SenseVoice 本地语音识别','audio_saved':False,
                'message':'语音在本服务内转写，录音不落盘；确认提交后，回答文字会发送给已配置的点评模型。' if installed and files and enabled else '本地语音模型未就绪，请管理员运行 deploy/setup_voice.py 并安装 sherpa-onnx；仍可使用文字回答。'}

    @staticmethod
    def audio(encoded):
        if not isinstance(encoded,str) or not encoded or len(encoded)>((MAX_BYTES+2)//3)*4:
            raise AccessError('录音过大，单次最多3分钟。',413)
        try:data=base64.b64decode(encoded,validate=True)
        except (ValueError,TypeError):raise AccessError('录音编码无效。') from None
        if len(data)>MAX_BYTES:raise AccessError('录音过大。',413)
        try:
            with wave.open(io.BytesIO(data),'rb') as wav:
                if wav.getnchannels()!=1 or wav.getsampwidth()!=2 or wav.getframerate()!=16000 or wav.getcomptype()!='NONE':
                    raise AccessError('请使用16kHz、单声道、16位PCM WAV录音。')
                count=wav.getnframes()
                if not 16000<=count<=MAX_SECONDS*16000:raise AccessError('录音需为1秒至3分钟。')
                raw=wav.readframes(count)
                if len(raw)!=count*2:raise AccessError('录音数据不完整，请重新录制。')
        except (wave.Error,EOFError,OverflowError):raise AccessError('无法读取录音，请重新录制。') from None
        import numpy as np
        samples=np.frombuffer(raw,dtype='<i2').astype('float32')/32768.0
        if float(np.max(np.abs(samples)))<0.003:
            raise AccessError('没有录到有效声音，请检查麦克风或提高音量后重试。')
        clipping=float(np.mean(np.abs(samples)>=0.995))
        return samples,{'seconds':round(count/16000,2),'warning':'录音中出现较多削波失真，请降低麦克风音量。' if clipping>0.01 else ''}

    def _decode(self,samples):
        import sherpa_onnx
        if self.recognizer is None:
            self.recognizer=sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(self.model_dir/'model.int8.onnx'),tokens=str(self.model_dir/'tokens.txt'),
                num_threads=2,provider='cpu',language='auto',use_itn=True,debug=False)
        stream=self.recognizer.create_stream();stream.accept_waveform(16000,samples)
        self.recognizer.decode_stream(stream)
        return stream.result.text

    def read(self,auth,interview):
        """Read the actual current private question; no arbitrary client text accepted."""
        if not self.options()['tts_available']:raise AccessError('本地中文朗读模型未就绪，请使用系统中文声音。',503)
        question=interview.get('rounds',[{}])[-1].get('question','') if interview.get('rounds') else ''
        if not isinstance(question,str) or not question.strip() or len(question)>900:
            raise AccessError('当前没有可朗读的题目。',409)
        if not self.tts_lock.acquire(blocking=False):raise AccessError('中文朗读正在准备，请稍后重试。',409)
        try:
            key=(auth['user_id'],auth['workspace'],interview['id'],interview['version'])
            for old,entry in list(self.read_cache.items()):
                if self.clock()-entry[0]>600:self.read_cache.pop(old,None)
            if key in self.read_cache:return self.read_cache[key][1]
            import sherpa_onnx
            import numpy as np
            if self.tts is None:
                config=sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(
                    vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=str(self.tts_dir/'model.onnx'),
                        lexicon=str(self.tts_dir/'lexicon.txt'),tokens=str(self.tts_dir/'tokens.txt')),
                    num_threads=2,provider='cpu',debug=False),
                    rule_fsts=','.join(str(self.tts_dir/n) for n in ('phone.fst','date.fst','number.fst')),max_num_sentences=1)
                self.tts=sherpa_onnx.OfflineTts(config)
            config=sherpa_onnx.GenerationConfig();config.sid=10;config.speed=1.;config.silence_scale=.2
            audio=self.tts.generate(question,config)
            samples=np.asarray(audio.samples,dtype='float32')
            if len(samples)==0 or len(samples)>audio.sample_rate*240:raise ValueError('Invalid synthesized audio')
            pcm=(np.clip(samples,-1,1)*32767).astype('<i2').tobytes();output=io.BytesIO()
            with wave.open(output,'wb') as wav:
                wav.setparams((1,2,audio.sample_rate,0,'NONE','not compressed'));wav.writeframes(pcm)
            result=output.getvalue()
            while self.read_cache and (len(self.read_cache)>=8 or sum(len(v[1]) for v in self.read_cache.values())+len(result)>32*1024*1024):
                self.read_cache.pop(min(self.read_cache,key=lambda k:self.read_cache[k][0]))
            self.read_cache[key]=(self.clock(),result)
            return result
        except AccessError:raise
        except Exception:raise AccessError('中文朗读未完成，请重试或选择系统中文声音。',503) from None
        finally:self.tts_lock.release()

    def _cleanup(self):
        current=self.clock()
        for jid,job in list(self.jobs.items()):
            if current-job['_created']>600 and job['status']!='running':self.jobs.pop(jid,None)
        for key,last in list(self.last_start.items()):
            if current-last>600:self.last_start.pop(key,None)

    @staticmethod
    def public(job):
        return {k:v for k,v in job.items() if not k.startswith('_')}

    def start(self,auth,interview,encoded):
        if not self.options()['available']:raise AccessError(self.options()['message'],503)
        if interview.get('status')!='ready' or interview.get('phase')!='question' or not interview.get('rounds'):
            raise AccessError('本题已提交或练习已结束，请刷新后继续。',409)
        with self.lock:
            self._cleanup()
            if self.busy:raise AccessError('语音识别正在处理其他录音，请稍后重试。',409)
            key=(auth['user_id'],auth['workspace'])
            if self.clock()-self.last_start.get(key,-1000)<3:raise AccessError('请稍等几秒再提交录音。',429)
            if len(self.jobs)>=64:raise AccessError('语音任务暂满，请稍后再试。',429)
            # Reserve the global slot before allocating/decoding audio.
            self.busy=True
        try:
            samples,meta=self.audio(encoded)
            with self.lock:
                mine=[j for j in self.jobs.values() if (j['_user'],j['_workspace'])==key and j['status']!='running']
                for old in sorted(mine,key=lambda j:j['_created'])[:-7]:self.jobs.pop(old['id'],None)
                job={'id':uuid.uuid4().hex,'interview_id':interview['id'],'version':interview['version'],
                     'round_index':interview['rounds'][-1]['index'],'status':'running','text':'','error':'',**meta,
                     '_user':key[0],'_workspace':key[1],'_created':self.clock()}
                self.jobs[job['id']]=job;self.last_start[key]=self.clock()
                initial=self.public(job)
            def run():
                try:
                    text=self.decode(samples)
                    if not isinstance(text,str) or not text.strip():raise ValueError('empty transcript')
                    text=re.sub(r'<\|[^>]{0,100}\|>','',text).strip()
                    if not text or len(text)>6000:raise ValueError('invalid transcript length')
                    values={'status':'completed','text':text}
                except Exception:
                    values={'status':'failed','error':'语音转写未完成，请重新录制或使用文字回答。','text':''}
                finally:
                    with self.lock:
                        if job['id'] in self.jobs:self.jobs[job['id']].update(values)
                        self.busy=False
            threading.Thread(target=run,daemon=True,name='local-interview-asr').start()
            return initial
        except Exception:
            with self.lock:
                self.busy=False
                if 'job' in locals():self.jobs.pop(job['id'],None)
            raise

    def get(self,auth,jid):
        self.identity(jid)
        with self.lock:
            self._cleanup();job=self.jobs.get(jid)
            if not job or job['_user']!=auth['user_id'] or job['_workspace']!=auth['workspace']:
                raise AccessError('语音任务不存在或已过期。',404)
            return self.public(job)

    def discard(self,auth,jid):
        with self.lock:
            self.get(auth,jid);self.jobs.pop(jid,None)
        return {'message':'临时转写已清除。'}
