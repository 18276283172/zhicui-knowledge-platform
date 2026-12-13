"""Read the signed-in user's favorites from the visible Xiaohongshu profile."""
import re
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from src.models import SearchResult

ORIGIN = "https://www.xiaohongshu.com"
NOTE_PATH = re.compile(r"/(?:explore|discovery/item|user/profile/[a-fA-F0-9]{24})/([a-fA-F0-9]{24})/?")
PROFILE_PATH = re.compile(r"/user/profile/([a-fA-F0-9]{24})/?")
CARD_SELECTOR = "section.note-item, .note-item"
PRIMARY_TABS = ".xhs-user-page-primary-tabs .reds-tab-item"
PROFILE_PANELS = ".user-page .feeds-tab-container > .transform-container > .tab-content-item"
FAVORITES_FEED_PATH = "/api/sns/web/v2/note/collect/page"
MAX_CARDS = 120
MAX_SCROLLS = 8
UNTITLED_NOTE = "未命名笔记"


class FavoritesUnavailable(RuntimeError):
    pass


def _site_url(href, path_pattern):
    url = urlsplit(urljoin(ORIGIN, href))
    match = path_pattern.fullmatch(url.path)
    if url.scheme != "https" or url.netloc not in ("www.xiaohongshu.com", "xiaohongshu.com") or not match:
        return None
    return match[1].lower(), url._replace(fragment="").geturl()


def favorite_note_url(href):
    return _site_url(href, NOTE_PATH)


def _check_guest_or_block(page):
    text = page.locator("body").inner_text(timeout=1500)
    if "captcha" in page.url.lower() or any(word in text for word in ("拖动滑块", "访问频繁", "请完成安全验证")):
        raise FavoritesUnavailable("小红书要求安全验证或暂时限制访问。请通过小红书连接处理后再同步。")
    if "/login" in urlsplit(page.url).path or any(word in text for word in ("扫码登录", "手机号登录")):
        raise FavoritesUnavailable("请先在知萃的「小红书连接」中扫码登录。")


def _favorites_profile_url(url):
    profile = urlsplit(url)
    query = dict(parse_qsl(profile.query, keep_blank_values=True))
    query.update(tab="fav", subTab="note")
    return profile._replace(query=urlencode(query), fragment="").geturl()


def _cards(panel):
    return panel.locator(CARD_SELECTOR).evaluate_all(
        """(cards, pathPattern) => {
            const notePath = new RegExp('^' + pathPattern + '$');
            return cards.flatMap(card => {
                if (!card.getClientRects().length || card.closest('[aria-hidden="true"]')) return [];
                const links = [...card.querySelectorAll('a[href]')].filter(a =>
                    a.protocol === 'https:' && ['www.xiaohongshu.com', 'xiaohongshu.com'].includes(a.host)
                    && notePath.test(a.pathname));
                const link = links.find(a => a.href.includes('xsec_token=')) || links[0];
                if (!link) return [];
                // The profile can defer rendering card text until it scrolls into view.
                const text = selector => (card.querySelector(selector)?.textContent || '').trim();
                return [{href: link.href,
                    title: text('.footer .title') || text('.title') || text('[class*="title"]'),
                    author: text('.author .name') || text('.author')}];
            });
        }""",
        NOTE_PATH.pattern,
    )


def scan_favorites(page, known_ids):
    try:
        page.goto(ORIGIN + "/explore", wait_until="domcontentloaded", timeout=15000)
        own_profile = page.locator('a[href*="/user/profile/"]:visible').filter(has_text=re.compile(r"^\s*我\s*$")).first
        try:
            own_profile.wait_for(timeout=9000)
        except PlaywrightTimeout:
            _check_guest_or_block(page)
            raise FavoritesUnavailable("未找到小红书个人主页。请检查登录状态后重试。") from None
        profile = _site_url(own_profile.get_attribute("href") or "", PROFILE_PATH)
        if not profile:
            raise FavoritesUnavailable("无法识别已登录的小红书个人主页。")
        # Use the route exposed by the web UI once the favorites tab is selected.
        # This also avoids a tab click being lost during client-side hydration.
        feed_loaded = False

        def on_response(response):
            nonlocal feed_loaded
            url = urlsplit(response.url)
            host = url.hostname or ""
            if response.ok and (host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com")) and url.path == FAVORITES_FEED_PATH:
                feed_loaded = True

        page.on("response", on_response)
        page.goto(_favorites_profile_url(profile[1]), wait_until="domcontentloaded", timeout=15000)
        opened = _site_url(page.url, PROFILE_PATH)
        if not opened or opened[0] != profile[0]:
            _check_guest_or_block(page)
            raise FavoritesUnavailable("无法打开当前登录账号的个人主页。")
        tabs = page.locator(PRIMARY_TABS)
        favorites_tab = tabs.filter(has_text=re.compile(r"^\s*收藏\s*$")).and_(page.locator(".active"))
        favorites_tab.wait_for(timeout=12000)
        tab_index = favorites_tab.evaluate(
            "tab => [...tab.parentElement.children].filter(el => el.matches('.reds-tab-item')).indexOf(tab)"
        )
        if tab_index < 0:
            raise FavoritesUnavailable("找不到小红书收藏对应的内容区。")
        panel = page.locator(PROFILE_PANELS).nth(tab_index)
        panel.wait_for(state="attached", timeout=10000)
        deadline = time.monotonic() + 15
        empty = panel.locator(".empty-text").filter(has_text=re.compile(r"暂无收藏|还没有收藏|没有收藏笔记")).first
        while time.monotonic() < deadline:
            cards = _cards(panel)
            if cards:
                break
            if feed_loaded and empty.is_visible() and not panel.locator(".feeds-loading.active").is_visible():
                return profile[0], []
            page.wait_for_timeout(350)
        else:
            _check_guest_or_block(page)
            raise FavoritesUnavailable("收藏列表没有加载完成，请稍后重试。")

        results = {}
        for scroll in range(MAX_SCROLLS + 1):
            previous_count = len(results)
            for item in cards:
                note = favorite_note_url(item["href"])
                if note and note[0] not in results:
                    results[note[0]] = SearchResult(
                        url=note[1], post_id=note[0], title=item["title"][:200] or UNTITLED_NOTE,
                        author_name=item["author"][:100],
                    )
                if len(results) >= MAX_CARDS:
                    break
            if len(results) >= MAX_CARDS or (scroll and len(results) == previous_count):
                break
            if scroll and any(note_id in known_ids for note_id in results):
                break
            if scroll < MAX_SCROLLS:
                page.mouse.wheel(0, 1300)
                page.wait_for_timeout(950)
                cards = _cards(panel)
        if not results:
            raise FavoritesUnavailable("收藏页已打开，但没有识别到笔记链接。")
        return profile[0], list(results.values())
    except PlaywrightTimeout:
        _check_guest_or_block(page)
        raise FavoritesUnavailable("小红书收藏页加载超时，请稍后重试。") from None
