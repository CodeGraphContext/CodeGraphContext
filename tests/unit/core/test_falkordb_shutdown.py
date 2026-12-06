import threading
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core import falkor_worker
from codegraphcontext.core.database_falkordb import FalkorDBManager


def test_worker_signal_saves_embedded_database_before_exiting(monkeypatch):
    database = MagicMock()
    monkeypatch.setattr(falkor_worker, "db_instance", database)

    with pytest.raises(SystemExit) as exc_info:
        falkor_worker.handle_signal(15, None)

    assert exc_info.value.code == 0
    database.shutdown.assert_called_once_with(save=True)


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


def test_failed_start_stops_worker_and_preserves_startup_error(monkeypatch):
    manager = object.__new__(FalkorDBManager)
    manager._lock = threading.Lock()
    manager._driver = None
    manager._graphs = {}
    manager.graph_name = "codegraph"
    manager._configuration_key = ("/tmp/falkordb.db", "/tmp/falkordb.sock")
    FalkorDBManager._failed_configurations.discard(manager._configuration_key)

    shutdown = MagicMock()
    monkeypatch.setattr(manager, "shutdown", shutdown)
    monkeypatch.setattr(
        FalkorDBManager,
        "_ensure_server_running",
        MagicMock(side_effect=RuntimeError("database initialization failed")),
    )

    try:
        with pytest.raises(RuntimeError, match="database initialization failed"):
            manager.get_driver()

        shutdown.assert_called_once_with()
        assert manager._driver is None
        assert manager._graphs == {}
        assert manager._configuration_key in FalkorDBManager._failed_configurations
    finally:
        FalkorDBManager._failed_configurations.discard(manager._configuration_key)
