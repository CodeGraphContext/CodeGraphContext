"""Real KuzuDB CLI integration tests for root query and lifecycle commands.

Exercises `query`, `cypher`, `stats`, `clean`, `diagram`, `report`, `list`, `ls`,
`doctor`, `version`, `help`, `unwatch`, and `watching` via `CliRunner` against
a real embedded `KuzuDBManager` database (no `CodeFinder` or
`_initialize_services` mocks).
"""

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


def _extract_json_array(output: str) -> list:
    return json.loads(output[output.index("[") :])


def _seed_root_graph(db_path: Path, repo: Path, other_repo: Path) -> dict[str, Path]:
    files = {
        "app": repo / "app.py",
        "other": other_repo / "extra.py",
    }
    for file_path in files.values():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("# fixture\n", encoding="utf-8")

    _reset_kuzu_singleton()
    manager = KuzuDBManager(db_path=str(db_path))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            repo_p = repo.resolve().as_posix()
            other_repo_p = other_repo.resolve().as_posix()
            app_p = files["app"].resolve().as_posix()
            other_p = files["other"].resolve().as_posix()

            session.run(
                "CREATE (:Repository {path: $p, name: 'repo', is_dependency: false})",
                p=repo_p,
            )
            session.run(
                "CREATE (:Repository {path: $p, name: 'other_repo', is_dependency: false})",
                p=other_repo_p,
            )
            session.run(
                "CREATE (:File {path: $p, name: 'app.py', relative_path: 'app.py', "
                "is_dependency: false})",
                p=app_p,
            )
            session.run(
                "CREATE (:File {path: $p, name: 'extra.py', relative_path: 'extra.py', "
                "is_dependency: false})",
                p=other_p,
            )
            session.run(
                "MATCH (r:Repository {path: $rp}), (f:File {path: $fp}) "
                "CREATE (r)-[:CONTAINS]->(f)",
                rp=repo_p,
                fp=app_p,
            )
            session.run(
                "MATCH (r:Repository {path: $rp}), (f:File {path: $fp}) "
                "CREATE (r)-[:CONTAINS]->(f)",
                rp=other_repo_p,
                fp=other_p,
            )

            session.run("CREATE (:Module {name: 'json', full_import_name: 'json'})")
            session.run(
                "MATCH (f:File {path: $fp}), (m:Module {name: 'json'}) "
                "CREATE (f)-[:IMPORTS {alias: 'j', line_number: 1}]->(m)",
                fp=app_p,
            )

            for name, fp, uid, line, comp in [
                ("alpha", app_p, f"alpha:{app_p}:1", 1, 2),
                ("beta", app_p, f"beta:{app_p}:5", 5, 1),
                ("gamma", other_p, f"gamma:{other_p}:1", 1, 1),
            ]:
                session.run(
                    "CREATE (:Function {uid: $u, name: $n, path: $p, line_number: $l, "
                    "cyclomatic_complexity: $c, is_dependency: false})",
                    u=uid,
                    n=name,
                    p=fp,
                    l=line,
                    c=comp,
                )
                session.run(
                    "MATCH (f:File {path: $fp}), (fn:Function {uid: $u}) "
                    "CREATE (f)-[:CONTAINS]->(fn)",
                    fp=fp,
                    u=uid,
                )

            session.run(
                "MATCH (a:Function {uid: $au}), (b:Function {uid: $bu}) "
                "CREATE (a)-[:CALLS {line_number: 2}]->(b)",
                au=f"alpha:{app_p}:1",
                bu=f"beta:{app_p}:5",
            )

            # Orphan node (no incoming CONTAINS) for `cgc clean`
            session.run(
                "CREATE (:Function {uid: 'orphan:1', name: 'orphan_fn', "
                "path: '/orphan/dead.py', line_number: 1, is_dependency: false})"
            )
    finally:
        _reset_kuzu_singleton()

    return files


@pytest.fixture
def kuzu_root_workspace(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    other_repo = tmp_path / "other_repo"
    repo.mkdir()
    other_repo.mkdir()
    db_path = tmp_path / "kuzu_db"
    config_dir = tmp_path / "cgc_config"
    config_dir.mkdir()

    monkeypatch.setattr(cli_main.config_manager, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(
        cli_main.config_manager, "CONFIG_FILE", config_dir / "config.json"
    )
    monkeypatch.setattr(
        cli_main.config_manager, "CONTEXT_CONFIG_FILE", config_dir / "config.yaml"
    )
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_PATH", str(db_path))
    monkeypatch.setenv("CGC_SELECTED_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_DB_SELECTION_SOURCE", "test")

    files = _seed_root_graph(db_path, repo, other_repo)
    monkeypatch.chdir(repo)
    try:
        yield {
            "tmp_path": tmp_path,
            "repo": repo,
            "other_repo": other_repo,
            "db_path": db_path,
            "files": files,
        }
    finally:
        _reset_kuzu_singleton()


def _invoke_kuzu(db_path: Path, *args: str):
    return runner.invoke(app, ["--db", "kuzudb", "--path", str(db_path), *args])


def test_query_and_cypher_read_write_guard_and_errors(kuzu_root_workspace):
    db_path = kuzu_root_workspace["db_path"]

    res_ok = _invoke_kuzu(
        db_path, "query", "MATCH (f:Function) RETURN f.name ORDER BY f.name"
    )
    assert res_ok.exit_code == 0, res_ok.output
    rows = _extract_json_array(res_ok.output)
    assert [r["f.name"] for r in rows] == ["alpha", "beta", "gamma", "orphan_fn"]

    res_legacy = _invoke_kuzu(db_path, "cypher", "MATCH (r:Repository) RETURN count(r)")
    assert res_legacy.exit_code == 0, res_legacy.output
    assert "deprecated" in res_legacy.output

    res_write = _invoke_kuzu(db_path, "query", "CREATE (n:Function {name: 'bad'})")
    assert res_write.exit_code == 1
    assert "read-only" in res_write.output

    res_syntax = _invoke_kuzu(db_path, "query", "NOT VALID CYPHER")
    assert res_syntax.exit_code == 1
    assert "Query Error" in res_syntax.output


def test_stats_global_and_scoped_repo(kuzu_root_workspace):
    db_path = kuzu_root_workspace["db_path"]

    res_global = _invoke_kuzu(db_path, "stats")
    assert res_global.exit_code == 0, res_global.output
    assert "Overall Database Statistics" in res_global.output
    assert "Repositories" in res_global.output

    res_scoped = _invoke_kuzu(db_path, "stats", ".")
    assert res_scoped.exit_code == 0, res_scoped.output
    assert "Statistics for:" in res_scoped.output
    assert "Imported Modules" in res_scoped.output


def test_diagram_mermaid_and_dot_output(kuzu_root_workspace):
    db_path = kuzu_root_workspace["db_path"]
    dot_out = kuzu_root_workspace["tmp_path"] / "call_graph.dot"

    res_mermaid = _invoke_kuzu(db_path, "diagram", ".")
    assert res_mermaid.exit_code == 0, res_mermaid.output
    assert "graph LR" in res_mermaid.output
    assert "app.py" in res_mermaid.output
    assert "json" in res_mermaid.output

    res_dot = _invoke_kuzu(
        db_path,
        "diagram",
        ".",
        "--level",
        "call",
        "--format",
        "dot",
        "-o",
        str(dot_out),
    )
    assert res_dot.exit_code == 0, res_dot.output
    assert dot_out.exists()
    dot_text = dot_out.read_text(encoding="utf-8")
    assert "alpha" in dot_text
    assert "beta" in dot_text

    res_bad = _invoke_kuzu(db_path, "diagram", ".", "--format", "svg")
    assert res_bad.exit_code == 2


def test_report_scoped_writes_markdown(kuzu_root_workspace):
    db_path = kuzu_root_workspace["db_path"]
    report_out = kuzu_root_workspace["tmp_path"] / "REPORT.md"

    res = _invoke_kuzu(db_path, "report", "--repo", ".", "-o", str(report_out))
    assert res.exit_code == 0, res.output
    assert report_out.exists()
    text = report_out.read_text(encoding="utf-8")
    assert "# CGC Report" in text
    assert "Scoped to repository:" in text


def test_clean_respects_deletion_guard_and_removes_orphans(
    kuzu_root_workspace, monkeypatch
):
    db_path = kuzu_root_workspace["db_path"]

    monkeypatch.setenv("ALLOW_DB_DELETION", "false")
    res_denied = _invoke_kuzu(db_path, "clean")
    assert res_denied.exit_code == 1
    assert "ALLOW_DB_DELETION=true" in res_denied.output

    monkeypatch.setenv("ALLOW_DB_DELETION", "true")
    res_clean = _invoke_kuzu(db_path, "clean")
    assert res_clean.exit_code == 0, res_clean.output
    assert "Deleted 1 orphaned nodes" in res_clean.output

    res_after = _invoke_kuzu(
        db_path, "query", "MATCH (f:Function {name: 'orphan_fn'}) RETURN f.name"
    )
    assert res_after.exit_code == 0
    assert _extract_json_array(res_after.output) == []


def test_list_ls_doctor_version_help_and_mcp_only_watch_stubs(kuzu_root_workspace):
    db_path = kuzu_root_workspace["db_path"]

    for cmd in ("list", "ls"):
        res = _invoke_kuzu(db_path, cmd)
        assert res.exit_code == 0, res.output
        assert "repo" in res.output

    res_doc = _invoke_kuzu(db_path, "doctor")
    assert res_doc.exit_code == 0, res_doc.output
    assert "KuzuDB is installed" in res_doc.output

    res_ver = _invoke_kuzu(db_path, "version")
    assert res_ver.exit_code == 0, res_ver.output
    assert "CodeGraphContext" in res_ver.output

    res_help = _invoke_kuzu(db_path, "help")
    assert res_help.exit_code == 0, res_help.output
    assert "Usage:" in res_help.output

    res_unwatch = _invoke_kuzu(db_path, "unwatch", ".")
    assert res_unwatch.exit_code == 1
    assert "not supported from the CLI" in res_unwatch.output

    res_watching = _invoke_kuzu(db_path, "watching")
    assert res_watching.exit_code == 1
    assert "not supported from the CLI" in res_watching.output
