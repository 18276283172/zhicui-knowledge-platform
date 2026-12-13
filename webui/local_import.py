"""Preview selected local files, then import immutable snapshots transactionally."""
import base64
import binascii
import copy
import hashlib
import io
import json
import re
import threading
import time
import unicodedata
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import yaml

from src.knowledge_base.builder import _slugify
from src.knowledge_base.import_guard import import_guard
from webui.kb_annotations import normalize_tags
from webui.kb_manager import split_document

MAX_FILE=5*1024*1024
MAX_TOTAL=20*1024*1024
MAX_TEXT=200_000
MAX_BATCH_TEXT=500_000
FORMATS={'.txt':'TXT','.md':'Markdown','.markdown':'Markdown','.docx':'Word','.pdf':'PDF'}


def content_hash(body):
    normalized=unicodedata.normalize('NFC',body).replace('\r\n','\n').replace('\r','\n')
    normalized='\n'.join(line.rstrip() for line in normalized.splitlines()).strip()
    normalized=re.sub(r'\n{3,}','\n\n',normalized)
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()


def _text(data):
    if data.startswith((b'\xff\xfe',b'\xfe\xff')):
        return data.decode('utf-16')
    for encoding in ('utf-8-sig','gb18030'):
        try:return data.decode(encoding)
        except UnicodeError:pass
    raise ValueError('文字编码无法识别，请另存为 UTF-8 后再导入。')


def extract_file(name,data):
    suffix=Path(name).suffix.lower();warnings=[];pages=None;title=Path(name).stem
    if suffix not in FORMATS:raise ValueError('不支持此格式，请选择 TXT、Markdown、DOCX 或文字型 PDF。')
    if not data:raise ValueError('文件为空。')
    if len(data)>MAX_FILE:raise ValueError('单个文件不能超过 5 MB。')
    if suffix in ('.txt','.md','.markdown'):
        body=_text(data).replace('\r\n','\n').replace('\r','\n').strip()
        if '\x00' in body:raise ValueError('文件含二进制内容，请选择文字文件。')
        if suffix!='.txt':
            meta,body,_=split_document(body)
            if isinstance(meta.get('title'),str) and meta['title'].strip():title=meta['title'].strip()[:300]
            else:
                heading=re.search(r'^#\s+([^\n]+)',body,re.M)
                if heading:title=heading.group(1).strip()[:300]
            # A single Markdown file cannot supply its relative image attachments.
            body,count=re.subn(r'!\[([^\]]*)\]\([^\n]*?\)|<img\b[^>]*>',lambda m:'[图片未导入'+('：'+m.group(1) if m.group(1) else '')+']',body,flags=re.I)
            if count:warnings.append(f'{count} 处图片引用已转为文字提示；未读取附件或下载远程图片。')
            if re.search(r'^\[[^\]]+\]:',body,re.M) and re.search(r'!\[',body):
                body=re.sub(r'!\[([^\]]*)\](?:\[[^\]]*\])?',lambda m:'[图片未导入：'+m.group(1)+']',body)
                warnings.append('引用式图片已转为文字提示。')
    elif suffix=='.docx':
        from docx import Document
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                infos=archive.infolist()
                if len(infos)>5000 or sum(i.file_size for i in infos)>60*1024*1024:raise ValueError('Word 文档解压后过大，请拆分后导入。')
                if 'word/document.xml' not in archive.namelist():raise ValueError('这不是有效的 DOCX 文件。')
            document=Document(io.BytesIO(data));parts=[]
            for block in document.iter_inner_content():
                if hasattr(block,'text'):
                    text=block.text.strip()
                    if text:parts.append(text)
                else:
                    for row in block.rows:
                        parts.append(' | '.join(cell.text.replace('\n',' / ').strip() for cell in row.cells))
            body='\n\n'.join(parts)
            warnings.append('已提取正文段落和表格文字；图片、页眉页脚、批注不入库，原文件会保留。')
        except ValueError:raise
        except Exception as exc:raise ValueError('Word 文件无法解析，请使用有效的 .docx 文件。') from exc
    else:
        from pypdf import PdfReader
        if not data.lstrip().startswith(b'%PDF-'):raise ValueError('这不是有效的 PDF 文件。')
        try:
            reader=PdfReader(io.BytesIO(data),strict=False)
            if reader.is_encrypted:raise ValueError('PDF 已加密，请先解密并保存后再导入。')
            pages=len(reader.pages)
            if pages>200:raise ValueError('PDF 超过 200 页，请拆分后导入。')
            parts=[];blank=[];length=0
            for number,page in enumerate(reader.pages,1):
                text=(page.extract_text() or '').strip();length+=len(text)
                if length>MAX_TEXT:raise ValueError('提取的正文超过 20 万字，请拆分后导入。')
                if text:parts.append(f'## 第 {number} 页\n\n{text}')
                else:blank.append(number)
            body='\n\n'.join(parts)
            if not body:raise ValueError('PDF 没有可提取的文字，可能是扫描件；请先 OCR 转为文字 PDF 或 TXT。')
            if blank:warnings.append('以下页未提取到文字，未进行 OCR：'+', '.join(map(str,blank[:30]))+('…' if len(blank)>30 else ''))
            warnings.append('提取 PDF 文字并保留页码；复杂排版顺序请与原文件核对。')
        except ValueError:raise
        except Exception as exc:raise ValueError('PDF 无法解析，请检查文件是否损坏。') from exc
    body=body.replace('\x00','').strip()
    if not body:raise ValueError('未提取到正文，文件不会入库。')
    if len(body)>MAX_TEXT:raise ValueError('提取的正文超过 20 万字，请拆分后导入。')
    return {'title':title[:300] or '本地资料','body':body,'format':FORMATS[suffix],'extension':suffix,'warnings':warnings,'pages':pages}


def _known(manager):
    if not manager.root.resolve().is_relative_to(manager.project_root) or not manager.categories.resolve().is_relative_to(manager.root.resolve()):
        raise ValueError('知识库目录不在项目内。')
    result={}
    for path in manager._files():
        meta,_,_=split_document(path.read_text(encoding='utf-8'))
        identity=meta.get('source_content_hash')
        if isinstance(identity,str) and re.fullmatch(r'[a-f0-9]{64}',identity):
            result.setdefault(identity,manager._read(path))
    return result


def _source_dir(manager):
    directory=manager.root/'sources/local'
    if not directory.resolve().is_relative_to(manager.root.resolve()) or not manager.root.resolve().is_relative_to(manager.project_root) or directory.is_symlink():
        raise ValueError('原始资料目录不在知识库内。')
    return directory


def cleanup_sources(manager):
    """Drop orphaned originals when deleting/clearing notes; backups retain them."""
    directory=_source_dir(manager)
    if not directory.exists():return
    referenced=set()
    for path in manager._files():
        meta,_,_=split_document(path.read_text(encoding='utf-8'));referenced.add(str(meta.get('source_file','')))
    for path in directory.iterdir():
        relative=path.relative_to(manager.root).as_posix()
        if re.fullmatch(r'[a-f0-9]{64}\.(?:txt|md|markdown|pdf|docx)',path.name) and path.is_file() and not path.is_symlink() and relative not in referenced:path.unlink()


def original_file(manager,document_id):
    if not manager.lock.acquire(blocking=False):raise RuntimeError('知识库正在更新，请稍后下载。')
    try:
        doc=manager._path(document_id);meta,_,_=split_document(doc.read_text(encoding='utf-8'))
        reference=meta.get('source_file','')
        if meta.get('source_type')!='local' or not isinstance(reference,str) or not re.fullmatch(r'sources/local/[a-f0-9]{64}\.(?:txt|md|markdown|pdf|docx)',reference):raise ValueError('这篇笔记没有可下载的本地原始资料。')
        directory=_source_dir(manager);path=(manager.root/reference).resolve()
        if not path.is_relative_to(directory.resolve()) or not path.is_file():raise ValueError('原始资料不存在，可能已经被删除。')
        return {'data':path.read_bytes(),'filename':str(meta.get('source_name') or path.name),'mime':'application/octet-stream','documents':1,'images':0,'missing_images':0}
    finally:manager.lock.release()


def import_items(manager,items,options,progress=lambda *args:None):
    if not manager.lock.acquire(blocking=False):raise RuntimeError('已有采集入库或知识库更新正在进行，请结束后重试导入。')
    originals=[];backup=None
    try:
        with import_guard(manager.root):
            if not manager.categories.resolve().is_relative_to(manager.root.resolve()):raise ValueError('分类目录不在知识库内。')
            source_dir=_source_dir(manager);known=_known(manager);new=[];skipped=[];seen=set()
            for item,option in zip(items,options):
                digest=item['content_hash']
                if digest in known or digest in seen:
                    previous=known.get(digest)
                    skipped.append({'item_id':item['id'],'filename':item['name'],'reason':'相同正文已入库' if previous else '本次选择中正文重复','document':previous});continue
                destination=(manager.categories/_slugify(option['category'])/('local_'+digest+'.md')).resolve()
                if not destination.is_relative_to(manager.categories.resolve()) or destination.exists() or any(p.stem==destination.stem for p in manager._files()):raise ValueError('目标文件已存在，无法确认内容身份；请刷新知识库后重试。')
                seen.add(digest);new.append((item,option,destination))
            if not new:return {'imported':0,'skipped':skipped,'documents':[],'backup':None,'message':'没有新增资料，重复正文已跳过。'}
            progress('正在准备可恢复备份',0,len(new))
            client=manager._client();backup,vectors=manager._backup(client,'local-import')
            try:
                documents=[]
                for number,(item,option,destination) in enumerate(new,1):
                    progress('正在入库：'+item['name'],number-1,len(new))
                    source_dir.mkdir(parents=True,exist_ok=True)
                    original=source_dir/(item['file_hash']+item['extension'])
                    if not original.exists():
                        with original.open('xb') as stream:
                            originals.append(original);stream.write(item['_data'])
                    elif original.read_bytes()!=item['_data']:raise ValueError('原始资料路径已存在不同内容，已停止导入。')
                    identity='local-'+item['content_hash'][:56]
                    meta={'post_id':identity,'title':option['title'],'category':option['category'],'author':'本地资料','url':'',
                        'source_type':'local','source_name':item['name'],'source_format':item['format'],'source_file':original.relative_to(manager.root).as_posix(),
                        'source_content_hash':item['content_hash'],'source_file_hash':item['file_hash'],'imported_at':datetime.now().isoformat(),
                        'tags':[],'keywords':option['tags'],'custom_tags':option['tags'],'favorite':False}
                    markdown='---\n'+yaml.safe_dump(meta,allow_unicode=True,sort_keys=False).strip()+'\n---\n\n'+item['body']+'\n'
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    with destination.open('x',encoding='utf-8') as stream:stream.write(markdown)
                    manager._index_document(client,destination);documents.append(manager._read(destination,content=True))
                    progress('已建立检索索引：'+option['title'],number,len(new))
                progress('正在更新目录和知识图谱',len(new),len(new));manager._refresh()
            except Exception as exc:
                try:
                    manager._rollback(backup,vectors,client)
                    for original in originals:
                        if original.resolve().is_relative_to(source_dir.resolve()):original.unlink(missing_ok=True)
                except Exception as restore_error:raise RuntimeError('导入失败且恢复未完成，请保留备份：'+str(backup)) from restore_error
                raise RuntimeError('导入未完成，已恢复原来的文档和索引：'+str(exc)) from exc
            (backup/'operation.json').write_text(json.dumps({'operation':'local-import','status':'completed'},ensure_ascii=False),encoding='utf-8')
            return {'imported':len(documents),'skipped':skipped,'documents':documents,'backup':str(backup),'message':f'已导入 {len(documents)} 篇资料，跳过 {len(skipped)} 篇重复内容。'}
    finally:manager.lock.release()


class LocalImports:
    TTL=30*60
    def __init__(self,manager):
        self.manager=manager;self.sessions={};self.lock=threading.RLock();self.preview_lock=threading.Lock()

    def _prune(self):
        now=time.time()
        for key,session in list(self.sessions.items()):
            if session['state']!='importing' and now-session['_touched']>self.TTL:del self.sessions[key]
        completed=sorted((s for s in self.sessions.values() if s['state']=='completed'),key=lambda s:s['_touched'])
        for session in completed[:-10]:del self.sessions[session['id']]

    def _session(self,key):
        self._prune()
        if not isinstance(key,str) or key not in self.sessions:raise ValueError('导入预览已过期或服务已重启，请重新选择文件。')
        session=self.sessions[key];session['_touched']=time.time();return session

    def _public(self,session):
        result={k:copy.deepcopy(v) for k,v in session.items() if not k.startswith('_') and k not in ('items','result','error')}
        if session.get('error'):result['failure_message']=session['error']
        result['items']=[{k:copy.deepcopy(v) for k,v in item.items() if not k.startswith('_') and k not in ('body','content_hash','file_hash','extension')} for item in session['items']]
        for dest,item in zip(result['items'],session['items']):dest['preview']=item.get('body','')[:8000];dest['preview_truncated']=len(item.get('body',''))>8000
        if session.get('result'):
            result['result']=copy.deepcopy(session['result'])
            for doc in result['result'].get('documents',[]):doc.pop('body',None)
        return result

    def preview(self,files):
        if not isinstance(files,list) or not 1<=len(files)<=10:raise ValueError('每次请选择 1–10 个文件。')
        if not self.preview_lock.acquire(blocking=False):raise RuntimeError('正在解析另一批文件，请稍后重试。')
        try:
            with self.lock:
                self._prune()
                if sum(s['state'] in ('preview','importing','failed') for s in self.sessions.values())>=4:raise ValueError('待确认预览过多，请关闭旧预览后再选择文件。')
            decoded=[];total=0
            for file in files:
                if not isinstance(file,dict) or not isinstance(file.get('name'),str) or not isinstance(file.get('data'),str):raise ValueError('无效文件上传。')
                name=file['name']
                if not name or len(name)>240 or any(c in name for c in '/\\\r\n\x00') or name in ('.','..'):raise ValueError('无效文件名。')
                if len(file['data'])>(MAX_FILE+2)//3*4:raise ValueError('单个文件不能超过 5 MB。')
                try:data=base64.b64decode(file['data'],validate=True)
                except (ValueError,binascii.Error) as exc:raise ValueError('文件上传编码无效，请重新选择。') from exc
                if len(data)>MAX_FILE:raise ValueError('单个文件不能超过 5 MB。')
                total+=len(data)
                if total>MAX_TOTAL:raise ValueError('本次文件合计不能超过 20 MB。')
                decoded.append((name,data))
            # Snapshot existing identities without holding the KB lock during parsing.
            if not self.manager.lock.acquire(blocking=False):raise RuntimeError('知识库正在更新，请完成后再预览导入。')
            try:known=_known(self.manager)
            finally:self.manager.lock.release()
            items=[];seen=set();total_text=0
            for name,data in decoded:
                item={'id':uuid.uuid4().hex,'name':name,'size':len(data),'status':'ready','duplicate':None,'warnings':[]}
                try:
                    parsed=extract_file(name,data);digest=content_hash(parsed['body']);total_text+=len(parsed['body'])
                    if total_text>MAX_BATCH_TEXT:raise ValueError('本次正文合计超过 50 万字，请减少文件后重新预览。')
                    item.update(parsed);item.update({'content_hash':digest,'file_hash':hashlib.sha256(data).hexdigest(),'characters':len(parsed['body']),'_data':data})
                    if digest in known:item['duplicate']={'kind':'existing','document':known[digest]}
                    elif digest in seen:item['duplicate']={'kind':'batch'}
                    seen.add(digest)
                except (ValueError,ImportError) as exc:
                    item['status']='error';item['error']=str(exc) if isinstance(exc,ValueError) else '解析组件缺失，请重新运行 setup_env.cmd。'
                items.append(item)
            session={'id':uuid.uuid4().hex,'state':'preview','items':items,'message':'预览完成。请核对正文并勾选需要入库的资料。','progress':{'done':0,'total':0},'_touched':time.time()}
            with self.lock:self.sessions[session['id']]=session;return self._public(session)
        finally:self.preview_lock.release()

    def get(self,key):
        with self.lock:return self._public(self._session(key))

    def discard(self,key):
        with self.lock:
            session=self._session(key)
            if session['state']=='importing':raise RuntimeError('资料正在入库，关闭窗口后仍会继续，请等待完成。')
            del self.sessions[key];return {'message':'已取消预览，未写入知识库。'}

    def confirm(self,key,selections):
        with self.lock:
            session=self._session(key)
            if session['state'] in ('importing','completed'):return self._public(session)
            if not isinstance(selections,list) or not 1<=len(selections)<=10:raise ValueError('请勾选 1–10 篇有效资料。')
            by_id={item['id']:item for item in session['items']};items=[];options=[];seen=set()
            for selection in selections:
                if not isinstance(selection,dict) or selection.get('id') not in by_id or selection.get('id') in seen:raise ValueError('所选资料无效或重复，请重新预览。')
                item=by_id[selection['id']]
                if item['status']=='error':raise ValueError('解析失败的文件不能入库。')
                title=selection.get('title');category=selection.get('category','本地资料')
                if not isinstance(title,str) or not isinstance(category,str) or not title.strip() or not category.strip() or len(title)>300 or len(category)>60 or any(c in title+category for c in '\r\n\x00'):raise ValueError('请填写有效标题（最多 300 字）和分类（最多 60 字）。')
                tags=normalize_tags(selection.get('tags',[]));options.append({'title':title.strip(),'category':category.strip(),'tags':tags});items.append(item);seen.add(item['id'])
            session.update(state='importing',message='正在准备导入，请稍候。',error=None);session['progress']={'done':0,'total':len(items)}
            thread=threading.Thread(target=self._run,args=(key,items,options),daemon=True,name='local-import-'+key[:8]);thread.start();return self._public(session)

    def _run(self,key,items,options):
        def progress(message,done,total):
            with self.lock:self.sessions[key].update(message=message,progress={'done':done,'total':total})
        try:
            result=import_items(self.manager,items,options,progress)
            with self.lock:
                session=self.sessions[key];session.update(state='completed',result=result,message=result['message'],_touched=time.time())
                for item in session['items']:item.pop('_data',None)
        except Exception as exc:
            with self.lock:self.sessions[key].update(state='failed',error=str(exc),message=str(exc),_touched=time.time())
