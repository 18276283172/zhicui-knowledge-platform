from src.task_control import TaskControl, TaskCancelled, control_scope, check_cancelled, current_control
"""Background collection jobs for the local web UI."""
import copy
import json
import logging
import threading
import time
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STAGES = ["搜索笔记", "抓取正文与 OCR", "AI 整理", "AI 分类", "保存知识库", "建立搜索索引", "更新图片与图谱"]


from src.knowledge_base.catalog import refresh_catalog


class JobLogHandler(logging.Handler):
    def __init__(self, manager, job_id):
        super().__init__(logging.INFO)
        self.manager, self.job_id = manager, job_id

    def emit(self, record):
        if current_control() is not self.manager.controls.get(self.job_id):
            return
        if not record.name.startswith(("src.search", "src.scrape", "src.classify", "src.knowledge_base", "src.kb_agent.indexer")):
            return
        message = record.getMessage()
        self.manager.log(self.job_id, message)
        if record.levelno >= logging.WARNING and not record.name.startswith("src.search"):
            self.manager.warn(self.job_id, message)


class PipelineJobs:
    def __init__(self, browser_lock, storage_path=None, browser=None, kb_lock=None):
        self.kb_lock = kb_lock
        self.browser_lock = browser_lock
        self.browser = browser
        self.lock = threading.RLock()
        self.controls = {}
        self.jobs = {}
        self.active_id = None
        self.storage_path = Path(storage_path) if storage_path else None
        if self.storage_path and self.storage_path.exists():
            try:
                self.jobs = json.loads(self.storage_path.read_text(encoding="utf-8"))
                for job in self.jobs.values():
                    if job["status"] == "cancelling":
                        job.update(status="cancelled", finished_at=time.time())
                    elif job["status"] in ("queued", "running"):
                        job.update(status="failed", failure="网页服务重启，任务已中断。已保存的文档可以查看；可在采集任务页面重试，完成剩余处理或修复索引。", finished_at=time.time())
            except (OSError, ValueError, TypeError, KeyError):
                self.jobs = {}
            self._persist()

    def _persist(self):
        if self.storage_path:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.storage_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.jobs, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.storage_path)

    def start(self, keyword, count):
        keyword = str(keyword).strip()
        if not keyword:
            raise ValueError("请输入小红书搜索关键词。")
        count = max(1, min(int(count), 10))
        with self.lock:
            if self.active_id:
                raise RuntimeError("已有采集任务正在运行，请等待完成。")
            job_id = uuid.uuid4().hex
            self.jobs[job_id] = {"id": job_id, "keyword": keyword, "count": count, "status": "queued",
                "stage": -1, "stages": STAGES, "logs": [], "warnings": [], "results": [],
                "documents": [], "stats": {}, "failure": "", "started_at": time.time(), "phase": "search", "selected_ids": [], "requested_count": count, "cancel_requested": False, "commit_started": False}
            self.active_id = job_id
            # Bound in-memory history; active work is never evicted.
            while len(self.jobs) > 200:
                del self.jobs[next(iter(self.jobs))]
            self._persist()
        threading.Thread(target=self._run, args=(job_id,), daemon=True, name="xhs-collection").start()
        return self.get(job_id)

    def confirm(self, job_id, selected_ids):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job.get("status") != "awaiting_confirmation":
                raise ValueError("这个搜索预览已过期或已确认，请重新搜索。")
            if self.active_id:
                raise RuntimeError("已有任务正在运行，请等待完成。")
            allowed = {item["post_id"] for item in job["results"]}
            if not isinstance(selected_ids, list) or not selected_ids:
                raise ValueError("请至少勾选一篇笔记再确认入库。")
            if any(not isinstance(item, str) or item not in allowed for item in selected_ids):
                raise ValueError("只能确认当前搜索预览中的笔记。")
            selected = list(dict.fromkeys(selected_ids))
            job.update(phase="import", selected_ids=selected, status="queued", finished_at=None,
                       import_started_at=time.time(), count=len(selected), cancel_requested=False, commit_started=False)
            self.active_id = job_id
            self._persist()
        threading.Thread(target=self._run, args=(job_id,), daemon=True, name="xhs-import").start()
        return self.get(job_id)

    def import_favorites(self, results):
        with self.lock:
            if self.active_id:
                raise RuntimeError("已有采集任务正在运行，请等待完成。")
            job_id = uuid.uuid4().hex
            ids = [item["post_id"] for item in results]
            self.jobs[job_id] = {
                "id": job_id, "source": "favorites", "keyword": "小红书收藏", "count": len(ids),
                "requested_count": len(ids), "status": "queued", "stage": -1, "stages": STAGES,
                "logs": [], "warnings": [], "results": copy.deepcopy(results), "documents": [],
                "stats": {"found": len(ids)}, "failure": "", "started_at": time.time(),
                "phase": "import", "selected_ids": ids, "cancel_requested": False, "commit_started": False,
            }
            self.active_id = job_id
            while len(self.jobs) > 200:
                del self.jobs[next(iter(self.jobs))]
            self._persist()
        threading.Thread(target=self._run, args=(job_id,), daemon=True, name="xhs-favorites-import").start()
        return self.get(job_id)

    def latest_favorites_job(self):
        with self.lock:
            for job in reversed(self.jobs.values()):
                if job.get("source") == "favorites":
                    return copy.deepcopy(job)
        return None

    def get(self, job_id=None):
        with self.lock:
            job_id = job_id or self.active_id or next(reversed(self.jobs), None)
            result=copy.deepcopy(self.jobs.get(job_id))
            if result:
                result["can_cancel"]=result["status"] in ("queued","running","awaiting_confirmation") and not result.get("commit_started",False)
                result["documents_count"]=len(result.get("documents",[]))
                saved={doc.get("post_id") for doc in self._saved_attempts(job_id)}
                saved.update(doc["post_id"] for doc in result.get("skipped_documents", []))
                result["retry_hint"]="repair" if saved and not any(pid not in saved for pid in result.get("selected_ids",[])) else "missing"
                result["can_retry"]=result["status"] in ("failed","partial","cancelled") and bool(result.get("finished_at"))
        if result and result.get("status")=="awaiting_confirmation":
            return self._decorate_preview(result)
        return result

    def _inventory(self):
        from src.knowledge_base.note_identity import existing_notes
        return existing_notes(PROJECT_ROOT / "output/knowledge_base")

    def _existing_document(self, note):
        return {**note, "path": note["path"].relative_to(PROJECT_ROOT.resolve()).as_posix(),
                "reason": "already_exists"}

    def _decorate_preview(self, result):
        from src.knowledge_base.note_identity import note_id
        acquired = False
        if self.kb_lock is not None:
            acquired = self.kb_lock.acquire(blocking=False)
            if not acquired:
                result["inventory_pending"] = True
                return result
        try:
            known = self._inventory()
            existing_count = 0
            for item in result.get("results", []):
                previous = known.get(note_id(item.get("post_id"), item.get("url")))
                item["already_in_kb"] = bool(previous)
                if previous:
                    item["existing_document"] = self._existing_document(previous)
                    existing_count += 1
                else:
                    item.pop("existing_document", None)
            result["stats"].update(existing=existing_count, new=len(result.get("results", []))-existing_count)
            result["inventory_pending"] = False
        finally:
            if acquired:
                self.kb_lock.release()
        return result

    def _record_skipped(self, job_id, documents):
        job = self.get(job_id)
        skipped = {doc["post_id"]:doc for doc in job.get("skipped_documents", [])}
        for doc in documents:
            if doc["post_id"] not in skipped:
                self.log(job_id, "跳过已入库笔记：" + doc["title"])
            skipped[doc["post_id"]] = doc
        self.update(job_id, skipped_documents=list(skipped.values()),
                    stats={**job["stats"], "skipped_existing":len(skipped)})

    def _complete_duplicates(self, job_id):
        job = self.get(job_id)
        self.update(job_id, status="completed", stage=len(STAGES)-1, progress=None,
                    stats={**job["stats"], "saved":0})
        self.log(job_id, "所选笔记均已入库，已跳过；没有覆盖已有文档或重复建立索引。")

    def _control(self, job_id):
        with self.lock:
            if job_id not in self.controls:
                self.controls[job_id] = TaskControl(progress=lambda label,current,total:self._progress(job_id,label,current,total))
            return self.controls[job_id]

    def _progress(self, job_id, label, current, total):
        self.update(job_id, progress={"label":label,"current":current,"total":total})

    def _begin_commit(self, job_id):
        with self.lock:
            self._control(job_id).check()
            self.jobs[job_id]["commit_started"] = True
            self._persist()

    def cancel(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                raise ValueError("任务不存在。")
            if job.get("status") == "cancelling":
                return self.get(job_id)
            if job.get("commit_started") and job.get("status") in ("queued","running"):
                raise RuntimeError("任务正在完成入库，暂时不能取消。请等待保存结束。")
            if job.get("status") not in ("queued","running","awaiting_confirmation"):
                raise ValueError("这项任务已经结束，无需取消。")
            job["cancel_requested"] = True
            if self.active_id == job_id:
                self._control(job_id).event.set()
                job["status"] = "cancelling"
                self.log(job_id,"收到取消请求，正在停止后续操作并等待当前请求退出。")
            else:
                job.update(status="cancelled", finished_at=time.time())
                self.log(job_id,"搜索预览已取消，未自动入库。")
            self._persist()
        return self.get(job_id)

    def history(self, query="", status="", page=1, page_size=15):
        with self.lock:
            items=[self.get(job_id) for job_id in reversed(self.jobs)]
            query=str(query).strip().casefold()
            items=[job for job in items if (not query or query in job["keyword"].casefold()) and
                (not status or job["status"]==status or status=="active" and job["status"] in ("queued","running","cancelling"))]
            page_size=max(1,min(int(page_size),50))
            pages=max(1,(len(items)+page_size-1)//page_size)
            page=max(1,min(int(page),pages))
            fields=("id","source","keyword","count","requested_count","status","phase","stage","stages","stats","progress","started_at","import_started_at","finished_at","failure","parent_id","retry_kind","can_cancel","can_retry","commit_started","documents_count","retry_hint")
            summaries=[{key:job[key] for key in fields if key in job} for job in items[(page-1)*page_size:page*page_size]]
            return {"items":summaries,"total":len(items),"page":page,"pages":pages,"active_id":self.active_id}

    def _saved_attempts(self, job_id):
        """Include successful descendant attempts when retrying an older failure."""
        saved = {}
        for candidate_id, candidate in self.jobs.items():
            ancestor = candidate_id
            seen = set()
            while ancestor and ancestor not in seen:
                if ancestor == job_id:
                    for document in candidate.get("documents", []):
                        if document.get("post_id"):
                            saved[document["post_id"]] = copy.deepcopy(document)
                    break
                seen.add(ancestor)
                ancestor = self.jobs.get(ancestor, {}).get("parent_id")
        return list(saved.values())

    def retry(self, job_id, mode="retry"):
        if mode not in ("retry","search"):
            raise ValueError("无效重试方式。")
        with self.lock:
            old=self.jobs.get(job_id)
            if not old:
                raise ValueError("任务不存在。")
            if self.active_id:
                raise RuntimeError("已有任务正在运行，请等待它结束。")
            if mode=="retry" and old["status"] not in ("failed","partial","cancelled"):
                raise ValueError("只有失败、部分完成或已取消的任务可以重试。")
            if mode == "search" and old.get("source") == "favorites":
                raise ValueError("请从首页的「小红书收藏同步」重新同步收藏。")
            new_id=uuid.uuid4().hex
            job={"id":new_id,"keyword":old["keyword"],"count":old.get("requested_count",old["count"]),
                "requested_count":old.get("requested_count",old["count"]),"status":"queued","stage":-1,"stages":STAGES,
                "logs":[],"warnings":[],"results":[],"documents":[],"stats":{},"failure":"","started_at":time.time(),
                "phase":"search","selected_ids":[],"parent_id":job_id,"cancel_requested":False,"commit_started":False}
            if mode=="retry" and old.get("phase")=="import":
                job.update(phase="import", results=copy.deepcopy(old["results"]), import_started_at=time.time())
                if old.get("source") == "favorites":
                    job["source"] = "favorites"
                saved_documents=self._saved_attempts(job_id)
                saved={doc["post_id"] for doc in saved_documents}
                if old.get("skipped_documents"):
                    known = self._inventory()
                    saved.update(doc["post_id"] for doc in old["skipped_documents"] if doc["post_id"] in known)
                pending=[pid for pid in old.get("selected_ids",[]) if pid not in saved]
                if pending:
                    job.update(selected_ids=pending,count=len(pending),retry_kind="missing")
                elif saved_documents:
                    job.update(documents=saved_documents,selected_ids=list(old.get("selected_ids",[])),
                        count=len(saved_documents),retry_kind="repair")
                else:
                    raise ValueError("没有已确认的笔记可重试，请选择“再次搜索”。")
            self.jobs[new_id]=job
            self.active_id=new_id
            while len(self.jobs)>200:
                del self.jobs[next(iter(self.jobs))]
            self.log(new_id,"从历史任务创建新的尝试；原任务记录保留。")
            self._persist()
        threading.Thread(target=self._run,args=(new_id,),daemon=True,name="xhs-retry").start()
        return self.get(new_id)

    def _repair(self, job_id):
        from src.kb_agent.indexer import build_index
        from src.kb_agent.image_indexer import build_image_index
        from src.knowledge_base.graph import KnowledgeGraph, GRAPH_JSON_PATH
        job=self.get(job_id)
        root=PROJECT_ROOT/"output/knowledge_base"
        paths=[]
        for document in job["documents"]:
            path=(PROJECT_ROOT/document["path"]).resolve()
            if not path.is_relative_to((root/"categories").resolve()) or not path.is_file():
                raise ValueError("原任务的已保存笔记已删除或移动，请在知识库管理中查看当前笔记。")
            paths.append(path)
        self._begin_commit(job_id)
        self.stage(job_id,5)
        stats=build_index(kb_dir=root,refresh_paths=paths)
        self.stage(job_id,6)
        build_image_index(kb_dir=root,incremental=True)
        graph=KnowledgeGraph()
        try:
            data=graph._export_from_files()
            temporary=GRAPH_JSON_PATH.with_suffix(".updating")
            temporary.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
            temporary.replace(GRAPH_JSON_PATH)
        finally:
            graph.close()
        self.update(job_id,status="completed",stats={"saved":len(paths),"chunks_added":stats["chunks_added"]})
        self.log(job_id,"已修复保存笔记的检索索引和图谱，没有重新抓取或调用 AI。")


    def update(self, job_id, **values):
        with self.lock:
            self.jobs[job_id].update(values)
            self._persist()

    def clean(self, message):
        from src.config import get_config
        key = get_config().api_key
        return str(message).replace(key, "[API key]") if key else str(message)

    def log(self, job_id, message):
        with self.lock:
            logs = self.jobs[job_id]["logs"]
            logs.append(datetime.now().strftime("%H:%M:%S") + "  " + self.clean(message))
            del logs[:-150]

    def warn(self, job_id, message):
        message = self.clean(message)
        with self.lock:
            if message not in self.jobs[job_id]["warnings"]:
                self.jobs[job_id]["warnings"].append(message)

    def stage(self, job_id, number):
        with self.lock:
            check_cancelled()
            self.update(job_id, status="running", stage=number, progress=None)
            self.log(job_id, STAGES[number])

    def _run(self, job_id):
        handler = JobLogHandler(self, job_id)
        root_logger = logging.getLogger()
        root_logger.addHandler(handler)
        kb_locked = False
        control=self._control(job_id)
        scope=control_scope(control)
        scope.__enter__()
        try:
            check_cancelled()
            if self.kb_lock is not None and self.get(job_id).get("phase") == "import":
                while not self.kb_lock.acquire(timeout=.2):
                    check_cancelled()
                kb_locked = True
            if self.get(job_id).get("retry_kind")=="repair":
                self._repair(job_id)
            else:
                self._execute(job_id)
            check_cancelled()
        except TaskCancelled:
            self.log(job_id,"任务已取消，未继续入库；已保存的文档保留。")
            self.update(job_id,status="cancelled",failure="")
        except Exception as exc:
            message = self.clean(exc)
            if any(word in message.lower() for word in ("processsingleton", "profile in use", "user data directory is already in use")):
                message = "登录浏览器仍占用登录资料，请在 login_xhs 运行窗口按回车关闭后重试。"
            self.log(job_id, "任务失败：" + message)
            self.update(job_id, status="failed", failure=message)
        finally:
            if kb_locked:
                self.kb_lock.release()
            root_logger.removeHandler(handler)
            scope.__exit__(None,None,None)
            with self.lock:
                self.controls.pop(job_id,None)
                if self.active_id == job_id:
                    self.active_id = None
                self.jobs[job_id]["finished_at"] = time.time()
                self._persist()

    def _execute(self, job_id):
        from src.models import SearchResult
        from src.knowledge_base.note_identity import note_id, unique_new
        job = self.get(job_id)
        if job.get("phase") == "search":
            if not self.browser_lock.acquire(blocking=False):
                raise RuntimeError("小红书浏览器正在被另一项搜索使用，请稍后重试。")
            try:
                self.stage(job_id, 0)
                started = time.perf_counter()
                if self.browser:
                    raw_results = self.browser.search(job["keyword"], job["count"], control=self._control(job_id))
                else:
                    from src.search.searcher import search
                    raw_results = search(job["keyword"], count=job["count"], headless=True)
                results, repeated = unique_new(raw_results, {})
                seconds = round(time.perf_counter() - started, 2)
                self.update(job_id, results=[asdict(result) for result in results],
                            stats={"found":len(results), "search_seconds":seconds, "repeated_results":len(repeated)})
                if not results:
                    raise RuntimeError("小红书明确提示没有匹配笔记，请换一个关键词。")
                self.log(job_id, f"找到 {len(results)} 篇，用时 {seconds} 秒。已入库笔记会自动跳过，请勾选新笔记确认入库。")
                self.update(job_id, status="awaiting_confirmation")
                return
            finally:
                self.browser_lock.release()
        selected = set(job["selected_ids"])
        results = [SearchResult(**{key:value for key,value in item.items() if key in SearchResult.__dataclass_fields__})
                   for item in job["results"] if item["post_id"] in selected]
        if not results:
            raise ValueError("没有已确认的笔记，请先搜索并确认。")
        # The import owns the shared KB lock before this check. Current documents,
        # rather than old preview markers or historical task results, decide.
        known = self._inventory()
        results, skipped = unique_new(results, known)
        self.update(job_id, stats={**job["stats"], "confirmed":len(selected), "to_import":len(results)})
        self._record_skipped(job_id, [self._existing_document(known[id]) for id in dict.fromkeys(skipped) if id in known])
        if not results:
            self._complete_duplicates(job_id)
            return
        from src.config import get_config
        if not get_config().api_key:
            raise ValueError("请先配置 API key，才能完成新笔记的 AI 整理与分类。")
        if not self.browser_lock.acquire(blocking=False):
            raise RuntimeError("小红书浏览器正在被另一项搜索使用，请稍后重试。")
        try:
            self.stage(job_id, 1)
            if job.get("source") == "favorites":
                posts = self.browser.scrape_favorites(results, control=self._control(job_id))
            elif self.browser:
                posts = self.browser.scrape(results, job["keyword"], control=self._control(job_id))
            else:
                from src.scrape.scraper import scrape_from_results
                posts = scrape_from_results(results, keyword=job["keyword"], headless=True, resume=False, max_concurrent=1)
        finally:
            self.browser_lock.release()
        allowed = {note_id(item.post_id, item.url) for item in results}
        posts, _ = unique_new([post for post in posts if note_id(post.post_id, post.url) in allowed], known)
        from src.classify.formatter import format_posts
        from src.classify.classifier import classify_posts
        from src.knowledge_base.builder import build_knowledge_base
        from src.kb_agent.indexer import build_index
        from src.kb_agent.image_indexer import build_image_index
        from src.knowledge_base.graph import KnowledgeGraph, GRAPH_JSON_PATH
        if not posts:
            raise RuntimeError("未能提取选中笔记的正文。请检查小红书登录、安全验证或原文是否仍可访问。")
        if len(posts) < len(results):
            self.warn(job_id, f"找到 {len(results)} 篇，只成功抓取 {len(posts)} 篇；其余笔记未入库。")
        self.update(job_id, stats={**self.get(job_id)["stats"], "scraped": len(posts),
            "ocr_characters": sum(len(p.ocr_text) for p in posts), "images": sum(len(p.image_urls) for p in posts)})
        self.stage(job_id, 2)
        posts = format_posts(posts, max_workers=2)
        self.stage(job_id, 3)
        classified = classify_posts(posts, max_workers=2)
        classified, _ = unique_new([item for item in classified if note_id(item.post.post_id, item.post.url) in allowed], {}, post=lambda item:item.post)
        if not classified:
            raise RuntimeError("分类没有返回结果。")
        fallback = sum(p.category == "未分类" for p in classified)
        if fallback:
            self.warn(job_id, f"{fallback} 篇正文较短或 AI 分类未成功，已保存到“未分类”，可查看原始内容。")
        self._begin_commit(job_id)
        self.stage(job_id, 4)
        report = {}
        root = build_knowledge_base(classified, report=report)
        self._record_skipped(job_id, [self._existing_document(doc) for doc in report["skipped"] if doc["reason"]=="already_exists"])
        saved_paths = {doc["post_id"]:doc["path"] for doc in report["saved"]}
        documents = []
        for p in classified:
            identity = note_id(p.post.post_id, p.post.url)
            if identity not in saved_paths:
                continue
            path = saved_paths[identity]
            documents.append({"title": p.post.title, "category": p.category, "summary": p.summary,
                "post_id": p.post.post_id, "url": p.post.url,
                "path": path.resolve().relative_to(PROJECT_ROOT).as_posix(),
                "ocr_characters": len(p.post.ocr_text), "images": len(p.post.image_urls)})
        self.update(job_id, documents=documents)
        if not documents:
            self._complete_duplicates(job_id)
            return
        refresh_catalog(root)
        self.stage(job_id, 5)
        # Upsert the affected documents, preserving all other indexed posts.
        stats = build_index(kb_dir=root, refresh_paths=list(saved_paths.values()))
        current_stats = self.get(job_id)["stats"]
        self.update(job_id, stats={**current_stats, "saved": len(documents), "chunks_added": stats["chunks_added"]})
        self.stage(job_id, 6)
        try:
            build_image_index(kb_dir=root, incremental=True)
            graph = KnowledgeGraph()
            try:
                data = graph._export_from_files()
                temporary=GRAPH_JSON_PATH.with_suffix(".updating")
                temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                temporary.replace(GRAPH_JSON_PATH)
            finally:
                graph.close()
        except Exception as exc:
            self.warn(job_id, "文档及语义索引已保存，图片或图谱更新失败：" + self.clean(exc))
        status = "partial" if self.get(job_id)["warnings"] else "completed"
        self.log(job_id, f"已保存 {len(documents)} 篇文档，可在网页查看并搜索。")
        self.update(job_id, status=status)
