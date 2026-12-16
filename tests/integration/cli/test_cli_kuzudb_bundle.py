"""Real KuzuDB CLI integration tests for `cgc bundle` and root `export`/`load`.

Exercises `bundle export`, `bundle verify`, `bundle inspect`, `bundle import`,
`bundle load`, `bundle diff`, `bundle merge`, and root `export`/`load` shortcuts
via `CliRunner` against real embedded `KuzuDBManager` databases (no `CGCBundle`
or `_initialize_services` mocks).
"""

import json
import shutil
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


def _extract_json_object(output: str) -> dict:
    return json.loads(output[output.index("{") :])


def _extract_json_array(output: str) -> list:
    return json.loads(output[output.index("[") :])


def _seed_bundle_source_db(
    db_path: Path, repo: Path, other_repo: Path, extra_fn: str | None = None
) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    other_repo.mkdir(parents=True, exist_ok=True)
    app_py = repo / "app.py"
    other_py = other_repo / "other.py"
    app_py.write_text("def alpha(): pass\n", encoding="utf-8")
    other_py.write_text("def external_fn(): pass\n", encoding="utf-8")

    _reset_kuzu_singleton()
    manager = KuzuDBManager(db_path=str(db_path))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            repo_p = repo.resolve().as_posix()
            other_repo_p = other_repo.resolve().as_posix()
            app_p = app_py.resolve().as_posix()
            other_p = other_py.resolve().as_posix()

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
                "CREATE (:File {path: $p, name: 'other.py', relative_path: 'other.py', "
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

            funcs = [("alpha", app_p, 1), ("external_fn", other_p, 1)]
            if extra_fn:
                funcs.append((extra_fn, app_p, 5))
            for name, fp, line in funcs:
                uid = f"{name}:{fp}:{line}"
                session.run(
                    "CREATE (:Function {uid: $u, name: $n, path: $p, line_number: $l, "
                    "is_dependency: false})",
                    u=uid,
                    n=name,
                    p=fp,
                    l=line,
                )
                session.run(
                    "MATCH (f:File {path: $fp}), (fn:Function {uid: $u}) "
                    "CREATE (f)-[:CONTAINS]->(fn)",
                    fp=fp,
                    u=uid,
                )
    finally:
        _reset_kuzu_singleton()


@pytest.fixture
def kuzu_bundle_workspace(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    other_repo = tmp_path / "other_repo"
    src_db = tmp_path / "src_kuzu_db"
    dst_db = tmp_path / "dst_kuzu_db"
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
    monkeypatch.setenv("CGC_RUNTIME_DB_PATH", str(src_db))
    monkeypatch.setenv("CGC_SELECTED_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_DB_SELECTION_SOURCE", "test")

    _seed_bundle_source_db(src_db, repo, other_repo)
    monkeypatch.chdir(tmp_path)
    try:
        yield {
            "tmp_path": tmp_path,
            "repo": repo,
            "other_repo": other_repo,
            "src_db": src_db,
            "dst_db": dst_db,
        }
    finally:
        _reset_kuzu_singleton()


def _invoke_kuzu(db_path: Path, *args: str):
    return runner.invoke(app, ["--db", "kuzudb", "--path", str(db_path), *args])


def test_bundle_export_verify_inspect_and_import_round_trip(kuzu_bundle_workspace):
    src_db = kuzu_bundle_workspace["src_db"]
    dst_db = kuzu_bundle_workspace["dst_db"]
    repo = kuzu_bundle_workspace["repo"]
    bundle_file = kuzu_bundle_workspace["tmp_path"] / "repo.cgc"

    res_export = _invoke_kuzu(
        src_db, "bundle", "export", str(bundle_file), "--repo", str(repo)
    )
    assert res_export.exit_code == 0, res_export.output
    assert bundle_file.exists()

    res_verify = runner.invoke(app, ["bundle", "verify", str(bundle_file)])
    assert res_verify.exit_code == 0, res_verify.output
    assert "Bundle verified" in res_verify.output

    res_inspect = runner.invoke(app, ["bundle", "inspect", str(bundle_file), "--json"])
    assert res_inspect.exit_code == 0, res_inspect.output
    info = _extract_json_object(res_inspect.output)
    assert info["valid"] is True
    assert info["metadata"]["repo"] == "repo"

    res_import = _invoke_kuzu(dst_db, "bundle", "import", str(bundle_file))
    assert res_import.exit_code == 0, res_import.output

    res_query = _invoke_kuzu(
        dst_db, "query", "MATCH (f:Function) RETURN f.name ORDER BY f.name"
    )
    assert res_query.exit_code == 0, res_query.output
    assert [r["f.name"] for r in _extract_json_array(res_query.output)] == ["alpha"]


def test_bundle_import_clear_guards_and_duplicate_rejection(kuzu_bundle_workspace):
    src_db = kuzu_bundle_workspace["src_db"]
    dst_db = kuzu_bundle_workspace["dst_db"]
    repo = kuzu_bundle_workspace["repo"]
    bundle_file = kuzu_bundle_workspace["tmp_path"] / "repo.cgc"

    assert (
        _invoke_kuzu(
            src_db, "bundle", "export", str(bundle_file), "--repo", str(repo)
        ).exit_code
        == 0
    )
    assert _invoke_kuzu(dst_db, "bundle", "import", str(bundle_file)).exit_code == 0

    # Re-importing the same repository without --clear must fail cleanly.
    res_dup = _invoke_kuzu(dst_db, "bundle", "import", str(bundle_file))
    assert res_dup.exit_code == 1
    assert "already exists" in res_dup.output

    # --clear without --yes must refuse in non-interactive mode.
    res_refused = _invoke_kuzu(dst_db, "bundle", "import", str(bundle_file), "--clear")
    assert res_refused.exit_code == 1
    assert "--yes" in res_refused.output

    # --clear --yes replaces cleanly.
    res_clear = _invoke_kuzu(
        dst_db, "bundle", "import", str(bundle_file), "--clear", "--yes"
    )
    assert res_clear.exit_code == 0, res_clear.output

    res_missing = _invoke_kuzu(
        dst_db, "bundle", "import", str(kuzu_bundle_workspace["tmp_path"] / "nope.cgc")
    )
    assert res_missing.exit_code == 1


def test_bundle_signed_and_encrypted_verify_inspect_and_error_codes(
    kuzu_bundle_workspace,
):
    src_db = kuzu_bundle_workspace["src_db"]
    repo = kuzu_bundle_workspace["repo"]
    secure_bundle = kuzu_bundle_workspace["tmp_path"] / "secure.cgc"

    res_export = _invoke_kuzu(
        src_db,
        "bundle",
        "export",
        str(secure_bundle),
        "--repo",
        str(repo),
        "--sign-key",
        "secret-hmac",
        "--encrypt-password",
        "pass-123",
    )
    assert res_export.exit_code == 0, res_export.output

    res_ok = runner.invoke(
        app,
        [
            "bundle",
            "verify",
            str(secure_bundle),
            "--password",
            "pass-123",
            "--verify-key",
            "secret-hmac",
        ],
    )
    assert res_ok.exit_code == 0, res_ok.output

    res_bad_key = runner.invoke(
        app,
        [
            "bundle",
            "verify",
            str(secure_bundle),
            "--password",
            "pass-123",
            "--verify-key",
            "wrong-key",
        ],
    )
    assert res_bad_key.exit_code == 1

    res_missing = runner.invoke(
        app, ["bundle", "inspect", str(kuzu_bundle_workspace["tmp_path"] / "no.cgc")]
    )
    assert res_missing.exit_code == 1


def test_root_export_and_load_shortcuts_round_trip(kuzu_bundle_workspace):
    src_db = kuzu_bundle_workspace["src_db"]
    dst_db = kuzu_bundle_workspace["dst_db"]
    repo = kuzu_bundle_workspace["repo"]
    bundle_file = kuzu_bundle_workspace["tmp_path"] / "shortcut.cgc"

    res_export = _invoke_kuzu(
        src_db, "export", str(bundle_file), "--repo", str(repo), "--no-stats"
    )
    assert res_export.exit_code == 0, res_export.output

    res_load = _invoke_kuzu(dst_db, "load", str(bundle_file))
    assert res_load.exit_code == 0, res_load.output

    res_query = _invoke_kuzu(dst_db, "query", "MATCH (f:Function) RETURN f.name")
    assert res_query.exit_code == 0, res_query.output
    assert [r["f.name"] for r in _extract_json_array(res_query.output)] == ["alpha"]


def test_bundle_diff_and_merge_on_kuzudb_exports(kuzu_bundle_workspace):
    tmp_path = kuzu_bundle_workspace["tmp_path"]
    src_db = kuzu_bundle_workspace["src_db"]
    repo = kuzu_bundle_workspace["repo"]
    other_repo = kuzu_bundle_workspace["other_repo"]
    b1 = tmp_path / "b1.cgc"
    b2 = tmp_path / "b2.cgc"

    assert (
        _invoke_kuzu(src_db, "bundle", "export", str(b1), "--repo", str(repo)).exit_code
        == 0
    )

    # Build a second KuzuDB with an added function `beta` to produce a real diff.
    src_db_v2 = tmp_path / "src_kuzu_db_v2"
    _seed_bundle_source_db(src_db_v2, repo, other_repo, extra_fn="beta")
    assert (
        _invoke_kuzu(
            src_db_v2, "bundle", "export", str(b2), "--repo", str(repo)
        ).exit_code
        == 0
    )

    res_diff = runner.invoke(app, ["bundle", "diff", str(b1), str(b2), "--json"])
    assert res_diff.exit_code == 0, res_diff.output
    diff_data = _extract_json_object(res_diff.output)
    assert len(diff_data["nodes"]["added"]) >= 1

    # Identical bundles: exits 0 silently without a conflict warning.
    current_same = tmp_path / "current_same.cgc"
    shutil.copy2(b1, current_same)
    res_merge_same = runner.invoke(
        app, ["bundle", "merge", str(b1), str(current_same), str(b1)]
    )
    assert res_merge_same.exit_code == 0, res_merge_same.output
    assert "Conflicting changes" not in res_merge_same.output

    # Differing bundles: keeps current unchanged, warns, and exits 0.
    current_bytes_before = current_same.read_bytes()
    res_merge_conflict = runner.invoke(
        app, ["bundle", "merge", str(b1), str(current_same), str(b2)]
    )
    assert res_merge_conflict.exit_code == 0, res_merge_conflict.output
    assert "Conflicting changes" in res_merge_conflict.output
    assert current_same.read_bytes() == current_bytes_before
