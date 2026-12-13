"""Web UI server — single-page app with API endpoints for all KB features

Usage:
    python webui/server.py
    # or: python webui/server.py --port 8080

Then open http://localhost:8080 in browser.
"""

import json
import errno
import os as _os
import sys
import threading
import time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote, quote

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_XHS_SEARCH_LOCK = threading.Lock()
sys.path.insert(0, str(PROJECT_ROOT))
_os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
from webui.pipeline_jobs import PipelineJobs
from webui.browser_worker import BrowserWorker
from webui.login_status import LoginStatus
from webui.kb_manager import KnowledgeBaseManager
from webui.kb_tools import compare_notes, export_notes
from webui.graph_data import GraphDataCache
from webui.qa_sources import resolve_source
from webui.image_sources import ImageSources
from webui.local_import import LocalImports, original_file
from webui.research_reports import ResearchReports
from webui.evidence_checks import EvidenceChecks
from webui.ai_studio import AIStudio
from webui.learning_cards import LearningCards
from webui.goal_planner import GoalPlanner
from webui.evaluation_center import EvaluationCenter
_GRAPH_DATA = GraphDataCache()
_KB_LOCK = threading.Lock()
_KB_MANAGER = KnowledgeBaseManager(PROJECT_ROOT, lock=_KB_LOCK)
_IMAGE_SOURCES = ImageSources(_KB_MANAGER)
_LOCAL_IMPORTS = LocalImports(_KB_MANAGER)
_RESEARCH = ResearchReports(_KB_MANAGER)
_CHECKS = EvidenceChecks(_KB_MANAGER, _RESEARCH)
_AI_STUDIO = AIStudio(_KB_MANAGER)
_LEARNING = LearningCards(_AI_STUDIO)
_GOALS = GoalPlanner(_AI_STUDIO,_LEARNING)
_EVALUATION = EvaluationCenter(_KB_MANAGER)
_XHS_BROWSER = BrowserWorker()
_LOGIN_STATUS = LoginStatus(_XHS_BROWSER, _XHS_SEARCH_LOCK)
_COLLECTION_JOBS = PipelineJobs(
    _XHS_SEARCH_LOCK, None if _os.getenv("ZC_WORKSPACE_ROOT") else PROJECT_ROOT / "output/webui_jobs.json",
    browser=_XHS_BROWSER, kb_lock=_KB_LOCK,
)
_FAVORITES = None


def retrieval_mode(method):
    from src.kb_agent.indexer import embedding_status
    status = embedding_status()['state']
    if method in ('semantic','rrf','graph','semantic+rerank','rrf+rerank') and status in ('loading','failed'):
        reason = '本地语义模型正在初始化' if status=='loading' else '本地语义模型初始化失败'
        return 'keyword', reason+'，本次先使用关键词检索；模型就绪后可再次检索。'
    return method, ''


class AppServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True


class APIHandler(SimpleHTTPRequestHandler):
    """Serves static files from project root + API endpoints."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(PROJECT_ROOT), **kwargs)

    def do_GET(self):
        parsed = urlparse(self.path)

        if any(part.startswith(".") for part in Path(unquote(parsed.path)).parts):
            self.send_error(404)
            return

        if unquote(parsed.path).lower().endswith('.ocr.json'):
            self.send_error(404)
            return

        # Archive downloads go through the validated local-only document endpoint.
        if unquote(parsed.path).replace("\\","/").startswith("/output/knowledge_base/sources/"):
            self.send_error(404)
            return

        if unquote(parsed.path).replace("\\","/").startswith("/output/research_reports/"):
            self.send_error(404)
            return
        normalized_static_path = "/" + "/".join(part for part in unquote(parsed.path).replace("\\","/").split("/") if part)
        if normalized_static_path == "/output/evidence_checks" or normalized_static_path.startswith("/output/evidence_checks/"):
            self.send_error(404)
            return
        if parsed.path.startswith("/api/"):
            self._handle_api_get(parsed)
        elif parsed.path == "/" or parsed.path == "":
            self.path = "/webui/index.html"
            super().do_GET()
        elif parsed.path == "/graph.html":
            self.path = "/webui/graph.html"
            super().do_GET()
        elif parsed.path == "/graph_viz.json":
            self._graph_data()
        elif parsed.path.startswith("/images/"):
            self.path = "/output/knowledge_base" + parsed.path
            super().do_GET()
        else:
            super().do_GET()

    def _graph_data(self):
        body, etag = _GRAPH_DATA.get(PROJECT_ROOT / "output/knowledge_base/graph_viz.json")
        not_modified = self.headers.get("If-None-Match") == etag
        self.send_response(304 if not_modified else 200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("ETag", etag)
        if not not_modified:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not not_modified:
            self.wfile.write(body)

    def do_POST(self):
        parsed = urlparse(self.path)

        if parsed.path.startswith("/api/"):
            query_params = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            try:
                content_len = int(self.headers.get("Content-Length", 0))
                if content_len < 0 or content_len > 29*1024*1024:
                    self.close_connection = True
                    self._json({"error":"上传请求过大，每批文件合计最多 20 MB。"},413)
                    return
                params = json.loads(self.rfile.read(content_len).decode("utf-8") if content_len else "{}")
            except (ValueError, UnicodeError):
                self._json({"error":"无效 JSON 请求，请重新选择文件。"},400)
                return
            if not isinstance(params, dict):
                self._json({"error": "请求内容必须是 JSON 对象"}, 400)
                return
            self._handle_api_post(parsed, {**query_params, **params})
        else:
            super().do_POST()

    def _handle_api_get(self, parsed):
        qs = parse_qs(parsed.query)
        path = parsed.path
        kb_read_lock = False
        if path in ("/api/search", "/api/search-images"):
            if not _KB_LOCK.acquire(blocking=False):
                self._json({"error": "知识库正在更新或采集入库，请稍后检索。"}, 409)
                return
            kb_read_lock = True

        try:
            if path == "/api/favorites" and _FAVORITES is not None:
                try:
                    result = _FAVORITES.get(qs.get("page", [1])[0])
                except ValueError:
                    self._json({"error": "收藏列表页码无效。"}, 400)
                    return
            elif path.startswith(('/api/goals/','/api/evaluation/')):
                self._growth(parsed);return
            elif path.startswith('/api/learning/'):
                self._learning(parsed);return
            elif path.startswith('/api/studio/'):
                self._studio_get(parsed);return
            elif path == '/api/runtime/status':
                from src.kb_agent.indexer import embedding_status
                result = {'embedding':embedding_status()}
            elif path == '/api/image-sources/job':
                if self.client_address[0] not in ('127.0.0.1','::1'):
                    self._json({'error':'请在本机网页查看图片来源。'},403)
                    return
                try:
                    result = _IMAGE_SOURCES.get(qs.get('id',[''])[0])
                except ValueError as exc:
                    self._json({'error':str(exc)},404)
                    return
            elif path in ("/api/evidence", "/api/evidence/export"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页查看核验记录。"},403)
                    return
                try:
                    if path.endswith("export"):
                        self._download(_CHECKS.export(qs.get("id",[""])[0],qs.get("format",["markdown"])[0]))
                        return
                    result = _CHECKS.get(qs.get("id",[None])[0])
                except ValueError as exc:
                    self._json({"error":str(exc)},400)
                    return
            elif path in ("/api/research", "/api/research/export"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页查看研究报告。"},403)
                    return
                try:
                    if path.endswith("export"):
                        self._download(_RESEARCH.export(qs.get("id",[""])[0],qs.get("format",["markdown"])[0],verification=_CHECKS.latest_report(qs.get("id",[""])[0])))
                        return
                    result = _RESEARCH.get(qs.get("id",[None])[0])
                except ValueError as exc:
                    self._json({"error":str(exc)},400)
                    return
            elif path == "/api/collection":
                result = _COLLECTION_JOBS.get(qs.get("id", [None])[0])
                if result is None and qs.get("id"):
                    self._json({"error": "任务不存在，服务器可能已经重启。"}, 404)
                    return
                result = result or {}
            elif path == "/api/tasks":
                result = _COLLECTION_JOBS.history(qs.get("query", [""])[0], qs.get("status", [""])[0], qs.get("page", [1])[0])
            elif path == "/api/kb":
                result = _KB_MANAGER.listing(qs.get("query", [""])[0], qs.get("category", [""])[0], qs.get("page", [1])[0], favorite=qs.get("favorite", ["all"])[0], tag=qs.get("tag", [""])[0])
            elif path == "/api/kb/document":
                result = _KB_MANAGER.document(qs.get("id", [""])[0])
            elif path == "/api/local-import":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页查看资料导入。"},403)
                    return
                try:
                    result = _LOCAL_IMPORTS.get(qs.get("id",[""])[0])
                except ValueError as exc:
                    self._json({"error":str(exc)},404)
                    return
            elif path == "/api/local-import/original":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页下载原始资料。"},403)
                    return
                try:
                    self._download(original_file(_KB_MANAGER,qs.get("id",[""])[0]))
                except ValueError as exc:
                    self._json({"error":str(exc)},404)
                except RuntimeError as exc:
                    self._json({"error":str(exc)},409)
                return
            elif path == "/api/login/status":
                result = _LOGIN_STATUS.get()
            elif path == "/api/login/qr":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在服务电脑上扫码登录。"},403)
                    return
                result = _LOGIN_STATUS.get(include_qr=True)
            elif path == "/api/search":
                result = self._search(qs)
            elif path == "/api/ask":
                result = self._ask(qs)
            elif path == "/api/search-images":
                result = self._search_images(qs)
            elif path == "/api/doc":
                result = self._doc(qs)
            else:
                self._json({"error": "Unknown endpoint"}, 404)
                return
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)
        finally:
            if kb_read_lock:
                _KB_LOCK.release()

    def _growth(self,parsed,params=None):
        actor=self.headers.get('X-Zhicui-Actor','')
        goals=parsed.path.startswith('/api/goals/')
        engine=_GOALS if goals else _EVALUATION
        action=parsed.path.rsplit('/',1)[-1]
        try:
            if params is None:
                qs=parse_qs(parsed.query)
                if action=='records':result=engine.get(actor,qs.get('id',[None])[0])
                elif action=='readiness' and not goals:result=engine.readiness(actor)
                elif action=='activity' and goals:result=engine.activity(actor)
                elif action=='export':
                    export=engine.export(actor,qs.get('id',[''])[0]) if goals else engine.export(actor,qs.get('id',[''])[0],qs.get('format',['json'])[0])
                    self._download(export);return
                else:self._json({'error':'接口不存在。'},404);return
            elif goals and action=='start':result=engine.start(actor,params)
            elif goals and action in ('check','adapt','delete'):result=engine.mutate(actor,action,params)
            elif not goals and action=='suite':result=engine.suite(actor,params)
            elif not goals and action=='run':result=engine.run(actor,params)
            elif not goals and action=='warmup':result=engine.warm(actor)
            elif not goals and action=='delete':result=engine.delete(actor,params)
            else:self._json({'error':'接口不存在。'},404);return
            self._json(result)
        except ValueError as exc:self._json({'error':str(exc)},400)
        except RuntimeError as exc:self._json({'error':str(exc)},409)
        except Exception:self._json({'error':'功能暂时不可用，请稍后重试。'},500)

    def _learning(self, parsed, params=None):
        actor=self.headers.get('X-Zhicui-Actor','')
        try:
            if params is None:
                qs=parse_qs(parsed.query)
                if parsed.path=='/api/learning/decks':
                    result=_LEARNING.get(actor,qs.get('id',[None])[0])
                elif parsed.path=='/api/learning/export':
                    self._download(_LEARNING.export(actor,qs.get('id',[''])[0]));return
                else:
                    self._json({'error':'接口不存在。'},404);return
            elif parsed.path=='/api/learning/generate':
                result=_LEARNING.generate(actor,params)
            elif parsed.path.rsplit('/',1)[-1] in ('confirm','review','edit','suspend','delete'):
                result=_LEARNING.mutate(actor,parsed.path.rsplit('/',1)[-1],params)
            else:
                self._json({'error':'接口不存在。'},404);return
            self._json(result)
        except ValueError as exc:
            self._json({'error':str(exc)},400)
        except RuntimeError as exc:
            self._json({'error':str(exc)},409)
        except Exception:
            self._json({'error':'学习记录暂时不可用，请稍后重试。'},500)

    def _studio_get(self, parsed):
        qs=parse_qs(parsed.query)
        path=parsed.path
        actor=self.headers.get('X-Zhicui-Actor','')
        try:
            _AI_STUDIO._path(actor,'interview')
            if path=='/api/studio/options':
                result=_AI_STUDIO.options()
            elif path=='/api/studio/materials':
                result=_KB_MANAGER.listing(qs.get('query',[''])[0],page=qs.get('page',[1])[0],page_size=20)
            elif path=='/api/studio/jobs':
                result=_AI_STUDIO.get(actor,qs.get('kind',['interview'])[0],qs.get('id',[None])[0])
            elif path=='/api/studio/image':
                self._download(_AI_STUDIO.image(actor,qs.get('id',[''])[0],qs.get('index',[1])[0]));return
            elif path=='/api/studio/export':
                self._download(_AI_STUDIO.export(actor,qs.get('kind',['interview'])[0],qs.get('id',[''])[0]));return
            else:
                self._json({'error':'接口不存在。'},404);return
            self._json(result)
        except ValueError as exc:
            self._json({'error':str(exc)},404)
        except RuntimeError as exc:
            self._json({'error':str(exc)},409)

    def _handle_api_post(self, parsed, params):
        path = parsed.path

        try:
            if path.startswith(('/api/goals/','/api/evaluation/')):
                self._growth(parsed,params);return
            elif path.startswith('/api/learning/'):
                self._learning(parsed,params);return
            elif path.startswith(('/api/interview/','/api/vision/','/api/studio/')):
                actor=self.headers.get('X-Zhicui-Actor','')
                try:
                    if path=='/api/interview/start':
                        result=_AI_STUDIO.interview_start(actor,params)
                    elif path=='/api/interview/answer':
                        result=_AI_STUDIO.interview_answer(actor,params.get('id'),params.get('version'),params.get('answer'),params.get('delivery'))
                    elif path in ('/api/interview/next','/api/interview/finish'):
                        result=_AI_STUDIO.interview_next(actor,params.get('id'),params.get('version'),path.endswith('/finish'))
                    elif path=='/api/vision/start':
                        result=_AI_STUDIO.vision_start(actor,params)
                    elif path=='/api/studio/delete':
                        result=_AI_STUDIO.delete(actor,params.get('kind'),params.get('id'))
                    else:
                        self._json({'error':'接口不存在。'},404);return
                except ValueError as exc:
                    self._json({'error':str(exc)},400);return
                except RuntimeError as exc:
                    self._json({'error':str(exc)},409);return
            elif path in ('/api/image-sources','/api/image-sources/locate'):
                if self.client_address[0] not in ('127.0.0.1','::1'):
                    self._json({'error':'请在本机网页定位图片原文。'},403)
                    return
                try:
                    if path.endswith('/locate'):
                        result = _IMAGE_SOURCES.start(params.get('document_id'),params.get('image_name'),params.get('excerpt',''),params.get('query',''))
                    else:
                        result = _IMAGE_SOURCES.gallery(params.get('document_id'),params.get('source'),params.get('image_name'))
                except ValueError as exc:
                    self._json({'error':str(exc)},400)
                    return
                except RuntimeError as exc:
                    self._json({'error':str(exc)},409)
                    return
            elif path in ("/api/evidence/context", "/api/evidence/start"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页核验证据。"},403)
                    return
                try:
                    result = (_CHECKS.context(params.get("context_id"),params.get("report_id")) if path.endswith("context")
                              else _CHECKS.start(params.get("context_id"),params.get("include_related",True)))
                except ValueError as exc:
                    self._json({"error":str(exc)},400)
                    return
                except RuntimeError as exc:
                    self._json({"error":str(exc)},409)
                    return
            elif path in ("/api/research/preview", "/api/research/generate"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页生成研究报告。"},403)
                    return
                try:
                    if path.endswith("preview"):
                        requested = params.get("method","rrf")
                        effective, notice = retrieval_mode(requested)
                        result = _RESEARCH.preview(params.get("topic"),effective)
                        result.update(requested_method=requested,method=effective,notice=notice)
                        if notice:result['message'] = notice+' '+result['message']
                    else:
                        result = _RESEARCH.start(params.get("topic"),params.get("documents"))
                except ValueError as exc:
                    self._json({"error":str(exc),"document_id":getattr(exc,"document_id",None)},400)
                    return
                except RuntimeError as exc:
                    self._json({"error":str(exc)},409)
                    return
            elif path == "/api/collection":
                result = _COLLECTION_JOBS.start(params.get("keyword", ""), params.get("count", 3))
            elif path == "/api/collection/confirm":
                result = _COLLECTION_JOBS.confirm(params.get("id"), params.get("selected_ids"))
            elif path == "/api/favorites/settings" and _FAVORITES is not None:
                result = _FAVORITES.set_enabled(params.get("enabled"))
            elif path == "/api/favorites/sync" and _FAVORITES is not None:
                result = _FAVORITES.sync_now()
            elif path == "/api/favorites/confirm" and _FAVORITES is not None:
                result = _FAVORITES.confirm(params.get("selected_ids"))
            elif path in ("/api/tasks/cancel", "/api/tasks/retry"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error": "请在本机网页管理采集任务。"}, 403)
                    return
                result = (_COLLECTION_JOBS.cancel(params.get("id")) if path.endswith("cancel")
                          else _COLLECTION_JOBS.retry(params.get("id"), params.get("mode", "retry")))
            elif path in ("/api/local-import/preview","/api/local-import/confirm","/api/local-import/discard"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页导入本地资料。"},403)
                    return
                try:
                    if path.endswith("preview"):
                        result = _LOCAL_IMPORTS.preview(params.get("files"))
                    elif path.endswith("confirm"):
                        result = _LOCAL_IMPORTS.confirm(params.get("id"),params.get("selections"))
                    else:
                        result = _LOCAL_IMPORTS.discard(params.get("id"))
                except ValueError as exc:
                    self._json({"error":str(exc)},400)
                    return
                except RuntimeError as exc:
                    self._json({"error":str(exc)},409)
                    return
            elif path == "/api/qa/source":
                try:
                    result = resolve_source(_KB_MANAGER, params.get("source"))
                except ValueError as exc:
                    self._json({"error":str(exc)},400)
                    return
                except RuntimeError as exc:
                    self._json({"error":str(exc)},409)
                    return
            elif path == "/api/kb/organize":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error":"请在本机网页管理收藏与标签。"},403)
                    return
                try:
                    result = _KB_MANAGER.organize(params.get("documents"), params.get("favorite"), params.get("tags"), params.get("tag_action", "keep"))
                except ValueError as exc:
                    self._json({"error":str(exc), "document_id":getattr(exc,"document_id",None)},400)
                    return
                except RuntimeError as exc:
                    self._json({"error":str(exc)},409)
                    return
            elif path in ("/api/kb/compare", "/api/kb/export"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error": "请在本机网页对比或导出笔记。"}, 403)
                    return
                try:
                    if path.endswith("compare"):
                        result = compare_notes(_KB_MANAGER, params.get("documents"))
                    else:
                        export = export_notes(_KB_MANAGER, params.get("documents"), params.get("format", "markdown"), params.get("include_images", True))
                        self._download(export)
                        return
                except ValueError as exc:
                    self._json({"error": str(exc), "document_id":getattr(exc, "document_id", None)}, 400)
                    return
                except RuntimeError as exc:
                    self._json({"error": str(exc)}, 409)
                    return
            elif path in ("/api/kb/create", "/api/kb/edit", "/api/kb/delete", "/api/kb/clear"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error": "请在本机网页管理知识库。"}, 403)
                    return
                if path == "/api/kb/create":
                    result = _KB_MANAGER.create(params.get('title'),params.get('category'),params.get('body'))
                elif path == "/api/kb/edit":
                    result = _KB_MANAGER.edit(params.get("id"), params.get("revision"), params.get("title"), params.get("category"), params.get("body"))
                elif path == "/api/kb/delete":
                    result = _KB_MANAGER.delete(params.get("documents"))
                else:
                    result = _KB_MANAGER.clear(params.get("confirmation"))
            elif path in ("/api/login/check", "/api/login/open", "/api/login/finish", "/api/login/qr-open", "/api/login/qr-refresh", "/api/login/poll", "/api/login/cancel"):
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error": "请在本机网页操作小红书登录。"}, 403)
                    return
                operation = {"/api/login/check": "check", "/api/login/open": "login_open", "/api/login/finish": "login_finish", "/api/login/qr-open": "login_qr_open", "/api/login/qr-refresh": "login_qr_refresh", "/api/login/poll": "login_poll", "/api/login/cancel": "login_cancel"}[path]
                result = _LOGIN_STATUS.start(operation)
            elif path == "/api/browser/release":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._json({"error": "仅允许本机登录脚本释放浏览器。"}, 403)
                    return
                if not _XHS_SEARCH_LOCK.acquire(blocking=False):
                    self._json({"error": "网页正在搜索或抓取小红书，请等任务结束后再运行登录脚本。"}, 409)
                    return
                try:
                    _XHS_BROWSER.close()
                    with _LOGIN_STATUS.lock:
                        _LOGIN_STATUS.value.update(state="unknown", checked_at=None, message="请完成登录后再检查登录状态。")
                    result = {"released": True}
                finally:
                    _XHS_SEARCH_LOCK.release()
            elif path == "/api/pipeline":
                result = self._pipeline(params)
            else:
                self._json({"error": "Unknown endpoint"}, 404)
                return
            self._json(result)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except RuntimeError as e:
            self._json({"error": str(e)}, 409)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API implementations ─────────────────────────────────

    def _search(self, qs):
        query = qs.get("query", [""])[0]
        top_k = int(qs.get("top_k", ["5"])[0])
        method = qs.get("method", ["semantic"])[0]
        from src.kb_agent.searcher import format_results
        started = time.perf_counter()
        results = self._run_search(query, top_k, method)
        return {
            "method": method,
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
            "results": [{
                "title": r.get("title", ""),
                "path": r.get("path", ""),
                "score": r.get("score", 0),
                "content": r.get("content", "")[:300],
                "category": r.get("category", ""),
                "url": r.get("url", ""),
                "method": r.get("method", ""),
            } for r in results],
            "notice": ("重排模型尚未就绪，本次已使用现有检索结果。" if "rerank" in method and results and not any("rerank" in r.get("method", "") for r in results) else ""),
            "markdown": format_results(results, query),
        }

    def _ask(self, qs):
        question = qs.get("question", [""])[0]
        top_k = int(qs.get("top_k", ["5"])[0])
        method = qs.get("method", ["semantic"])[0]
        from src.kb_agent.qa import answer_question
        effective, notice = retrieval_mode(method)
        result = answer_question(question, top_k=top_k, method=effective, rewrite=False, project_root=PROJECT_ROOT, knowledge_lock=_KB_LOCK)
        return {"question":question, "method":effective, "requested_method":method, "notice":notice, "answer":result["answer"],
            "trace":result.get("trace",{}), "sources":[{key:value for key,value in source.items() if key!="path"} for source in result["sources"]],
            "citations":result.get("citations",{}), "graph":result.get("graph"), "verification_context":_CHECKS.offer(question,result)}

    def _search_images(self, qs):
        query = qs.get("query", [""])[0]
        top_k = int(qs.get("top_k", ["5"])[0])
        from src.kb_agent.searcher import search_images
        results = search_images(query, top_k=top_k)
        return {
            "results": [{
                "image_path": r.get("image_path", ""),
                "kb_path": r.get("kb_path", ""),
                "score": r.get("score", 0),
                "post_title": r.get("post_title", ""),
                "category": r.get("category", ""),
                "content": r.get("content", "")[:200],
            } for r in results],
        }

    def _pipeline(self, params):
        keyword = str(params.get("keyword", "")).strip()
        count = max(1, min(int(params.get("count", 3)), 10))
        if not keyword:
            raise ValueError("请输入小红书搜索关键词。")
        from src.search.searcher import search, XHSLoginRequiredError, XHSRateLimitError
        if not _XHS_SEARCH_LOCK.acquire(blocking=False):
            raise RuntimeError("已有小红书搜索正在运行，请等待它结束后再试。")
        try:
            try:
                results = _XHS_BROWSER.search(keyword, count)
            except XHSLoginRequiredError as exc:
                raise RuntimeError("小红书需要登录，请运行 login_xhs.py，扫码成功后回到运行窗口按回车保存登录状态。") from exc
            except XHSRateLimitError as exc:
                raise RuntimeError("小红书要求安全验证或限制访问，请在登录浏览器中完成验证后再试。") from exc
            except Exception as exc:
                if any(word in str(exc).lower() for word in ("processsingleton", "profile in use", "user data directory is already in use")):
                    raise RuntimeError("登录浏览器仍占用登录资料，请回到 login_xhs 运行窗口按回车关闭后再试。") from exc
                raise
        finally:
            _XHS_SEARCH_LOCK.release()
        return {"keyword": keyword, "count": count, "results_found": len(results),
                "results": [{"title": r.title, "url": r.url} for r in results]}

    def _doc(self, qs):
        from urllib.parse import unquote
        path = unquote(qs.get("path", [""])[0])
        if not path:
            return {"error": "missing path"}
        # normalize path separators (frontend sends forward slashes)
        path = path.replace("/", "\\")
        p = PROJECT_ROOT / path
        if not p.exists():
            return {"error": f"file not found: {path}"}
        # safety: ensure resolved path is within project
        if not p.resolve().is_relative_to((PROJECT_ROOT/'output/knowledge_base/categories').resolve()) or p.suffix.lower()!='.md' or any(part.startswith(".") for part in Path(path).parts):
            return {"error": "path outside accessible documents"}
        text = p.read_text(encoding="utf-8")
        if text.startswith("---"):
            end = text.find("---", 3)
            if end > 0:
                text = text[end + 3:]
        # Extract only: 摘要, 正文, 关键信息 sections
        sections = []
        for keyword in ["## 摘要", "## 正文", "## 图片提取文字", "## 关键信息"]:
            idx = text.find(keyword)
            if idx >= 0:
                # extract from this heading to the next ## heading
                chunk = text[idx:]
                next_h2 = chunk.find("\n## ", len(keyword) + 1)
                if next_h2 > 0:
                    chunk = chunk[:next_h2]
                sections.append(chunk.strip())
        content = "\n\n".join(sections) if sections else text.strip()
        return {"content": content, "path": path}

    def _download(self, export):
        data = export["data"]
        extension = export["filename"].rsplit(".", 1)[-1]
        self.send_response(200)
        self.send_header("Content-Type", export["mime"])
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", "attachment; filename=knowledge-base."+extension+"; filename*=UTF-8''"+quote(export["filename"]))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for field in ("documents", "images", "missing_images"):
            self.send_header("X-Export-"+field.replace("_", "-"), str(export[field]))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def _run_search(query, top_k, method):
        from src.kb_agent.rag_engine import keyword_search, semantic_search, _rrf_fusion, hybrid_search
        from src.kb_agent.reranker import ReRanker

        if method == "keyword":
            return keyword_search(query, top_k=top_k)
        elif method == "semantic":
            return semantic_search(query, top_k=top_k)
        elif method == "rrf":
            kw = keyword_search(query, top_k=top_k)
            sem = semantic_search(query, top_k=top_k)
            return _rrf_fusion(kw, sem)[:top_k]
        elif method == "rrf+rerank":
            candidates = hybrid_search(query, top_k=max(top_k, 20), rerank=False)
            reranker = ReRanker()
            if candidates and reranker._load(local_files_only=True):
                return reranker.rerank(query, candidates, top_k=top_k)
            return candidates[:top_k]
        elif method == "semantic+rerank":
            candidates = semantic_search(query, top_k=max(top_k, 20))
            reranker = ReRanker()
            if candidates and reranker._load(local_files_only=True):
                return reranker.rerank(query, candidates, top_k=top_k)
            return candidates[:top_k]
        else:
            return semantic_search(query, top_k=top_k)

    # ── helpers ────────────────────────────────────────────

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if isinstance(getattr(self,'path',None),str) and urlparse(self.path).path.startswith('/api/login/'):
                self.send_header('Cache-Control','no-store')
            else:
                self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            # Refreshing closes in-flight polling requests; the background job continues.
            self.close_connection = True

    def log_message(self, format, *args):
        # suppress default logging noise
        pass


def main():
    from webui.collaboration import run_server
    port = int(sys.argv[2]) if len(sys.argv)>2 and sys.argv[1]=='--port' else 8080
    return run_server(PROJECT_ROOT,port)


def _legacy_main():
    _os.chdir(PROJECT_ROOT)
    port = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[1] == "--port" else 8080

    try:
        server = AppServer(("0.0.0.0", port), APIHandler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE and getattr(exc, "winerror", None) != 10048:
            raise
        print(f"\n端口 {port} 已被占用，网页服务可能已经在运行。")
        print(f"如果已启动本项目，请直接打开 http://localhost:{port}/ 。")
        print("如需在 PyCharm 中重新启动，请先停止之前的 server.py 实例，再点击运行。\n")
        return 1

    def warm_model():
        try:
            from src.kb_agent.indexer import _get_embedder
            _get_embedder()
        except Exception as exc:
            print("Embedding warmup failed:", type(exc).__name__)
    threading.Thread(target=warm_model, daemon=True, name="embedding-warmup").start()
    print(f"\n  Web UI: http://localhost:{port}\n")
    print("  Features:")
    print("    [主页]   Keyword search + pipeline trigger")
    print("    [问答]   RAG QA over knowledge base")
    print("    [图谱]   Knowledge graph visualization")
    print("    [搜图]   Text-to-image search\n")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        _XHS_BROWSER.close()
        server.shutdown()


if __name__ == "__main__":
    sys.exit(main())
