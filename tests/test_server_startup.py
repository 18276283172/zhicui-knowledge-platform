import errno
from unittest.mock import patch

import pytest
from webui import server
from webui import collaboration


def test_real_port_conflict_has_actionable_message_without_traceback(capsys):
    existing = server.AppServer(('0.0.0.0', 0), server.APIHandler)
    try:
        with patch.object(server.sys, 'argv', ['server.py', '--port', str(existing.server_port)]):
            assert server.main() == 1
    finally:
        existing.server_close()
    output = capsys.readouterr().out
    assert '已被占用' in output
    assert 'PyCharm' in output
    assert 'http://localhost:' in output
    assert 'Traceback' not in output


def test_other_bind_errors_are_not_misreported_as_port_conflicts():
    with patch.object(collaboration, 'CollaborationServer', side_effect=OSError(errno.EACCES, 'denied')):
        with pytest.raises(OSError) as error:
            server.main()
    assert error.value.errno == errno.EACCES
