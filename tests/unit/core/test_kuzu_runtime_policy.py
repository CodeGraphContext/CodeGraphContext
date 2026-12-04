"""Legacy stores stay accessible without becoming implicit runtime choices."""

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from packaging.requirements import Requirement

import codegraphcontext.core as core


@pytest.fixture
def selection(monkeypatch):
    for name in ("CGC_RUNTIME_DB_TYPE", "DEFAULT_DATABASE", "FALKORDB_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(core, "is_falkordb_usable", lambda: False)
    monkeypatch.setattr(core, "_is_kuzudb_available", lambda: True)
    monkeypatch.setattr(core, "_is_ladybugdb_available", lambda: True)
    monkeypatch.setattr(core, "_is_neo4j_configured", lambda: False)
    monkeypatch.setattr(core, "_is_nornic_configured", lambda: False)
    for module_name, manager_name, backend in (
        ("database_kuzu", "KuzuDBManager", "kuzudb"),
        ("database_ladybug", "LadybugDBManager", "ladybugdb"),
    ):
        module = ModuleType(f"codegraphcontext.core.{module_name}")
        setattr(
            module,
            manager_name,
            lambda db_path=None, name=backend: SimpleNamespace(
                db_path=db_path,
                backend=name,
            ),
        )
        monkeypatch.setitem(sys.modules, module.__name__, module)


@pytest.mark.parametrize("system", ["Windows", "Linux", "Darwin"])
@pytest.mark.parametrize("requested", [None, "falkordb"])
def test_installed_kuzu_is_never_an_implicit_choice(selection, monkeypatch, system, requested):
    monkeypatch.setattr(core.platform, "system", lambda: system)
    if requested:
        monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", requested)
    manager = core.get_database_manager("/project/db/falkordb")
    assert manager.backend == "ladybugdb"
    assert manager.db_path == "/project/db/ladybugdb"


@pytest.mark.parametrize("requested", [None, "falkordb"])
def test_only_installed_kuzu_does_not_enable_implicit_runtime(selection, monkeypatch, requested):
    monkeypatch.setattr(core, "_is_ladybugdb_available", lambda: False)
    if requested:
        monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", requested)
    with pytest.raises(ValueError):
        core.get_database_manager()


@pytest.mark.parametrize("setting", ["CGC_RUNTIME_DB_TYPE", "DEFAULT_DATABASE"])
def test_explicit_kuzu_preserves_the_store_and_warns(selection, monkeypatch, setting):
    from codegraphcontext.utils import debug_log

    warnings = []
    monkeypatch.setattr(debug_log, "warning_logger", warnings.append)
    monkeypatch.setenv(setting, "kuzudb")
    manager = core.get_database_manager("/existing/custom-store")
    assert manager.backend == "kuzudb"
    assert manager.db_path == "/existing/custom-store"
    assert any("deprecated" in message and "cgc bundle migrate" in message for message in warnings)


@pytest.mark.parametrize("source_name", ["kuzudb", "kuzudb.db", "falkordb", "falkordb.db"])
def test_maintained_backend_never_opens_a_conventional_legacy_path(selection, source_name):
    manager = core.get_database_manager(f"/project/db/{source_name}")
    assert manager.db_path == "/project/db/ladybugdb"


def test_normal_install_excludes_archived_engine_but_keeps_legacy_extra():
    tomllib = pytest.importorskip("tomllib")
    project = tomllib.loads((Path(__file__).parents[3] / "pyproject.toml").read_text())["project"]
    assert "kuzu" not in {Requirement(value).name for value in project["dependencies"]}
    for extra in ("kuzu", "dev"):
        legacy = [
            Requirement(value) for value in project["optional-dependencies"][extra] if Requirement(value).name == "kuzu"
        ]
        assert len(legacy) == 1
        assert str(legacy[0].specifier) == "==0.11.3"
        assert not legacy[0].marker.evaluate({"python_version": "3.14", "sys_platform": "win32"})
        assert legacy[0].marker.evaluate({"python_version": "3.13", "sys_platform": "win32"})
        assert legacy[0].marker.evaluate({"python_version": "3.14", "sys_platform": "linux"})
        assert not legacy[0].marker.evaluate({"python_version": "3.15", "sys_platform": "linux"})
