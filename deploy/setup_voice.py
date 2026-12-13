"""Download a pinned public SenseVoice model; never extract arbitrary archive paths."""
import argparse
import hashlib
import shutil
import tarfile
import urllib.request
import uuid
from pathlib import Path

MODEL_NAME='sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09'
URL='https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/'+MODEL_NAME+'.tar.bz2'
SHA256='7305f7905bfcf77fa0b39388a313f3da35c68d971661a65475b56fb2162c8e63'
DEFAULT=Path(__file__).resolve().parents[1]/'models/voice/sensevoice-int8-20250909'

def setup(directory,include_samples=False):
    directory=Path(directory).resolve();directory.mkdir(parents=True,exist_ok=True)
    if (directory/'model.int8.onnx').is_file() and (directory/'tokens.txt').is_file():
        print('Voice model already installed.',flush=True);return
    archive=directory/('download-'+uuid.uuid4().hex+'.tmp')
    temporary=[]
    try:
        req=urllib.request.Request(URL,headers={'User-Agent':'Zhicui-voice-setup'})
        digest=hashlib.sha256();total=0;last=0
        with urllib.request.urlopen(req,timeout=60) as response,archive.open('wb') as out:
            while True:
                chunk=response.read(1024*1024)
                if not chunk:break
                total+=len(chunk)
                if total>180*1024*1024:raise ValueError('Unexpected model archive size.')
                out.write(chunk);digest.update(chunk)
                if total-last>=20*1024*1024:print('Downloaded',total//1024//1024,'MiB',flush=True);last=total
        if digest.hexdigest()!=SHA256:raise ValueError('Official model archive checksum mismatch.')
        wanted={'model.int8.onnx','tokens.txt'}
        if include_samples:wanted|={'test_wavs/zh.wav','test_wavs/en.wav'}
        with tarfile.open(archive,'r:bz2') as bundle:
            for name in sorted(wanted):
                member=bundle.getmember(MODEL_NAME+'/'+name)
                if not member.isfile() or member.size>300*1024*1024:raise ValueError('Unexpected model asset.')
                dest=directory/name;dest.parent.mkdir(parents=True,exist_ok=True)
                temp=dest.with_name(dest.name+'.'+uuid.uuid4().hex+'.tmp');temporary.append(temp)
                with bundle.extractfile(member) as source,temp.open('wb') as target:shutil.copyfileobj(source,target)
                temp.replace(dest)
        print('SenseVoice model installed; archive checksum verified.',flush=True)
    finally:
        archive.unlink(missing_ok=True)
        for path in temporary:path.unlink(missing_ok=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--directory',type=Path,default=DEFAULT);parser.add_argument('--include-samples',action='store_true');args=parser.parse_args()
    setup(args.directory,args.include_samples)
