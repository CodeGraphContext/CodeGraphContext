from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.database_falkordb import (
    FalkorDBManager,
    FalkorDBSessionWrapper,
    FalkorDBUnavailableError,
)


def test_run_translates_single_unique_constraint_to_graph_constraint():
    graph = MagicMock()
    graph.name = "g"
    session = FalkorDBSessionWrapper(graph)

    session.run("CREATE CONSTRAINT repository_path IF NOT EXISTS FOR (r:Repository) REQUIRE r.path IS UNIQUE")

    graph.execute_command.assert_called_once_with(
        "GRAPH.CONSTRAINT",
        "CREATE",
        "g",
        "UNIQUE",
        "NODE",
        "Repository",
        "PROPERTIES",
        1,
        "path",
    )


def test_run_translates_composite_unique_constraint_to_graph_constraint():
    graph = MagicMock()
    graph.name = "g"
    session = FalkorDBSessionWrapper(graph)

    session.run(
        "CREATE CONSTRAINT function_unique IF NOT EXISTS FOR (f:Function) "
        "REQUIRE (f.name, f.path, f.line_number) IS UNIQUE"
    )

    graph.execute_command.assert_called_once_with(
        "GRAPH.CONSTRAINT",
        "CREATE",
        "g",
        "UNIQUE",
        "NODE",
        "Function",
        "PROPERTIES",
        3,
        "name",
        "path",
        "line_number",
    )


def test_run_keeps_regular_queries_on_graph_query():
    graph = MagicMock()
    graph.name = "g"
    graph.query.return_value = MagicMock(result_set=[])
    session = FalkorDBSessionWrapper(graph)

    session.run("MATCH (n) RETURN count(n) AS c")

    graph.query.assert_called_once()
    graph.execute_command.assert_not_called()


def test_startup_failure_for_one_path_does_not_disable_another_path(tmp_path, monkeypatch):
    monkeypatch.setattr(FalkorDBManager, "_instance", None)
    monkeypatch.setattr(FalkorDBManager, "_process", None)
    monkeypatch.setattr(FalkorDBManager, "_driver", None)
    monkeypatch.setattr(FalkorDBManager, "_graphs", {})
    monkeypatch.setattr(FalkorDBManager, "_failed_configurations", set())

    unavailable = FalkorDBManager(db_path=str(tmp_path / "unavailable" / "falkordb.db"))
    monkeypatch.setattr(
        unavailable,
        "_ensure_server_running",
        MagicMock(side_effect=FalkorDBUnavailableError("test startup failure")),
    )

    with pytest.raises(FalkorDBUnavailableError, match="test startup failure"):
        unavailable.get_driver()

    available = FalkorDBManager(db_path=str(tmp_path / "available" / "falkordb.db"))
    graph = MagicMock()
    available._driver = MagicMock()
    available._graphs = {available.graph_name: graph}

    assert available.get_driver().graph is graph


def test_factory_retries_falkordb_for_a_different_database_path(monkeypatch):
    from codegraphcontext import core
    from codegraphcontext.core import database_falkordb, database_kuzu

    class FallbackKuzuManager:
        def __init__(self, db_path):
            self.db_path = db_path

    class PathScopedFalkorManager:
        def __init__(self, db_path):
            self.db_path = db_path

        def get_driver(self):
            if self.db_path == "/repo/failed/falkordb":
                raise FalkorDBUnavailableError("test startup failure")

    monkeypatch.setenv("DEFAULT_DATABASE", "falkordb")
    monkeypatch.delenv("CGC_RUNTIME_DB_TYPE", raising=False)
    monkeypatch.setattr(core, "_FALKORDB_DISABLED", False)
    monkeypatch.setattr(core, "_is_falkordb_available", lambda: True)
    monkeypatch.setattr(core, "_is_kuzudb_available", lambda: True)
    monkeypatch.setattr(database_falkordb, "FalkorDBManager", PathScopedFalkorManager)
    monkeypatch.setattr(database_kuzu, "KuzuDBManager", FallbackKuzuManager)

    assert isinstance(core.get_database_manager("/repo/failed/falkordb"), FallbackKuzuManager)
    assert isinstance(core.get_database_manager("/repo/working/falkordb"), PathScopedFalkorManager)


@pytest.mark.parametrize("read_only, method", [(False, "query"), (True, "ro_query")])
def test_run_sends_no_nul_characters(read_only, method):
    graph = MagicMock()
    rows = [{"name": 'bar("\0")', "args": ["\0a", 1, None], "path": "a.py", "line": 3}]
    FalkorDBSessionWrapper(graph, read_only=read_only).run("UNWIND $batch AS row RETURN row", batch=rows, other="\0")
    getattr(graph, method).assert_called_once_with(
        "UNWIND $batch AS row RETURN row",
        {"batch": [{"name": 'bar("")', "args": ["a", 1, None], "path": "a.py", "line": 3}], "other": ""},
    )
    assert rows[0]["name"] == 'bar("\0")'
