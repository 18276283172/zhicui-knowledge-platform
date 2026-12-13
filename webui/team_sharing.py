"""Copy explicitly selected revisions and local images into an authorized team KB."""
import base64
import hashlib
import json
import re
import uuid
from pathlib import Path
import yaml
from webui.kb_tools import _snapshot, _image_path
from webui.kb_manager import split_document
from src.knowledge_base.builder import _slugify

MAX_BYTES=20*1024*1024
IMAGE=re.compile(r'!\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s)]+))(?:\s+["\'][^\n]*["\'])?\s*\)')


def prepare(manager,selected,source_id,source_name):
    if not manager.lock.acquire(blocking=False):
        raise RuntimeError('知识库正在更新，请稍后分享。')
    try:
        documents=_snapshot(manager,selected,1,20)
        total=0
        images={}
        output=[]
        for doc in documents:
            body=doc['body']
            def replace(match):
                nonlocal total
                ref=match.group(1) or match.group(2)
                if ref.startswith(('http://','https://')):
                    return match.group(0)
                path=_image_path(manager,manager._path(doc['id']),ref)
                if path is None or not path.is_file():
                    raise ValueError('笔记引用的本地图片不存在或路径无效，请先修复后分享。')
                if path.suffix.lower() not in ('.png','.jpg','.jpeg','.gif','.webp','.bmp','.tif','.tiff'):
                    raise ValueError('不支持分享该图片格式。')
                if path.stat().st_size>MAX_BYTES:
                    raise ValueError('图片过大，请减少所选笔记。')
                data=path.read_bytes()
                name='shared_'+hashlib.sha256(data).hexdigest()+path.suffix.lower()
                if name not in images:
                    total+=len(data)
                    if total>MAX_BYTES:
                        raise ValueError('每次分享的图片与正文合计最多20MB。')
                    images[name]=base64.b64encode(data).decode()
                return match.group(0).replace(ref,'../../images/'+name,1)
            body=IMAGE.sub(replace,body)
            total+=len(body.encode())
            if total>MAX_BYTES or len(body)>2_000_000:
                raise ValueError('所选内容过大，请分批分享。')
            key=hashlib.sha256((source_id+'\0'+doc['id']+'\0'+doc['revision']).encode()).hexdigest()
            metadata={k:doc[k] for k in ('title','category','author','url','keywords','tags','post_id','custom_tags')}
            metadata.update(source_type='shared',source_name=source_name,shared_key=key)
            output.append({'metadata':metadata,'body':body})
        return {'documents':output,'images':images}
    finally:
        manager.lock.release()


def receive(manager,payload):
    documents=payload.get('documents',[])
    if not 1<=len(documents)<=20:
        raise ValueError('每次可分享1–20篇笔记。')
    decoded={}
    total=0
    for name,value in payload.get('images',{}).items():
        if not re.fullmatch(r'shared_[a-f0-9]{64}\.(png|jpg|jpeg|gif|webp|bmp|tif|tiff)',name):
            raise ValueError('无效图片文件名。')
        data=base64.b64decode(value,validate=True)
        total+=len(data)
        if total>MAX_BYTES:
            raise ValueError('图片过大。')
        decoded[name]=data
    created=skipped=0
    with manager._mutation('share') as (client,backup):
        keys=set();post_ids=set()
        for file in manager._files():
            meta,_,_=split_document(file.read_text(encoding='utf-8'))
            keys.add(meta.get('shared_key'))
            if meta.get('post_id'):
                post_ids.add(str(meta['post_id']))
        for doc in documents:
            meta=doc['metadata'];body=doc['body']
            total+=len(body.encode())
            if total>MAX_BYTES or not body.strip() or len(body)>2_000_000:
                raise ValueError('正文为空或过大。')
            if meta['shared_key'] in keys or (meta.get('post_id') and str(meta['post_id']) in post_ids):
                skipped+=1
                continue
            path=(manager.categories/_slugify(meta['category'])/('shared_'+uuid.uuid4().hex+'.md')).resolve()
            if not path.is_relative_to(manager.categories.resolve()):
                raise ValueError('无效分类。')
            path.parent.mkdir(parents=True,exist_ok=True)
            # Only referenced images are copied. Personal originals, API keys and caches are excluded.
            for name in decoded:
                if '../../images/'+name in body:
                    image=manager.root/'images'/name
                    image.parent.mkdir(parents=True,exist_ok=True)
                    image.write_bytes(decoded[name])
            path.write_text('---\n'+yaml.safe_dump(meta,allow_unicode=True,sort_keys=False)+'---\n\n'+body+'\n',encoding='utf-8')
            manager._index_document(client,path)
            keys.add(meta['shared_key'])
            if meta.get('post_id'):
                post_ids.add(str(meta['post_id']))
            created+=1
        if created:
            manager._refresh()
    return {'created':created,'skipped':skipped,'message':f'已复制{created}篇到团队，跳过{skipped}篇重复笔记。原个人资料保持不变。'}
