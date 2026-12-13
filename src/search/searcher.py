from src.task_control import check_cancelled, controlled_sleep, current_control
import random
import re
import json
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse, parse_qs

from playwright.sync_api import Page, sync_playwright, TimeoutError as PwTimeout, Error as PwError

from src.config import get_config
from src.logger import get_logger
from src.models import SearchResult

log = get_logger(__name__)

XHS_SEARCH_URL = "https://www.xiaohongshu.com/search_result?keyword={keyword}&sort={sort}"
XHS_BASE = "https://www.xiaohongshu.com"

USER_DATA_DIR = Path.home() / ".xhs_browser_profile"


class XHSSearchError(Exception):
    pass


class XHSRateLimitError(XHSSearchError):
    pass


class XHSLoginRequiredError(XHSSearchError):
    pass


def _random_delay(min_s: float = 0.5, max_s: float = 2.0) -> None:
    controlled_sleep(random.uniform(min_s, max_s))


def _build_search_url(keyword: str, sort: str = "general") -> str:
    return XHS_SEARCH_URL.format(keyword=quote(keyword), sort=sort)



def _navigate_search(page: Page, url: str) -> None:
    """Wait for navigation to commit, then let result selectors handle rendering."""
    for attempt in range(2):
        check_cancelled()
        try:
            page.goto(url, wait_until="commit", timeout=12000 if attempt == 0 else 20000)
            return
        except PwTimeout as exc:
            if page.url.split("?", 1)[0] == url.split("?", 1)[0] and parse_qs(urlparse(page.url).query).get("keyword") == parse_qs(urlparse(url).query).get("keyword"):
                log.info("Search URL is open; continuing to wait for result cards")
                return
            if attempt == 0:
                log.warning("Connection to XHS timed out; retrying once")
                page.wait_for_timeout(1000)
            else:
                raise XHSSearchError("连接小红书超时，重试后仍未连接成功。请确认本机可以打开小红书网页，稍后再试。") from exc


def _wait_for_results(page: Page, timeout: int = 15000) -> bool:
    """wait for search result cards to appear"""
    selectors = [
        "section.note-item",
        ".note-item",
        "[class*='note'] a[href*='/explore/']",
        "a[href*='/explore/']",
    ]
    if current_control():
        deadline=time.monotonic()+timeout/1000
        while time.monotonic()<deadline:
            check_cancelled()
            try:
                page.wait_for_selector(", ".join(selectors),timeout=min(1500,max(1,int((deadline-time.monotonic())*1000))))
                return True
            except PwTimeout:
                pass
        check_cancelled()
        return False
    try:
        page.wait_for_selector(", ".join(selectors), timeout=timeout)
        log.info("Results loaded")
        return True
    except PwTimeout:
        return False



def _visible_search_text(page: Page) -> str:
    try:
        return page.locator("body").inner_text(timeout=5000)
    except PwTimeout:
        return ""


def _save_search_diagnostic(page: Page) -> None:
    """Save visible page state, excluding cookies and embedded script data."""
    try:
        directory = get_config().project_root / "output/search_diagnostics"
        directory.mkdir(parents=True, exist_ok=True)
        snapshot = {"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "page": page.url.split("?", 1)[0], "title": page.title(),
                    "visible_text": _visible_search_text(page)[:4000]}
        (directory / "latest.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        page.screenshot(path=str(directory / "latest.png"), timeout=5000)
    except Exception:
        log.info("Could not save search page diagnostic")


def _ensure_search_results(page: Page, url: str) -> bool:
    """A selector timeout is not evidence that the keyword has no results."""
    for attempt in range(2):
        if _wait_for_results(page, timeout=25000):
            return True
        # Authentication and verification can appear after the initial page load.
        blocked = _detect_block(page)
        if blocked == "login_required":
            _save_search_diagnostic(page)
            raise XHSLoginRequiredError("小红书需要重新登录。请运行 login_xhs.py，登录成功后按回车保存并关闭浏览器，再重新采集。")
        if blocked:
            _save_search_diagnostic(page)
            raise XHSRateLimitError("小红书要求安全验证或限制访问，请在登录浏览器完成验证后稍后重试。")
        text = _visible_search_text(page)
        if any(message in text for message in ("登录后查看搜索结果", "登录后即可搜索", "扫码登录")):
            _save_search_diagnostic(page)
            raise XHSLoginRequiredError("小红书弹出了登录窗口。请重新运行 login_xhs.py，登录后按回车保存，再采集。")
        if any(message in text for message in ("没有找到相关", "未找到相关笔记", "暂时没有找到", "无相关搜索结果")):
            log.info("XHS explicitly reports no matching notes")
            return False
        if attempt == 0:
            log.warning("搜索结果尚未加载，正在自动重新打开搜索页面（1/1）")
            page.wait_for_timeout(1000)
            _navigate_search(page, url)
            _random_delay(0.5, 1)
    _save_search_diagnostic(page)
    raise XHSSearchError("小红书搜索页面没有成功加载笔记，自动重试后仍未完成，并非确认没有相关笔记。请稍后重试；若小红书要求登录或安全验证，请完成后再采集。")


def _scroll_to_load_more(page: Page, target_count: int, max_scrolls: int = 30) -> int:
    """scroll down to load more search results, return current result count"""
    selectors = [
        "section.note-item",
        ".note-item",
        "a[href*='/explore/']",
    ]
    previous_count = max(len(page.query_selector_all(sel)) for sel in selectors)
    if previous_count >= target_count:
        return previous_count
    stalled_scrolls = 0
    for _ in range(max_scrolls):
        page.evaluate("window.scrollBy(0, window.innerHeight * 2)")
        _random_delay(0.8, 1.5)
        current_count = max(len(page.query_selector_all(sel)) for sel in selectors)
        if current_count >= target_count:
            return current_count
        stalled_scrolls = stalled_scrolls + 1 if current_count <= previous_count else 0
        previous_count = current_count
        if stalled_scrolls >= 3:
            break

    for sel in selectors:
        items = page.query_selector_all(sel)
        if items:
            return len(items)
    return 0


def _parse_note_card(card) -> Optional[SearchResult]:
    """parse a single note card element"""
    try:
        # find the explore link
        link_el = card.query_selector("a[href*='/explore/']")
        if not link_el:
            link_el = card.query_selector("a[href*='/discovery/item/']")
        if not link_el:
            # the card itself might be the link
            if card.evaluate("el => el.tagName") == "A":
                link_el = card
        if not link_el:
            return None

        href = link_el.get_attribute("href") or ""
        if not href or "/explore/" not in href:
            return None

        url = href if href.startswith("http") else f"{XHS_BASE}{href}"
        post_id = urlparse(href).path.rstrip("/").split("/")[-1]

        # extract title — check various elements within the card
        title = ""
        title_selectors = [
            ".title",
            "[class*='title']",
            "span",
            "[class*='desc']",
        ]
        for sel in title_selectors:
            el = card.query_selector(sel)
            if el:
                text = el.inner_text().strip()
                if text and len(text) > 2 and not re.fullmatch(r"\d+\s*(?:秒|分钟|小时|天)前|刚刚", text):
                    title = text
                    break
        if not title:
            # fallback: use first meaningful text from card
            full_text = card.inner_text().strip()
            lines = [l.strip() for l in full_text.split("\n") if l.strip() and len(l.strip()) > 2 and not re.fullmatch(r"\d+\s*(?:秒|分钟|小时|天)前|刚刚", l.strip())]
            title = lines[0] if lines else ""

        # extract author
        author_name = ""
        author_selectors = [
            ".author .name",
            "[class*='author'] [class*='name']",
            "[class*='name']",
            ".author",
            "[class*='author']",
        ]
        for sel in author_selectors:
            el = card.query_selector(sel)
            if el:
                text = el.inner_text().strip()
                if text and len(text) > 1 and len(text) < 30:
                    author_name = text
                    break

        # extract cover image
        img_el = card.query_selector("img")
        cover_url = img_el.get_attribute("src") or "" if img_el else ""

        return SearchResult(
            url=url,
            post_id=post_id,
            title=title,
            author_name=author_name,
            cover_url=cover_url,
        )
    except Exception:
        return None


def _detect_block(page: Page) -> Optional[str]:
    """detect if we're blocked or need verification"""
    for attempt in range(5):
        try:
            title = page.title().lower()
            html = page.content().lower()
            url = page.url.lower()
            break
        except PwError as exc:
            if "navigat" not in str(exc).lower():
                raise
            if attempt == 4:
                log.info("Page is still navigating; waiting for result elements instead")
                return None
            page.wait_for_timeout(300)

    if "captcha" in url or "安全验证" in title or "安全验证" in html:
        return "captcha_detected"
    if "验证" in html and ("滑块" in html or "点击" in html):
        return "captcha_detected"
    if "访问频繁" in html or "请稍后再试" in html:
        return "rate_limited"
    if "登录" in title or "login" in url:
        return "login_required"
    return None


def search(
    keyword: str,
    count: int = 20,
    sort: str = "general",
    headless: bool = True,
    user_data_dir: Optional[Path] = None,
) -> list[SearchResult]:
    """search xiaohongshu for the given keyword, return list of SearchResult"""
    config = get_config()
    if count <= 0:
        count = config.search_max_results

    profile_dir = str(user_data_dir or USER_DATA_DIR)
    profile_dir_path = Path(profile_dir)
    profile_dir_path.mkdir(parents=True, exist_ok=True)

    results: list[SearchResult] = []
    url = _build_search_url(keyword, sort)

    log.info("Searching XHS: keyword=%s, count=%d", keyword, count)

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            user_data_dir=profile_dir,
            channel=get_config().browser_channel,
            headless=headless,
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0.0.0 Safari/537.36"
            ),
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
            ],
        )
        page = context.new_page()

        try:
            return search_page(page, keyword, count=count, sort=sort, headless=headless)
        except XHSSearchError:
            raise
        except Exception:
            log.exception("Search failed for: %s", keyword)
            raise
        finally:
            context.close()

    return results


def search_page(page: Page, keyword: str, count: int = 20, sort: str = "general", headless: bool = True, reuse: bool = False) -> list[SearchResult]:
    """Search using an already-open page, without sharing Playwright across threads."""
    results = []
    url = _build_search_url(keyword, sort)
    log.info("Searching XHS: keyword=%s, count=%d", keyword, count)
    same_query = parse_qs(urlparse(page.url).query).get("keyword") == [keyword]
    if not (reuse and same_query and page.query_selector_all("section.note-item, .note-item")):
        _navigate_search(page, url)
    _random_delay(0.15, 0.35)

    blocked = _detect_block(page)
    if blocked == "captcha_detected":
        if not headless:
            log.info("Captcha page detected, waiting for manual solve (120s)...")
            for _ in range(120):
                time.sleep(1)
                if "captcha" not in page.url.lower():
                    log.info("Captcha solved, continuing")
                    blocked = None
                    break
            if blocked:
                raise XHSRateLimitError("Captcha timeout")
        else:
            raise XHSRateLimitError("Captcha detected, try --no-headless")
    if blocked == "rate_limited":
        raise XHSRateLimitError("Rate limited by XHS")
    if blocked == "login_required":
        raise XHSLoginRequiredError(
            "Login required. Run with headless=False to login first."
        )

    if not _ensure_search_results(page, url):
        log.warning("No results found for: %s", keyword)
        return results

    _scroll_to_load_more(page, count)
    # prioritize .note-item cards, fallback to bare links
    cards = page.query_selector_all("section.note-item, .note-item")
    if not cards:
        cards = page.query_selector_all("a[href*='/explore/']")

    for card in cards:
        parsed = _parse_note_card(card)
        if parsed and parsed.url not in {r.url for r in results}:
            results.append(parsed)
        if len(results) >= count:
            break

    log.info("Found %d results for: %s", len(results), keyword)

    return results


def search_batch(
    keywords: list[str],
    count_per: int = 20,
    headless: bool = True,
) -> dict[str, list[SearchResult]]:
    """search multiple keywords, return dict keyed by keyword"""
    all_results: dict[str, list[SearchResult]] = {}
    for i, kw in enumerate(keywords):
        log.info("[%d/%d] Searching: %s", i + 1, len(keywords), kw)
        try:
            results = search(kw, count=count_per, headless=headless)
            all_results[kw] = results
            if i < len(keywords) - 1:
                delay = random.uniform(5, 10)
                log.info("Waiting %.1fs before next keyword...", delay)
                time.sleep(delay)
        except XHSSearchError as e:
            log.error("Search failed for '%s': %s", kw, e)
            all_results[kw] = []
    return all_results