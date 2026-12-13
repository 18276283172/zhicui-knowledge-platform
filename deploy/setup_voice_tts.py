"""Download a pinned public Chinese TTS model; never extract arbitrary archive paths."""
import argparse
import hashlib
import shutil
import tarfile
import urllib.request
import uuid
from pathlib import Path

MODEL_NAME='vits-icefall-zh-aishell3'
URL='https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/'+MODEL_NAME+'.tar.bz2'
SHA256='ab468db3a3308cdd861495e0db2f25d79418a0c00639f74944c7cdf5dd8c6ec1'
DEFAULT=Path(__file__).resolve().parents[1]/'models/voice/chinese-tts'

def setup(directory,include_samples=False):
    directory=Path(directory).resolve();directory.mkdir(parents=True,exist_ok=True)
    if all((directory/name).is_file() for name in ('model.onnx','tokens.txt','lexicon.txt','date.fst','phone.fst','number.fst')):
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
        wanted={'model.onnx','tokens.txt','lexicon.txt','date.fst','number.fst','phone.fst'}
        
        with tarfile.open(archive,'r:bz2') as bundle:
            for name in sorted(wanted):
                member=bundle.getmember(MODEL_NAME+'/'+name)
                if not member.isfile() or member.size>300*1024*1024:raise ValueError('Unexpected model asset.')
                dest=directory/name;dest.parent.mkdir(parents=True,exist_ok=True)
                temp=dest.with_name(dest.name+'.'+uuid.uuid4().hex+'.tmp');temporary.append(temp)
                with bundle.extractfile(member) as source,temp.open('wb') as target:shutil.copyfileobj(source,target)
                temp.replace(dest)
        print('Chinese TTS model installed; archive checksum verified.',flush=True)
    finally:
        archive.unlink(missing_ok=True)
        for path in temporary:path.unlink(missing_ok=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--directory',type=Path,default=DEFAULT);parser.add_argument('--include-samples',action='store_true');args=parser.parse_args()
    setup(args.directory,args.include_samples)
