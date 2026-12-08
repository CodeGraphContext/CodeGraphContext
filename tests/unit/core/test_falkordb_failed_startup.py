import threading
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.database_falkordb import FalkorDBManager, FalkorDBUnavailableError


@pytest.mark.parametrize("error", [
    FalkorDBUnavailableError("health check failed"),
    RuntimeError("worker initialization failed"),
    ImportError("client import failed"),
])
def test_failed_startup_stops_owned_worker(error, tmp_path, monkeypatch):
    manager = object.__new__(FalkorDBManager)
    manager._lock = threading.Lock()
    manager._driver = None
    manager._graphs = {}
    manager._configuration_key = (str(tmp_path), "socket")
    manager.graph_name = "codegraph"
    monkeypatch.setattr(FalkorDBManager, "_failed_configurations", set())
    monkeypatch.setattr(manager, "_ensure_server_running", MagicMock(side_effect=error))
    monkeypatch.setattr(manager, "shutdown", MagicMock())
    with pytest.raises((ValueError, RuntimeError), match="failed|missing"):
        manager.get_driver()
    manager.shutdown.assert_called_once()
    assert manager._driver is None and manager._graphs == {}


def test_failed_startup_does_not_stop_a_borrowed_server(monkeypatch):
    import redis

    manager = object.__new__(FalkorDBManager)
    manager._process = None
    manager._driver = MagicMock()
    manager._graphs = {"codegraph": object()}
    connection = MagicMock()
    monkeypatch.setattr(redis, "Redis", connection)
    driver = manager._driver
    manager._abort_startup()
    connection.assert_not_called()
    driver.connection.connection_pool.disconnect.assert_called_once()
    assert manager._driver is None and manager._graphs == {}
