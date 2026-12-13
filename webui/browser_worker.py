from src.task_control import control_scope, check_cancelled
"""Keep Playwright objects on one owning thread and reuse the search page."""
import copy
import base64
import queue
import threading
import time
from concurrent.futures import Future

from src.logger import get_logger
from src.search.browser_profile import BrowserProfileLease, BUSY_MESSAGE

log = get_logger("src.search.browser_worker")


class BrowserWorker:
    def __init__(self, idle_seconds=90, cache_seconds=45):
        self.idle_seconds = idle_seconds
        self.cache_seconds = cache_seconds
        self.queue = queue.Queue()
        self.thread = None
        self.start_lock = threading.Lock()
        self.cache = {}
        self.pw = self.context = self.page = None
        self.phase = "search"
        self.profile_lease = BrowserProfileLease(owner="web")
        self.login_active = False
        self.login_mode = None
        self.login_deadline = None
        self.login_result = None

    def _submit(self, operation, *args, control=None):
        with self.start_lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._serve, daemon=True, name="xhs-browser-owner")
                self.thread.start()
        future = Future()
        self.queue.put((future, operation, args, control))
        return future.result()

    def search(self, keyword, count, control=None):
        return self._submit("search", keyword, count, control=control)

    def scrape(self, results, keyword, control=None):
        return self._submit("scrape", results, keyword, control=control)

    def favorites(self, known_ids):
        return self._submit("favorites", known_ids)

    def scrape_favorites(self, results, control=None):
        return self._submit("scrape_favorites", results, control=control)

    def close(self):
        if self.thread:
            self._submit("close")

    def check_login(self):
        return self._submit("login_check")

    def open_login(self):
        return self._submit("login_open")

    def open_qr_login(self):
        return self._submit("login_qr_open")

    def poll_login(self):
        return self._submit("login_poll")

    def refresh_qr_login(self):
        return self._submit("login_qr_refresh")

    def cancel_login(self):
        return self._submit("login_cancel")

    def finish_login(self):
        return self._submit("login_finish")

    def _open(self, headless=True):
        if headless and self.login_active:
            raise RuntimeError(BUSY_MESSAGE)
        if self.context:
            if self.page is not None and not self.page.is_closed():
                return
            self._close()
        self.profile_lease.acquire()
        from playwright.sync_api import sync_playwright
        from src.config import get_config
        from src.search.searcher import USER_DATA_DIR
        try:
            self._launch(sync_playwright, get_config, USER_DATA_DIR, headless=headless)
        except Exception as exc:
            self._close()
            message = str(exc).lower()
            if any(marker in message for marker in ("exitcode=21", "processsingleton", "profile in use", "user data directory is already in use")):
                raise RuntimeError(BUSY_MESSAGE) from exc
            raise RuntimeError("小红书浏览器启动失败，请检查浏览器安装，或查看 output/webui.stderr.log。") from exc

    def _launch(self, sync_playwright, get_config, USER_DATA_DIR, headless=True):
        self.pw = sync_playwright().start()
        self.context = self.pw.chromium.launch_persistent_context(
            str(USER_DATA_DIR), channel=get_config().browser_channel, headless=headless,
            viewport={"width": 1280, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])
        self.login_result = None
        self.login_active = not headless
        self.login_mode = "window" if self.login_active else None
        self.login_deadline = time.monotonic()+300 if self.login_active else None
        self.profile_lease.set_owner("web_login" if self.login_active else "web")
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        for other in self.context.pages:
            if other != self.page:
                other.close()
        def route_request(route):
            # OCR still downloads original images during the confirmed scrape.
            if route.request.resource_type in ("font", "media") or (self.phase == "search" and route.request.resource_type == "image"):
                route.abort()
            else:
                route.continue_()
        self.context.route("**/*", route_request)

    def _close(self):
        try:
            if self.context:
                self.context.close()
        except Exception:
            pass
        self.context = self.page = None
        try:
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        self.pw = None
        self.profile_lease.release()
        self.login_active = False
        self.login_mode = self.login_deadline = None

    def _check_login(self):
        from webui.login_status import inspect_login_page
        from playwright.sync_api import TimeoutError as PwTimeout, Error as PwError
        page = self.context.new_page()
        previous_phase, self.phase = self.phase, "search"
        deadline = time.monotonic() + 18
        try:
            try:
                page.goto("https://www.xiaohongshu.com/explore", wait_until="commit", timeout=10000)
            except PwTimeout:
                pass
            while time.monotonic() < deadline:
                try:
                    state = inspect_login_page(page, self.context.cookies("https://www.xiaohongshu.com"))
                except PwError as exc:
                    if isinstance(exc, PwTimeout) or any(word in str(exc).lower() for word in ("execution context was destroyed", "navigat")):
                        state = "unknown"
                    else:
                        raise
                if state != "unknown":
                    return {"state": state}
                page.wait_for_timeout(400)
            return {"state": "unknown"}
        finally:
            self.phase = previous_phase
            try:
                page.close()
            except Exception:
                pass

    def _show_login_panel(self):
        """Click only the official site's login control; no credential collection."""
        from webui.login_status import inspect_login_page
        try:
            if inspect_login_page(self.page, self.context.cookies("https://www.xiaohongshu.com")) == "logged_in":
                return
        except Exception:
            pass
        for selector in ('button:has-text("登录")', '.login-btn', '.login-button', '[class*="login-btn"]'):
            try:
                candidate = self.page.locator(selector).first
                if candidate.count() and candidate.is_visible():
                    candidate.click(timeout=1200)
                    return
            except Exception:
                continue

    def _poll_login(self):
        from webui.login_status import inspect_login_page
        if not self.login_active:
            return self.login_result or {"state": "login_required"}
        if self.login_deadline and time.monotonic() > self.login_deadline:
            self._close()
            self.login_result = {"state": "login_required", "message": "扫码已超时，请重新打开扫码登录。"}
            return self.login_result
        if not self.page or self.page.is_closed():
            self._close()
            self.login_result = {"state": "login_required", "message": "登录浏览器已关闭，可重新打开扫码登录。"}
            return self.login_result
        try:
            state = inspect_login_page(self.page, self.context.cookies("https://www.xiaohongshu.com"))
        except Exception:
            state = "unknown"  # A page may replace its execution context during login.
        if state == "logged_in":
            self._close()
            self.cache.clear()
            self.login_result = {"state": "logged_in", "message": "扫码登录成功，登录状态已保存，可以搜索和采集。"}
            return self.login_result
        if state == "verification_required":
            return {"state": state, "message": "小红书要求安全验证，请点击“在浏览器中验证”完成后回到弹窗。"}
        result = {"state": "logging_in", "message": "请使用手机小红书 App 扫码，并在手机上确认登录。"}
        # Capture only the official QR element, never the whole page, cookies or phone inputs.
        selectors = ('img.qrcode-img', 'img[class*="qrcode"]', '[class*="qrcode"] img',
                     '[class*="qr-code"] img', 'img[alt*="二维码"]',
                     '[class*="qrcode"] canvas', '[class*="qr-code"] canvas',
                     '.qrcode', '.qr-code')
        for selector in selectors:
            try:
                matches = self.page.locator(selector)
                for i in range(min(matches.count(), 3)):
                    qr = matches.nth(i)
                    if not qr.evaluate("node => node.tagName !== 'IMG' || (node.complete && node.naturalWidth >= 80)"):
                        continue
                    box = qr.bounding_box(timeout=300)
                    if not box or not 80 <= box['width'] <= 420 or not 80 <= box['height'] <= 420 or abs(box['width']-box['height']) > 70:
                        continue
                    if qr.locator('input').count():
                        continue
                    data = qr.screenshot(type='png', timeout=1200, animations='disabled')
                    if len(data) <= 500_000:
                        result['qr_image'] = 'data:image/png;base64,'+base64.b64encode(data).decode('ascii')
                        return result
            except Exception:
                continue
        result['message'] = "小红书登录页正在加载；若二维码未出现，可刷新或在浏览器中验证。"
        return result

    def _serve(self):
        while True:
            try:
                future, operation, args, control = self.queue.get(timeout=min(self.idle_seconds, 3) if self.login_active else self.idle_seconds)
            except queue.Empty:
                if self.login_active:
                    try:
                        if self.login_deadline and time.monotonic() > self.login_deadline:
                            self._close()
                            self.login_result = {"state": "login_required", "message": "扫码已超时，请重新打开扫码登录。"}
                        elif self.page and self.page.is_closed():
                            self._close()
                            self.login_result = {"state": "login_required", "message": "登录浏览器已关闭，可重新打开扫码登录。"}
                    except Exception:
                        self._close()
                else:
                    self._close()
                continue
            scope=control_scope(control)
            scope.__enter__()
            try:
                check_cancelled()
                if operation == "close":
                    self._close()
                    self.login_result = None
                    self.cache.clear()
                    future.set_result(None)
                    continue
                if operation == "login_cancel":
                    if self.login_active:
                        self._close()
                    future.set_result(self.login_result or {"state": "login_required", "message": "扫码窗口已关闭，登录资料已释放。"})
                    continue
                if operation == "login_poll":
                    future.set_result(self._poll_login())
                    continue
                if operation in ("login_open", "login_qr_open", "login_qr_refresh"):
                    if operation == "login_qr_refresh" and self.login_active:
                        result = self._poll_login()
                        if result.get('state') == 'logged_in':
                            future.set_result(result)
                            continue
                        self._close()
                    mode = "qr" if operation == "login_qr_open" else "window"
                    if operation == "login_qr_refresh":
                        mode = "qr"
                    if not self.login_active or self.login_mode != mode:
                        self._close()
                        self.login_result = None
                        self.cache.clear()
                        self.phase = "login"
                        self._open(headless=mode == "qr")
                        self.login_active = True
                        self.login_mode = mode
                        self.login_deadline = time.monotonic()+300
                        self.profile_lease.set_owner("web_login")
                        from playwright.sync_api import TimeoutError as PwTimeout
                        try:
                            self.page.goto("https://www.xiaohongshu.com/explore", wait_until="commit", timeout=10000)
                        except PwTimeout:
                            pass
                        self._show_login_panel()
                    future.set_result(self._poll_login())
                    continue
                if operation == "login_finish":
                    self._close()
                    self.cache.clear()
                if operation in ("login_check", "login_finish"):
                    self.login_result = None
                    self._open()
                    try:
                        result = self._check_login()
                    finally:
                        self._close()
                    self.login_result = result
                    future.set_result(result)
                    continue
                if self.login_active:
                    raise RuntimeError(BUSY_MESSAGE)
                if operation == "search":
                    keyword, count = args
                    key = (keyword, count)
                    cached = self.cache.get(key)
                    if cached and time.monotonic() - cached[0] < self.cache_seconds:
                        log.info("复用最近 %d 秒内的搜索预览", self.cache_seconds)
                        future.set_result(copy.deepcopy(cached[1]))
                        continue
                self._open()
                if operation == "search":
                    from src.search.searcher import search_page
                    self.phase = "search"
                    results = search_page(self.page, keyword, count=count, reuse=False)
                    self.cache[key] = (time.monotonic(), copy.deepcopy(results))
                    while len(self.cache) > 16:
                        del self.cache[next(iter(self.cache))]
                    future.set_result(results)
                elif operation in ("favorites", "scrape_favorites"):
                    previous_phase = self.phase
                    self.phase = "search" if operation == "favorites" else "scrape"
                    page = self.context.new_page()
                    try:
                        if operation == "favorites":
                            from src.search.favorites import scan_favorites
                            results = scan_favorites(page, args[0])
                        else:
                            from src.scrape.scraper import scrape_favorite_links
                            results = scrape_favorite_links(page, args[0])
                    finally:
                        self.phase = previous_phase
                        page.close()
                    future.set_result(results)
                else:
                    from src.scrape.scraper import scrape_on_page
                    self.phase = "scrape"
                    results, keyword = args
                    posts = scrape_on_page(self.page, [r.url for r in results], keyword=keyword, resume=False, reuse_search=True)
                    future.set_result(posts)
            except Exception as exc:
                try:
                    if not self.login_active:
                        self._close()
                except Exception:
                    pass
                future.set_exception(exc)
            finally:
                scope.__exit__(None,None,None)
                self.queue.task_done()
