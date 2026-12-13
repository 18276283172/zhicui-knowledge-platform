import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from tests.test_collaboration import Client, NoWorkers
from tests.test_ai_studio import studio, png, vision, done, A, B
from webui.accounts import Accounts
from webui.collaboration import make_handler


def test_gateway_overwrites_forged_actor_and_blocks_readonly_studio_writes(tmp_path):
    seen=[]
    class Worker(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length','0')))
            seen.append(self.headers.get('X-Zhicui-Actor'))
            raw=json.dumps({'actor':seen[-1]}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    private=ThreadingHTTPServer(('127.0.0.1',0),Worker)
    threading.Thread(target=private.serve_forever,daemon=True).start()
    class Workers:
        def get(self,scope):return {'port':private.server_port,'secret':'test-worker-secret'}
    accounts=Accounts(tmp_path)
    app=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,Workers()))
    threading.Thread(target=app.serve_forever,daemon=True).start()
    try:
        base='http://127.0.0.1:'+str(app.server_port)
        owner,viewer=Client(base),Client(base);owner.register('owner');viewer.register('viewer')
        status,data=owner.request('/api/interview/start',{'actor':viewer.state['user']['id']},{'X-Zhicui-Actor':viewer.state['user']['id']})
        assert status==200 and data['actor']==owner.state['user']['id']
        assert Client(base).request('/api/studio/jobs')[0]==401
        assert owner.request('/api/interview/start',{}, {'X-CSRF-Token':'bad'})[0]==403
        _,team=owner.request('/api/teams/create',{'name':'研究组'});wid=team['workspace']['id']
        _,invite=owner.request('/api/teams/invite',{'workspace':wid,'role':'viewer'})
        assert viewer.request('/api/teams/accept',{'code':invite['code']})[0]==200
        assert viewer.request('/api/workspaces/switch',{'workspace':wid})[0]==200
        viewer.state['workspace']['id']=wid
        for path in ('/api/interview/start','/api/interview/answer','/api/interview/next','/api/interview/finish','/api/vision/start','/api/studio/delete'):
            assert viewer.request(path,{})[0]==403
        assert len(seen)==1
    finally:
        app.shutdown();app.server_close();private.shutdown();private.server_close()


def test_worker_apis_return_images_exports_and_hide_another_users_records(studio):
    from webui import server
    studio.complete.return_value=vision()
    job=done(studio,studio.vision_start(A,{'question':'线程池图片','files':[png()]}))
    with patch.object(server,'_AI_STUDIO',studio):
        app=ThreadingHTTPServer(('127.0.0.1',0),server.APIHandler)
        threading.Thread(target=app.serve_forever,daemon=True).start()
        try:
            c=Client('http://127.0.0.1:'+str(app.server_port))
            headers={'X-Zhicui-Actor':A}
            assert c.request('/api/studio/jobs?kind=vision&id='+job['id'],extra=headers)[0]==200
            status,raw=c.request('/api/studio/image?id='+job['id']+'&index=1',extra=headers)
            assert status==200 and raw.startswith(b'\xff\xd8')
            status,raw=c.request('/api/studio/export?kind=vision&id='+job['id'],extra=headers)
            assert status==200 and '图片观察' in raw.decode()
            for path in ('/api/studio/jobs?kind=vision&id='+job['id'],'/api/studio/image?id='+job['id'],'/api/studio/export?kind=vision&id='+job['id']):
                assert c.request(path,extra={'X-Zhicui-Actor':B})[0]==404
            assert c.request('/api/studio/jobs?kind=vision',extra={'X-Zhicui-Actor':B})[1]['items']==[]
        finally:app.shutdown();app.server_close()
