import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from src.search.browser_profile import BrowserProfileLease
from webui.browser_worker import BrowserWorker
from webui.login_status import LoginStatus, inspect_login_page


def page_state(text='', account=False, guest=False, url='https://www.xiaohongshu.com/explore'):
    page = MagicMock()
    page.url = url
    page.locator.return_value.inner_text.return_value = text
    page.locator.return_value.evaluate_all.return_value = account
    page.get_by_role.return_value.count.return_value = int(guest)
    page.get_by_role.return_value.first.is_visible.return_value = guest
    return page


def session(**changes):
    return [{'name': 'web_session', 'value': 'private-session-test-only', 'domain': '.xiaohongshu.com', 'expires': -1, **changes}]


def test_cookies_or_feed_links_alone_do_not_prove_login():
    assert inspect_login_page(page_state(), session()) == 'unknown'
    assert inspect_login_page(page_state(account=True), []) == 'unknown'


def test_authenticated_account_and_valid_session_prove_login():
    assert inspect_login_page(page_state(account=True), session()) == 'logged_in'


def test_expired_or_other_domain_cookie_does_not_prove_login():
    assert inspect_login_page(page_state(account=True), session(expires=time.time()-10)) == 'unknown'
    assert inspect_login_page(page_state(account=True), session(domain='.example.com')) == 'unknown'


@pytest.mark.parametrize('text,state', [('扫码登录','login_required'),('安全验证','verification_required'),('访问频繁','verification_required')])
def test_guest_and_verification_messages_override_saved_cookies(text, state):
    assert inspect_login_page(page_state(text, account=True), session()) == state


def test_visible_guest_button_is_explicit_login_required():
    assert inspect_login_page(page_state(guest=True), session()) == 'login_required'


def test_status_check_refuses_to_interrupt_capture():
    lock = threading.Lock()
    browser = MagicMock(login_active=False)
    manager = LoginStatus(browser, lock)
    with lock:
        result = manager.start()
    assert result['busy'] is True
    browser.check_login.assert_not_called()


def test_status_check_is_async_single_flight_and_no_private_data_leaks(tmp_path):
    started, release = threading.Event(), threading.Event()
    browser = BrowserWorker()
    browser.profile_lease = BrowserProfileLease(tmp_path/'browser.lock')
    def check():
        started.set()
        release.wait(3)
        return {'state':'logged_in'}
    manager = LoginStatus(browser, threading.Lock())
    with patch.object(browser, 'check_login', side_effect=check) as checker:
        manager.start()
        assert started.wait(1)
        assert manager.start()['checking']
        release.set()
        for _ in range(100):
            if not manager.get()['checking']:
                break
            time.sleep(.01)
        result=manager.get()
    checker.assert_called_once()
    assert result['state']=='logged_in'
    assert result['checked_at']
    assert not any(word in json.dumps(result) for word in ('web_session','private-session','cookies'))


def test_manual_login_lock_is_visible_and_stale_marker_is_ignored(tmp_path):
    path=tmp_path/'browser.lock'
    browser=BrowserWorker()
    browser.profile_lease=BrowserProfileLease(path)
    manager=LoginStatus(browser, threading.Lock())
    with patch('webui.login_status.BrowserProfileLease', side_effect=lambda actual:BrowserProfileLease(actual)), \
         patch('webui.login_status.LOCK_PATH', path):
        with BrowserProfileLease(path,owner='login'):
            assert manager.get()['browser']=='cli_login'
            assert '回车' in manager.get()['message']
        path.with_suffix('.owner.json').write_text('{"owner":"login"}')
        assert manager.get()['browser']=='idle'


def test_search_cannot_close_interactive_login_browser():
    browser=BrowserWorker(idle_seconds=1000)
    browser.login_active=True
    with patch.object(browser, '_close') as close:
        with pytest.raises(RuntimeError, match='login_xhs'):
            browser.search('test',1)
    close.assert_not_called()
    browser.login_active=False
    browser.close()


def test_check_uses_temporary_page_and_does_not_navigate_search_page():
    browser=BrowserWorker()
    browser.page=MagicMock()
    browser.context=MagicMock()
    temporary=browser.context.new_page.return_value
    with patch('webui.login_status.inspect_login_page',return_value='logged_in'):
        assert browser._check_login()=={'state':'logged_in'}
    browser.page.goto.assert_not_called()
    temporary.close.assert_called_once()


def test_login_finish_closes_visible_browser_before_checking_saved_session():
    browser=BrowserWorker(idle_seconds=1000)
    calls=[]
    with patch.object(browser,'_close',side_effect=lambda:calls.append('close')), \
         patch.object(browser,'_open',side_effect=lambda:calls.append('open')), \
         patch.object(browser,'_check_login',return_value={'state':'logged_in'}):
        assert browser.finish_login()=={'state':'logged_in'}
    assert calls==['close','open','close']


def test_status_poll_never_acquires_profile_while_browser_startup_is_pending():
    browser=BrowserWorker()
    manager=LoginStatus(browser, threading.Lock())
    manager.pending=True
    with patch('webui.login_status.BrowserProfileLease') as probe:
        assert manager.get()['browser']=='checking'
    probe.assert_not_called()


def test_interactive_launch_uses_visible_browser_and_records_owner(tmp_path):
    from types import SimpleNamespace
    browser=BrowserWorker()
    browser.profile_lease=BrowserProfileLease(tmp_path/'browser.lock')
    pw=MagicMock()
    context=pw.chromium.launch_persistent_context.return_value
    context.pages=[MagicMock()]
    with browser.profile_lease:
        browser._launch(lambda:SimpleNamespace(start=lambda:pw),lambda:SimpleNamespace(browser_channel='chromium'),tmp_path,headless=False)
        assert browser.login_active
        assert pw.chromium.launch_persistent_context.call_args.kwargs['headless'] is False
        assert json.loads((tmp_path/'browser.owner.json').read_text())['owner']=='web_login'
        browser._close()
