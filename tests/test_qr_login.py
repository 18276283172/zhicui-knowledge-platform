import base64
import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from src.search.browser_profile import BrowserProfileLease
from webui.browser_worker import BrowserWorker
from webui.login_status import LoginStatus


def worker(tmp_path):
    browser=BrowserWorker(idle_seconds=1000)
    browser.profile_lease=BrowserProfileLease(tmp_path/'workspace/xhs_browser.lock',owner='web_login')
    browser.profile_lease.acquire()
    browser.login_active=True;browser.login_mode='qr';browser.login_deadline=time.monotonic()+300
    browser.page=MagicMock();browser.page.is_closed.return_value=False
    browser.context=MagicMock();browser.pw=MagicMock()
    return browser


def wait(manager):
    for _ in range(300):
        if not manager.get()['checking']:return manager.get()
        time.sleep(.01)
    raise AssertionError('login operation did not finish')


def test_current_workspace_probe_ignores_other_workspaces_lock(tmp_path):
    browser=BrowserWorker();browser.profile_lease=BrowserProfileLease(tmp_path/'current.lock')
    status=LoginStatus(browser,threading.Lock())
    with BrowserProfileLease(tmp_path/'another.lock',owner='web'):
        assert status.get()['browser']=='idle'
    with BrowserProfileLease(browser.profile_lease.path,owner='web_login'):
        assert status.get()['state']=='profile_in_use'
    assert status.get()['state']=='unknown' or status.get()['browser']=='idle'


def test_real_external_owner_marker_is_read_from_actual_workspace(tmp_path):
    browser=BrowserWorker();browser.profile_lease=BrowserProfileLease(tmp_path/'current.lock')
    status=LoginStatus(browser,threading.Lock())
    with BrowserProfileLease(browser.profile_lease.path,owner='login'):
        assert status.get()['browser']=='cli_login'


def test_authenticated_poll_saves_closes_and_releases_profile(tmp_path):
    browser=worker(tmp_path);context=browser.context
    browser.cache['old']='value'
    with patch('webui.login_status.inspect_login_page',return_value='logged_in'):
        result=browser._poll_login()
    assert result['state']=='logged_in' and 'qr_image' not in result
    context.close.assert_called_once()
    assert not browser.login_active and not browser.cache
    with BrowserProfileLease(browser.profile_lease.path):pass


def test_qr_only_element_is_captured_not_page_or_cookies(tmp_path):
    browser=worker(tmp_path);qr=MagicMock()
    browser.page.locator.return_value.count.return_value=1
    browser.page.locator.return_value.nth.return_value=qr
    qr.bounding_box.return_value={'width':180,'height':180}
    qr.evaluate.return_value=True
    qr.locator.return_value.count.return_value=0
    qr.screenshot.return_value=b'cropped-test-png'
    with patch('webui.login_status.inspect_login_page',return_value='login_required'):
        result=browser._poll_login()
    assert base64.b64decode(result['qr_image'].split(',')[1])==b'cropped-test-png'
    browser.page.screenshot.assert_not_called()
    assert 'cookies' not in result
    browser._close()


@pytest.mark.parametrize('box',[{'width':50,'height':50},{'width':600,'height':600},{'width':180,'height':400}])
def test_non_qr_element_shapes_are_not_captured(tmp_path,box):
    browser=worker(tmp_path);qr=MagicMock()
    browser.page.locator.return_value.count.return_value=1;browser.page.locator.return_value.nth.return_value=qr
    qr.bounding_box.return_value=box
    with patch('webui.login_status.inspect_login_page',return_value='login_required'):
        assert 'qr_image' not in browser._poll_login()
    qr.screenshot.assert_not_called();browser._close()


def test_safety_verification_has_no_qr_image(tmp_path):
    browser=worker(tmp_path)
    with patch('webui.login_status.inspect_login_page',return_value='verification_required'):
        result=browser._poll_login()
    assert result['state']=='verification_required' and 'qr_image' not in result
    status=LoginStatus(browser,threading.Lock());status.value=result
    assert status.get()['state']=='verification_required'
    browser._close()


def test_active_browser_does_not_hide_a_login_error(tmp_path):
    browser=worker(tmp_path);status=LoginStatus(browser,threading.Lock())
    status.value={'state':'error','message':'页面未加载成功'}
    assert status.get()['state']=='error'
    assert status.get()['message']=='页面未加载成功'
    browser._close()


def test_terminal_result_clears_old_qr_even_before_status_value_refreshes(tmp_path):
    browser=BrowserWorker();browser.profile_lease=BrowserProfileLease(tmp_path/'browser.lock')
    browser.login_result={'state':'login_required','message':'扫码超时'}
    status=LoginStatus(browser,threading.Lock());status.value={'state':'logging_in','qr_image':'private-old-qr'}
    result=status.get(include_qr=True)
    assert result['state']=='login_required' and 'qr_image' not in result


def test_expired_or_closed_login_releases_without_deleting_profile(tmp_path):
    browser=worker(tmp_path);browser.login_deadline=time.monotonic()-1
    result=browser._poll_login()
    assert result['state']=='login_required' and not browser.login_active
    assert browser.profile_lease.path.exists()
    with BrowserProfileLease(browser.profile_lease.path):pass


def test_default_status_and_repeated_posts_never_expose_qr_data(tmp_path):
    browser=worker(tmp_path);status=LoginStatus(browser,threading.Lock())
    status.value={'state':'logging_in','qr_image':'data:image/png;base64,U0VDUkVU','message':'扫码'}
    assert 'qr_image' not in status.get()
    assert status.get(include_qr=True)['qr_image']
    status.pending=True
    assert 'qr_image' not in status.start('login_qr_open')
    status.pending=False
    with status.browser_lock:
        assert 'qr_image' not in status.start('login_qr_open')
    browser._close()


def test_closing_dialog_during_launch_cancels_after_launch_finishes(tmp_path):
    browser=BrowserWorker();browser.profile_lease=BrowserProfileLease(tmp_path/'browser.lock')
    status=LoginStatus(browser,threading.Lock());started=threading.Event();release=threading.Event()
    def launch():
        started.set();release.wait(2);browser.login_active=True
        return {'state':'logging_in','qr_image':'private-qr'}
    def cancel():
        browser.login_active=False
        return {'state':'login_required','message':'已关闭'}
    with patch.object(browser,'open_qr_login',side_effect=launch),patch.object(browser,'cancel_login',side_effect=cancel) as close:
        status.start('login_qr_open');assert started.wait(1)
        status.start('login_cancel');release.set()
        result=wait(status)
    close.assert_called_once()
    assert not browser.login_active and 'qr_image' not in status.get(include_qr=True)


def test_poll_cannot_interrupt_real_collection(tmp_path):
    browser=BrowserWorker();browser.profile_lease=BrowserProfileLease(tmp_path/'browser.lock')
    status=LoginStatus(browser,threading.Lock())
    with status.browser_lock,patch.object(browser,'poll_login') as poll:
        assert status.start('login_poll')['busy']
    poll.assert_not_called()


def test_check_always_closes_profile_after_network_error(tmp_path):
    browser=BrowserWorker(idle_seconds=1000);browser.profile_lease=BrowserProfileLease(tmp_path/'browser.lock')
    with patch.object(browser,'_open'),patch.object(browser,'_check_login',side_effect=RuntimeError('network')),patch.object(browser,'_close') as close:
        with pytest.raises(RuntimeError):browser.check_login()
    assert close.call_count>=1


def test_qr_gateway_requires_auth_csrf_and_write_role_but_can_run_remotely(tmp_path):
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from webui.accounts import Accounts
    from webui.collaboration import make_handler
    from tests.test_collaboration import Client
    class Private(BaseHTTPRequestHandler):
        def do_GET(self):self.answer()
        def do_POST(self):self.rfile.read(int(self.headers.get('Content-Length',0)));self.answer()
        def answer(self):
            raw=b'{"state":"logging_in"}';self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def log_message(self,*args):pass
    worker_app=ThreadingHTTPServer(('127.0.0.1',0),Private);threading.Thread(target=worker_app.serve_forever,daemon=True).start()
    class Workers:
        def get(self,scope):return {'port':worker_app.server_port,'secret':'test-only'}
    accounts=Accounts(tmp_path);handler=make_handler(tmp_path,accounts,Workers())
    class Remote(handler):
        def __init__(self,request,address,server):super().__init__(request,('198.51.100.5',address[1]),server)
    app=ThreadingHTTPServer(('127.0.0.1',0),Remote);threading.Thread(target=app.serve_forever,daemon=True).start()
    try:
        owner=Client('http://127.0.0.1:'+str(app.server_port));viewer=Client(owner.base);anon=Client(owner.base)
        assert anon.request('/api/login/qr')[0]==401
        owner.register('owner');viewer.register('viewer')
        assert owner.request('/api/login/qr-open',{},extra={'X-CSRF-Token':'wrong'})[0]==403
        assert owner.request('/api/login/qr-open',{})[0]==200
        assert owner.request('/api/login/qr')[0]==200
        assert owner.request('/api/login/open',{})[0]==403
        wid=owner.request('/api/teams/create',{'name':'扫码权限团队'})[1]['workspace']['id']
        owner.state=owner.request('/api/auth/me')[1]
        invite=owner.request('/api/teams/invite',{'workspace':wid,'role':'viewer','target':'viewer'})[1]['code']
        assert viewer.request('/api/teams/accept',{'code':invite})[0]==200
        assert viewer.request('/api/workspaces/switch',{'workspace':wid})[0]==200
        viewer.state=viewer.request('/api/auth/me',extra={'X-Zhicui-Workspace':wid})[1]
        assert viewer.request('/api/login/qr')[0]==403
        assert viewer.request('/api/login/qr-open',{})[0]==403
    finally:
        app.shutdown();app.server_close();worker_app.shutdown();worker_app.server_close()
