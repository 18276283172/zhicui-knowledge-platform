"""Login checks share the browser owner's thread and never expose cookies."""
import threading
import time
from datetime import datetime, timezone

from src.search.browser_profile import BrowserProfileLease, LOCK_PATH


def inspect_login_page(page, cookies):
    """Require an authenticated navigation link, rather than a cookie alone."""
    text = page.locator('body').inner_text(timeout=1000)
    url = page.url.lower()
    if 'captcha' in url or any(word in text for word in ('安全验证', '拖动滑块', '访问频繁')):
        return 'verification_required'
    if '/login' in url or any(word in text for word in ('扫码登录', '手机号登录', '登录后即可搜索')):
        return 'login_required'
    account_link = page.locator('a[href*="/user/profile/"]').evaluate_all(
        "links => links.some(a => a.innerText.trim() === '我' && a.getClientRects().length > 0)")
    valid_session = any(c.get('name') == 'web_session' and c.get('value')
        and (c.get('expires', -1) < 0 or c['expires'] > time.time())
        and (c.get('domain', '').lstrip('.') == 'xiaohongshu.com' or c.get('domain', '').endswith('.xiaohongshu.com'))
        for c in cookies)
    if account_link and valid_session:
        return 'logged_in'
    # A login button is positive evidence of guest mode, even if old cookies remain.
    guest = page.get_by_role('button', name='登录', exact=True)
    if guest.count() and guest.first.is_visible():
        return 'login_required'
    return 'unknown'


MESSAGES = {
    'unknown': '尚未确认登录状态，请点击“检查登录”。',
    'checking': '正在连接小红书检查登录状态…',
    'logged_in': '小红书登录有效，可以搜索和采集。',
    'login_required': '小红书尚未登录或登录已过期，请打开登录浏览器扫码。',
    'verification_required': '小红书要求安全验证，请打开登录浏览器完成验证。',
    'logging_in': '登录浏览器已打开。扫码或验证完成后，点击“完成登录并检查”。',
    'profile_in_use': '登录资料被其他浏览器占用，请关闭对应浏览器后再检查。',
    'busy': '网页正在搜索或抓取，请等任务结束后再检查或登录。',
    'error': '暂时无法检查小红书登录，请检查网络后重试。',
}


class LoginStatus:
    def __init__(self, browser, browser_lock):
        self.browser = browser
        self.browser_lock = browser_lock
        self.lock = threading.Lock()
        self.value = {'state': 'unknown', 'checked_at': None, 'message': MESSAGES['unknown']}
        self.pending = False
        self.cancel_requested = False

    def get(self, include_qr=False):
        with self.lock:
            result = dict(self.value)
            pending = self.pending
        if not include_qr:
            result.pop('qr_image', None)
        if not pending and not self.browser.login_active and isinstance(getattr(self.browser, 'login_result', None), dict):
            result.pop('qr_image', None)
            result.update(self.browser.login_result)
            if not include_qr:
                result.pop('qr_image', None)
        if pending:
            result['browser'] = 'checking'
        elif self.browser.login_active:
            result['browser']='web_login'
            if result['state'] not in ('logging_in','verification_required','error'):
                result.update(state='logging_in',message=MESSAGES['logging_in'])
        elif self.browser.profile_lease.file is not None:
            result['browser'] = 'web'
        elif self.browser_lock.locked():
            result['browser'] = 'task_running'
        else:
            probe = BrowserProfileLease(self.browser.profile_lease.path)
            try:
                probe.acquire()
            except RuntimeError:
                import json
                try:
                    owner = json.loads(self.browser.profile_lease.path.with_suffix('.owner.json').read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    owner = {}
                cli_login = owner.get('owner') == 'login'
                result.update(state='logging_in' if cli_login else 'profile_in_use',
                    message=('请在 PyCharm 的 login_xhs 运行窗口按回车保存并关闭登录浏览器，再点击“检查登录”。' if cli_login else MESSAGES['profile_in_use']),
                    browser='cli_login' if cli_login else 'external')
            else:
                probe.release()
                result['browser'] = 'idle'
        result['checking'] = pending
        result['busy'] = self.browser_lock.locked() and not pending
        result['can_finish'] = self.browser.login_active and not pending
        return result

    def start(self, operation='check'):
        if operation not in ('check', 'login_open', 'login_finish', 'login_qr_open', 'login_qr_refresh', 'login_poll', 'login_cancel'):
            raise ValueError('无效登录操作。')
        with self.lock:
            if self.pending:
                if operation=='login_cancel':
                    self.cancel_requested=True
                return {k:v for k,v in dict(self.value, checking=True).items() if k!='qr_image'}
            if not self.browser_lock.acquire(blocking=False):
                return {k:v for k,v in dict(self.value, busy=True, notice=MESSAGES['busy']).items() if k!='qr_image'}
            self.pending = True
            self.value.update(state='checking', message=MESSAGES['checking'])
            if operation!='login_poll':
                self.value.pop('qr_image',None)
        threading.Thread(target=self._run, args=(operation,), daemon=True, name='xhs-login-check').start()
        return self.get()

    def _run(self, operation):
        result = {'state': 'error', 'message': MESSAGES['error']}
        try:
            if operation == 'login_open':
                result = self.browser.open_login()
            elif operation == 'login_qr_open':
                result = self.browser.open_qr_login()
            elif operation == 'login_qr_refresh':
                result = self.browser.refresh_qr_login()
            elif operation == 'login_poll':
                result = self.browser.poll_login()
            elif operation == 'login_cancel':
                result = self.browser.cancel_login()
            elif operation == 'login_finish':
                result = self.browser.finish_login()
            else:
                result = self.browser.check_login()
            state = result.get('state', 'unknown')
            result.setdefault('message', MESSAGES.get(state, MESSAGES['unknown']))
            if state == 'unknown':
                result['message'] = '小红书页面未能确认登录，可能尚未加载完成。请稍后重试。'
        except Exception as exc:
            from src.search.browser_profile import BUSY_MESSAGE
            state = 'profile_in_use' if str(exc) == BUSY_MESSAGE else 'error'
            result = {'state': state, 'message': MESSAGES[state]}
        finally:
            # Closing the dialog while launch is pending must still release that browser.
            with self.lock:
                cancel = self.cancel_requested
                self.cancel_requested = False
            if cancel:
                try:
                    result = self.browser.cancel_login()
                except Exception:
                    result = {'state':'error','message':MESSAGES['error']}
            with self.lock:
                self.value = {**result, 'checked_at': datetime.now(timezone.utc).isoformat()}
                self.pending = False
                self.browser_lock.release()
