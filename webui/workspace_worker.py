"""A private loopback worker isolates legacy global caches and background jobs per KB."""
import hmac
import json
import os
import sys
import threading
from pathlib import Path
from urllib.parse import unquote, urlparse

CODE_ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(CODE_ROOT))


def main():
    root=Path(os.environ['ZC_WORKSPACE_ROOT']).resolve()
    root.mkdir(parents=True,exist_ok=True)
    os.chdir(root)
    # Initialize native ML DLLs on the main thread before Chroma/browser threads.
    # On Windows, lazy scipy imports inside a request thread can deadlock.
    # This imports code only: weights remain lazy and local; no model downloads.
    if os.name=='nt':
        import sentence_transformers
    from src.config import get_config
    config=get_config()
    config.project_root=root
    config.config_dir=CODE_ROOT/'config'
    from webui import server, pipeline_jobs
    from src.kb_agent import searcher
    from src.search import searcher as xhs_search
    from src.scrape import scraper
    from webui.browser_worker import BrowserWorker
    from webui.login_status import LoginStatus
    from webui.favorites_sync import FavoritesInbox
    from src.search.browser_profile import BrowserProfileLease
    server.PROJECT_ROOT=pipeline_jobs.PROJECT_ROOT=searcher.PROJECT_ROOT=root
    profile=Path.home()/'.xhs_browser_profile' if root==CODE_ROOT else root/'output/browser_profile'
    xhs_search.USER_DATA_DIR=scraper.USER_DATA_DIR=profile
    server._KB_MANAGER=server.KnowledgeBaseManager(root,lock=server._KB_LOCK)
    server._IMAGE_SOURCES=server.ImageSources(server._KB_MANAGER)
    server._LOCAL_IMPORTS=server.LocalImports(server._KB_MANAGER)
    server._RESEARCH=server.ResearchReports(server._KB_MANAGER)
    server._CHECKS=server.EvidenceChecks(server._KB_MANAGER,server._RESEARCH)
    server._AI_STUDIO=server.AIStudio(server._KB_MANAGER)
    server._LEARNING=server.LearningCards(server._AI_STUDIO)
    server._GOALS=server.GoalPlanner(server._AI_STUDIO,server._LEARNING)
    server._EVALUATION=server.EvaluationCenter(server._KB_MANAGER)
    browser=BrowserWorker()
    browser.profile_lease=BrowserProfileLease(root/'output/xhs_browser.lock',owner='web')
    server._XHS_BROWSER=browser
    server._LOGIN_STATUS=LoginStatus(browser,server._XHS_SEARCH_LOCK)
    server._COLLECTION_JOBS=server.PipelineJobs(server._XHS_SEARCH_LOCK,root/'output/webui_jobs.json',browser=browser,kb_lock=server._KB_LOCK)
    favorites=FavoritesInbox(root,browser,server._COLLECTION_JOBS)
    server._FAVORITES=favorites
    # Reuse the host's model files without sharing any user's vectors or documents.
    # The configured cache directory is code-only; worker vectors remain under its own cwd.
    secret=os.environ['ZC_WORKER_SECRET']

    class PrivateHandler(server.APIHandler):
        def permitted(self):
            if not hmac.compare_digest(self.headers.get('X-Zhicui-Worker','').encode(),secret.encode()):
                self._json({'error':'内部服务不接受直接访问。'},403)
                return False
            return True

        def do_GET(self):
            if not self.permitted():
                return
            path=unquote(urlparse(self.path).path).replace('\\','/')
            if path.startswith('/images/'):
                images=root/'output/knowledge_base/images'
                target=(images/path[len('/images/'):]).resolve()
                if not target.is_relative_to(images.resolve()) or target.suffix.lower() not in {'.png','.jpg','.jpeg','.gif','.webp','.bmp','.tif','.tiff'}:
                    self._json({'error':'无效图片路径。'},404)
                    return
            elif not path.startswith('/api/') and path!='/graph_viz.json':
                self._json({'error':'未开放的内部路径。'},404)
                return
            super().do_GET()

        def do_POST(self):
            if not self.permitted():
                return
            if urlparse(self.path).path.startswith('/api/_internal/share-'):
                from webui.team_sharing import prepare,receive
                try:
                    size=int(self.headers.get('Content-Length','0'))
                    if not 0<size<=29*1024*1024:
                        raise ValueError('分享内容过大。')
                    data=json.loads(self.rfile.read(size))
                    result=(prepare(server._KB_MANAGER,data.get('documents'),data.get('source_id'),data.get('source_name'))
                            if self.path=='/api/_internal/share-export' else receive(server._KB_MANAGER,data))
                    self._json(result)
                except (ValueError,RuntimeError) as exc:
                    self._json({'error':str(exc)},409)
                return
            super().do_POST()

    app=server.AppServer(('127.0.0.1',0),PrivateHandler)
    def parent_lifetime():
        # The gateway owns this pipe. EOF also fires when PyCharm stops the gateway.
        sys.stdin.buffer.read()
        app.shutdown()
    threading.Thread(target=parent_lifetime,daemon=True,name='gateway-lifetime').start()
    ready=Path(os.environ['ZC_WORKER_READY'])
    temporary=ready.with_suffix('.tmp')
    temporary.write_text(json.dumps({'port':app.server_port}),encoding='utf-8')
    temporary.replace(ready)
    favorites.resume()
    try:
        app.serve_forever()
    finally:
        favorites.close()
        browser.close()
        app.server_close()


if __name__=='__main__':
    main()
