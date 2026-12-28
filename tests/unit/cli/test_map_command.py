"""`cgc map` CLI wiring and validation (#1976)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from typer.testing import CliRunner

from codegraphcontext.cli import main as cli
import codegraphcontext.tools.repository_map as repository_map


runner = CliRunner()


def _payload():
    return {
        "repository": "/repo",
        "budget": 4000,
        "estimated_tokens": 120,
        "truncated": False,
        "focus": None,
        "ranking": {"algorithm": "pagerank+weighted-indegree", "files_considered": 2},
        "files": [
            {"path": "src/a.py", "score": 1.0, "rank": 1, "reasons": ["central"],
             "symbols": [{"name": "alpha", "type": "Function", "line": 1, "score": 1.0, "in": 2, "out": 0}]},
        ],
        "relationships": [],
        "warnings": [],
        "omitted": {"files": 0, "symbols": 0, "relationships": 0},
    }


def _install(monkeypatch, builder):
    db = SimpleNamespace(close_driver=lambda: None)
    monkeypatch.setattr(cli, "_load_credentials", lambda: None)
    monkeypatch.setattr(cli, "_initialize_services", lambda context: (db, object(), object(), None))
    monkeypatch.setattr(repository_map, "build_repository_map", builder)


def test_invalid_format_fails_before_opening_the_database(monkeypatch):
    monkeypatch.setattr(cli, "_load_credentials", lambda: None)

    def boom(context):
        raise AssertionError("services must not be initialized for an invalid format")

    monkeypatch.setattr(cli, "_initialize_services", boom)
    result = runner.invoke(cli.app, ["map", ".", "--format", "xml"])
    assert result.exit_code == 1
    assert "json" in result.output and "text" in result.output


def test_json_output_is_the_payload(monkeypatch):
    _install(monkeypatch, lambda *args, **kwargs: _payload())
    result = runner.invoke(cli.app, ["map", ".", "--format", "json", "--budget", "4000"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == _payload()


def test_text_output_is_rendered(monkeypatch):
    _install(monkeypatch, lambda *args, **kwargs: _payload())
    result = runner.invoke(cli.app, ["map", ".", "--format", "text"])
    assert result.exit_code == 0, result.output
    assert "Repository map:" in result.output
    assert "src/a.py" in result.output
    assert "alpha" in result.output


def test_text_preserves_bracketed_paths_and_ranking_reasons(monkeypatch):
    payload = _payload()
    payload["files"][0]["path"] = "pages/[id]/page.ts"
    payload["warnings"] = ["unknown symbol [/bold]"]
    _install(monkeypatch, lambda *args, **kwargs: payload)
    result = runner.invoke(cli.app, ["map", ".", "--format", "text"])
    assert result.exit_code == 0, result.output
    assert "pages/[id]/page.ts" in result.output
    assert "[central]" in result.output
    assert "unknown symbol [/bold]" in result.output


def test_focus_error_and_candidates_are_literal_text(monkeypatch):
    def builder(*args, **kwargs):
        return {
            "error": "Ambiguous focus [/bold]",
            "candidates": [
                {"type": "Function", "name": "get", "path": "pages/[id]/page.ts", "line": 1},
                "pages/[index]/page.ts",
            ],
        }

    _install(monkeypatch, builder)
    result = runner.invoke(cli.app, ["map", ".", "--focus", "[/bold]"])
    assert result.exit_code == 1, result.output
    assert "Ambiguous focus [/bold]" in result.output
    assert "pages/[id]/page.ts:1" in result.output
    assert "pages/[index]/page.ts" in result.output


def test_arguments_are_forwarded(monkeypatch):
    seen = {}

    def builder(_db, **kwargs):
        seen.update(kwargs)
        return _payload()

    _install(monkeypatch, builder)
    result = runner.invoke(
        cli.app,
        ["map", "src", "--budget", "1234", "--focus", "AuthService",
         "--max-files", "5", "--max-symbols", "3", "--max-relationships", "7"],
    )
    assert result.exit_code == 0, result.output
    assert seen == {
        "repo_path": "src",
        "budget": 1234,
        "focus": "AuthService",
        "max_files": 5,
        "max_symbols": 3,
        "max_relationships": 7,
    }


def test_engine_error_is_printed_with_candidates_and_exit_code(monkeypatch):
    def builder(_db, **kwargs):
        raise repository_map.RepositoryMapError(
            "focus_ambiguous",
            "Focus target 'Dup' matches 2 symbols.",
            candidates=[{"name": "Dup", "path": "src/a.py", "type": "Class", "line": 1}],
        )

    _install(monkeypatch, builder)
    result = runner.invoke(cli.app, ["map", ".", "--focus", "Dup"])
    assert result.exit_code == 1
    assert "matches 2 symbols" in result.output
    assert "src/a.py" in result.output


def test_budget_validation_reaches_the_engine(monkeypatch):
    def builder(_db, **kwargs):
        return {"error": "budget 10 is too small", "code": "invalid_budget"}

    _install(monkeypatch, builder)
    result = runner.invoke(cli.app, ["map", ".", "--budget", "10"])
    assert result.exit_code == 1
    assert "too small" in result.output
