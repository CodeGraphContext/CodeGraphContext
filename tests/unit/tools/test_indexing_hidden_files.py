"""Hidden-file settings apply relative to each indexed directory."""

from unittest.mock import MagicMock

import pytest

from codegraphcontext.cli.config_manager import DEFAULT_CONFIG
from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.tools.indexing.discovery import discover_files_to_index


def test_unconfigured_hidden_filter_preserves_existing_scope():
    assert DEFAULT_CONFIG["IGNORE_HIDDEN_FILES"] == "false"


@pytest.mark.parametrize("enabled", [False, True])
def test_discovery_and_watch_agree_on_dotfiles(tmp_path, monkeypatch, enabled):
    monkeypatch.setenv("IGNORE_HIDDEN_FILES", " TrUe " if enabled else "false")
    monkeypatch.setenv("MAX_DEPTH", "unlimited")
    monkeypatch.setenv("IGNORE_TEST_FILES", "true")
    monkeypatch.setenv("IGNORE_DIRS", "vendor")
    repo = tmp_path / ".work" / ".project"
    normal = {"main.py", "src/v1.2/app.py", "src/normal.config.py"}
    hidden = {".github/workflows/ci.yml", ".env", ".gitignore", ".dockerignore",
              "src/.helper.py", "src/.cache/hidden.py"}
    excluded = {"tests/main.py", "vendor/main.py", "ignored.py"}
    for name in normal | hidden | excluded:
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    (repo / ".cgcignore").write_text("ignored.py\n", encoding="utf-8")
    builder = MagicMock()
    builder.parsers = {".py": object()}
    handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
    expected = {repo / name for name in (normal if enabled else normal | hidden)}
    files, _ = discover_files_to_index(repo, supported_extensions={".py"})
    assert set(files) == expected
    assert set(handler._iter_supported_files()) == expected
    for name in normal | hidden | excluded:
        assert handler._should_ignore(repo / name) == ((repo / name) not in expected)
    single, _ = discover_files_to_index(repo / "src/.helper.py")
    assert single == ([] if enabled else [repo / "src/.helper.py"])


def test_visible_symlink_does_not_reintroduce_hidden_target(tmp_path, monkeypatch):
    monkeypatch.setenv("IGNORE_HIDDEN_FILES", "true")
    monkeypatch.setenv("MAX_DEPTH", "unlimited")
    target = tmp_path / ".private.py"
    target.touch()
    alias = tmp_path / "public.py"
    try:
        alias.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    files, _ = discover_files_to_index(tmp_path, supported_extensions={".py"})
    assert files == []
    handler = RepositoryEventHandler(MagicMock(), tmp_path, perform_initial_scan=False)
    assert handler._should_ignore(alias)
