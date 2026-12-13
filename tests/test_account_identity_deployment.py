import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from webui.accounts import Accounts, AccessError
from webui.collaboration import make_handler, proxy_client_ip
from tests.test_collaboration import Client, NoWorkers, new_user
from tests.test_phone_auth import phones, login as phone_login


def test_first_and_later_accounts_are_ordinary_and_cannot_manage_each_other(tmp_path):
    accounts=Accounts(tmp_path)
    first=new_user(accounts,'first')
    later=new_user(accounts,'later')
    team=accounts.create_team(first,'我的团队')['workspace']['id']
    for auth in (first,later):
        user=accounts.state(auth)['user']
        assert user['role']=='user' and user['is_admin'] is False
        assert accounts.state(auth)['workspace']['role']=='owner'
    for wid in ('p'+first['user_id'],team):
        with pytest.raises(AccessError):
            accounts.switch(later,wid)
    with pytest.raises(AccessError):
        accounts.manage_member(later,team,first['user_id'],'remove')
    token=accounts.login('first','test-password-123')
    accounts.switch(accounts.authenticate(token),team)
    state=accounts.state(accounts.authenticate(token))
    assert state['user']['is_admin'] is False
    assert state['workspace']['kind']=='team' and state['workspace']['role']=='owner'


def test_new_and_returning_phone_accounts_are_ordinary(phones):
    service,accounts,_,clock=phones
    first=phone_login(service)
    assert accounts.state(first)['user']['role']=='user'
    assert accounts.state(first)['user']['is_admin'] is False
    clock.return_value+=61
    again=phone_login(service)
    assert first['user_id']==again['user_id']
    assert accounts.state(again)['user']['is_admin'] is False


def test_release_excludes_private_files_and_keeps_deploy_templates(tmp_path):
    from deploy.build_release import build
    from zipfile import ZipFile
    for name in ('webui/index.html','deploy/production.env.example','deploy/zhicui.service','.env.example','requirements.txt','.env','output/collaboration/accounts.sqlite3','.venv/lib/secret.py','webui/.env','webui/__pycache__/private.pyc'):
        path=tmp_path/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('fixture')
    build(tmp_path,tmp_path/'release.zip')
    with ZipFile(tmp_path/'release.zip') as archive:
        names=set(archive.namelist())
    assert names=={'webui/index.html','deploy/production.env.example','deploy/zhicui.service','.env.example','requirements.txt','release-manifest.json'}


def test_http_registration_cannot_request_admin_and_personal_crud_is_retained(tmp_path):
    accounts=Accounts(tmp_path)
    handler=make_handler(tmp_path,accounts,NoWorkers())
    seen=[]
    def proxy(self,auth,method,body=None):
        seen.append((auth['scope']['id'],self.path))
        self._json({'ok':True})
    with patch.object(handler,'_proxy',proxy):
        server=ThreadingHTTPServer(('127.0.0.1',0),handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            client=Client('http://127.0.0.1:'+str(server.server_port))
            code,state=client.request('/api/auth/register',{'username':'ordinary','password':'password123','role':'admin','is_admin':True,'name':'普通用户'})
            assert code==200
            client.state=state
            assert state['user']['role']=='user' and state['user']['is_admin'] is False
            for operation in ('create','edit','delete','clear'):
                assert client.request('/api/kb/'+operation,{})[0]==200
            assert len(seen)==4
        finally:
            server.shutdown();server.server_close()


def test_real_ip_is_only_trusted_from_explicit_proxy():
    assert proxy_client_ip('203.0.113.10',{'X-Real-IP':'127.0.0.1'},{'127.0.0.1'})=='203.0.113.10'
    assert proxy_client_ip('127.0.0.1',{'X-Real-IP':'198.51.100.20','X-Forwarded-For':'127.0.0.1'},{'127.0.0.1'})=='198.51.100.20'
    assert proxy_client_ip('::1',{},set())=='::1'
    for value in ('198.51.100.1,127.0.0.1','evil.example',''):
        if value:
            with pytest.raises(AccessError):proxy_client_ip('127.0.0.1',{'X-Real-IP':value},{'127.0.0.1'})


def test_proxy_cannot_open_server_desktop_browser_even_with_loopback_header(tmp_path,monkeypatch):
    monkeypatch.setenv('ZC_TRUSTED_PROXIES','127.0.0.1')
    accounts=Accounts(tmp_path)
    handler=make_handler(tmp_path,accounts,NoWorkers())
    server=ThreadingHTTPServer(('127.0.0.1',0),handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        client=Client('http://127.0.0.1:'+str(server.server_port))
        client.register('ordinary')
        for ip in ('198.51.100.20','127.0.0.1'):
            assert client.request('/api/login/open',{}, {'X-Real-IP':ip})[0]==403
        # No private account data exposed by the liveness endpoint.
        assert Client(client.base).request('/api/health')==(200,{'status':'ok'})
    finally:
        server.shutdown();server.server_close()


def test_proxy_clients_have_independent_login_rate_limits(tmp_path,monkeypatch):
    monkeypatch.setenv('ZC_TRUSTED_PROXIES','127.0.0.1')
    accounts=Accounts(tmp_path)
    sms=SimpleNamespace(options=lambda:{},send=lambda phone,ip:{'ip':ip})
    server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,NoWorkers(),sms))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        client=Client('http://127.0.0.1:'+str(server.server_port))
        for _ in range(30):
            assert client.request('/api/auth/sms/send',{}, {'X-Real-IP':'198.51.100.1'})==(200,{'ip':'198.51.100.1'})
        assert client.request('/api/auth/sms/send',{}, {'X-Real-IP':'198.51.100.1'})[0]==429
        assert client.request('/api/auth/sms/send',{}, {'X-Real-IP':'198.51.100.2'})==(200,{'ip':'198.51.100.2'})
    finally:
        server.shutdown();server.server_close()
