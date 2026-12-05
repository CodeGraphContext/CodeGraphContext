"""Default selection must agree across the factory and context/config layer."""

import json
import subprocess
import sys
from importlib.metadata import requires
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from packaging.requirements import Requirement

from codegraphcontext import core
from codegraphcontext.cli import config_manager as config
from codegraphcontext.core.backend_migration import DatabaseLocation, MigrationError


@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
@pytest.mark.parametrize("minor", [10, 11, 12, 13, 14])
def test_fresh_install_defaults_agree(system, minor):
    # A fresh interpreter also checks the import-time DEFAULT_CONFIG/dataclass values.
    script = """
import json, platform, sys
from types import SimpleNamespace
from codegraphcontext.core import backend_defaults
platform.system = lambda: sys.argv[1]
backend_defaults.sys = SimpleNamespace(version_info=(3, int(sys.argv[2])))
from codegraphcontext.cli import config_manager as c
from codegraphcontext.core.backend_defaults import default_database
print(json.dumps([default_database(), c.DEFAULT_CONFIG['DEFAULT_DATABASE'], c.ContextInfo('new').database]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, system, str(minor)], capture_output=True, text=True, check=True
    )
    expected = "relate" if system == "Windows" or minor < 12 else "falkordb"
    assert json.loads(result.stdout) == [expected] * 3


@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
@pytest.mark.parametrize("minor", [10, 11, 12, 13, 14])
def test_standard_install_includes_the_default_driver(system, minor):
    environment = {
        "sys_platform": {"Windows": "win32", "Linux": "linux", "Darwin": "darwin"}[system],
        "python_version": f"3.{minor}",
        "extra": "",
    }
    dependencies = [Requirement(item) for item in requires("codegraphcontext")]
    installed = {r.name for r in dependencies if r.marker is None or r.marker.evaluate(environment)}
    default_driver = "relate-db" if system == "Windows" or minor < 12 else "falkordblite"
    assert default_driver in installed


@pytest.mark.parametrize(
    "system,minor", [("Windows", 12), ("Linux", 10), ("Linux", 11), ("Darwin", 10), ("Darwin", 11)]
)
def test_relate_default_avoids_probing_other_natives(monkeypatch, tmp_path, system, minor):
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("codegraphcontext.core.backend_defaults.sys", SimpleNamespace(version_info=(3, minor)))
    for key in ("CGC_RUNTIME_DB_TYPE", "DEFAULT_DATABASE", "FALKORDB_HOST"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(core, "_is_kuzudb_available", Mock(side_effect=AssertionError("unexpected Kuzu probe")))
    monkeypatch.setattr(core, "is_falkordb_usable", Mock(side_effect=AssertionError("unexpected FalkorDB probe")))
    monkeypatch.setattr(core, "_is_ladybugdb_available", Mock(side_effect=AssertionError("unexpected Ladybug probe")))
    manager = core.get_database_manager(db_path=str(tmp_path / "graph"))
    try:
        assert manager.get_backend_type() == "relate"
        assert manager.db_path == str(tmp_path / "graph")
    finally:
        manager.close_driver()


@pytest.mark.parametrize("key", ["DEFAULT_DATABASE", "CGC_RUNTIME_DB_TYPE"])
@pytest.mark.parametrize(
    "system,minor", [("Windows", 12), ("Linux", 10), ("Linux", 11), ("Darwin", 10), ("Darwin", 11)]
)
def test_explicit_backend_still_wins(monkeypatch, key, tmp_path, system, minor):
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("codegraphcontext.core.backend_defaults.sys", SimpleNamespace(version_info=(3, minor)))
    monkeypatch.delenv("CGC_RUNTIME_DB_TYPE", raising=False)
    monkeypatch.setenv(key, "kuzudb")
    monkeypatch.setattr(core, "_is_kuzudb_available", lambda: True)
    manager_type = Mock()
    monkeypatch.setattr("codegraphcontext.core.database_kuzu.KuzuDBManager", manager_type)
    assert core.get_database_manager(str(tmp_path / "existing")) is manager_type.return_value
    manager_type.assert_called_once_with(db_path=str(tmp_path / "existing"))


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    directory = tmp_path / "config"
    monkeypatch.setattr(config, "CONFIG_DIR", directory)
    monkeypatch.setattr(config, "CONFIG_FILE", directory / ".env")
    monkeypatch.setattr(config, "CONTEXT_CONFIG_FILE", directory / "config.yaml")
    monkeypatch.setattr(config, "_LEGACY_CONTEXT_CONFIG_FILE", directory / "cgc_config.yaml")
    monkeypatch.setattr(config, "find_local_env", lambda: None)
    for key in ("DEFAULT_DATABASE", "CGC_RUNTIME_DB_TYPE", "CGC_RUNTIME_DB_PATH", "RELATE_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(config.DEFAULT_CONFIG, "DEFAULT_DATABASE", "relate")
    monkeypatch.setitem(config.DEFAULT_CONFIG, "RELATE_PATH", str(directory / "global/db/relate"))
    return directory


def test_relate_global_named_and_per_repo_contexts(isolated_config, tmp_path):
    global_context = config.resolve_context(cwd=tmp_path)
    assert global_context.database == "relate"
    assert global_context.db_path == str(isolated_config / "global/db/relate")
    assert config.create_context("new")
    assert config.resolve_context(cli_context="new", cwd=tmp_path).database == "relate"
    config.set_context_mode("per-repo")
    repo = tmp_path / "project"
    repo.mkdir()
    local = config.resolve_context(cwd=repo)
    assert local.database == "relate"
    assert local.db_path == str(repo / ".codegraphcontext/db/relate")
    assert config.discover_child_contexts(tmp_path)[0].database == "relate"


def test_saved_defaults_and_contexts_are_preserved(isolated_config, tmp_path):
    isolated_config.mkdir(parents=True)
    (isolated_config / ".env").write_text("DEFAULT_DATABASE=kuzudb\n", encoding="utf-8")
    assert config.resolve_context(cwd=tmp_path).database == "kuzudb"
    config.create_context("existing", "ladybugdb")
    assert config.resolve_context(cli_context="existing", cwd=tmp_path).database == "ladybugdb"


def test_relate_migration_requires_an_explicit_store(tmp_path):
    with pytest.raises(MigrationError, match="explicit database path"):
        DatabaseLocation("relate").normalized()
    assert DatabaseLocation("relate", tmp_path / "graph").normalized().path == tmp_path / "graph"
