"""Real KuzuDB integration for `cgc map` (#1976).

Seeds a small Repository -> File -> symbols graph in a real embedded KuzuDB
instance and runs the Typer CLI, so the portable-Cypher assumptions in the
repository map are checked against the actual embedded query translator.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import codegraphcontext.cli.main as cli_main
from codegraphcontext.cli.main import app
from codegraphcontext.core.database_kuzu import KuzuDBManager

kuzu = pytest.importorskip("kuzu")

runner = CliRunner()


def _reset_kuzu_singleton() -> None:
    if KuzuDBManager._instance is not None:
        try:
            KuzuDBManager._instance.close_driver()
        except Exception:
            pass
    KuzuDBManager._instance = None
    KuzuDBManager._db = None
    KuzuDBManager._pool = None
    KuzuDBManager._conn = None


def _seed(db_path: Path, repo: Path) -> dict[str, Path]:
    files = {name: repo / name for name in ("a.py", "b.py", "c.py")}
    for path in files.values():
        path.write_text("# fixture\n", encoding="utf-8")

    _reset_kuzu_singleton()
    manager = KuzuDBManager(db_path=str(db_path))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            session.run(
                "CREATE (:Repository {path: $path, name: 'repo'})",
                path=repo.resolve().as_posix(),
            )
            for name, path in files.items():
                posix = path.resolve().as_posix()
                session.run(
                    "CREATE (:File {path: $path, name: $name})", path=posix, name=name
                )
                session.run(
                    "MATCH (r:Repository {path: $repo}), (f:File {path: $file}) "
                    "CREATE (r)-[:CONTAINS]->(f)",
                    repo=repo.resolve().as_posix(),
                    file=posix,
                )
            session.run(
                "CREATE (:Function {uid: 'a:alpha', name: 'alpha', path: $path, "
                "line_number: 10, args: ['x'], is_dependency: false})",
                path=files["a.py"].resolve().as_posix(),
            )
            session.run(
                "CREATE (:Class {uid: 'b:Beta', name: 'Beta', path: $path, "
                "line_number: 5, is_dependency: false})",
                path=files["b.py"].resolve().as_posix(),
            )
            session.run(
                "CREATE (:Function {uid: 'c:gamma', name: 'gamma', path: $path, "
                "line_number: 7, args: [], is_dependency: false})",
                path=files["c.py"].resolve().as_posix(),
            )
            for file_name, label, symbol in (
                ("a.py", "Function", "alpha"),
                ("b.py", "Class", "Beta"),
                ("c.py", "Function", "gamma"),
            ):
                session.run(
                    f"MATCH (f:File {{path: $file}}), (n:{label} {{name: $name}}) "
                    "CREATE (f)-[:CONTAINS]->(n)",
                    file=files[file_name].resolve().as_posix(),
                    name=symbol,
                )
            session.run(
                "MATCH (a:Function {name: 'alpha'}), (b:Class {name: 'Beta'}) "
                "CREATE (a)-[:CALLS {line_number: 20, confidence_label: 'EXTRACTED'}]->(b)"
            )
            session.run(
                "MATCH (a:Function {name: 'gamma'}), (b:Class {name: 'Beta'}) "
                "CREATE (a)-[:CALLS {line_number: 8, confidence_label: 'INFERRED'}]->(b)"
            )
    finally:
        _reset_kuzu_singleton()
    return files


@pytest.fixture
def kuzu_workspace(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    db_path = tmp_path / "kuzu_db"
    config_dir = tmp_path / "cgc_config"
    config_dir.mkdir()
    monkeypatch.setattr(cli_main.config_manager, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(cli_main.config_manager, "CONFIG_FILE", config_dir / "config.json")
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_PATH", str(db_path))
    monkeypatch.setenv("CGC_SELECTED_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_DB_SELECTION_SOURCE", "test")
    files = _seed(db_path, repo)
    monkeypatch.chdir(repo)
    try:
        yield {"repo": repo, "db_path": db_path, "files": files}
    finally:
        _reset_kuzu_singleton()


def _invoke(workspace, *args: str):
    return runner.invoke(
        app,
        ["--db", "kuzudb", "--path", str(workspace["db_path"]), "map", str(workspace["repo"]), *args],
    )


def _payload(result):
    """The CLI prints context banners before the JSON body."""
    text = result.output
    return json.loads(text[text.index("{"):])


def test_map_runs_against_real_kuzu_and_respects_budget(kuzu_workspace):
    result = _invoke(kuzu_workspace, "--budget", "2000", "--format", "json")
    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert payload["repository"] == kuzu_workspace["repo"].resolve().as_posix()
    assert payload["files"]
    assert payload["estimated_tokens"] <= 2000
    assert payload["ranking"]["files_considered"] == 3
    assert {entry["path"] for entry in payload["files"]} <= {"a.py", "b.py", "c.py"}


def test_map_focus_runs_against_real_kuzu(kuzu_workspace):
    result = _invoke(kuzu_workspace, "--focus", "Beta", "--budget", "2000", "--format", "json")
    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert payload["focus"]["kind"] == "symbol"
    assert payload["focus"]["target"] == "b.py::Beta"
    assert any(entry["path"] == "b.py" and "focus" in entry["reasons"] for entry in payload["files"])


def test_map_directory_focus_runs_against_real_kuzu(kuzu_workspace):
    result = _invoke(kuzu_workspace, "--focus", ".", "--budget", "2000", "--format", "json")
    assert result.exit_code == 0, result.output
    payload = _payload(result)
    assert payload["focus"]["kind"] == "directory"
