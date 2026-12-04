"""CLI connection recovery must not select the archived Kuzu runtime."""

from io import StringIO
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock
import sys

import pytest
from rich.console import Console

from codegraphcontext.cli import cli_helpers
from codegraphcontext.core.database import Neo4jConnectionError
from codegraphcontext.core.database_falkordb import FalkorDBUnavailableError


@pytest.mark.parametrize(
    "backend,error",
    [
        ("falkordb", FalkorDBUnavailableError("worker unavailable")),
        ("neo4j", Neo4jConnectionError("server unavailable")),
    ],
)
def test_connection_recovery_uses_ladybug_in_separate_runtime_path(monkeypatch, tmp_path, backend, error):
    source = tmp_path / "custom-store"
    ctx = SimpleNamespace(mode="global", database=backend, db_path=str(tmp_path / backend))
    failed = MagicMock()
    failed.get_driver.side_effect = error
    replacement = MagicMock()
    constructor = MagicMock(return_value=replacement)
    module = ModuleType("codegraphcontext.core.database_ladybug")
    module.LadybugDBManager = constructor
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setenv("CGC_RUNTIME_DB_PATH", str(source))
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", backend)
    monkeypatch.setenv("CGC_ALLOW_NEO4J_FALLBACK", "true")
    monkeypatch.setattr(cli_helpers, "ensure_first_run_bootstrap", lambda: None)
    monkeypatch.setattr(cli_helpers, "resolve_context", lambda *args, **kwargs: ctx)
    monkeypatch.setattr(cli_helpers, "get_database_manager", lambda **kwargs: failed)
    monkeypatch.setattr(cli_helpers, "GraphBuilder", MagicMock())
    monkeypatch.setattr(cli_helpers, "CodeFinder", MagicMock())
    monkeypatch.setattr(cli_helpers, "JobManager", MagicMock())
    output = StringIO()
    monkeypatch.setattr(cli_helpers, "console", Console(file=output, width=160))

    manager, _, _, _ = cli_helpers._initialize_services()

    assert manager is replacement
    constructor.assert_called_once_with(db_path=str(tmp_path / "custom-store.ladybugdb"))
    replacement.get_driver.assert_called_once()
    assert "LadybugDB fallback" in output.getvalue()


@pytest.mark.parametrize("source_name", ["falkordb", "falkordb.db", "neo4j", "custom.db"])
def test_fallback_path_preserves_context_directory(monkeypatch, tmp_path, source_name):
    monkeypatch.delenv("CGC_RUNTIME_DB_PATH", raising=False)
    ctx = SimpleNamespace(db_path=str(tmp_path / source_name))
    expected_name = "custom.db.ladybugdb" if source_name == "custom.db" else "ladybugdb"
    assert cli_helpers._ladybug_fallback_path(ctx) == str(tmp_path / expected_name)
