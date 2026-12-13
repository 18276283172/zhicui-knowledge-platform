import json
import subprocess
import sys
import threading
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from src.search.browser_profile import BrowserProfileLease, BUSY_MESSAGE
from webui.browser_worker import BrowserWorker


def test_profile_lock_prevents_another_process_and_releases_on_close(tmp_path):
    path = tmp_path / 'browser.lock'
    code = 'from src.search.browser_profile import BrowserProfileLease; import sys; BrowserProfileLease(sys.argv[1]).acquire()'
    with BrowserProfileLease(path):
        blocked = subprocess.run([sys.executable, '-c', code, str(path)], capture_output=True)
        assert blocked.returncode != 0
    released = subprocess.run([sys.executable, '-c', code, str(path)], capture_output=True)
    assert released.returncode == 0, released.stderr.decode(errors='replace')


def test_failed_launch_releases_profile_and_reports_code21_clearly(tmp_path):
    worker = BrowserWorker()
    worker.profile_lease = BrowserProfileLease(tmp_path / 'browser.lock')
    with patch.object(worker, '_launch', side_effect=RuntimeError('BrowserType.launch_persistent_context exitCode=21')):
        with pytest.raises(RuntimeError, match='login_xhs') as error:
            worker._open()
    assert str(error.value) == BUSY_MESSAGE
    with BrowserProfileLease(tmp_path / 'browser.lock'):
        pass


def test_closed_browser_is_reopened_instead_of_reused(tmp_path):
    worker = BrowserWorker()
    worker.profile_lease = BrowserProfileLease(tmp_path / 'browser.lock')
    old_context = worker.context = MagicMock()
    worker.page = MagicMock()
    worker.page.is_closed.return_value = True
    try:
        with patch.object(worker, '_launch') as launch:
            worker._open()
        old_context.close.assert_called_once()
        launch.assert_called_once()
    finally:
        worker._close()


def test_web_release_refuses_to_interrupt_search_and_releases_when_idle():
    from webui.server import APIHandler, AppServer
    lock = threading.Lock()
    browser = MagicMock()
    server = AppServer(('127.0.0.1', 0), APIHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    request = Request(f'http://127.0.0.1:{server.server_port}/api/browser/release', data=b'{}', headers={'Content-Type': 'application/json'})
    try:
        with patch('webui.server._XHS_SEARCH_LOCK', lock), patch('webui.server._XHS_BROWSER', browser):
            lock.acquire()
            with pytest.raises(HTTPError) as error:
                urlopen(request, timeout=2)
            assert error.value.code == 409
            browser.close.assert_not_called()
            lock.release()
            with urlopen(request, timeout=2) as response:
                assert json.load(response) == {'released': True}
            browser.close.assert_called_once()
            assert not lock.locked()
    finally:
        if lock.locked():
            lock.release()
        server.shutdown()
        server.server_close()


def test_manual_login_requests_release_before_launching():
    import login_xhs
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'{"released":true}'
    with patch.object(login_xhs, 'urlopen', return_value=response) as send:
        login_xhs.release_web_browser()
    assert send.call_args.args[0].full_url == 'http://127.0.0.1:8080/api/browser/release'


def test_explicit_close_invalidates_preview_cache():
    worker = BrowserWorker(idle_seconds=1000)
    worker.cache[('old login', 1)] = (0, [])
    with patch.object(worker, '_close'):
        worker._submit('close')
    assert worker.cache == {}
