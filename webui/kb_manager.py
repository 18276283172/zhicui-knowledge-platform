"""Local knowledge-base CRUD with recoverable backups and synchronized indexes."""
import hashlib
import json
import re
import shutil
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import chromadb
import yaml

from src.knowledge_base.builder import _slugify
from webui.kb_annotations import annotation_fields, organize
from src.knowledge_base.import_guard import import_guard
from src.kb_agent.indexer import COLLECTION_NAME, _get_embedding
from src.kb_agent.image_indexer import IMAGE_COLLECTION, _extract_images


def split_document(text):
    match = re.match(r'\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)', text, re.S)
    if not match:
        return {}, text.strip(), ''
    header = match.group(1)
    try:
        values = yaml.safe_load(header)
        meta = values if isinstance(values, dict) else {}
    except yaml.YAMLError:
        meta = {}
        for line in header.splitlines():
            key, sep, value = line.partition(':')
            if sep:
                meta[key.strip()] = value.strip().strip('"')
    return meta, text[match.end():].strip(), header


def meta_string(value):
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else str(value or '')


class KnowledgeBaseManager:
    def __init__(self, project_root, lock=None, embed=None):
        self.project_root = Path(project_root).resolve()
        self.root = self.project_root / 'output/knowledge_base'
        self.categories = self.root / 'categories'
        self.chroma = self.project_root / 'output/chroma_db'
        self.backups = self.project_root / 'output/backups'
        if not self.root.resolve().is_relative_to(self.project_root) or not self.chroma.resolve().is_relative_to(self.project_root) or not self.categories.resolve().is_relative_to(self.root.resolve()) or not self.backups.resolve().is_relative_to(self.project_root):
            raise ValueError('知识库或索引目录不在项目内。')
        self.lock = lock if lock is not None else threading.Lock()
        self.embed = embed if embed is not None else _get_embedding

    def _path(self, document_id):
        if not isinstance(document_id, str) or not document_id or Path(document_id).is_absolute():
            raise ValueError('无效笔记。')
        path = (self.categories / document_id).resolve()
        if not path.is_relative_to(self.categories.resolve()) or path.suffix.lower() != '.md' or any(part.startswith('.') for part in Path(document_id).parts) or path.name.startswith('_'):
            raise ValueError('无效笔记路径。')
        if not path.is_file():
            raise ValueError('笔记不存在，可能已经被删除。')
        return path

    def _files(self):
        return [p for p in self.categories.rglob('*.md') if not p.name.startswith('_') and p.resolve().is_relative_to(self.categories.resolve())]

    def _read(self, path, content=False):
        raw = path.read_text(encoding='utf-8')
        meta, body, header = split_document(raw)
        summary = re.search(r'^## 摘要\s*\n(.*?)(?=^## |\Z)', body, re.M|re.S)
        result = {'id':path.relative_to(self.categories).as_posix(), 'title':meta_string(meta.get('title')) or path.stem,
            'category':meta_string(meta.get('category')) or path.parent.name, 'author':meta_string(meta.get('author')),
            'url':meta_string(meta.get('url')), 'source_type':meta_string(meta.get('source_type')) or 'xhs',
            'source_name':meta_string(meta.get('source_name')), 'source_format':meta_string(meta.get('source_format')), 'summary':(summary.group(1).strip() if summary else body)[:220],
            'updated_at':datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
            'revision':hashlib.sha256(raw.encode()).hexdigest()}
        result.update(annotation_fields(meta))
        if content:
            result['body'] = body
        return result

    def listing(self, query='', category='', page=1, page_size=20, favorite='all', tag=''):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('知识库正在更新或采集入库，请稍后刷新。')
        try:
            all_items = [self._read(p) for p in self._files()]
            categories = sorted({item['category'] for item in all_items})
            if favorite not in ('all', 'true', 'false'):
                raise ValueError('无效收藏筛选。')
            tag = str(tag).strip().casefold()
            from collections import Counter
            tag_counts = Counter(tag for item in all_items for tag in item['custom_tags'])
            query = str(query).strip().casefold()
            items = [item for item in all_items if (not category or item['category'] == category)
                and (favorite == 'all' or item['favorite'] == (favorite == 'true'))
                and (not tag or tag in [value.casefold() for value in item['custom_tags']])
                and (not query or query in (item['title']+' '+item['summary']+' '+item['category']+' '+item['author']+' '+' '.join(item['custom_tags'])).casefold())]
            items.sort(key=lambda item:item['updated_at'], reverse=True)
            page_size = max(1,min(int(page_size),50))
            pages = max(1,(len(items)+page_size-1)//page_size)
            page = max(1,min(int(page),pages))
            return {'items':items[(page-1)*page_size:page*page_size], 'total':len(items), 'page':page, 'pages':pages,
                'categories':categories, 'tags':[{'name':name,'count':count} for name,count in sorted(tag_counts.items(),key=lambda item:item[0].casefold())],
                'stats':{'documents':len(all_items), 'categories':len(categories), 'favorites':sum(item['favorite'] for item in all_items), 'tags':len(tag_counts)}}
        finally:
            self.lock.release()

    def document(self, document_id):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('知识库正在更新或采集入库，请稍后查看。')
        try:
            return self._read(self._path(document_id), content=True)
        finally:
            self.lock.release()

    def _collection(self, client, name):
        return client.get_or_create_collection(name, metadata={"hnsw:space":"cosine"} if name == IMAGE_COLLECTION else None)

    def _client(self):
        return chromadb.PersistentClient(path=str(self.chroma))

    def _snapshot_vectors(self, client):
        result = {}
        names = {collection.name for collection in client.list_collections()}
        for name in (COLLECTION_NAME, IMAGE_COLLECTION):
            if name not in names:
                continue
            collection = client.get_collection(name)
            stored = collection.get(include=['documents','metadatas','embeddings'])
            embeddings = stored.get('embeddings')
            result[name] = {'ids':stored['ids'], 'documents':stored.get('documents'), 'metadatas':stored.get('metadatas'),
                'embeddings':embeddings.tolist() if hasattr(embeddings,'tolist') else embeddings,
                'metadata':collection.metadata}
        return result

    def _backup(self, client, operation):
        directory = self.backups / ('kb-'+operation+'-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6])
        directory.mkdir(parents=True, exist_ok=False)
        if self.root.exists():
            if any(p.is_symlink() for p in self.root.rglob('*')):
                raise ValueError('知识库中存在链接目录，请先移除链接再操作。')
            shutil.copytree(self.root, directory/'knowledge_base')
        vectors = self._snapshot_vectors(client)
        (directory/'vectors.json').write_text(json.dumps(vectors,ensure_ascii=False),encoding='utf-8')
        (directory/'operation.json').write_text(json.dumps({'operation':operation,'status':'prepared'},ensure_ascii=False),encoding='utf-8')
        return directory, vectors

    def _clear_tree(self, path):
        path = Path(path)
        if path.resolve() not in ((self.root/'categories').resolve(),(self.root/'images').resolve()) or not path.resolve().is_relative_to(self.root.resolve()) or path.is_symlink():
            raise ValueError('目录不在知识库内。')
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(parents=True)

    def _clear_collection(self, client, name):
        collection = self._collection(client,name)
        ids = collection.get()['ids']
        if ids:
            collection.delete(ids=ids)
        return collection

    def _rollback(self, directory, vectors, client):
        for name in ('categories','images'):
            self._clear_tree(self.root/name)
        saved = directory/'knowledge_base'
        for name in ('INDEX.md','metadata.json','graph_viz.json'):
            if not (saved/name).exists():
                (self.root/name).unlink(missing_ok=True)
        if saved.exists():
            shutil.copytree(saved,self.root,dirs_exist_ok=True)
        for name in (COLLECTION_NAME, IMAGE_COLLECTION):
            collection = self._clear_collection(client,name)
            stored = vectors.get(name)
            if stored and stored['ids']:
                collection.upsert(ids=stored['ids'],embeddings=stored['embeddings'],documents=stored['documents'],metadatas=stored['metadatas'])

    @contextmanager
    def _mutation(self, operation):
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('已有采集入库或知识库更新正在进行，请等它结束后再操作。')
        directory = None
        try:
            with import_guard(self.root):
                client = self._client()
                directory, vectors = self._backup(client,operation)
                try:
                    yield client, directory
                except Exception as exc:
                    try:
                        self._rollback(directory,vectors,client)
                    except Exception as rollback_error:
                        raise RuntimeError('更新失败，自动恢复也未完成。请保留备份：'+str(directory)) from rollback_error
                    raise RuntimeError('更新未完成，已恢复原来的文档和索引：'+str(exc)) from exc
                (directory/'operation.json').write_text(json.dumps({'operation':operation,'status':'completed'},ensure_ascii=False),encoding='utf-8')
        finally:
            self.lock.release()

    def _check_revision(self, path, revision):
        if not isinstance(revision,str) or self._read(path)['revision'] != revision:
            raise ValueError('笔记已经被修改，请刷新后重新操作。')

    def _text_ids(self, collection, paths):
        paths = set(paths)
        stems = {path.stem for path in paths}
        stored = collection.get(include=['metadatas'])
        return [cid for cid,meta in zip(stored['ids'],stored.get('metadatas') or [])
            if ((meta and meta.get('path') and (self.project_root/str(meta['path'])).resolve() in paths)
                or (not meta or not meta.get('path')) and cid.rsplit('_',1)[0] in stems)]

    def _drop_rows(self, client, paths):
        text = self._collection(client,COLLECTION_NAME)
        ids = self._text_ids(text,paths)
        if ids:
            text.delete(ids=ids)
        removed_images = set()
        for path in paths:
            removed_images.update(Path(image).stem for image,_ in _extract_images(split_document(path.read_text(encoding='utf-8'))[1]))
        remaining_images = set()
        for path in self._files():
            if path not in paths:
                remaining_images.update(Path(image).stem for image,_ in _extract_images(split_document(path.read_text(encoding='utf-8'))[1]))
        images = self._collection(client,IMAGE_COLLECTION)
        ids = list((removed_images-remaining_images)&set(images.get()['ids']))
        if ids:
            images.delete(ids=ids)

    def _index_document(self, client, path):
        meta,body,_ = split_document(path.read_text(encoding='utf-8'))
        from src.kb_agent.chunking import local_chunks
        chunks = local_chunks(body) if meta.get('source_type')=='local' else [chunk.strip() for chunk in re.split(r'\n(?=## )',body) if chunk.strip()]
        base = {'title':meta_string(meta.get('title')), 'category':meta_string(meta.get('category')),
            'path':str(path.relative_to(self.project_root)), 'url':meta_string(meta.get('url')),
            'tags':meta_string(meta.get('tags')), 'keywords':meta_string(meta.get('keywords'))}
        text=self._collection(client,COLLECTION_NAME)
        if chunks:
            text.upsert(ids=[path.stem+'_'+str(i) for i in range(len(chunks))], documents=chunks,
                embeddings=[self.embed(chunk) for chunk in chunks], metadatas=[dict(base,chunk_index=i) for i in range(len(chunks))])
        images=self._collection(client,IMAGE_COLLECTION)
        references = list({Path(image).stem:(image,context) for image,context in _extract_images(body)}.values())
        if references:
            images.upsert(ids=[Path(image).stem for image,_ in references],documents=[context for _,context in references],
                embeddings=[self.embed(context) for _,context in references],metadatas=[{'image_path':image,
                    'post_title':base['title'],'category':base['category'],'url':base['url']} for image,_ in references])

    def _refresh(self):
        from webui.pipeline_jobs import refresh_catalog
        from src.knowledge_base.graph import KnowledgeGraph
        refresh_catalog(self.root)
        for index in self.categories.rglob('_index.md'):
            if not any(p.suffix=='.md' and not p.name.startswith('_') for p in index.parent.iterdir()):
                index.unlink()
        graph=KnowledgeGraph()
        try:
            data=graph._export_from_files(kb_dir=self.root)
        finally:
            graph.close()
        temporary=self.root/'graph_viz.updating'
        temporary.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        temporary.replace(self.root/'graph_viz.json')
        from src.kb_agent.rag_engine import _cached_md
        _cached_md.cache_clear()

    def create(self, title, category, body):
        if not all(isinstance(value,str) for value in (title,category,body)) or not title.strip() or not category.strip() or not body.strip():
            raise ValueError('标题、分类和正文不能为空。')
        title,category=title.strip(),category.strip()
        if len(title)>300 or len(category)>60 or '\n' in title+category or '\r' in title+category or len(body)>2_000_000:
            raise ValueError('标题、分类或正文长度不合适。')
        with self._mutation('create') as (client,backup):
            destination=(self.categories/_slugify(category)/('manual_'+uuid.uuid4().hex+'.md')).resolve()
            if not destination.is_relative_to(self.categories.resolve()):
                raise ValueError('无效分类。')
            destination.parent.mkdir(parents=True,exist_ok=True)
            metadata={'title':title,'category':category,'source_type':'manual','source_name':'手动新增','author':'手动笔记'}
            header=yaml.safe_dump(metadata,allow_unicode=True,sort_keys=False)
            destination.write_text('---\n'+header+'---\n\n'+body.strip()+'\n',encoding='utf-8')
            self._index_document(client,destination)
            self._refresh()
            document=self._read(destination,content=True)
        return {'document':document,'message':'笔记已新增，检索索引和图谱已更新。'}

    def edit(self, document_id, revision, title, category, body):
        if not all(isinstance(value,str) for value in (title,category,body)) or not title.strip() or not category.strip() or not body.strip():
            raise ValueError('标题、分类和正文不能为空。')
        title,category=title.strip(),category.strip()
        if len(title)>300 or len(category)>60 or '\n' in title+category or '\r' in title+category or len(body)>2_000_000:
            raise ValueError('标题、分类或正文长度不合适。')
        with self._mutation('edit') as (client, backup):
            path=self._path(document_id)
            self._check_revision(path,revision)
            _,_,header=split_document(path.read_text(encoding='utf-8'))
            for key,value in (('title',title),('category',category)):
                line=key+': '+json.dumps(value,ensure_ascii=False)
                pattern=r'^'+key+r':.*$'
                header=re.sub(pattern,lambda match:line,header,flags=re.M) if re.search(pattern,header,re.M) else header+'\n'+line
            body=re.sub(r'^# [^\n]+',lambda match:'# '+title,body.strip(),count=1)
            destination=(self.categories/_slugify(category)/path.name).resolve()
            if not destination.is_relative_to(self.categories.resolve()) or (destination!=path and destination.exists()):
                raise ValueError('目标分类中已有同名笔记，请更换分类。')
            self._drop_rows(client,{path})
            destination.parent.mkdir(parents=True,exist_ok=True)
            temporary=destination.with_suffix('.editing')
            temporary.write_text('---\n'+header.strip()+'\n---\n\n'+body+'\n',encoding='utf-8')
            temporary.replace(destination)
            if path!=destination:
                path.unlink()
            self._index_document(client,destination)
            self._refresh()
            result=self._read(destination,content=True)
        return {'document':result,'backup':str(backup),'message':'笔记已保存，检索索引和图谱已更新。'}

    def organize(self, documents, favorite=None, tags=None, tag_action='keep'):
        return organize(self, documents, favorite, tags, tag_action)

    def delete(self, documents):
        if not isinstance(documents,list) or not documents or len(documents)>100:
            raise ValueError('请选择 1–100 篇笔记。')
        with self._mutation('delete') as (client,backup):
            paths=set()
            for item in documents:
                if not isinstance(item,dict):
                    raise ValueError('无效笔记选择。')
                path=self._path(item.get('id'))
                self._check_revision(path,item.get('revision'))
                paths.add(path)
            self._drop_rows(client,paths)
            for path in paths:
                path.unlink()
            from webui.local_import import cleanup_sources
            cleanup_sources(self)
            self._refresh()
        return {'deleted':len(paths),'backup':str(backup),'message':f'已删除 {len(paths)} 篇笔记，原数据已备份。'}

    def clear(self, confirmation):
        if confirmation!='清空知识库':
            raise ValueError('请输入“清空知识库”确认操作。')
        with self._mutation('clear') as (client,backup):
            count=len(self._files())
            self._clear_tree(self.categories)
            self._clear_tree(self.root/'images')
            for name in (COLLECTION_NAME,IMAGE_COLLECTION):
                self._clear_collection(client,name)
            from webui.local_import import cleanup_sources
            cleanup_sources(self)
            self._refresh()
        return {'deleted':count,'backup':str(backup),'message':'知识库、图片及检索索引和图谱已清空，原数据已备份。'}
