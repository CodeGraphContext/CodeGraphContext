"""Real KuzuDB CLI integration tests for `cgc analyze calls|callers|chain`.

These tests exercise the Typer CLI against a real embedded KuzuDB database
(no CodeFinder or _initialize_services mocks) to verify:
- caller/callee scope isolation with `--file`, `--from-file`, and `--to-file`
- relative, `./`-prefixed, and absolute path resolution
- CLI exit codes for matched results, empty results, and invalid backends
"""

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


def _seed_call_graph(db_path: Path, repo: Path) -> dict[str, Path]:
    """Seed a multi-file call graph with colliding function names across files."""
    files = {
        "entry": repo / "entry.py",
        "relay": repo / "sub" / "relay.py",
        "leaf": repo / "leaf.py",
        "billing": repo / "billing.py",
        "notifications": repo / "notifications.py",
        "other": repo / "other.py",
    }
    for file_path in files.values():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("# fixture\n", encoding="utf-8")

    _reset_kuzu_singleton()
    manager = KuzuDBManager(db_path=str(db_path))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            nodes = [
                ("main", files["entry"], 2),
                ("relay_step", files["relay"], 5),
                ("finish", files["leaf"], 8),
                ("send_invoice", files["billing"], 3),
                ("process", files["billing"], 10),
                ("charge_card", files["billing"], 20),
                ("send_alert", files["notifications"], 4),
                ("process", files["notifications"], 12),
                ("push_email", files["notifications"], 22),
                ("finish", files["other"], 15),
            ]
            for name, file_path, line in nodes:
                posix_path = file_path.resolve().as_posix()
                session.run(
                    "CREATE (:Function {uid: $uid, name: $name, path: $path, "
                    "line_number: $line, is_dependency: false})",
                    uid=f"{name}:{posix_path}:{line}",
                    name=name,
                    path=posix_path,
                    line=line,
                )

            edges = [
                ("main", files["entry"], "relay_step", files["relay"], 3),
                ("relay_step", files["relay"], "finish", files["leaf"], 6),
                ("send_invoice", files["billing"], "process", files["billing"], 4),
                ("process", files["billing"], "charge_card", files["billing"], 12),
                (
                    "send_alert",
                    files["notifications"],
                    "process",
                    files["notifications"],
                    5,
                ),
                (
                    "process",
                    files["notifications"],
                    "push_email",
                    files["notifications"],
                    14,
                ),
            ]
            for src_name, src_file, dst_name, dst_file, call_line in edges:
                session.run(
                    "MATCH (a:Function {name: $src_name, path: $src_path}), "
                    "(b:Function {name: $dst_name, path: $dst_path}) "
                    "CREATE (a)-[:CALLS {line_number: $call_line}]->(b)",
                    src_name=src_name,
                    src_path=src_file.resolve().as_posix(),
                    dst_name=dst_name,
                    dst_path=dst_file.resolve().as_posix(),
                    call_line=call_line,
                )
    finally:
        _reset_kuzu_singleton()

    return files


@pytest.fixture
def kuzu_cli_workspace(tmp_path, monkeypatch):
    """Provide an isolated config/env and seeded KuzuDB workspace."""
    repo = tmp_path / "repo"
    repo.mkdir()
    db_path = tmp_path / "kuzu_db"
    config_dir = tmp_path / "cgc_config"
    config_dir.mkdir()

    monkeypatch.setattr(cli_main.config_manager, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(
        cli_main.config_manager, "CONFIG_FILE", config_dir / "config.json"
    )
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_PATH", str(db_path))
    monkeypatch.setenv("CGC_SELECTED_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_DB_SELECTION_SOURCE", "test")

    files = _seed_call_graph(db_path, repo)
    monkeypatch.chdir(repo)
    try:
        yield {"repo": repo, "db_path": db_path, "files": files}
    finally:
        _reset_kuzu_singleton()


def _invoke_kuzu(db_path: Path, *args: str):
    return runner.invoke(app, ["--db", "kuzudb", "--path", str(db_path), *args])


@pytest.mark.parametrize("path_style", ["relative", "dot_relative", "absolute"])
def test_analyze_calls_scopes_by_file_and_path_style(kuzu_cli_workspace, path_style):
    db_path = kuzu_cli_workspace["db_path"]
    billing = kuzu_cli_workspace["files"]["billing"]
    file_arg = {
        "relative": "billing.py",
        "dot_relative": "./billing.py",
        "absolute": str(billing.resolve()),
    }[path_style]

    result = _invoke_kuzu(db_path, "analyze", "calls", "process", "--file", file_arg)

    assert result.exit_code == 0, result.output
    assert "charge_card" in result.output
    assert "push_email" not in result.output


@pytest.mark.parametrize("path_style", ["relative", "dot_relative", "absolute"])
def test_analyze_callers_scopes_by_file_and_path_style(kuzu_cli_workspace, path_style):
    db_path = kuzu_cli_workspace["db_path"]
    notifications = kuzu_cli_workspace["files"]["notifications"]
    file_arg = {
        "relative": "notifications.py",
        "dot_relative": "./notifications.py",
        "absolute": str(notifications.resolve()),
    }[path_style]

    result = _invoke_kuzu(db_path, "analyze", "callers", "process", "--file", file_arg)

    assert result.exit_code == 0, result.output
    assert "send_alert" in result.output
    assert "send_invoice" not in result.output


@pytest.mark.parametrize("path_style", ["relative", "dot_relative", "absolute"])
def test_analyze_chain_resolves_relative_and_absolute_files(
    kuzu_cli_workspace, path_style
):
    db_path = kuzu_cli_workspace["db_path"]
    entry = kuzu_cli_workspace["files"]["entry"]
    leaf = kuzu_cli_workspace["files"]["leaf"]

    from_arg = {
        "relative": "entry.py",
        "dot_relative": "./entry.py",
        "absolute": str(entry.resolve()),
    }[path_style]
    to_arg = {
        "relative": "leaf.py",
        "dot_relative": "./leaf.py",
        "absolute": str(leaf.resolve()),
    }[path_style]

    result = _invoke_kuzu(
        db_path,
        "analyze",
        "chain",
        "main",
        "finish",
        "--from-file",
        from_arg,
        "--to-file",
        to_arg,
    )

    assert result.exit_code == 0, result.output
    assert "relay_step" in result.output
    assert "finish" in result.output


def test_analyze_chain_excludes_unconnected_same_name_target_file(kuzu_cli_workspace):
    db_path = kuzu_cli_workspace["db_path"]

    result = _invoke_kuzu(
        db_path,
        "analyze",
        "chain",
        "main",
        "finish",
        "--from-file",
        "entry.py",
        "--to-file",
        "other.py",
    )

    assert result.exit_code == 0, result.output
    assert "No call chain found" in result.output


def test_analyze_call_graph_empty_results_exit_zero(kuzu_cli_workspace):
    db_path = kuzu_cli_workspace["db_path"]

    calls_res = _invoke_kuzu(db_path, "analyze", "calls", "missing_fn")
    callers_res = _invoke_kuzu(db_path, "analyze", "callers", "missing_fn")
    chain_res = _invoke_kuzu(db_path, "analyze", "chain", "missing_a", "missing_b")

    assert calls_res.exit_code == 0
    assert "No function calls found" in calls_res.output
    assert callers_res.exit_code == 0
    assert "No callers found" in callers_res.output
    assert chain_res.exit_code == 0
    assert "No call chain found" in chain_res.output


def test_analyze_calls_invalid_db_exits_nonzero(kuzu_cli_workspace):
    db_path = kuzu_cli_workspace["db_path"]

    result = runner.invoke(
        app,
        [
            "--db",
            "invalid-backend",
            "--path",
            str(db_path),
            "analyze",
            "calls",
            "process",
        ],
    )

    assert result.exit_code == 1

@pytest.mark.parametrize(
    ('command', 'first', 'second'),
    [('calls', 'charge_card', 'push_email'), ('callers', 'send_alert', 'send_invoice')],
)
def test_one_hop_limit_applies_to_real_graph(kuzu_cli_workspace, command, first, second):
    result = _invoke_kuzu(kuzu_cli_workspace['db_path'], 'analyze', command, 'process', '--limit', '1')
    assert result.exit_code == 0, result.output
    assert ('truncated' in result.output)
    assert (first in result.output) != (second in result.output)
