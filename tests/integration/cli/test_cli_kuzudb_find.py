"""Real KuzuDB CLI integration tests for `cgc find` subcommands.

Exercises `name`, `pattern`, `type`, `variable`, `content`, `decorator`, and
`argument` via `CliRunner` against a real embedded `KuzuDBManager` database
(no `CodeFinder` or `_initialize_services` mocks).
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


def _strip_table_wrap(output: str) -> str:
    return "".join(ch for ch in output if ch not in "\n\r │")


def _seed_find_graph(db_path: Path, repo: Path) -> dict[str, Path]:
    files = {
        "app": repo / "app.py",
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
            app_p = files["app"].resolve().as_posix()
            other_p = files["other"].resolve().as_posix()

            session.run(
                "CREATE (:Repository {path: $p, name: 'repo', is_dependency: false})",
                p=repo.resolve().as_posix(),
            )
            session.run(
                "CREATE (:File {path: $p, name: 'app.py', is_dependency: false})",
                p=app_p,
            )
            session.run(
                "CREATE (:File {path: $p, name: 'other.py', is_dependency: false})",
                p=other_p,
            )
            session.run(
                "CREATE (:Module {name: 'auth_utils', full_import_name: 'auth_utils'})"
            )
            session.run(
                "CREATE (:Class {uid: $u, name: 'AuthService', path: $p, line_number: 1, "
                "source: 'class AuthService: pass', docstring: 'Handles auth token', "
                "is_dependency: false})",
                u=f"AuthService:{app_p}:1",
                p=app_p,
            )

            fn_specs = [
                (
                    "process_auth",
                    app_p,
                    10,
                    "def process_auth(user_id: str): return 503",
                    "error 503 handler",
                    ["route"],
                    ["user_id"],
                    ["str"],
                ),
                (
                    "helper_auth",
                    other_p,
                    20,
                    "def helper_auth(user_id: int): pass",
                    "helper",
                    ["route"],
                    ["user_id"],
                    ["int"],
                ),
            ]
            for name, path, line, source, doc, decs, args, arg_types in fn_specs:
                fn_uid = f"{name}:{path}:{line}"
                session.run(
                    "CREATE (:Function {uid: $u, name: $n, path: $p, line_number: $l, "
                    "source: $s, docstring: $doc, decorators: $d, args: $a, "
                    "arg_types: $at, is_dependency: false})",
                    u=fn_uid,
                    n=name,
                    p=path,
                    l=line,
                    s=source,
                    doc=doc,
                    d=decs,
                    a=args,
                    at=arg_types,
                )
                param_uid = f"param:{fn_uid}:user_id"
                session.run(
                    "CREATE (:Parameter {uid: $pu, name: 'user_id', path: $p, "
                    "function_line_number: $l})",
                    pu=param_uid,
                    p=path,
                    l=line,
                )
                session.run(
                    "MATCH (f:Function {uid: $fu}), (p:Parameter {uid: $pu}) "
                    "CREATE (f)-[:HAS_PARAMETER]->(p)",
                    fu=fn_uid,
                    pu=param_uid,
                )

            session.run(
                "CREATE (:Variable {uid: $u, name: 'MAX_RETRIES', path: $p, "
                "line_number: 3, value: '5', context: 'module', is_dependency: false})",
                u=f"MAX_RETRIES:{app_p}:3",
                p=app_p,
            )
    finally:
        _reset_kuzu_singleton()

    return files


@pytest.fixture
def kuzu_find_workspace(tmp_path, monkeypatch):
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

    files = _seed_find_graph(db_path, repo)
    monkeypatch.chdir(repo)
    try:
        yield {"repo": repo, "db_path": db_path, "files": files}
    finally:
        _reset_kuzu_singleton()


def _invoke_kuzu(db_path: Path, *args: str):
    return runner.invoke(app, ["--db", "kuzudb", "--path", str(db_path), *args])


def test_find_name_filters_by_type_and_rejects_invalid_type(kuzu_find_workspace):
    db_path = kuzu_find_workspace["db_path"]

    res_fn = _invoke_kuzu(
        db_path, "find", "name", "process_auth", "--type", "function", "--no-fuzzy"
    )
    assert res_fn.exit_code == 0, res_fn.output
    assert "process_auth" in res_fn.output

    res_cls = _invoke_kuzu(db_path, "find", "name", "AuthService", "--type", "class")
    assert res_cls.exit_code == 0, res_cls.output
    assert "AuthService" in res_cls.output

    res_file = _invoke_kuzu(db_path, "find", "name", "app.py", "--type", "file")
    assert res_file.exit_code == 0, res_file.output
    assert "app.py" in res_file.output

    res_empty = _invoke_kuzu(db_path, "find", "name", "missing_symbol", "--no-fuzzy")
    assert res_empty.exit_code == 0, res_empty.output
    assert "No code elements found" in res_empty.output

    res_bad = _invoke_kuzu(db_path, "find", "name", "process_auth", "--type", "bogus")
    assert res_bad.exit_code == 1
    assert "Invalid --type" in res_bad.output


def test_find_pattern_supports_case_sensitivity_and_empty(kuzu_find_workspace):
    db_path = kuzu_find_workspace["db_path"]

    # A matching File must stay outside the searchable symbol tables.
    manager = KuzuDBManager(db_path=str(db_path))
    try:
        with manager.get_driver().session() as session:
            session.run(
                "CREATE (:File {path: $p, name: 'Auth.py', is_dependency: false})",
                p=str(kuzu_find_workspace["repo"] / "Auth.py"),
            )
    finally:
        _reset_kuzu_singleton()

    res_ci = _invoke_kuzu(db_path, "find", "pattern", "Auth")
    assert res_ci.exit_code == 0, res_ci.output
    assert "AuthService" in res_ci.output
    assert "process_auth" in res_ci.output
    assert "Auth.py" not in res_ci.output

    res_cs = _invoke_kuzu(db_path, "find", "pattern", "Auth", "--case-sensitive")
    assert res_cs.exit_code == 0, res_cs.output
    assert "AuthService" in res_cs.output
    assert "process_auth" not in res_cs.output
    assert "Auth.py" not in res_cs.output

    res_empty = _invoke_kuzu(db_path, "find", "pattern", "zzz_no_match")
    assert res_empty.exit_code == 0, res_empty.output
    assert "No matches found" in res_empty.output


def test_find_type_respects_limit_and_handles_missing(kuzu_find_workspace):
    db_path = kuzu_find_workspace["db_path"]

    res_fn = _invoke_kuzu(db_path, "find", "type", "function", "--limit", "1")
    assert res_fn.exit_code == 0, res_fn.output
    assert "Found 1 functions:" in res_fn.output

    res_cls = _invoke_kuzu(db_path, "find", "type", "class")
    assert res_cls.exit_code == 0, res_cls.output
    assert "AuthService" in res_cls.output

    res_empty = _invoke_kuzu(db_path, "find", "type", "interface")
    assert res_empty.exit_code == 0, res_empty.output
    assert "No elements found" in res_empty.output


def test_find_variable_and_content_on_kuzudb(kuzu_find_workspace):
    db_path = kuzu_find_workspace["db_path"]

    res_var = _invoke_kuzu(db_path, "find", "variable", "MAX_RETRIES")
    assert res_var.exit_code == 0, res_var.output
    assert "MAX_RETRIES" in res_var.output

    res_var_empty = _invoke_kuzu(db_path, "find", "variable", "NO_SUCH_VAR")
    assert res_var_empty.exit_code == 0, res_var_empty.output
    assert "No variables found" in res_var_empty.output

    res_content = _invoke_kuzu(db_path, "find", "content", "error 503")
    assert res_content.exit_code == 0, res_content.output
    assert "process_auth" in res_content.output

    res_content_empty = _invoke_kuzu(
        db_path, "find", "content", "zz_nonexistent_token_999"
    )
    assert res_content_empty.exit_code == 0, res_content_empty.output
    assert "No content matches found" in res_content_empty.output


@pytest.mark.parametrize("path_style", ["relative", "dot_relative", "absolute"])
def test_find_decorator_scopes_by_file_and_path_style(kuzu_find_workspace, path_style):
    db_path = kuzu_find_workspace["db_path"]
    app_py = kuzu_find_workspace["files"]["app"]
    file_arg = {
        "relative": "app.py",
        "dot_relative": "./app.py",
        "absolute": str(app_py.resolve()),
    }[path_style]

    res = _invoke_kuzu(db_path, "find", "decorator", "route", "--file", file_arg)
    assert res.exit_code == 0, res.output
    flat = _strip_table_wrap(res.output)
    assert "process_auth" in flat
    assert "helper_auth" not in flat


@pytest.mark.parametrize("path_style", ["relative", "dot_relative", "absolute"])
def test_find_argument_scopes_by_file_and_matches_types(
    kuzu_find_workspace, path_style
):
    db_path = kuzu_find_workspace["db_path"]
    app_py = kuzu_find_workspace["files"]["app"]
    file_arg = {
        "relative": "app.py",
        "dot_relative": "./app.py",
        "absolute": str(app_py.resolve()),
    }[path_style]

    res = _invoke_kuzu(db_path, "find", "argument", "user_id", "--file", file_arg)
    assert res.exit_code == 0, res.output
    flat = _strip_table_wrap(res.output)
    assert "process_auth" in flat
    assert "helper_auth" not in flat

    res_type = _invoke_kuzu(db_path, "find", "argument", "str")
    assert res_type.exit_code == 0, res_type.output
    assert "process_auth" in res_type.output

    res_empty = _invoke_kuzu(db_path, "find", "argument", "missing_arg")
    assert res_empty.exit_code == 0, res_empty.output
    assert "No functions found" in res_empty.output
