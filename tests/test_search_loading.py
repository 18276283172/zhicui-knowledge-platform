from unittest.mock import MagicMock, patch

import pytest

from src.search.searcher import _ensure_search_results, XHSSearchError, XHSLoginRequiredError, XHSRateLimitError


def test_slow_results_reload_once_and_succeed():
    page=MagicMock()
    with patch('src.search.searcher._wait_for_results',side_effect=[False,True]), \
         patch('src.search.searcher._detect_block',return_value=None), \
         patch('src.search.searcher._visible_search_text',return_value=''), \
         patch('src.search.searcher._navigate_search') as navigate, \
         patch('src.search.searcher._random_delay'):
        assert _ensure_search_results(page,'https://www.xiaohongshu.com/search_result')
    navigate.assert_called_once()


@pytest.mark.parametrize('block,error',[('login_required',XHSLoginRequiredError),('captcha_detected',XHSRateLimitError)])
def test_late_login_or_verification_is_reported_after_wait(block,error):
    with patch('src.search.searcher._wait_for_results',return_value=False), \
         patch('src.search.searcher._detect_block',return_value=block), \
         patch('src.search.searcher._save_search_diagnostic'):
        with pytest.raises(error):
            _ensure_search_results(MagicMock(),'url')


def test_explicit_empty_result_is_not_retried():
    with patch('src.search.searcher._wait_for_results',return_value=False), \
         patch('src.search.searcher._detect_block',return_value=None), \
         patch('src.search.searcher._visible_search_text',return_value='没有找到相关笔记'), \
         patch('src.search.searcher._navigate_search') as navigate:
        assert not _ensure_search_results(MagicMock(),'url')
    navigate.assert_not_called()


def test_blank_page_is_not_reported_as_empty_keyword():
    with patch('src.search.searcher._wait_for_results',return_value=False), \
         patch('src.search.searcher._detect_block',return_value=None), \
         patch('src.search.searcher._visible_search_text',return_value=''), \
         patch('src.search.searcher._navigate_search'), \
         patch('src.search.searcher._random_delay'), \
         patch('src.search.searcher._save_search_diagnostic'):
        with pytest.raises(XHSSearchError,match='没有成功加载'):
            _ensure_search_results(MagicMock(),'url')


def test_login_popup_is_reported_without_login_page_redirect():
    with patch('src.search.searcher._wait_for_results',return_value=False), \
         patch('src.search.searcher._detect_block',return_value=None), \
         patch('src.search.searcher._visible_search_text',return_value='扫码登录 手机号登录'), \
         patch('src.search.searcher._save_search_diagnostic'):
        with pytest.raises(XHSLoginRequiredError,match='登录窗口'):
            _ensure_search_results(MagicMock(),'url')
