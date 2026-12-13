import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from unittest.mock import patch

import pytest
from webui.accounts import Accounts, AccessError
from webui.collaboration import make_handler
from webui.kb_manager import KnowledgeBaseManager


@pytest.fixture
def accounts(tmp_path):
    return Accounts(tmp_path)


def new_user(accounts, name):
    return accounts.authenticate(accounts.register(name,'test-password-123',name))


def team_pair(accounts):
    owner=new_user(accounts,'owner')
    editor=new_user(accounts,'editor')
    wid=accounts.create_team(owner,'共享研究组')['workspace']['id']
    code=accounts.invite(owner,wid,'editor','editor')['code']
    accounts.accept(editor,code)
    return owner,editor,wid


def test_passwords_and_sessions_are_not_plaintext(accounts):
    token=accounts.register('alice','a-long-password','甲')
    auth=accounts.authenticate(token)
    with accounts.db() as db:
        assert db.execute('SELECT password FROM users').fetchone()[0]!='a-long-password'
        assert db.execute('SELECT token FROM sessions').fetchone()[0]!=token
    assert accounts.state(auth)['user']['username']=='alice'
    with pytest.raises(AccessError):
        accounts.login('alice','wrong-password')
    second=accounts.login('ALICE','a-long-password')
    accounts.logout(auth)
    with pytest.raises(AccessError):
        accounts.authenticate(token)
    assert accounts.authenticate(second)['user_id']==auth['user_id']


def test_only_first_account_claims_legacy_data(accounts):
    a,b=new_user(accounts,'alice'),new_user(accounts,'bobby')
    assert a['scope']['root']==str(accounts.project_root)
    assert b['scope']['root']!=str(accounts.project_root)
    assert 'root' not in accounts.state(a)['workspace']
    with pytest.raises(AccessError):
        accounts.switch(b,'p'+a['user_id'])


def test_invites_are_targeted_expiring_and_single_use(accounts):
    owner,editor,wid=team_pair(accounts)
    outsider=new_user(accounts,'outsider')
    code=accounts.invite(owner,wid,'viewer','outsider')['code']
    with pytest.raises(AccessError,match='指定账号'):
        accounts.accept(editor,code)
    assert accounts.accept(outsider,code)['workspace']['role']=='viewer'
    with pytest.raises(AccessError,match='已使用'):
        accounts.accept(new_user(accounts,'another'),code)
    with pytest.raises(AccessError):
        accounts.invite(outsider,wid,'editor')
    expired=accounts.invite(owner,wid,'viewer')['code']
    with accounts.db() as db:
        db.execute('UPDATE invites SET expires=0')
    with pytest.raises(AccessError,match='过期'):
        accounts.accept(new_user(accounts,'third'),expired)


def test_membership_removal_role_change_and_ownership_transfer(accounts):
    owner,editor,wid=team_pair(accounts)
    accounts.switch(editor,wid)
    assert accounts.authenticate(accounts.login('editor','test-password-123'))['scope']['kind']=='personal'
    with pytest.raises(AccessError):
        accounts.manage_member(editor,wid,owner['user_id'],'remove')
    accounts.manage_member(owner,wid,editor['user_id'],'role','viewer')
    assert accounts.members(editor,wid)['members'][1]['role']=='viewer'
    with pytest.raises(AccessError):
        accounts.manage_member(owner,wid,owner['user_id'],'leave')
    accounts.manage_member(owner,wid,editor['user_id'],'transfer')
    accounts.manage_member(editor,wid,owner['user_id'],'remove')
    with pytest.raises(AccessError):
        accounts.members(owner,wid)
    with pytest.raises(AccessError):
        accounts.manage_member(editor,wid,editor['user_id'],'remove')


def test_revoked_inviter_cannot_grant_access(accounts):
    owner,editor,wid=team_pair(accounts)
    code=accounts.invite(editor,wid,'editor')['code']
    accounts.manage_member(owner,wid,editor['user_id'],'role','viewer')
    with pytest.raises(AccessError,match='失去邀请权限'):
        accounts.accept(new_user(accounts,'newcomer'),code)


def test_invitation_race_admits_exactly_one_user(accounts):
    owner=new_user(accounts,'owner')
    a,b=new_user(accounts,'alice'),new_user(accounts,'bobby')
    wid=accounts.create_team(owner,'研究组')['workspace']['id']
    code=accounts.invite(owner,wid,'editor')['code']
    def accept(auth):
        try:
            accounts.accept(auth,code)
            return True
        except AccessError:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(accept,[a,b]))==1


def test_expired_session_is_rejected(accounts):
    token=accounts.register('alice','password123','甲')
    with accounts.db() as db:
        db.execute('UPDATE sessions SET expires=0')
    with pytest.raises(AccessError):
        accounts.authenticate(token)


class NoWorkers:
    def get(self,scope):
        raise AssertionError('Unauthorized requests must never reach a worker')


@pytest.fixture
def gateway(tmp_path):
    (tmp_path/'webui').mkdir()
    (tmp_path/'webui/index.html').write_text('<h1>test</h1>')
    (tmp_path/'secret.py').write_text('secret')
    accounts=Accounts(tmp_path)
    server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,NoWorkers()))
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    yield 'http://127.0.0.1:'+str(server.server_port),accounts
    server.shutdown();server.server_close()


class Client:
    def __init__(self,base):
        self.base=base
        self.opener=build_opener(HTTPCookieProcessor(CookieJar()))
        self.state=None

    def request(self,path,body=None,extra=None):
        headers={'Content-Type':'application/json','X-Zhicui-Request':'1'}
        if self.state:
            headers.update({'X-CSRF-Token':self.state['csrf'],'X-Zhicui-Workspace':self.state['workspace']['id']})
        headers.update(extra or {})
        req=Request(self.base+path,data=None if body is None else json.dumps(body).encode(),headers=headers)
        try:
            with self.opener.open(req,timeout=60) as response:
                data=response.read()
                return response.status,json.loads(data) if response.headers.get_content_type()=='application/json' else data
        except HTTPError as exc:
            return exc.code,json.loads(exc.read())

    def register(self,name):
        status,self.state=self.request('/api/auth/register',{'username':name,'password':'password123','name':name})
        assert status==200


def test_http_requires_auth_csrf_and_same_origin(gateway):
    base,accounts=gateway
    c=Client(base)
    for path in ('/api/kb','/api/search?query=secret','/graph_viz.json','/images/a.png','/secret.py','/output/collaboration/accounts.sqlite3'):
        assert c.request(path)[0]==401
    c.register('alice')
    assert c.request('/secret.py')[0]==404
    assert c.request('/api/teams/create',{'name':'组'},{'X-CSRF-Token':'bad'})[0]==403
    assert c.request('/api/teams/create',{'name':'组'},{'Origin':'https://other.example'})[0]==403
    assert c.request('/api/teams/create',{'name':'组'},{'Content-Type':'text/plain'})[0]==403
    assert c.request('/api/auth/logout',{})[0]==200
    assert c.request('/api/kb')[0]==401


def test_http_viewer_cannot_mutate_and_removed_member_loses_access(gateway):
    base,accounts=gateway
    a,b=Client(base),Client(base)
    a.register('owner');b.register('viewer')
    _,team=a.request('/api/teams/create',{'name':'组'})
    wid=team['workspace']['id']
    _,inv=a.request('/api/teams/invite',{'workspace':wid,'role':'viewer','target':'viewer'})
    assert b.request('/api/teams/accept',{'code':inv['code']})[0]==200
    assert b.request('/api/workspaces/switch',{'workspace':wid})[0]==200
    b.state['workspace']['id']=wid
    for path in ('/api/kb/create','/api/kb/edit','/api/kb/delete','/api/kb/clear','/api/collection','/api/research/generate','/api/local-import/confirm'):
        assert b.request(path,{})[0]==403
    assert a.request('/api/teams/remove',{'workspace':wid,'user_id':b.state['user']['id']})[0]==200
    assert b.request('/api/kb')[0]==409
    b.state=None
    _,state=b.request('/api/auth/me')
    assert state['workspace']['kind']=='personal'


def test_manual_create_updates_search_vectors_graph_and_rolls_back(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda text:[1.,2.,3.])
    result=manager.create('共享笔记','团队分类','## 正文\n共同研究团队知识库。')
    doc=result['document']
    assert manager.listing()['stats']['documents']==1
    assert manager._client().get_collection('xhs_knowledge').count()>0
    assert (manager.root/'graph_viz.json').is_file()
    from src.kb_agent import rag_engine
    with patch.object(rag_engine,'KB_DIR',manager.root):
        assert rag_engine.keyword_search('共同研究')[0]['title']=='共享笔记'
    with patch.object(manager,'embed',side_effect=RuntimeError('test failure')):
        with pytest.raises(RuntimeError,match='已恢复'):
            manager.create('失败笔记','分类','不应残留。')
    assert manager.listing()['stats']['documents']==1
    manager.edit(doc['id'],doc['revision'],'更新标题','团队分类','## 正文\n更新正文。')
    with pytest.raises(RuntimeError,match='已经被修改'):
        manager.edit(doc['id'],doc['revision'],'过期修改','团队分类','不应覆盖。')


def test_share_copies_selected_images_and_deduplicates_without_changing_source(tmp_path):
    from webui.team_sharing import prepare,receive
    source=KnowledgeBaseManager(tmp_path/'source',embed=lambda text:[1.,2.,3.])
    target=KnowledgeBaseManager(tmp_path/'target',embed=lambda text:[1.,2.,3.])
    (source.root/'images').mkdir(parents=True)
    (source.root/'images/pic.png').write_bytes(b'fixture-image-bytes')
    doc=source.create('测试图文','测试分类','## 正文\n分享笔记。\n![图](../../images/pic.png)')['document']
    pack=prepare(source,[doc],'personal-scope','个人知识库')
    assert 'markdown' not in pack['documents'][0]
    assert receive(target,pack)['created']==1
    assert receive(target,pack)['skipped']==1
    shared=target.listing()['items'][0]
    assert shared['source_type']=='shared'
    from src.kb_agent import rag_engine
    with patch.object(rag_engine,'KB_DIR',target.root):
        assert rag_engine.keyword_search('分享笔记')[0]['title']=='测试图文'
    assert list((target.root/'images').glob('shared_*.png'))
    assert source.document(doc['id'])['revision']==doc['revision']
    target.edit(shared['id'],shared['revision'],'团队改名','测试分类','只更新团队副本。')
    assert source.document(doc['id'])['title']=='测试图文'


def test_share_checks_selected_revision_and_rolls_back_on_index_failure(tmp_path):
    from webui.team_sharing import prepare,receive
    source=KnowledgeBaseManager(tmp_path/'source',embed=lambda text:[1.,2.,3.])
    target=KnowledgeBaseManager(tmp_path/'target',embed=lambda text:[1.,2.,3.])
    doc=source.create('标题','分类','正文内容')['document']
    with pytest.raises(ValueError,match='已被修改'):
        prepare(source,[{**doc,'revision':'stale'}],'scope','来源')
    pack=prepare(source,[doc],'scope','来源')
    with patch.object(target,'embed',side_effect=RuntimeError('test failure')):
        with pytest.raises(RuntimeError,match='已恢复'):
            receive(target,pack)
    assert target.listing()['total']==0


@pytest.mark.parametrize('value',['../private','汉字','a','A'*33])
def test_invalid_account_names(accounts,value):
    with pytest.raises(AccessError):
        accounts.register(value,'password123','用户')


def test_legacy_login_script_explains_workspace_login(monkeypatch):
    import os
    cwd=os.getcwd()
    try:
        import login_xhs
        with patch.object(login_xhs,'urlopen',side_effect=HTTPError('http://localhost',403,'Forbidden',{},None)):
            with pytest.raises(RuntimeError,match='当前工作区'):
                login_xhs.release_web_browser()
    finally:
        os.chdir(cwd)
