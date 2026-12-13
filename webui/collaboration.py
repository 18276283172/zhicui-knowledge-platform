"""Authenticated front door for all application data and workspace-scoped workers."""
import atexit
import errno
import http.client
import ipaddress
import signal
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from collections import defaultdict, deque
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from webui.accounts import Accounts, AccessError

COOKIE='zhicui_session'
READ_POSTS={'/api/kb/compare','/api/kb/export','/api/qa/source','/api/image-sources','/api/image-sources/locate','/api/research/preview','/api/evidence/context'}
BROWSER_POSTS={'/api/login/open','/api/login/check','/api/login/finish','/api/login/qr-open','/api/login/qr-refresh','/api/login/poll','/api/login/cancel','/api/browser/release'}
QR_POSTS={'/api/login/qr-open','/api/login/qr-refresh','/api/login/poll','/api/login/cancel'}


class CollaborationServer(ThreadingHTTPServer):
    allow_reuse_address=False
    daemon_threads=True


class WorkspaceWorkers:
    def __init__(self, root, accounts):
        self.root,self.accounts=root,accounts
        self.lock=threading.Lock()
        self.items={}
        self.closed=False
        atexit.register(self.close)

    def get(self, scope):
        with self.lock:
            if self.closed:
                raise AccessError('网页服务正在关闭。',503)
            old=self.items.get(scope['id'])
            if old and old['process'].poll() is None:
                return old
            # Workers are private and lazy. They do not warm/download models at startup.
            ready=self.accounts.root/('worker-'+scope['id']+'-'+secrets.token_hex(8)+'.json')
            secret=secrets.token_urlsafe(32)
            env=os.environ.copy()
            env.update(ZC_WORKSPACE_ROOT=scope['root'],ZC_WORKER_SECRET=secret,ZC_WORKER_READY=str(ready),
                       PYTHONUNBUFFERED='1',ZC_SHARED_MODEL_ROOT=os.environ.get('ZC_SHARED_MODEL_ROOT') or str(self.root/'output/models'),
                       HF_HOME=str(Path(scope['root'])/'output/cache/huggingface'),
                       TRANSFORMERS_CACHE=str(Path(scope['root'])/'output/cache/huggingface/transformers'),
                       HF_HUB_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1')
            env.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='4',MKL_NUM_THREADS='4')
            log=(self.accounts.root/('worker-'+scope['id']+'.log')).open('ab')
            try:
                process=subprocess.Popen([sys.executable,'-m','webui.workspace_worker'],cwd=self.root,env=env,
                    stdin=subprocess.PIPE,stdout=log,stderr=log,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
            finally:
                log.close()
            deadline=time.monotonic()+45
            while time.monotonic()<deadline and process.poll() is None:
                if ready.is_file():
                    port=json.loads(ready.read_text(encoding='utf-8'))['port']
                    ready.unlink(missing_ok=True)
                    item={'process':process,'port':port,'secret':secret}
                    self.items[scope['id']]=item
                    return item
                time.sleep(.05)
            process.terminate() if process.poll() is None else None
            ready.unlink(missing_ok=True)
            raise AccessError('工作区启动失败，请查看服务器日志后重试。',503)

    def restore_favorites(self):
        from webui.favorites_sync import sync_enabled
        from src.logger import get_logger
        for scope in self.accounts.personal_scopes():
            if self.closed:
                return
            if sync_enabled(scope['root']):
                try:
                    self.get(scope)
                except (AccessError, OSError) as exc:
                    get_logger(__name__).warning('Favorites worker could not resume: %s', type(exc).__name__)

    def close(self):
        with self.lock:
            self.closed=True
            items=list(self.items.values())
            self.items.clear()
        for item in items:
            if item['process'].poll() is None:
                item['process'].stdin.close()
                try:
                    item['process'].wait(timeout=10)
                except subprocess.TimeoutExpired:
                    item['process'].kill()


class LoginLimiter:
    def __init__(self):
        self.lock=threading.Lock()
        self.attempts=defaultdict(deque)

    def check(self, address):
        with self.lock:
            now=time.monotonic()
            attempts=self.attempts[address]
            while attempts and attempts[0]<now-300:
                attempts.popleft()
            if len(attempts)>=30:
                raise AccessError('登录或注册尝试过于频繁，请5分钟后再试。',429)
            attempts.append(now)
            if len(self.attempts)>10000:
                self.attempts={k:v for k,v in self.attempts.items() if v and v[-1]>now-300}
                self.attempts=defaultdict(deque,self.attempts)


def proxy_client_ip(peer, headers, trusted_proxies):
    """Trust only a single IP set by our configured reverse proxy, never arbitrary XFF."""
    if peer not in trusted_proxies:
        return peer
    forwarded=headers.get('X-Real-IP')
    if not forwarded:
        return peer
    try:
        return str(ipaddress.ip_address(forwarded.strip()))
    except ValueError:
        raise AccessError('反向代理客户端地址无效。',403) from None


def make_handler(root, accounts, workers, phone_auth=None, speech_service=None):
    from webui.community import Community
    from webui.phone_auth import PhoneAuth
    community=Community(accounts)
    from webui.friend_sharing import FriendSharing
    friends=FriendSharing(community)
    phones=phone_auth or PhoneAuth(accounts)
    limiter=LoginLimiter()
    from webui.speech_interview import SpeechInterview
    speech=speech_service or SpeechInterview(root)
    trusted_proxies={str(ipaddress.ip_address(value.strip())) for value in os.getenv('ZC_TRUSTED_PROXIES','').split(',') if value.strip()}
    assets=root/'webui'
    allowed={('/webui/'+p.relative_to(assets).as_posix()) for p in assets.rglob('*')
             if p.is_file() and p.suffix.lower() in ('.js','.css','.png','.jpg','.jpeg','.svg','.woff','.woff2','.ico') and '__pycache__' not in p.parts}
    allowed.update({'/webui/index.html','/webui/graph.html'})

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,directory=str(root),**kwargs)

        def end_headers(self):
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','SAMEORIGIN')
            self.send_header('Referrer-Policy','same-origin')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',"object-src 'none'; base-uri 'self'; frame-ancestors 'self'")
            super().end_headers()

        def _json(self,data,status=200,cookie=None):
            body=json.dumps(data,ensure_ascii=False).encode()
            try:
                self.send_response(status)
                self.send_header('Content-Type','application/json; charset=utf-8')
                self.send_header('Content-Length',str(len(body)))
                if cookie is not None:
                    secure='; Secure' if os.getenv('ZC_COOKIE_SECURE')=='1' else ''
                    self.send_header('Set-Cookie',f'{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={Accounts.SESSION_AGE if cookie else 0}'+secure)
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:
                self.close_connection=True

        def _auth(self):
            cookie=SimpleCookie()
            try:
                cookie.load(self.headers.get('Cookie',''))
            except Exception:
                raise AccessError('请重新登录。',401)
            auth=accounts.authenticate(cookie[COOKIE].value if COOKIE in cookie else '')
            requested=self.headers.get('X-Zhicui-Workspace')
            if requested and requested!=auth['workspace']:
                raise AccessError('工作区已切换或成员权限已变化，请刷新页面。',409)
            return auth

        def _client_ip(self):
            return proxy_client_ip(self.client_address[0],self.headers,trusted_proxies)

        def _local_browser_allowed(self):
            # A request through Nginx is remote even if its client claims a loopback IP.
            return self.client_address[0] in ('127.0.0.1','::1') and self.client_address[0] not in trusted_proxies

        def _origin(self):
            origin=self.headers.get('Origin')
            if self.headers.get('Sec-Fetch-Site')=='cross-site' or (origin and urlparse(origin).netloc.lower()!=self.headers.get('Host','').lower()):
                raise AccessError('不接受跨站操作请求。',403)
            if self.headers.get('X-Zhicui-Request')!='1' or self.headers.get_content_type()!='application/json':
                raise AccessError('请通过知萃网页提交操作。',403)

        def _body(self):
            try:
                size=int(self.headers.get('Content-Length','0'))
                if size<0 or size>29*1024*1024:
                    self.close_connection=True
                    raise AccessError('上传请求过大。',413)
                raw=self.rfile.read(size)
                data=json.loads(raw or b'{}')
                if not isinstance(data,dict):
                    raise ValueError()
                return data,raw
            except AccessError:
                raise
            except (ValueError,UnicodeError):
                raise AccessError('无效JSON请求。') from None

        def do_HEAD(self):
            # Never inherit directory listing or arbitrary project-file access.
            self.send_error(405)

        def do_GET(self):
            try:
                parsed=urlparse(self.path)
                path=parsed.path
                if path in ('/','/graph.html') or path in allowed:
                    self.path='/webui/index.html' if path=='/' else '/webui/graph.html' if path=='/graph.html' else path
                    return super().do_GET()
                if path=='/api/health':
                    return self._json({'status':'ok'})
                if path=='/api/auth/options':
                    return self._json(phones.options())
                auth=self._auth()
                if path.startswith('/api/_internal/'):
                    raise AccessError('接口不存在。',404)
                if path.startswith('/api/favorites') and auth['scope']['kind']!='personal':
                    raise AccessError('收藏同步仅用于个人知识库。',403)
                if path=='/api/login/qr' and auth['scope']['role']=='viewer':
                    raise AccessError('请使用有编辑权限的工作区扫码登录。',403)
                if path=='/api/auth/me':
                    return self._json(accounts.state(auth))
                if path=='/api/teams/members':
                    wid=parse_qs(parsed.query).get('workspace',[auth['workspace']])[0]
                    return self._json(accounts.members(auth,wid))
                if path=='/api/teams/activity':
                    return self._json(accounts.activity(auth))
                if path=='/api/interview/speech/options':
                    return self._json(speech.options())
                if path=='/api/interview/speech/jobs':
                    return self._json(speech.get(auth,parse_qs(parsed.query).get('id',[''])[0]))
                if path.startswith('/api/community/'):
                    return self._community_get(auth,parsed)
                if path.startswith('/output/knowledge_base/images/'):
                    self.path='/images/'+path.split('/output/knowledge_base/images/',1)[1]
                    path='/images/'
                if path.startswith('/api/') or path=='/graph_viz.json' or path.startswith('/images/'):
                    return self._proxy(auth,'GET')
                raise AccessError('文件不存在。',404)
            except AccessError as exc:
                self._json({'error':str(exc)},exc.status)
            except (ConnectionError,OSError):
                self.close_connection=True

        def do_POST(self):
            try:
                params,raw=self._body()
                self._origin()
                path=urlparse(self.path).path
                if path in ('/api/auth/sms/send','/api/auth/sms/login'):
                    limiter.check(self._client_ip())
                    if path.endswith('/send'):
                        return self._json(phones.send(params.get('phone'),self._client_ip()))
                    token=phones.verify(params.get('phone'),params.get('code'),params.get('challenge_id'))
                    return self._json(accounts.state(accounts.authenticate(token)),cookie=token)
                if path in ('/api/auth/login','/api/auth/register'):
                    limiter.check(self._client_ip())
                    token=(accounts.register(params.get('username'),params.get('password'),params.get('name')) if path.endswith('register')
                           else accounts.login(params.get('username'),params.get('password')))
                    return self._json(accounts.state(accounts.authenticate(token)),cookie=token)
                auth=self._auth()
                if not secrets.compare_digest(auth['csrf'].encode(),self.headers.get('X-CSRF-Token','').encode()):
                    raise AccessError('页面会话已变化，请刷新后再操作。',403)
                if path=='/api/auth/logout':
                    accounts.logout(auth)
                    return self._json({'message':'已退出登录。'},cookie='')
                if path=='/api/auth/phone/send':
                    limiter.check(self._client_ip())
                    return self._json(phones.send(params.get('phone'),self._client_ip(),'bind',auth,params.get('password','')))
                if path=='/api/auth/phone/bind':
                    limiter.check(self._client_ip())
                    token=phones.verify(params.get('phone'),params.get('code'),params.get('challenge_id'),'bind',auth)
                    return self._json(accounts.state(accounts.authenticate(token)),cookie=token)
                if path.startswith('/api/community/'):
                    return self._community_post(auth,path,params)
                if path=='/api/workspaces/switch':
                    return self._json(accounts.switch(auth,params.get('workspace')))
                if path=='/api/teams/create':
                    return self._json(accounts.create_team(auth,params.get('name')))
                if path=='/api/teams/invite':
                    return self._json(accounts.invite(auth,params.get('workspace'),params.get('role','editor'),params.get('target','')))
                if path=='/api/teams/accept':
                    return self._json(accounts.accept(auth,params.get('code')))
                if path in ('/api/teams/role','/api/teams/remove','/api/teams/leave','/api/teams/transfer'):
                    return self._json(accounts.manage_member(auth,params.get('workspace'),params.get('user_id'),path.rsplit('/',1)[1],params.get('role')))
                if path.startswith('/api/_internal/'):
                    raise AccessError('接口不存在。',404)
                if path=='/api/kb/share':
                    target=accounts.writable_team(auth,params.get('workspace'))
                    if target['id']==auth['workspace']:
                        raise AccessError('请选择其他团队作为分享目标。')
                    payload=self._rpc(auth['scope'],'/api/_internal/share-export',{'documents':params.get('documents'),'source_id':auth['workspace'],'source_name':auth['scope']['name']})
                    result=self._rpc(target,'/api/_internal/share-import',payload)
                    accounts.audit({**auth,'workspace':target['id']},'/api/kb/share',str(result.get('created',0)))
                    return self._json(result)
                if not path.startswith('/api/'):
                    raise AccessError('接口不存在。',404)
                if path.startswith('/api/favorites') and auth['scope']['kind']!='personal':
                    raise AccessError('收藏同步仅用于个人知识库。',403)
                if auth['scope']['role']=='viewer' and path not in READ_POSTS:
                    raise AccessError('你在该团队为只读成员，不能新增、编辑或删除资料。',403)
                if path in ('/api/interview/speech/start','/api/interview/speech/read'):
                    identity=speech.identity(params.get('id'))
                    if type(params.get('version')) is not int:
                        raise AccessError('请选择有效的面试轮次。')
                    interview=self._rpc(auth['scope'],'/api/studio/jobs?kind=interview&id='+identity,None,actor=auth['user_id'],method='GET')
                    if interview.get('version')!=params['version']:
                        raise AccessError('面试轮次已变化，请刷新后重新录制。',409)
                    if path.endswith('/read'):
                        audio=speech.read(auth,interview)
                        self.send_response(200);self.send_header('Content-Type','audio/wav');self.send_header('Content-Length',str(len(audio)));self.end_headers();self.wfile.write(audio)
                        return
                    return self._json(speech.start(auth,interview,params.get('audio')))
                if path=='/api/interview/speech/discard':
                    return self._json(speech.discard(auth,params.get('id')))
                if path=='/api/kb/clear' and auth['scope']['role']!='owner':
                    raise AccessError('只有管理员可以清空整个团队知识库。',403)
                if path in BROWSER_POSTS and path not in QR_POSTS and not self._local_browser_allowed():
                    raise AccessError('请在服务电脑上操作小红书登录浏览器。',403)
                return self._proxy(auth,'POST',raw)
            except AccessError as exc:
                self._json({'error':str(exc)},exc.status)
            except (ConnectionError,OSError):
                self.close_connection=True

        def _community_get(self,auth,parsed):
            qs=parse_qs(parsed.query)
            value=lambda key,default='':qs.get(key,[default])[0]
            path=parsed.path.rsplit('/',1)[1]
            if path=='subscriptions':
                result=community.subscriptions(auth,value('page',1))
            elif path=='notifications':
                result=community.notifications(auth,value('page',1),value('unread')=='1')
            elif path=='notification-count':
                result=community.notification_count(auth)
            elif path in ('people','friends'):
                result=friends.people(auth,value('q'),path=='friends',value('page',1))
            elif path=='friend-inbox':
                result=friends.inbox(auth,value('sent')=='1',value('page',1))
            elif path=='friend-count':
                result=friends.unread(auth)
            elif path=='friend-detail':
                result=friends.detail(auth,value('id'))
            elif path=='friend-image':
                body,mime=friends.image(auth,value('id'),value('name'))
                self.send_response(200)
                self.send_header('Content-Type',mime)
                self.send_header('Content-Length',str(len(body)))
                self.end_headers();self.wfile.write(body)
                return
            elif path=='feed':
                result=community.feed(auth,value('q'),value('kind','all'),value('page',1),value('sort','latest'),value('profile'),value('mine')=='1')
            elif path=='publication':
                result=community.detail(auth,value('id'))
            elif path=='profile':
                result=community.profile(auth,value('id','p'+auth['user_id']))
            elif path=='connections':
                result=community.connections(auth,value('id'),value('kind','followers'),value('page',1))
            elif path=='image':
                body,mime=community.image(value('id'),value('name'))
                self.send_response(200)
                self.send_header('Content-Type',mime)
                self.send_header('Content-Length',str(len(body)))
                self.end_headers();self.wfile.write(body)
                return
            else:
                raise AccessError('社区接口不存在。',404)
            self._json(result)

        def _community_post(self,auth,path,params):
            action=path.rsplit('/',1)[1]
            if action=='subscribe':
                result=community.subscribe(auth,params.get('id'),params.get('subscribed'))
            elif action=='notification-read':
                result=community.read_notifications(auth,params.get('id'),params.get('all',False))
            elif action=='release-update':
                community.validate_release(auth,params.get('id'),params.get('version'))
                if not isinstance(params.get('summary',''),str) or len(params.get('summary',''))>300:
                    raise AccessError('更新说明最多300个字符。')
                pack=self._rpc(auth['scope'],'/api/_internal/share-export',{'documents':params.get('documents'),'source_id':auth['workspace'],'source_name':auth['scope']['name']})
                result=community.update_release(auth,params.get('id'),params.get('version'),pack,params.get('summary',''))
            elif action=='friend-send':
                publication=params.get('publication')
                if 'publication' in params and not isinstance(publication,str):
                    raise AccessError('请选择要转发的公开知识库。')
                friends.validate_send(auth,params.get('recipient'),params.get('title',''),params.get('message',''),publication)
                pack=None if publication is not None else self._rpc(auth['scope'],'/api/_internal/share-export',{'documents':params.get('documents'),'source_id':auth['workspace'],'source_name':auth['scope']['name']})
                result=friends.send(auth,params.get('recipient'),params.get('title',''),params.get('message',''),publication,pack)
            elif action=='friend-read':
                result=friends.mark_read(auth,params.get('id'))
            elif action=='friend-revoke':
                result=friends.revoke(auth,params.get('id'))
            elif action=='friend-import':
                if auth['scope']['role']=='viewer':
                    raise AccessError('当前工作区只读，请切换到个人库或有编辑权限的团队。',403)
                pack=friends.import_payload(auth,params.get('id'))
                result=self._rpc(auth['scope'],'/api/_internal/share-import',pack)
                accounts.audit(auth,'friends/import',params['id'])
            elif action=='publish':
                community.publisher(auth)
                # Reject invalid metadata before starting a potentially cold worker.
                community._fields(params.get('title'),params.get('description',''),params.get('tags',[]))
                pack=self._rpc(auth['scope'],'/api/_internal/share-export',{'documents':params.get('documents'),'source_id':auth['workspace'],'source_name':auth['scope']['name']})
                result=community.publish(auth,pack,params.get('title'),params.get('description',''),params.get('tags',[]))
            elif action=='update':
                result=community.manage(auth,params.get('id'),params.get('title'),params.get('description',''),params.get('tags',[]))
            elif action=='visibility':
                if not isinstance(params.get('visible'),bool):
                    raise AccessError('请选择发布或撤回状态。')
                result=community.manage(auth,params.get('id'),visible=params['visible'])
            elif action=='like':
                result=community.react(auth,params.get('id'),liked=params.get('liked'))
            elif action=='share':
                result=community.react(auth,params.get('id'),share=True)
            elif action=='follow':
                result=community.follow(auth,params.get('profile'),params.get('following'))
            elif action=='edit-profile':
                result=community.edit_profile(auth,params.get('name'),params.get('bio',''))
            elif action=='import':
                if auth['scope']['role']=='viewer':
                    raise AccessError('当前工作区只读，请切换到个人库或有编辑权限的团队。',403)
                pack=community.import_payload(auth,params.get('id'))
                result=self._rpc(auth['scope'],'/api/_internal/share-import',pack)
                accounts.audit(auth,'community/import',params['id'])
            else:
                raise AccessError('社区接口不存在。',404)
            self._json(result)

        def _proxy(self,auth,method,body=None):
            worker=workers.get(auth['scope'])
            conn=http.client.HTTPConnection('127.0.0.1',worker['port'],timeout=180)
            sending=False
            headers={'X-Zhicui-Worker':worker['secret'],'X-Zhicui-Actor':auth['user_id'],'Content-Type':'application/json'}
            if self.headers.get('If-None-Match'):
                headers['If-None-Match']=self.headers['If-None-Match']
            try:
                conn.request(method,self.path,body=body,headers=headers)
                response=conn.getresponse()
                data=response.read()
                if response.status<300 and method=='POST' and urlparse(self.path).path in ('/api/kb/create','/api/kb/edit','/api/kb/delete','/api/kb/clear','/api/kb/organize','/api/local-import/confirm','/api/collection/confirm','/api/favorites/confirm'):
                    accounts.audit(auth,urlparse(self.path).path)
                sending=True
                self.send_response(response.status)
                for key,value in response.getheaders():
                    if key.lower() in ('content-type','content-disposition','etag') or key.lower().startswith('x-export-'):
                        self.send_header(key,value)
                self.send_header('Content-Length',str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (TimeoutError,ConnectionError,OSError,http.client.HTTPException) as exc:
                if sending:
                    self.close_connection=True
                    return
                raise AccessError('工作区暂时没有响应，请稍后重试。',503) from exc
            finally:
                conn.close()

        def _rpc(self,scope,path,body,actor=None,method='POST'):
            worker=workers.get(scope)
            conn=http.client.HTTPConnection('127.0.0.1',worker['port'],timeout=180)
            try:
                headers={'X-Zhicui-Worker':worker['secret'],'Content-Type':'application/json'}
                if actor:headers['X-Zhicui-Actor']=actor
                conn.request(method,path,None if method=='GET' else json.dumps(body,ensure_ascii=False).encode(),headers)
                response=conn.getresponse()
                result=json.loads(response.read())
                if response.status!=200:
                    raise AccessError(result.get('error','分享失败。'),response.status)
                return result
            except (TimeoutError,ConnectionError,OSError,http.client.HTTPException) as exc:
                raise AccessError('面试工作区暂时没有响应，请稍后重试。' if method=='GET' else '分享暂时没有完成，请稍后查看目标知识库。',503) from exc
            finally:
                conn.close()

        def log_message(self,*args):
            pass

    return Handler


def run_server(root,port=8080):
    root=Path(root).resolve()
    accounts=Accounts(root)
    workers=WorkspaceWorkers(root,accounts)
    try:
        app=CollaborationServer((os.getenv('ZC_BIND_HOST','0.0.0.0'),port),make_handler(root,accounts,workers))
    except OSError as exc:
        if exc.errno!=errno.EADDRINUSE and getattr(exc,'winerror',None)!=10048:
            raise
        print(f'端口{port}已被占用。请在PyCharm停止旧的server.py实例，再启动新版。网页地址：http://localhost:{port}/')
        return 1
    app.daemon_threads=True
    threading.Thread(target=workers.restore_favorites, daemon=True, name='restore-favorites').start()
    print(f'知萃团队版：http://localhost:{port}/\n首个注册账号继承原有本地知识库。')
    previous_sigterm=None
    if threading.current_thread() is threading.main_thread():
        def terminate(signum,frame):
            raise KeyboardInterrupt
        previous_sigterm=signal.signal(signal.SIGTERM,terminate)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.server_close()
        workers.close()
        if previous_sigterm is not None:
            signal.signal(signal.SIGTERM,previous_sigterm)
    return 0
