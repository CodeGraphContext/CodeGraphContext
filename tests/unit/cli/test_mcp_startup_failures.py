from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from codegraphcontext.cli import main


def test_mcp_lock_conflict_is_actionable_and_closes_loop(monkeypatch):
    monkeypatch.setattr(main, "_load_credentials", lambda: None)
    monkeypatch.setattr(main, "MCPServer", MagicMock(side_effect=RuntimeError(
        "IO exception: Could not set lock on file /tmp/db: Resource temporarily unavailable"
    )))
    loop = MagicMock()
    monkeypatch.setattr(main.asyncio, "new_event_loop", lambda: loop)
    monkeypatch.setattr(main.asyncio, "set_event_loop", lambda value: None)
    result = CliRunner().invoke(main.app, ["mcp", "start"])
    assert result.exit_code == 1
    assert "already in use" in result.output
    assert "gateway" in result.output and "separate database path" in result.output
    assert "Traceback" not in result.output
    loop.close.assert_called_once()


@pytest.mark.parametrize("message", ["native engine failed", "clock skew"])
def test_unrelated_runtime_errors_keep_their_diagnostics(monkeypatch, message):
    monkeypatch.setattr(main, "_load_credentials", lambda: None)
    monkeypatch.setattr(main, "MCPServer", MagicMock(side_effect=RuntimeError(message)))
    result = CliRunner().invoke(main.app, ["mcp", "start"])
    assert isinstance(result.exception, RuntimeError)
    assert str(result.exception) == message
