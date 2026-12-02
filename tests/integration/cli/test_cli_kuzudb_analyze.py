"""Real KuzuDB CLI integration tests for remaining `cgc analyze` subcommands.

Exercises `deps`, `tree`, `complexity`, `dead-code`, `overrides`, `variable`,
and `kotlin-call-audit` via `CliRunner` against a real embedded `KuzuDBManager`
database (no `CodeFinder` or `_initialize_services` mocks).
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


def _seed_analyze_graph(db_path: Path, repo: Path, other_repo: Path) -> dict[str, Path]:
    files = {
        "app": repo / "app.py",
        "models": repo / "models.py",
        "other_models": repo / "other_models.py",
        "dep_mod": repo / "vendor_dep.py",
        "kt_main": repo / "Main.kt",
        "other_repo_file": other_repo / "extra.py",
    }
    for file_path in files.values():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text("# fixture\n", encoding="utf-8")

    _reset_kuzu_singleton()
    manager = KuzuDBManager(db_path=str(db_path))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            repo_posix = repo.resolve().as_posix()
            other_repo_posix = other_repo.resolve().as_posix()

            session.run(
                "CREATE (:Repository {path: $p, name: 'repo', is_dependency: false})",
                p=repo_posix,
            )
            session.run(
                "CREATE (:Repository {path: $p, name: 'other_repo', is_dependency: false})",
                p=other_repo_posix,
            )

            for key, is_dep in [
                ("app", False),
                ("models", False),
                ("other_models", False),
                ("dep_mod", True),
                ("kt_main", False),
                ("other_repo_file", False),
            ]:
                p = files[key].resolve().as_posix()
                session.run(
                    "CREATE (:File {path: $p, name: $name, is_dependency: $dep})",
                    p=p,
                    name=files[key].name,
                    dep=is_dep,
                )

            session.run("CREATE (:Module {name: 'json', full_import_name: 'json'})")
            for key in ("app", "dep_mod"):
                session.run(
                    "MATCH (f:File {path: $p}), (m:Module {name: 'json'}) "
                    "CREATE (f)-[:IMPORTS {alias: 'j', line_number: 1}]->(m)",
                    p=files[key].resolve().as_posix(),
                )

            # Classes & inheritance (including colliding `Base` in other_models.py)
            models_p = files["models"].resolve().as_posix()
            other_models_p = files["other_models"].resolve().as_posix()
            session.run(
                "CREATE (:Class {uid: $u, name: 'Base', path: $p, line_number: 1, is_dependency: false})",
                u=f"Base:{models_p}:1",
                p=models_p,
            )
            session.run(
                "CREATE (:Class {uid: $u, name: 'Child', path: $p, line_number: 10, is_dependency: false})",
                u=f"Child:{models_p}:10",
                p=models_p,
            )
            session.run(
                "CREATE (:Class {uid: $u, name: 'Base', path: $p, line_number: 1, is_dependency: false})",
                u=f"Base:{other_models_p}:1",
                p=other_models_p,
            )
            session.run(
                "CREATE (:Class {uid: $u, name: 'OtherChild', path: $p, line_number: 10, is_dependency: false})",
                u=f"OtherChild:{other_models_p}:10",
                p=other_models_p,
            )
            session.run(
                "MATCH (c:Class {uid: $cu}), (b:Class {uid: $bu}) CREATE (c)-[:INHERITS]->(b)",
                cu=f"Child:{models_p}:10",
                bu=f"Base:{models_p}:1",
            )
            session.run(
                "MATCH (c:Class {uid: $cu}), (b:Class {uid: $bu}) CREATE (c)-[:INHERITS]->(b)",
                cu=f"OtherChild:{other_models_p}:10",
                bu=f"Base:{other_models_p}:1",
            )

            # Functions for complexity, overrides, and dead-code
            app_p = files["app"].resolve().as_posix()
            other_repo_p = files["other_repo_file"].resolve().as_posix()
            fn_specs = [
                ("render", models_p, 3, 15, ["route"]),
                ("render", models_p, 12, 4, []),
                ("orphan_fn", app_p, 20, 2, []),
                ("route_handler", app_p, 30, 1, ["route"]),
                ("other_orphan", other_repo_p, 5, 3, []),
            ]
            for name, path, line, comp, decs in fn_specs:
                session.run(
                    "CREATE (:Function {uid: $u, name: $n, path: $p, line_number: $l, "
                    "cyclomatic_complexity: $c, is_dependency: false, decorators: $d})",
                    u=f"{name}:{path}:{line}",
                    n=name,
                    p=path,
                    l=line,
                    c=comp,
                    d=decs,
                )

            session.run(
                "MATCH (c:Class {uid: $cu}), (f:Function {uid: $fu}) CREATE (c)-[:CONTAINS]->(f)",
                cu=f"Base:{models_p}:1",
                fu=f"render:{models_p}:3",
            )
            session.run(
                "MATCH (c:Class {uid: $cu}), (f:Function {uid: $fu}) CREATE (c)-[:CONTAINS]->(f)",
                cu=f"Child:{models_p}:10",
                fu=f"render:{models_p}:12",
            )

            # Variables in two files to verify `--file` scoping
            session.run(
                "CREATE (:Variable {uid: $u, name: 'MAX_RETRIES', path: $p, line_number: 2, "
                "value: '3', context: 'module', is_dependency: false})",
                u=f"MAX_RETRIES:{app_p}:2",
                p=app_p,
            )
            session.run(
                "CREATE (:Variable {uid: $u, name: 'MAX_RETRIES', path: $p, line_number: 7, "
                "value: '99', context: 'module', is_dependency: false})",
                u=f"MAX_RETRIES:{other_models_p}:7",
                p=other_models_p,
            )
            session.run(
                "MATCH (f:File {path: $p}), (v:Variable {uid: $u}) CREATE (f)-[:CONTAINS]->(v)",
                p=app_p,
                u=f"MAX_RETRIES:{app_p}:2",
            )
            session.run(
                "MATCH (f:File {path: $p}), (v:Variable {uid: $u}) CREATE (f)-[:CONTAINS]->(v)",
                p=other_models_p,
                u=f"MAX_RETRIES:{other_models_p}:7",
            )

            # Ambiguous Kotlin call edges for `kotlin-call-audit`
            kt_p = files["kt_main"].resolve().as_posix()
            for uid, name, line, ctx in [
                (f"caller:{kt_p}:1", "caller", 1, None),
                (f"ping:{kt_p}:10", "ping", 10, "ServiceA"),
                (f"ping:{kt_p}:20", "ping", 20, "ServiceB"),
            ]:
                session.run(
                    "CREATE (:Function {uid: $u, name: $n, path: $p, line_number: $l, "
                    "end_line: $el, context: $ctx, is_dependency: false})",
                    u=uid,
                    n=name,
                    p=kt_p,
                    l=line,
                    el=line + 2,
                    ctx=ctx,
                )
            for target_line in (10, 20):
                session.run(
                    "MATCH (a:Function {uid: $au}), (b:Function {uid: $bu}) "
                    "CREATE (a)-[:CALLS {line_number: 2, full_call_name: 'ping()'}]->(b)",
                    au=f"caller:{kt_p}:1",
                    bu=f"ping:{kt_p}:{target_line}",
                )
    finally:
        _reset_kuzu_singleton()

    return files


@pytest.fixture
def kuzu_analyze_workspace(tmp_path, monkeypatch):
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
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_PATH", str(db_path))
    monkeypatch.setenv("CGC_SELECTED_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_DB_SELECTION_SOURCE", "test")

    files = _seed_analyze_graph(db_path, repo, other_repo)
    monkeypatch.chdir(repo)
    try:
        yield {
            "repo": repo,
            "other_repo": other_repo,
            "db_path": db_path,
            "files": files,
        }
    finally:
        _reset_kuzu_singleton()


def _invoke_kuzu(db_path: Path, *args: str):
    return runner.invoke(app, ["--db", "kuzudb", "--path", str(db_path), *args])


def _extract_json(output: str) -> dict:
    return json.loads(output[output.index("{") :])


def _strip_table_wrap(output: str) -> str:
    return "".join(ch for ch in output if ch not in "\n\r │")


def test_analyze_deps_filters_external_and_handles_missing(kuzu_analyze_workspace):
    db_path = kuzu_analyze_workspace["db_path"]

    res_all = _invoke_kuzu(db_path, "analyze", "deps", "json")
    assert res_all.exit_code == 0, res_all.output
    flat_all = _strip_table_wrap(res_all.output)
    assert "app.py" in flat_all
    assert "vendor_dep.py" in flat_all

    res_internal = _invoke_kuzu(db_path, "analyze", "deps", "json", "--no-external")
    assert res_internal.exit_code == 0, res_internal.output
    flat_internal = _strip_table_wrap(res_internal.output)
    assert "app.py" in flat_internal
    assert "vendor_dep.py" not in flat_internal

    res_missing = _invoke_kuzu(db_path, "analyze", "deps", "nonexistent_mod")
    assert res_missing.exit_code == 0, res_missing.output
    assert "No dependency information found" in res_missing.output


@pytest.mark.parametrize("path_style", ["relative", "dot_relative", "absolute"])
def test_analyze_tree_scopes_by_file_and_path_style(kuzu_analyze_workspace, path_style):
    db_path = kuzu_analyze_workspace["db_path"]
    models = kuzu_analyze_workspace["files"]["models"]
    file_arg = {
        "relative": "models.py",
        "dot_relative": "./models.py",
        "absolute": str(models.resolve()),
    }[path_style]

    res = _invoke_kuzu(db_path, "analyze", "tree", "Base", "--file", file_arg)

    assert res.exit_code == 0, res.output
    assert "Child" in res.output
    assert "OtherChild" not in res.output
    assert "render" in res.output


def test_analyze_complexity_formats_scope_and_exit_codes(kuzu_analyze_workspace):
    db_path = kuzu_analyze_workspace["db_path"]

    res_fn = _invoke_kuzu(
        db_path, "analyze", "complexity", "render", "--file", "./models.py"
    )
    assert res_fn.exit_code == 0, res_fn.output
    assert "Cyclomatic Complexity: 15" in res_fn.output

    res_file = _invoke_kuzu(db_path, "analyze", "complexity", "./models.py")
    assert res_file.exit_code == 0, res_file.output
    assert "render" in res_file.output

    res_gate = _invoke_kuzu(
        db_path,
        "analyze",
        "complexity",
        "-t",
        "10",
        "--format",
        "json",
        "--fail-on-violations",
    )
    assert res_gate.exit_code == 1, res_gate.output
    payload = _extract_json(res_gate.output)
    assert payload["violations_count"] == 1
    assert payload["violations"][0]["function"] == "render"

    res_bad_fmt = _invoke_kuzu(db_path, "analyze", "complexity", "--format", "xml")
    assert res_bad_fmt.exit_code == 2


def test_analyze_dead_code_scopes_repo_and_excludes_decorators(kuzu_analyze_workspace):
    db_path = kuzu_analyze_workspace["db_path"]

    res_scoped = _invoke_kuzu(db_path, "analyze", "dead-code", ".")
    assert res_scoped.exit_code == 0, res_scoped.output
    assert "orphan_fn" in res_scoped.output
    assert "other_orphan" not in res_scoped.output

    res_excluded = _invoke_kuzu(
        db_path, "analyze", "dead-code", ".", "--exclude", "route"
    )
    assert res_excluded.exit_code == 0, res_excluded.output
    assert "orphan_fn" in res_excluded.output
    assert "route_handler" not in res_excluded.output


def test_analyze_overrides_lists_implementations_and_handles_missing(
    kuzu_analyze_workspace,
):
    db_path = kuzu_analyze_workspace["db_path"]

    res = _invoke_kuzu(db_path, "analyze", "overrides", "render")
    assert res.exit_code == 0, res.output
    assert "Base" in res.output
    assert "Child" in res.output

    res_missing = _invoke_kuzu(db_path, "analyze", "overrides", "no_such_method")
    assert res_missing.exit_code == 0, res_missing.output
    assert "No implementations found" in res_missing.output


def test_analyze_variable_scopes_by_file_and_handles_missing(kuzu_analyze_workspace):
    db_path = kuzu_analyze_workspace["db_path"]

    res = _invoke_kuzu(
        db_path, "analyze", "variable", "MAX_RETRIES", "--file", "./app.py"
    )
    assert res.exit_code == 0, res.output
    assert "app.py:2" in res.output
    assert "other_models.py" not in res.output

    res_missing = _invoke_kuzu(db_path, "analyze", "variable", "NO_SUCH_VAR")
    assert res_missing.exit_code == 0, res_missing.output
    assert "No instances found" in res_missing.output


def test_analyze_kotlin_call_audit_json_and_fail_on_ambiguity(kuzu_analyze_workspace):
    db_path = kuzu_analyze_workspace["db_path"]
    other_repo = kuzu_analyze_workspace["other_repo"]

    res_json = _invoke_kuzu(
        db_path, "analyze", "kotlin-call-audit", "--repo-path", ".", "--json"
    )
    assert res_json.exit_code == 0, res_json.output
    payload = _extract_json(res_json.output)
    assert payload["kotlin_fn_to_fn_edges"] == 2
    assert payload["ambiguous_groups"] == 1

    res_fail = _invoke_kuzu(
        db_path,
        "analyze",
        "kotlin-call-audit",
        "--repo-path",
        ".",
        "--fail-on-ambiguity",
    )
    assert res_fail.exit_code == 1

    res_clean = _invoke_kuzu(
        db_path,
        "analyze",
        "kotlin-call-audit",
        "--repo-path",
        str(other_repo),
        "--fail-on-ambiguity",
    )
    assert res_clean.exit_code == 0, res_clean.output
