"""The embedded server must not outlive a CGC process that dies without cleanup (#1974)."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or sys.version_info < (3, 12),
    reason="FalkorDB Lite needs Unix and Python 3.12+",
)

OWNER = """
import sys, time
from codegraphcontext.core.database_falkordb import FalkorDBManager

FalkorDBManager._STARTUP_TIMEOUT_SEC = 30
manager = FalkorDBManager(db_path=sys.argv[1], socket_path=sys.argv[2])
manager.get_driver()
print(manager._process.pid, flush=True)
time.sleep(120)
"""


def _answers(client):
    import redis

    try:
        return client.ping()
    except redis.RedisError:
        return False


def _wait_until_stopped(socket_path, timeout=20):
    import redis

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # A fresh client per probe: a pooled connection would keep the server in use.
        client = redis.Redis(unix_socket_path=socket_path)
        try:
            if not _answers(client):
                return True
        finally:
            client.close()
        time.sleep(0.5)
    return False


@pytest.fixture
def owner(tmp_path):
    """A real CGC process that owns a real embedded server."""
    pytest.importorskip("redislite.falkordb_client")
    import redis

    # Not under tmp_path: on macOS that exceeds the 104-byte limit for Unix socket paths.
    socket_dir = tempfile.mkdtemp(prefix="cgc-", dir="/tmp")
    socket_path = os.path.join(socket_dir, "f.sock")
    process = subprocess.Popen(
        [sys.executable, "-c", OWNER, str(tmp_path / "f.db"), socket_path],
        stdout=subprocess.PIPE,
        text=True,
    )
    worker_pid = None
    try:
        worker_pid = int(process.stdout.readline())
        yield process, socket_path, worker_pid
    finally:
        process.kill()
        process.wait()
        process.stdout.close()
        try:
            redis.Redis(unix_socket_path=socket_path).shutdown(nosave=True)
        except redis.RedisError:
            pass
        if worker_pid is not None:
            try:
                os.kill(worker_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        shutil.rmtree(socket_dir, ignore_errors=True)


@pytest.mark.parametrize("signum", [signal.SIGTERM, getattr(signal, "SIGKILL", None)])
def test_server_stops_when_its_owner_is_killed(owner, signum):
    process, socket_path, _ = owner

    process.send_signal(signum)
    process.wait()

    assert _wait_until_stopped(socket_path), "redis-server outlived the CGC process that started it"


def test_server_stops_when_the_worker_is_signalled_before_its_owner(owner):
    """A client that signals the whole process group reaches the worker too."""
    process, socket_path, worker_pid = owner

    os.kill(worker_pid, signal.SIGTERM)
    time.sleep(1)
    process.send_signal(signal.SIGTERM)
    process.wait()

    assert _wait_until_stopped(socket_path), "redis-server outlived both its worker and its owner"


def test_server_stays_up_until_other_clients_leave(owner):
    import redis

    process, socket_path, _ = owner
    borrower = redis.Redis(unix_socket_path=socket_path)
    assert borrower.ping()

    process.kill()
    process.wait()
    time.sleep(4)
    still_serving = _answers(borrower)
    borrower.close()

    assert still_serving, "a second CGC process lost the server it was using"
    assert _wait_until_stopped(socket_path), "redis-server outlived its last client"
