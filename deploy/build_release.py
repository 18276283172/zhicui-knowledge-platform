"""Package code/configuration only. Never package .env, accounts, images or browser profiles."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT=Path(__file__).resolve().parents[1]
FOLDERS=('src','webui','config','deploy','docs')
EXTENSIONS={'.py','.js','.css','.html','.svg','.png','.jpg','.jpeg','.woff','.woff2','.ico','.json','.yaml','.yml','.md','.txt','.service','.conf'}


def files(root):
    for folder in FOLDERS:
        for path in sorted((root/folder).rglob('*')):
            rel=path.relative_to(root)
            if not path.is_file() or path.is_symlink() or any(part.startswith('.') or part=='__pycache__' for part in rel.parts):
                continue
            if path.suffix in EXTENSIONS or rel.as_posix()=='deploy/production.env.example':
                yield path
    for name in ('requirements.txt','.env.example','README.md','login_xhs.py','xiaohongshu.py'):
        if (root/name).is_file():
            yield root/name


def build(root,destination):
    if destination.exists():
        raise FileExistsError('Destination exists; choose a new release filename.')
    destination.parent.mkdir(parents=True,exist_ok=True)
    manifest=[]
    with ZipFile(destination,'x',ZIP_DEFLATED) as archive:
        for path in files(root):
            name=path.relative_to(root).as_posix()
            data=path.read_bytes()
            archive.writestr(name,data)
            manifest.append({'file':name,'sha256':hashlib.sha256(data).hexdigest()})
        archive.writestr('release-manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
    return len(manifest)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    print('Packaged',build(ROOT,args.out.resolve()),'code/config files; private data and credentials excluded.')
