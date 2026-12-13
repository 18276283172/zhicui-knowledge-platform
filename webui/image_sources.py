"""Resolve local note images and locate OCR text without treating a note as an image citation."""
import copy
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse, quote

from src.scrape.ocr_cache import image_signature, read_cache, write_cache
from webui.qa_sources import resolve_source

IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.gif', '.tif', '.tiff'}


def image_path(manager, name, exists=True):
    if not isinstance(name, str) or not name or len(name)>240 or any(c in name for c in '/\\:') or name.startswith('.') or Path(name).suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError('无效图片名称。')
    root = manager.root/'images'
    target = root/name
    if root.is_symlink() or target.is_symlink() or not manager.root.resolve().is_relative_to(manager.project_root) or not root.resolve().is_relative_to(manager.root.resolve()) or not target.resolve().is_relative_to(root.resolve()):
        raise ValueError('图片不在知识库图片目录内。')
    if exists and not target.is_file():
        raise ValueError('本地原图不存在，可能已被删除。')
    return target


def image_references(manager, document):
    names=[]
    doc_path=manager._path(document['id'])
    for match in re.finditer(r'!\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s)]+))(?:\s+["\'][^\n]*["\'])?\s*\)', document['body']):
        reference=unquote(match.group(1) or match.group(2))
        parsed=urlparse(reference.replace('\\','/'))
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
            continue
        name=Path(parsed.path).name
        try:
            target=image_path(manager,name,exists=False)
            if parsed.path.startswith('/images/'):
                candidate=manager.root/parsed.path.lstrip('/')
            elif parsed.path.startswith('images/'):
                candidate=manager.root/parsed.path
            else:
                candidate=doc_path.parent/parsed.path
            if candidate.resolve()!=target.resolve():
                continue
        except (ValueError,OSError):
            continue
        if name not in names:
            names.append(name)
    return names


def _normalized(text):
    # Ignore formatting and punctuation while preserving all words, numbers and negations.
    return ''.join(ch for ch in text.casefold() if ch.isalnum())


def locate_text(evidence, excerpt='', query=''):
    result=copy.deepcopy(evidence)
    pieces=[_normalized(block['text']) for block in result['blocks']]
    full=''.join(pieces)
    ranges=[];basis='none';matched_text=[]
    if query:
        terms=list(dict.fromkeys(_normalized(term) for term in re.split(r'[\s,，;；]+',query)))[:20]
        terms=[term for term in terms if len(term)>=2]
        for term in terms:
            start=full.find(term);found=0
            while start>=0 and found<100:
                ranges.append((start,start+len(term)));found+=1;start=full.find(term,start+len(term))
        basis='query_match' if ranges else 'no_match'
    elif excerpt:
        text=_normalized(excerpt)
        if len(text)>=8:
            anchors={text[i:i+8]:i for i in range(len(text)-7)}
            end_previous=-1
            for pos in range(max(0,len(full)-7)):
                if pos<end_previous:continue
                anchor=anchors.get(full[pos:pos+8])
                if anchor is None:continue
                left=0
                while pos-left>0 and anchor-left>0 and full[pos-left-1]==text[anchor-left-1]:left+=1
                size=8
                while pos+size<len(full) and anchor+size<len(text) and full[pos+size]==text[anchor+size]:size+=1
                ranges.append((pos-left,pos+size));matched_text.append(full[pos-left:pos+size][:160]);end_previous=pos+size
                if len(ranges)>=100:break
        basis='fragment_match' if ranges else 'no_match'
    offset=0;count=0
    for block,piece in zip(result['blocks'],pieces):
        block['matched']=any(start<offset+len(piece) and end>offset for start,end in ranges)
        if block['matched']:count+=1
        offset+=len(piece)
    result.update(match_basis=basis,matched_count=count,matched_fragments=list(dict.fromkeys(matched_text))[:12])
    return result


class ImageSources:
    def __init__(self, manager, recognize=None):
        self.manager=manager
        self.recognize=recognize
        self.lock=threading.Lock()
        self.jobs={}
        self.active=None

    def gallery(self, document_id=None, source=None, image_name=None):
        resolved=resolve_source(self.manager,source) if source is not None else None
        if resolved:document_id=resolved['document']['id']
        if not self.manager.lock.acquire(blocking=False):
            raise RuntimeError('知识库正在更新，请稍后查看原图。')
        try:
            documents=[]
            if document_id:
                doc=self.manager._read(self.manager._path(document_id),content=True)
                if resolved and doc['revision']!=resolved['document']['revision']:
                    raise RuntimeError('笔记刚刚更新，请重新打开图片来源。')
                if image_name and image_name not in image_references(self.manager,doc):
                    raise ValueError('这张图片已不属于当前笔记，请重新打开来源。')
                documents=[doc]
            elif image_name:
                image_path(self.manager,image_name,exists=False)
                for path in self.manager._files():
                    doc=self.manager._read(path,content=True)
                    if image_name in image_references(self.manager,doc):documents.append(doc)
                if not documents:raise ValueError('此图片已没有对应的当前笔记，请刷新检索结果。')
            else:
                raise ValueError('请选择来源笔记或图片。')
            selected=next((doc for doc in documents if image_name in image_references(self.manager,doc)),documents[0]) if image_name else documents[0]
            images=[]
            for name in image_references(self.manager,selected):
                path=image_path(self.manager,name,exists=False)
                signature=image_signature(path) if path.is_file() else None
                cached=read_cache(path,signature) if signature else None
                images.append({'name':name,'src':'/images/'+quote(name,safe=''),'available':path.is_file(),'cached':cached is not None})
            return {'document':{key:selected[key] for key in ('id','title','category','url','revision')},
                    'documents':[{key:doc[key] for key in ('id','title')} for doc in documents],
                    'images':images,'preferred_image':image_name,
                    'message':resolved['message'] if resolved else '当前笔记引用的本地原图；请选择图片核对 OCR 文字。'}
        finally:
            self.manager.lock.release()

    def start(self, document_id, image_name, excerpt='', query=''):
        if not isinstance(excerpt,str) or len(excerpt)>2000 or not isinstance(query,str) or len(query)>200:
            raise ValueError('定位片段最多 2000 字，查询最多 200 字。')
        if not self.manager.lock.acquire(blocking=False):raise RuntimeError('知识库正在更新，请稍后定位。')
        try:
            doc=self.manager._read(self.manager._path(document_id),content=True)
            if image_name not in image_references(self.manager,doc):raise ValueError('图片不属于当前笔记，不能定位到此来源。')
            path=image_path(self.manager,image_name)
            signature=image_signature(path)
        finally:self.manager.lock.release()
        key=(doc['id'],image_name,signature,excerpt,query)
        with self.lock:
            if self.active:
                job=self.jobs[self.active]
                if job['_key']==key:return self._public(job)
                raise RuntimeError('已有图片正在识别，请等完成后再定位下一张。')
            self.jobs={job_id:job for job_id,job in self.jobs.items() if time.time()-job['created_at']<3600}
            while len(self.jobs)>=80:self.jobs.pop(next(iter(self.jobs)))
            job={'id':uuid.uuid4().hex,'status':'running','message':'正在本地识别并定位图片文字…','created_at':time.time(),'image_name':image_name,'document_id':doc['id'],'_key':key}
            self.jobs[job['id']]=job;self.active=job['id']
            threading.Thread(target=self._run,args=(job['id'],doc,path,signature,excerpt,query),daemon=True).start()
            return self._public(job)

    @staticmethod
    def _public(job):return copy.deepcopy({key:value for key,value in job.items() if not key.startswith('_')})

    def get(self, job_id):
        with self.lock:
            if job_id not in self.jobs:raise ValueError('图片定位任务不存在，请重新打开原图。')
            return self._public(self.jobs[job_id])

    def _run(self, job_id, original, path, signature, excerpt, query):
        try:
            cached=read_cache(path,signature)
            if cached is not None:evidence=cached
            else:
                if self.recognize is None:
                    from src.scrape.ocr import ocr_image_details
                    evidence=ocr_image_details(path,cache=False)
                else:evidence=self.recognize(path)
            saved=True
            # Recheck membership and bytes after OCR, before any sidecar write.
            with self.manager.lock:
                current=self.manager._read(self.manager._path(original['id']),content=True)
                if path.name not in image_references(self.manager,current) or image_signature(path)!=signature or evidence.get('image_sha256')!=signature:
                    raise ValueError('识别期间图片或笔记关联已变化，请重新打开来源。')
                if cached is None:
                    try:write_cache(path,evidence)
                    except OSError:saved=False
            result=locate_text(evidence,excerpt,query)
            if not result['blocks']:message='此图未识别到可用文字，可以直接核对左侧原图。'
            elif result['matched_count']:message=f"图片中有 {result['matched_count']} 个文字框匹配。框选是 OCR 文字匹配，请结合完整原图核对。"
            elif excerpt or query:message='此图没有找到可靠的文字匹配；请换一张图片或输入图中的关键词，不将这张图认作已定位来源。'
            else:message=f"已识别 {len(result['blocks'])} 个文字框，点击右侧原文可定位到图片。"
            if current['revision']!=original['revision']:message+=' 笔记信息已更新，原图关联已重新核对。'
            if not saved:message+=' 定位记录未能保存，当前结果仍可查看。'
            with self.lock:self.jobs[job_id].update(status='completed',message=message,evidence=result,cached=cached is not None,cache_saved=saved)
        except Exception as exc:
            with self.lock:self.jobs[job_id].update(status='failed',message='图片定位失败：'+str(exc))
        finally:
            with self.lock:
                if self.active==job_id:self.active=None
