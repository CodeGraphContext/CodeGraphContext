import importlib.util
import os
import subprocess
import sys

import pytest
import yaml


@pytest.fixture
def context_cli(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "PYTHONPATH": os.pathsep.join(sys.path),
        "PYTHONIOENCODING": "utf-8",
        "TTY_COMPATIBLE": "0",
        "COLUMNS": "200",
    }
    env.pop("CGC_CONTEXT_MODE", None)
    env.pop("CGC_RUNTIME_DB_PATH", None)
    env.pop("CGC_RUNTIME_DB_TYPE", None)
    config = tmp_path / ".codegraphcontext" / "config.yaml"
    config.parent.mkdir()
    config.write_text(
        yaml.safe_dump({
            "mode": "named",
            "default_context": "demo",
            "contexts": {"demo": {"database": "kuzudb"}, "other": {}},
        }),
        encoding="utf-8",
    )

    def run(args, stdin):
        return subprocess.run(
            [sys.executable, "-m", "codegraphcontext.cli.main", *args],
            cwd=project, env=env, input=stdin, capture_output=True, encoding="utf-8", timeout=30,
        )

    return run, config


@pytest.mark.parametrize(
    ("args", "stdin", "message"),
    [
        (["mode", "typo"], "", "Invalid mode 'typo'"),
        (["default", "missing"], "", "Context 'missing' not found"),
        (["create", "demo"], "", "Context 'demo' already exists"),
        (["delete", "missing"], "y\n", "Context 'missing' not found"),
    ],
)
def test_context_failure_preserves_config(context_cli, args, stdin, message):
    run, config = context_cli
    before = config.read_bytes()
    result = run(["context", *args], stdin)
    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stdout + result.stderr
    assert config.read_bytes() == before


@pytest.mark.parametrize(
    ("args", "stdin", "success"),
    [
        (["context", "mode", "global"], "", "Mode set to"),
        (["context", "default", "other"], "", "Default context set to"),
        (["context", "create", "new"], "", "Created context"),
        (["context", "delete", "demo"], "y\n", "Deleted context"),
        (["config", "set", "mode", "global"], "", "Mode set to"),
    ],
)
def test_context_write_failure_returns_error(context_cli, args, stdin, success):
    run, config = context_cli
    before = config.read_bytes()
    config.with_suffix(".yaml.tmp").mkdir()
    result = run(args, stdin)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Error saving config.yaml" in output
    assert success not in output
    assert config.read_bytes() == before
    assert not (config.parent / "contexts").exists()


def test_failed_create_preserves_existing_directories(context_cli, tmp_path):
    run, config = context_cli
    existing = config.parent / "contexts" / "new"
    existing.mkdir(parents=True)
    storage = tmp_path / "storage"
    storage.mkdir()
    marker = storage / "keep"
    marker.write_text("existing data", encoding="utf-8")
    db = storage / "nested" / "db" / "graph"
    config.with_suffix(".yaml.tmp").mkdir()

    result = run(["context", "create", "new", "--db-path", str(db)], "")
    assert result.returncode == 1, result.stdout + result.stderr
    assert existing.is_dir()
    assert marker.read_text(encoding="utf-8") == "existing data"
    assert not (storage / "nested").exists()


def test_create_rolls_back_partial_directory_setup(context_cli, tmp_path):
    run, config = context_cli
    before = config.read_bytes()
    blocker = config.parent / "contexts"
    blocker.write_text("keep", encoding="utf-8")
    result = run(["context", "create", "new", "--db-path", str(tmp_path / "custom" / "db")], "")
    assert result.returncode == 1
    assert "Error creating context directories" in result.stdout + result.stderr
    assert blocker.read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / "custom").exists()
    assert config.read_bytes() == before


def test_cancel_does_not_migrate_legacy_registry(context_cli):
    run, config = context_cli
    legacy = config.rename(config.with_name("cgc_config.yaml"))
    before = legacy.read_bytes()
    cancelled = run(["context", "delete", "demo"], "n\n")
    assert cancelled.returncode == 0
    assert not config.exists()
    assert legacy.read_bytes() == before

    updated = run(["context", "default", "other"], "")
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert yaml.safe_load(config.read_bytes())["default_context"] == "other"


def test_index_does_not_fall_back_to_global_on_invalid_config(context_cli):
    run, config = context_cli
    config.write_text("mode: named\ndefault_context: demo\ncontexts: {demo: {repos: 1}}\n", encoding="utf-8")
    before = config.read_bytes()
    result = run(["--db", "kuzudb", "index", ".", "--force", "--no-progress"], "")
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Could not load config.yaml" in output
    assert "Initializing services and database connection" not in output
    assert config.read_bytes() == before


@pytest.mark.skipif(importlib.util.find_spec("kuzu") is None, reason="KuzuDB not installed")
@pytest.mark.parametrize(
    "flags", [[], ["--context", "demo"], ["--context", "demo", "--force"]], ids=["default", "explicit", "force"]
)
def test_index_stops_when_registration_fails(context_cli, tmp_path, flags):
    run, config = context_cli
    (tmp_path / "project" / "a.py").write_text("def f(): pass\n", encoding="utf-8")
    before = config.read_bytes()
    index = ["--db", "kuzudb", "index", ".", "--no-progress"]
    if "--force" in flags:
        seeded = run(index, "")
        assert seeded.returncode == 0, seeded.stdout + seeded.stderr
        assert yaml.safe_load(config.read_bytes())["contexts"]["demo"]["repos"]
        config.write_bytes(before)
    config.with_suffix(".yaml.tmp").mkdir()
    result = run([*index, *flags], "")
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Error saving config.yaml" in output
    assert "Successfully finished indexing" not in output
    assert "Successfully re-indexed" not in output
    assert "Deleting existing index" not in output
    assert config.read_bytes() == before


@pytest.mark.parametrize(
    "content",
    [
        "contexts: [",
        "[]",
        "contexts: [demo]",
        "contexts: {demo: {repos: 1}}",
        "contexts: {demo: {}, other: {database: null}}",
        "contexts: {demo: {}, 42: {}}",
    ],
)
def test_context_mode_preserves_unreadable_yaml(context_cli, content):
    run, config = context_cli
    config.write_text(content, encoding="utf-8")
    before = config.read_bytes()
    result = run(["context", "mode", "named"], "")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Could not load config.yaml" in result.stdout + result.stderr
    assert config.read_bytes() == before
