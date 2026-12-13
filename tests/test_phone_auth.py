import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from webui.accounts import Accounts,AccessError,digest
from webui.phone_auth import PhoneAuth,PhoneConfig,AliyunSMS
from webui.collaboration import make_handler
from tests.test_collaboration import Client,NoWorkers,new_user


class SMS:
    def __init__(self):
        self.sent=[]
        self.checked=[]
        self.failure=None
        self.result=True

    def send(self,phone,purpose,out_id):
        self.sent.append((phone,purpose,out_id))
        if self.failure:
            raise self.failure

    def verify(self,phone,purpose,out_id,code):
        self.checked.append((phone,purpose,out_id,code))
        if self.failure:
            raise self.failure
        return self.result is True and code=='123456' and (phone,purpose,out_id) in self.sent


@pytest.fixture
def phones(tmp_path):
    accounts=Accounts(tmp_path)
    clock=Mock(return_value=1000000.)
    sms=SMS()
    service=PhoneAuth(accounts,PhoneConfig(enabled=True),sms,clock)
    return service,accounts,sms,clock


def login(service,phone='13800138000',ip='127.0.0.1'):
    challenge=service.send(phone,ip)['challenge_id']
    return service.accounts.authenticate(service.verify(phone,'123456',challenge))


@pytest.mark.parametrize('phone',['',None,12345678901,'12345678901','１3800138000','138001380001','+1 3800138000'])
def test_invalid_phone_cannot_send(phones,phone):
    service,_,sms,_=phones
    with pytest.raises(AccessError):service.send(phone,'ip')
    assert not sms.sent


def test_normalization_and_private_public_identity(phones):
    service,accounts,sms,_=phones
    auth=login(service,'+86 138-0013-8000')
    user=accounts.state(auth)['user']
    assert user['phone']=='138****8000'
    assert user['username'].startswith('u_') and '13800138000' not in user['username']
    assert user['password_login'] is False
    assert auth['scope']['root']==str(accounts.project_root)
    from webui.community import Community
    public=json.dumps(Community(accounts).profile(auth,'p'+auth['user_id']))
    assert '13800138000' not in public and '138****8000' not in public


def test_phone_login_reuses_identity_and_does_not_claim_another_legacy_owner(phones):
    service,accounts,_,clock=phones
    legacy=new_user(accounts,'legacy')
    first=login(service)
    assert first['user_id']!=legacy['user_id']
    assert first['scope']['root']!=str(accounts.project_root)
    clock.return_value+=61
    second=login(service)
    assert first['user_id']==second['user_id']
    with accounts.db() as db:assert db.execute('SELECT COUNT(*) FROM users').fetchone()[0]==2


def test_wrong_code_cannot_create_users_and_five_attempts_lock_challenge(phones):
    service,accounts,sms,_=phones
    challenge=service.send('13800138000','ip')['challenge_id']
    for _ in range(5):
        with pytest.raises(AccessError,match='不正确'):service.verify('13800138000','000000',challenge)
    with pytest.raises(AccessError):service.verify('13800138000','123456',challenge)
    assert len(sms.checked)==5
    with accounts.db() as db:assert db.execute('SELECT COUNT(*) FROM users').fetchone()[0]==0


def test_success_is_single_use_and_challenge_never_stored_plaintext(phones):
    service,accounts,_,_=phones
    result=service.send('13800138000','ip')
    service.verify('13800138000','123456',result['challenge_id'])
    with pytest.raises(AccessError):service.verify('13800138000','123456',result['challenge_id'])
    with accounts.db() as db:
        row=db.execute('SELECT * FROM sms_challenges').fetchone()
        assert row['id']==digest(result['challenge_id']) and row['status']=='consumed'
        assert '123456' not in json.dumps(dict(row))


def test_expiry_and_wrong_phone_purpose_or_user_are_rejected(phones):
    service,accounts,sms,clock=phones
    challenge=service.send('13800138000','ip')['challenge_id']
    for phone in ('13800138001','13900139000'):
        with pytest.raises(AccessError):service.verify(phone,'123456',challenge)
    user=new_user(accounts,'alice')
    with pytest.raises(AccessError):service.verify('13800138000','123456',challenge,'bind',user)
    clock.return_value+=301
    with pytest.raises(AccessError):service.verify('13800138000','123456',challenge)
    assert not sms.checked


def test_disabled_service_has_no_fake_code_or_provider_call(tmp_path):
    service=PhoneAuth(Accounts(tmp_path),PhoneConfig(enabled=False),SMS())
    assert service.options()['sms_enabled'] is False
    with pytest.raises(AccessError,match='尚未配置'):service.send('13800138000','ip')
    assert not service.provider.sent


def test_provider_errors_are_redacted_and_still_rate_limited(phones):
    service,_,sms,_=phones
    sms.failure=RuntimeError('SECRET full phone 13800138000')
    with pytest.raises(AccessError) as error:service.send('13800138000','ip')
    assert 'SECRET' not in str(error.value) and '13800138000' not in str(error.value)
    with pytest.raises(AccessError) as error:service.send('13800138000','ip')
    assert error.value.status==429 and len(sms.sent)==1


def test_restarting_does_not_reset_limits(phones):
    service,accounts,sms,clock=phones
    service.send('13800138000','ip')
    restarted=PhoneAuth(accounts,service.config,sms,clock)
    with pytest.raises(AccessError) as error:restarted.send('13800138000','ip')
    assert error.value.status==429 and len(sms.sent)==1


def test_resend_invalidates_old_challenge_and_daily_cap(phones):
    service,_,sms,clock=phones
    first=service.send('13800138000','ip')['challenge_id']
    clock.return_value+=61
    second=service.send('13800138000','ip')['challenge_id']
    with pytest.raises(AccessError):service.verify('13800138000','123456',first)
    assert service.verify('13800138000','123456',second)
    for _ in range(4):
        clock.return_value+=61;service.send('13800138000','ip')
    clock.return_value+=61
    with pytest.raises(AccessError) as error:service.send('13800138000','ip')
    assert error.value.status==429 and len(sms.sent)==6


def test_atomic_send_and_verify_under_concurrency(phones):
    service,accounts,sms,_=phones
    def send(_):
        try:return service.send('13800138000','ip')['challenge_id']
        except AccessError:return None
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(send,range(2)))
    challenge=next(x for x in results if x)
    assert len(sms.sent)==1
    def verify(_):
        try:return service.verify('13800138000','123456',challenge)
        except AccessError:return None
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(verify,range(2)))
    assert sum(bool(x) for x in results)==1
    with accounts.db() as db:assert db.execute('SELECT COUNT(*) FROM users').fetchone()[0]==1


def test_global_cap_applies_across_phones_ips_and_purges_after_24_hours(phones):
    _,accounts,sms,clock=phones
    service=PhoneAuth(accounts,PhoneConfig(enabled=True,daily_limit=1),sms,clock)
    service.send('13800138000','ip1')
    with pytest.raises(AccessError):service.send('13800138001','ip2')
    clock.return_value+=86401
    assert service.send('13800138001','ip2')['challenge_id']


def test_bind_requires_password_retains_workspace_and_revokes_old_sessions(phones):
    service,accounts,_,_=phones
    legacy=new_user(accounts,'legacy')
    team=accounts.create_team(legacy,'团队')['workspace']['id']
    accounts.switch(legacy,team)
    legacy=accounts.authenticate(accounts.login('legacy','test-password-123'))
    accounts.switch(legacy,team)
    with accounts.db() as db:
        legacy=dict(db.execute('SELECT * FROM sessions WHERE token=?',(legacy['token'],)).fetchone()) | {'user_id':legacy['user_id'],'username':'legacy','name':'legacy'}
    with pytest.raises(AccessError,match='密码'):service.send('13800138000','ip','bind',legacy,'wrong')
    result=service.send('13800138000','ip','bind',legacy,'test-password-123')
    token=service.verify('13800138000','123456',result['challenge_id'],'bind',legacy)
    auth=accounts.authenticate(token)
    assert auth['user_id']==legacy['user_id'] and auth['workspace']==team
    assert accounts.state(auth)['user']['password_login'] is True
    with accounts.db() as db:
        assert not db.execute('SELECT 1 FROM sessions WHERE token=?',(legacy['token'],)).fetchone()
    password_auth=accounts.authenticate(accounts.login('legacy','test-password-123'))
    assert password_auth['scope']['root']==str(accounts.project_root)
    assert len(accounts.state(auth)['workspaces'])==2


def test_bind_challenge_cannot_be_used_as_login_or_by_another_user(phones):
    service,accounts,sms,_=phones
    alice,bobby=new_user(accounts,'alice'),new_user(accounts,'bobby')
    challenge=service.send('13800138000','ip','bind',alice,'test-password-123')['challenge_id']
    with pytest.raises(AccessError):service.verify('13800138000','123456',challenge)
    with pytest.raises(AccessError):service.verify('13800138000','123456',challenge,'bind',bobby)
    assert not sms.checked


def test_cannot_bind_phone_owned_by_another_account(phones):
    service,accounts,sms,_=phones
    login(service)
    user=new_user(accounts,'legacy')
    with pytest.raises(AccessError,match='其他账号'):service.send('13800138000','ip','bind',user,'test-password-123')
    assert len(sms.sent)==1


def test_provider_ok_without_pass_does_not_authenticate(phones):
    service,accounts,sms,_=phones
    sms.result=False
    challenge=service.send('13800138000','ip')['challenge_id']
    with pytest.raises(AccessError):service.verify('13800138000','123456',challenge)
    with accounts.db() as db:assert db.execute('SELECT COUNT(*) FROM users').fetchone()[0]==0


def test_aliyun_result_requires_ok_success_and_pass():
    provider=object.__new__(AliyunSMS)
    provider._call=Mock(return_value={'VerifyResult':'UNKNOWN'})
    pytest.importorskip('alibabacloud_dypnsapi20170525')
    assert provider.verify('13800138000','login','id','123456') is False
    provider._call.return_value={'VerifyResult':'PASS'}
    assert provider.verify('13800138000','login','id','123456') is True
    response=SimpleNamespace(body=SimpleNamespace(to_map=lambda:{'Code':'OK','Success':False,'Model':{'VerifyResult':'PASS'}}))
    with pytest.raises(AccessError):AliyunSMS._result(response)


def test_aliyun_request_uses_generated_code_and_correct_template():
    pytest.importorskip('alibabacloud_dypnsapi20170525')
    provider=object.__new__(AliyunSMS)
    provider.config=PhoneConfig(sign='测试签名',login_template='100001',bind_template='100004')
    provider._call=Mock(return_value={})
    for purpose,template in [('login','100001'),('bind','100004')]:
        provider.send('13800138000',purpose,'out')
        request=provider._call.call_args.args[1]
        assert request.template_code==template and request.sign_name=='测试签名'
        assert request.return_verify_code is False and request.code_length==6 and request.valid_time==300
        assert json.loads(request.template_param)=={'code':'##code##','min':'5'}


def test_http_otp_and_binding_require_origin_csrf_and_preserve_cookie(phones,tmp_path):
    service,accounts,sms,_=phones
    (tmp_path/'webui').mkdir()
    app=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,NoWorkers(),phone_auth=service))
    threading.Thread(target=app.serve_forever,daemon=True).start()
    try:
        client=Client('http://127.0.0.1:'+str(app.server_port))
        assert client.request('/api/auth/options')[1]['sms_enabled'] is True
        assert client.request('/api/auth/sms/send',{'phone':'13800138000'},{'Origin':'https://evil.example'})[0]==403
        status,data=client.request('/api/auth/sms/send',{'phone':'13800138000'})
        assert status==200 and '123456' not in json.dumps(data)
        assert client.request('/api/auth/sms/login',{'phone':'13800138000','code':'000000','challenge_id':data['challenge_id']})[0]==401
        status,client.state=client.request('/api/auth/sms/login',{'phone':'13800138000','code':'123456','challenge_id':data['challenge_id']})
        assert status==200 and client.request('/api/auth/me')[1]['user']['phone']=='138****8000'
        other=Client(client.base);other.register('legacy')
        params={'phone':'13800138001','password':'password123'}
        assert other.request('/api/auth/phone/send',params,{'X-CSRF-Token':'bad'})[0]==403
        challenge=other.request('/api/auth/phone/send',params)[1]['challenge_id']
        status,state=other.request('/api/auth/phone/bind',{'phone':'13800138001','code':'123456','challenge_id':challenge})
        assert status==200 and state['user']['id']==other.state['user']['id']
        other.state=state
        assert other.request('/api/auth/me')[0]==200
        assert len(sms.sent)==2
    finally:
        app.shutdown();app.server_close()
