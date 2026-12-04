"""
Regression tests for #1331 — a backend fallback must name the backend it landed on.

The bug these pin down: when an explicitly requested backend was unavailable,
`get_database_manager` returned a *different* backend without logging which one.
The user's only signal was the banner naming the backend they *asked* for, so an
interpreter where FalkorDB Lite cannot load was indistinguishable from one where
it loaded fine — while queries silently ran against a different, often empty, DB.
"""
import sys

import pytest

import codegraphcontext.core as core


@pytest.fixture
def fallback_log(monkeypatch):
    """Capture warning_logger output emitted during backend selection."""
    messages = []

    import codegraphcontext.utils.debug_log as debug_log

    monkeypatch.setattr(debug_log, "warning_logger", messages.append)
    monkeypatch.setattr(debug_log, "info_logger", lambda *_a, **_k: None)
    return messages


def _only_backend(monkeypatch, available):
    """Make exactly one backend look available, and none of the others."""
    for name, flag in (
        ("_is_kuzudb_available", "kuzudb"),
        ("_is_ladybugdb_available", "ladybugdb"),
    ):
        monkeypatch.setattr(core, name, lambda f=flag: f == available)
    monkeypatch.setattr(core, "_is_neo4j_configured", lambda: available == "neo4j")
    monkeypatch.setattr(core, "_is_nornic_configured", lambda: available == "nornic")


def test_falkordb_to_ladybug_fallback_names_ladybug(monkeypatch, fallback_log):
    """An unavailable FalkorDB must identify the maintained replacement."""
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "falkordb")
    monkeypatch.setattr(core, "is_falkordb_usable", lambda: False)
    _only_backend(monkeypatch, "ladybugdb")

    sentinel = object()
    fake = type(sys)("codegraphcontext.core.database_ladybug")
    fake.LadybugDBManager = lambda db_path=None: sentinel
    monkeypatch.setitem(sys.modules, "codegraphcontext.core.database_ladybug", fake)

    assert core.get_database_manager() is sentinel

    joined = " ".join(fallback_log)
    assert "fallback" in joined.lower(), f"no fallback logged: {fallback_log!r}"
    assert "LadybugDB" in joined, f"fallback did not name the backend it landed on: {fallback_log!r}"


def test_missing_explicit_kuzu_does_not_open_a_different_store(monkeypatch, fallback_log):
    """A missing legacy reader must not hide an existing graph behind an empty DB."""
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    _only_backend(monkeypatch, "ladybugdb")

    def reject_fallback(*args, **kwargs):
        pytest.fail("an explicit legacy store must not fall back")

    monkeypatch.setattr(core, "_try_fallback_backends", reject_fallback)
    with pytest.raises(ValueError, match="--source-python"):
        core.get_database_manager("/existing/custom-store")


def test_no_backend_available_still_raises(monkeypatch, fallback_log):
    """Funnelling through the helper must not swallow the 'nothing installed' error."""
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    _only_backend(monkeypatch, "none-of-them")

    with pytest.raises(ValueError, match="Kùzu is not installed"):
        core.get_database_manager()
