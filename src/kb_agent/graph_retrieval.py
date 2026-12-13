"""Expand retrieval over the stored graph, retaining inspectable relation paths."""
import copy
import json
import math
import re
import threading
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from src.kb_agent.evidence import parse_document,_terms
from src.knowledge_base.document_paths import document_paths


def _values(value):
    if isinstance(value,list):return {str(v).strip().casefold() for v in value if str(v).strip()}
    if isinstance(value,str):
        try:
            parsed=json.loads(value)
            if isinstance(parsed,list):return _values(parsed)
        except ValueError:pass
        return {v.strip().strip('"\x27').casefold() for v in re.split('[,，]',value.strip('[]')) if v.strip()}
    return set()


class GraphRetrieval:
    def __init__(self,project_root):
        self.root=Path(project_root).resolve();self.categories=self.root/'output/knowledge_base/categories';self.graph_file=self.root/'output/knowledge_base/graph_viz.json'
        self.lock=threading.RLock();self.key=None;self.data=None

    def _load(self):
        if not self.categories.resolve().is_relative_to(self.root) or not self.graph_file.resolve().is_relative_to(self.root):raise ValueError('图谱目录不在项目内。')
        if not self.graph_file.is_file():raise ValueError('图谱数据尚未生成。')
        stat=self.graph_file.stat()
        if stat.st_size>8*1024*1024:raise ValueError('当前图谱过大，暂不扩展检索。')
        files=[]
        for path in document_paths(self.categories):
            try:s=path.stat()
            except OSError:continue
            files.append((path,s.st_mtime_ns,s.st_size))
            if len(files)>5000:raise ValueError('当前资料数量过多，暂不扩展检索。')
        key=(stat.st_mtime_ns,stat.st_size,tuple((str(p),mtime,size) for p,mtime,size in files))
        with self.lock:
            if key==self.key:return self.data
            raw=json.loads(self.graph_file.read_text(encoding='utf-8'))
            if not isinstance(raw,dict) or not isinstance(raw.get('nodes'),list) or not isinstance(raw.get('edges'),list) or len(raw['nodes'])>20000 or len(raw['edges'])>50000:raise ValueError('图谱数据格式无效。')
            docs={};by_node=defaultdict(list)
            for path,_,size in files:
                if size>2_000_000:continue
                try:
                    with path.open(encoding='utf-8') as stream:meta,_=parse_document(stream.read(65536))
                except (OSError,UnicodeError):continue
                document_id=path.relative_to(self.categories).as_posix()
                docs[document_id]={'document_id':document_id,'path':str(path.relative_to(self.root)),'title':str(meta.get('title') or path.stem),
                    'keywords':_values(meta.get('keywords')),'entities':_values(meta.get('entities'))}
                by_node[path.stem.rsplit('_',1)[-1]].append(document_id)
            mapped={};concepts={}
            for node in raw['nodes']:
                if not isinstance(node,dict) or not isinstance(node.get('id'),str):continue
                key_id=node['id']
                if key_id.startswith(('kw:','ent:')):
                    label=key_id.split(':',1)[1]
                    if label and len(label)<=100:concepts[key_id]={'id':key_id,'kind':'keyword' if key_id.startswith('kw:') else 'entity','label':label}
                elif isinstance(node.get('document_id'),str) and node['document_id'] in docs:
                    mapped[key_id]=node['document_id']
                elif len(by_node.get(key_id,[]))==1:mapped[key_id]=by_node[key_id][0]
            adjacency=defaultdict(set);members=defaultdict(set);similar=defaultdict(set)
            for edge in raw['edges']:
                if not isinstance(edge,dict):continue
                source,target=edge.get('source'),edge.get('target')
                if not isinstance(source,str) or not isinstance(target,str):continue
                if source in mapped and target in concepts:
                    doc_id,concept=mapped[source],concepts[target];field='keywords' if concept['kind']=='keyword' else 'entities'
                    # Discard graph edges that no longer match the current document metadata.
                    if concept['label'].casefold() in docs[doc_id][field]:adjacency[doc_id].add(target);members[target].add(doc_id)
                elif edge.get('type')=='similar' and source in mapped and target in mapped and mapped[source]!=mapped[target]:
                    similar[mapped[source]].add(mapped[target]);similar[mapped[target]].add(mapped[source])
            self.key=key;self.data=(docs,concepts,adjacency,members,similar);return self.data

    def expand(self,query,base,top_k=5):
        limit=max(1,min(int(top_k),20));info={'enabled':True,'status':'unchanged','paths':[],'seed_document_ids':[],'message':''}
        try:docs,concepts,adjacency,members,similar=self._load()
        except (OSError,ValueError,TypeError,UnicodeError):
            info.update(status='unavailable',message='图谱暂无可用关系，本次保留普通检索结果。');return base[:limit],info
        def doc_id(item):
            try:return (self.root/item.get('path','')).resolve().relative_to(self.categories.resolve()).as_posix()
            except (ValueError,TypeError):return ''
        base=[item for item in base if doc_id(item) in docs]
        seeds=list(dict.fromkeys(doc_id(item) for item in base[:3]));info['seed_document_ids']=seeds
        query_lower=query.casefold();terms=_terms(query)
        def match(label):
            value=label.casefold()
            if re.fullmatch(r'[a-zA-Z0-9_ ]+',value):return bool(re.search(r'(?<!\w)'+re.escape(value)+r'(?!\w)',query_lower))
            return value in query_lower or any(term in value for term in terms if len(term)>=2)
        query_concepts={cid for cid,c in concepts.items() if match(c['label'])}
        candidates={}
        def document_node(identity):return {'id':'doc:'+identity,'kind':'document','document_id':identity,'label':docs[identity]['title']}
        for rank,seed in enumerate(seeds):
            choices=sorted(adjacency[seed],key=lambda cid:(cid not in query_concepts,len(members[cid]),cid))[:4]
            for cid in choices:
                if not 2<=len(members[cid])<=40:continue
                concept=concepts[cid];weight=(2 if cid in query_concepts else 1)*math.log(1+len(docs)/len(members[cid]))/(rank+1)
                for target in sorted(members[cid]):
                    if target in seeds:continue
                    path={'target_document_id':target,'nodes':[document_node(seed),concept,document_node(target)],'relations':['关联'+('关键词' if concept['kind']=='keyword' else '实体'),'关联资料'],'_score':weight}
                    if target not in candidates or candidates[target]['_score']<weight:candidates[target]=path
            for target in sorted(similar[seed]):
                if target not in seeds and target not in candidates:candidates[target]={'target_document_id':target,'nodes':[document_node(seed),document_node(target)],'relations':['图谱中的相似关系'],'_score':.4/(rank+1)}
        if not seeds:
            for cid in sorted(query_concepts):
                for target in sorted(members[cid])[:20]:candidates.setdefault(target,{'target_document_id':target,'nodes':[concepts[cid],document_node(target)],'relations':['关联资料'],'_score':1/(1+len(members[cid]))})
        reserve=min(2,max(0,limit-1)) if base else limit
        chosen=[];seen=set()
        def add(item):
            identity=doc_id(item)
            if identity and identity not in seen and len(chosen)<limit:chosen.append(item);seen.add(identity)
        for item in base[:max(1,limit-reserve)]:add(item)
        for target,path in sorted(candidates.items(),key=lambda pair:(-pair[1]['_score'],pair[0])):
            if len(chosen)>=limit:break
            if target in seen:continue
            add({'path':docs[target]['path'],'title':docs[target]['title'],'score':0,'content':'','method':'graph','retrieval_origin':'graph'})
            info['paths'].append({k:copy.deepcopy(v) for k,v in path.items() if not k.startswith('_')})
        for item in base:add(item)
        info.update(status='expanded' if info['paths'] else 'unchanged',message=f"沿图谱关系补充了 {len(info['paths'])} 篇资料。" if info['paths'] else '未找到可补充的图谱关系，本次保留普通检索结果。')
        return chosen,info


@lru_cache(maxsize=4)
def get_graph(project_root):return GraphRetrieval(project_root)


def graph_context(info,sources):
    result=copy.deepcopy(info);by_doc=defaultdict(list)
    for source in sources:by_doc[source['document_id']].append(source)
    result['paths']=[path for path in result.get('paths',[]) if path['target_document_id'] in by_doc]
    for path in result['paths']:
        path['citation_ids']=[s['citation_id'] for s in by_doc[path['target_document_id']]]
        path['cited']=any(s.get('cited') for s in by_doc[path['target_document_id']])
    result['context_documents']=len(by_doc);result['expanded_documents']=len(result['paths'])
    if result.get('status')=='expanded':result['message']=f"沿图谱关系补充 {len(result['paths'])} 篇可核对的资料原文。"
    return result
