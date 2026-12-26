import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from interface_lock import is_pid_alive


@pytest.mark.skipif(os.name != 'nt', reason='Windows process handle lifetime')
def test_exited_process_is_stale_even_while_parent_retains_handle():
    assert is_pid_alive(os.getpid())
    with subprocess.Popen([sys.executable, '-c', 'pass']) as child:
        child.wait(timeout=10)
        assert not is_pid_alive(child.pid)
