"""Measured retrieval evaluation with human labels, corpus fingerprints and raw samples."""
import csv
import hashlib
import io
import json
import math
import os
import platform
import statistics
import time
from pathlib import Path

from webui.ai_studio import text
from webui.kb_tools import _snapshot
from webui.private_jobs import PrivateJobs,identity,version
from src.kb_agent.evidence import build_sources


class EvaluationCenter(PrivateJobs):
    def __init__(self,manager,search=None,availability=None,locate=None):
        super().__init__(manager.project_root/'output/evaluations')
        self.manager=manager
        self.search=search or self._search
        self.availability=availability or self._availability
        self.locate=locate or self._locate

    def readiness(self,actor):
        """Read-only preflight; never load a model or run a search on page entry."""
        identity(actor)
        if not self.manager.lock.acquire(blocking=False):
            raise RuntimeError('知识库正在更新，请稍后检查。')
        try:
            count=len(self.manager._files())
            methods=[]
            for name,label in (('keyword','关键词检索'),('rrf','混合检索'),('graph','图谱辅助检索')):
                try:reason=self.availability(name) if count else '知识库为空，请先采集或导入资料。'
                except Exception:reason='暂时无法检查此方法，请刷新检查或查看本地索引。'
                methods.append({'id':name,'label':label,'ready':not bool(reason),'reason':reason})
            return {'documents':count,'methods':methods,'llm_calls':0}
        finally:self.manager.lock.release()

    def _availability(self,method):
        if method=='keyword':return ''
        from src.kb_agent.indexer import embedding_status,COLLECTION_NAME
        if embedding_status()['state']!='ready':return '语义模型尚未就绪，请先点击准备本地模型。'
        if not (self.manager.chroma/'chroma.sqlite3').is_file():return '当前知识库没有向量索引，请先采集或导入资料建立索引。'
        try:
            if self.manager._client().get_collection(COLLECTION_NAME).count()==0:return '当前知识库向量索引为空。'
        except Exception:return '当前知识库向量索引不可用。'
        if method=='graph' and not (self.manager.root/'graph_viz.json').is_file():return '当前知识库没有图谱数据。'
        return ''

    def _search(self,query,k,method):
        from src.kb_agent.qa import _search_by_method
        from src.kb_agent.graph_retrieval import get_graph
        docs=_search_by_method(query,k,'rrf' if method=='graph' else method)
        if method=='graph':
            docs,info=get_graph(str(self.manager.project_root)).expand(query,docs,k)
            if info['status']=='unavailable':raise ValueError('图谱不可用，不能将普通检索伪装成图谱检索。')
        return docs

    def _locate(self,source):
        from webui.qa_sources import resolve_source
        return resolve_source(self.manager,source)['located']

    def corpus(self):
        # No account data, model weights, or vector values enter the report.
        digest=hashlib.sha256();files=self.manager._files();size=0
        if len(files)>3000:raise ValueError('评测最多支持3000篇资料，请使用较小的工作区。')
        for path in sorted(files):
            size+=path.stat().st_size
            if path.stat().st_size>2_000_000 or size>64_000_000:raise ValueError('评测语料过大，请使用较小的工作区。')
            digest.update(path.relative_to(self.manager.categories).as_posix().encode());digest.update(path.read_bytes())
        graph=self.manager.root/'graph_viz.json'
        if graph.is_file():
            if graph.stat().st_size>8_000_000:raise ValueError('图谱过大，暂不评测。')
            digest.update(graph.read_bytes())
        return {'sha256':digest.hexdigest(),'documents':len(files),'bytes':size}

    def suite(self,actor,params):
        identity(actor);title=text(params.get('title'),'测试集名称',100)
        cases=params.get('cases')
        if not isinstance(cases,list) or not 1<=len(cases)<=20:raise ValueError('每个测试集需包含1–20个问题。')
        prepared=[];seen=set()
        if not self.manager.lock.acquire(blocking=False):raise RuntimeError('知识库正在更新，请稍后标注。')
        try:
            for case in cases:
                query=text(case.get('query'),'测试问题',300)
                if query in seen:raise ValueError('测试集存在重复问题。')
                seen.add(query)
                docs=_snapshot(self.manager,case.get('documents'),1,10)
                prepared.append({'query':query,'documents':[{k:d[k] for k in ('id','revision','title')} for d in docs]})
        finally:self.manager.lock.release()
        record=self.fresh(title);record.update(kind='suite',status='ready',cases=prepared,labeling='用户手动选择相关文档；不是系统自动生成的正确答案。')
        with self.lock,self.db() as db:
            if db.execute('SELECT COUNT(*) FROM records WHERE actor=?',(actor,)).fetchone()[0]>=40:raise RuntimeError('最多保存40条评测记录，请先删除旧记录。')
            self.save(db,actor,record)
        return record

    def run(self,actor,params):
        identity(actor);identity(params.get('id'));suite=self.get(actor,params.get('id'));version(suite,params.get('version'))
        if suite.get('kind')!='suite':raise ValueError('请选择测试集。')
        methods=params.get('methods',['keyword','rrf','graph']);k=params.get('k',5);repeat=params.get('repeat',2)
        if not isinstance(methods,list) or not methods or any(not isinstance(m,str) for m in methods) or len(methods)!=len(set(methods)) or any(m not in ('keyword','rrf','graph') for m in methods):raise ValueError('评测方法无效。')
        if type(k) is not int or not 1<=k<=10 or type(repeat) is not int or not 1<=repeat<=3:raise ValueError('Top K为1–10，重复次数为1–3。')
        if not self.manager.lock.acquire(blocking=False):raise RuntimeError('知识库正在更新，请稍后评测。')
        try:
            for case in suite['cases']:_snapshot(self.manager,case['documents'],1,10)
            corpus=self.corpus()
        finally:self.manager.lock.release()
        record=self.fresh(suite['title']+' · 检索评测')
        code=Path(__file__).resolve().parent.parent
        implementation=hashlib.sha256(b''.join((code/name).read_bytes() for name in
            ('src/kb_agent/rag_engine.py','src/kb_agent/qa.py','src/kb_agent/graph_retrieval.py','webui/evaluation_center.py'))).hexdigest()
        record.update(kind='run',suite_id=suite['id'],suite_version=suite['version'],cases=suite['cases'],methods=methods,k=k,repeat=repeat,
                      corpus=corpus,samples=[],warmups=[],metrics={},runtime={'python':platform.python_version(),'platform':platform.system(),'cpu_count':os.cpu_count(),
                        'implementation_sha256':implementation,'embedding_model':'nlp_gte_sentence-embedding_chinese-small','rerank':False},
                      protocol='每个问题、每种方法先预热一次并单独保存，不计入指标；汇总为热模型、已缓存查询的进程内检索耗时，包含图谱扩展，不含网络、来源定位和大模型回答。轮换方法顺序。标注集为本人选择，不能据此推断全场景效果或冷启动时延。')
        with self.lock:return self.launch(actor,record,self._measure)

    def _measure(self,record):
        started=time.monotonic();skips={m:self.availability(m) for m in record['methods']}
        for case_index,case in enumerate(record['cases']):
            for method in record['methods']:
                if skips[method] or time.monotonic()-started>120:continue
                item={'case':case_index+1,'method':method,'status':'error','latency_ms':None}
                record['warmups'].append(item)
                try:
                    if not self.manager.lock.acquire(blocking=False):raise RuntimeError('知识库正在更新。')
                    try:
                        begin=time.perf_counter();self.search(case['query'],record['k'],method)
                        item.update(status='ok',latency_ms=round((time.perf_counter()-begin)*1000,3))
                    finally:self.manager.lock.release()
                except Exception:pass
        for repetition in range(record['repeat']):
            for case_index,case in enumerate(record['cases']):
                offset=(repetition+case_index)%len(record['methods'])
                methods=record['methods'][offset:]+record['methods'][:offset]
                expected={d['id'] for d in case['documents']}
                for method in methods:
                    sample={'case':case_index+1,'query':case['query'],'method':method,'repeat':repetition+1,'status':'skipped','reason':skips[method],
                            'latency_ms':None,'hits':[],'sources':[],'located':0,'source_count':0}
                    record['samples'].append(sample)
                    if skips[method]:continue
                    if time.monotonic()-started>120:sample['reason']='运行超过120秒，剩余样本跳过。';continue
                    try:
                        if not self.manager.lock.acquire(blocking=False):raise RuntimeError('知识库正在更新。')
                        try:
                            begin=time.perf_counter();docs=self.search(case['query'],record['k'],method);elapsed=(time.perf_counter()-begin)*1000
                            result_ids=[]
                            for doc in docs:
                                path=(self.manager.project_root/doc.get('path','')).resolve()
                                if not path.is_relative_to(self.manager.categories.resolve()):raise ValueError('返回结果超出当前知识库。')
                                doc_id=path.relative_to(self.manager.categories.resolve()).as_posix()
                                if doc_id not in result_ids:result_ids.append(doc_id)
                            result_ids=result_ids[:record['k']]
                            sources=build_sources(docs[:record['k']],case['query'],self.manager.project_root,max_documents=record['k'])
                            for source in sources:source.pop('path',None)
                        finally:self.manager.lock.release()
                        located=0
                        for source in sources:
                            try:located+=bool(self.locate(source))
                            except (ValueError,RuntimeError):pass
                        ranks=[i+1 for i,rid in enumerate(result_ids) if rid in expected]
                        sample.update(status='ok',reason='',latency_ms=round(elapsed,3),hits=result_ids,sources=sources,
                                      located=located,source_count=len(sources),hit=float(bool(ranks)),
                                      recall=len(set(result_ids)&expected)/len(expected),precision=len(set(result_ids)&expected)/record['k'],
                                      reciprocal_rank=1/min(ranks) if ranks else 0.)
                    except Exception:
                        sample.update(status='error',reason='该次检索失败或返回内容无效，请核对索引和资料。')
        if not self.manager.lock.acquire(blocking=False):raise RuntimeError('无法核对语料版本。')
        try:unchanged=self.corpus()==record['corpus']
        finally:self.manager.lock.release()
        for method in record['methods']:
            all_samples=[s for s in record['samples'] if s['method']==method]
            samples=[s for s in all_samples if s['status']=='ok']
            times=sorted(s['latency_ms'] for s in samples)
            item={'valid':len(samples),'total':len(all_samples),'skipped':sum(s['status']=='skipped' for s in all_samples),
                  'errors':sum(s['status']=='error' for s in all_samples),'hit':None,'recall':None,'precision':None,'mrr':None,
                  'mean_ms':None,'p50_ms':None,'p95_ms':None,'source_location_rate':None,'source_count':sum(s['source_count'] for s in samples)}
            if samples and unchanged:
                item.update(hit=statistics.mean(s['hit'] for s in samples),recall=statistics.mean(s['recall'] for s in samples),
                            precision=statistics.mean(s['precision'] for s in samples),mrr=statistics.mean(s['reciprocal_rank'] for s in samples),
                            mean_ms=statistics.mean(times),p50_ms=statistics.median(times),p95_ms=times[math.ceil(len(times)*.95)-1],
                            source_location_rate=sum(s['located'] for s in samples)/item['source_count'] if item['source_count'] else None)
            record['metrics'][method]=item
        record.update(status='completed' if unchanged else 'invalid',error='' if unchanged else '评测过程中语料发生变化，汇总指标已作废，请重新运行。',
                      elapsed_seconds=round(time.monotonic()-started,2),corpus_unchanged=unchanged)

    def warm(self,actor):
        identity(actor)
        record=self.fresh('准备本地语义模型');record['kind']='warmup'
        def load(record):
            from pathlib import Path
            from src.config import get_config
            from src.kb_agent.indexer import _get_embedder
            cache=Path(os.getenv('ZC_SHARED_MODEL_ROOT') or get_config().project_root/'output/models')
            candidates=[cache/'models/iic--nlp_gte_sentence-embedding_chinese-small/snapshots/master',cache/'iic/nlp_gte_sentence-embedding_chinese-small']
            if not any((p/'config.json').is_file() and ((p/'pytorch_model.bin').is_file() or (p/'model.safetensors').is_file()) for p in candidates):raise ValueError('本地模型未安装。')
            _get_embedder();record.update(status='completed',message='本地语义模型已就绪；向量索引和图谱需已有对应资料。')
        with self.lock:return self.launch(actor,record,load)

    def export(self,actor,rid,format='json'):
        identity(rid)
        record=self.get(actor,rid)
        if record['status']=='running':raise ValueError('任务尚未完成。')
        if format=='json':data=json.dumps(record,ensure_ascii=False,indent=2).encode();mime='application/json; charset=utf-8'
        elif format=='csv' and record.get('kind')=='run':
            output=io.StringIO();writer=csv.writer(output)
            writer.writerow(['case','query','method','repeat','status','latency_ms','hit','recall','precision','reciprocal_rank','located','source_count','reason'])
            for sample in record['samples']:
                # Spreadsheet formula injection protection for user-authored queries.
                values=[sample.get(k,'') for k in ['case','query','method','repeat','status','latency_ms','hit','recall','precision','reciprocal_rank','located','source_count','reason']]
                writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v for v in values])
            data=('\ufeff'+output.getvalue()).encode();mime='text/csv; charset=utf-8'
        else:raise ValueError('请选择JSON，或为评测结果选择CSV。')
        return {'data':data,'mime':mime,'filename':'检索评测.'+format,'documents':len(record.get('cases',[])),'images':0,'missing_images':0}
