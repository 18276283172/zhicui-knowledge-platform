import json
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from unittest.mock import MagicMock, patch

import pytest
from playwright.sync_api import Error as PwError
from src.search.searcher import _detect_block
from src.models import SearchResult
from webui.server import APIHandler, AppServer


def test_navigation_is_retried_without_losing_login_detection():
    page = MagicMock()
    page.url = 'https://www.xiaohongshu.com/login'
    page.title.return_value = '登录'
    page.content.side_effect = [PwError('Unable to retrieve content because the page is navigating'), '<html>登录</html>']
    assert _detect_block(page) == 'login_required'
    assert page.content.call_count == 2


def test_closed_browser_error_is_not_hidden():
    page = MagicMock()
    page.content.side_effect = PwError('Target page, context or browser has been closed')
    with pytest.raises(PwError, match='closed'):
        _detect_block(page)


@pytest.fixture
def app_url():
    server = AppServer(('127.0.0.1', 0), APIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}'
    server.shutdown()
    server.server_close()
    thread.join(2)


@pytest.mark.parametrize('use_json', [True, False])
def test_capture_receives_keyword_and_count(app_url, use_json):
    target = app_url + '/api/pipeline'
    payload = {'keyword': 'lol s16', 'count': 2}
    if use_json:
        request = Request(target, data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
    else:
        request = Request(target + '?keyword=lol%20s16&count=2', data=b'', method='POST')
    note = SearchResult(url='https://www.xiaohongshu.com/explore/test', post_id='test', title='example', author_name='')
    with patch('webui.server._XHS_BROWSER.search', return_value=[note]) as search:
        with urlopen(request, timeout=3) as response:
            data = json.load(response)
    search.assert_called_once_with('lol s16', 2)
    assert data['results_found'] == 1


def test_slow_search_does_not_block_homepage(app_url):
    started, release = threading.Event(), threading.Event()
    def slow_search(*args):
        started.set()
        release.wait(5)
        return []
    with patch.object(APIHandler, '_run_search', side_effect=slow_search):
        with ThreadPoolExecutor() as executor:
            def request_search():
                with urlopen(app_url + '/api/search?query=test', timeout=5) as response:
                    return json.load(response)
            future = executor.submit(request_search)
            assert started.wait(2)
            try:
                with urlopen(app_url + '/', timeout=1) as response:
                    assert response.status == 200
            finally:
                release.set()
            assert future.result(timeout=2)['results'] == []

from playwright.sync_api import TimeoutError as PwTimeout
from src.search.searcher import _navigate_search, _scroll_to_load_more, XHSSearchError


def test_navigation_retries_a_temporary_connection_timeout():
    page = MagicMock()
    page.url = 'about:blank'
    page.goto.side_effect = [PwTimeout('connection timeout'), None]
    _navigate_search(page, 'https://www.xiaohongshu.com/search_result?keyword=test')
    assert page.goto.call_count == 2
    assert all(call.kwargs['wait_until'] == 'commit' for call in page.goto.call_args_list)


def test_committed_navigation_can_continue_to_result_wait():
    page = MagicMock()
    page.url = 'https://www.xiaohongshu.com/search_result?keyword=test'
    page.goto.side_effect = PwTimeout('page is still loading')
    _navigate_search(page, page.url)
    assert page.goto.call_count == 1


def test_repeated_connection_timeout_has_actionable_error():
    page = MagicMock()
    page.url = 'about:blank'
    page.goto.side_effect = PwTimeout('connection timeout')
    with pytest.raises(XHSSearchError, match='重试'):
        _navigate_search(page, 'https://www.xiaohongshu.com/search_result?keyword=test')
    assert page.goto.call_count == 2


def test_scroll_skips_when_enough_cards_already_exist():
    page = MagicMock()
    page.query_selector_all.return_value = [object(), object(), object()]
    assert _scroll_to_load_more(page, 3) == 3
    page.evaluate.assert_not_called()


def test_scroll_stops_when_no_more_results_are_loaded():
    page = MagicMock()
    page.query_selector_all.return_value = [object()]
    with patch('src.search.searcher._random_delay'):
        assert _scroll_to_load_more(page, 3) == 1
    assert page.evaluate.call_count == 3
