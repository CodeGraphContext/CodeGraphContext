from unittest.mock import MagicMock
from types import SimpleNamespace
import signal
import subprocess
import sys

import pytest

from codegraphcontext.core import falkor_worker
from codegraphcontext.core.database_falkordb import FalkorDBManager


def test_worker_signal_saves_embedded_database_before_exiting(monkeypatch):
    database = MagicMock(spec=["execute_command", "select_graph"])
    monkeypatch.setattr(falkor_worker, "db_instance", database)

    with pytest.raises(SystemExit) as exc_info:
        falkor_worker.handle_signal(15, None)

    assert exc_info.value.code == 0
    database.execute_command.assert_called_once_with("SAVE")


@pytest.mark.parametrize("health_failure", [True, False])
def test_worker_failure_shuts_down_redis_it_started(tmp_path, monkeypatch, health_failure):
    """The Redis daemon must not survive a failed worker's health check."""
    database = MagicMock(spec=["execute_command", "select_graph"])
    if health_failure:
        database.select_graph.return_value.query.side_effect = RuntimeError("unknown command GRAPH.QUERY")
    monkeypatch.setenv("FALKORDB_PATH", str(tmp_path / "graph.db"))
    monkeypatch.setenv("FALKORDB_SOCKET_PATH", str(tmp_path / "graph.sock"))
    monkeypatch.setattr(falkor_worker, "is_port_in_use", lambda *args: False)
    monkeypatch.setattr(falkor_worker, "db_instance", None)
    monkeypatch.setitem(sys.modules, "redislite.falkordb_client", SimpleNamespace(FalkorDB=lambda *a, **k: database))
    monkeypatch.setattr(falkor_worker.time, "sleep", MagicMock(side_effect=RuntimeError("forced worker failure")))
    with pytest.raises(SystemExit) as exc_info:
        falkor_worker.run_worker()
    assert exc_info.value.code == (2 if health_failure else 1)
    database.execute_command.assert_called_once_with("SAVE")
    assert falkor_worker.db_instance is None


@pytest.mark.skipif(sys.platform == "win32", reason="FalkorDB Lite needs Unix")
def test_orphaned_server_is_stopped_when_redislite_leaves_it_running(monkeypatch):
    """redislite skips its shutdown if a client connects while it is closing."""
    server = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    database = SimpleNamespace(client=SimpleNamespace(pid=server.pid), close=MagicMock())
    monkeypatch.setattr(falkor_worker, "db_instance", database)
    try:
        falkor_worker._stop_orphaned_server()

        assert server.wait(timeout=10) == -signal.SIGTERM
    finally:
        server.kill()
        server.wait()
    database.close.assert_called_once_with()
    assert falkor_worker.db_instance is None


def test_manager_shutdown_saves_server_before_terminating_worker(monkeypatch):
    import redis

    manager = object.__new__(FalkorDBManager)
    manager.socket_path = "/tmp/falkordb.sock"
    manager._process = MagicMock()
    manager._process.poll.return_value = None
    redis_client = MagicMock()
    redis_client.shutdown.side_effect = redis.ConnectionError("server closed connection")
    monkeypatch.setattr(redis, "Redis", MagicMock(return_value=redis_client))

    manager.shutdown()

    redis.Redis.assert_called_once_with(unix_socket_path="/tmp/falkordb.sock")
    redis_client.shutdown.assert_called_once_with(save=True)
    manager._process.terminate.assert_called_once()


def test_falkordb_close_driver_acquires_lock():
    import threading
    from codegraphcontext.core.database_falkordb_remote import FalkorDBRemoteManager

    class TrackingLock:
        def __init__(self):
            self._lock = threading.Lock()
            self.enter_count = 0

        def __enter__(self):
            self.enter_count += 1
            return self._lock.__enter__()

        def __exit__(self, *args):
            return self._lock.__exit__(*args)

    embedded = object.__new__(FalkorDBManager)
    embedded._lock = TrackingLock()
    embedded._driver = MagicMock()
    embedded._graphs = {"codegraph": MagicMock()}
    embedded._process = None
    embedded.close_driver(teardown=False)
    assert embedded._lock.enter_count == 1
    assert embedded._driver is None
    assert embedded._graphs == {}

    remote = object.__new__(FalkorDBRemoteManager)
    remote._lock = TrackingLock()
    remote._driver = MagicMock()
    remote._graphs = {"codegraph": MagicMock()}
    remote.close_driver()
    assert remote._lock.enter_count == 1
    assert remote._driver is None
    assert remote._graphs == {}
