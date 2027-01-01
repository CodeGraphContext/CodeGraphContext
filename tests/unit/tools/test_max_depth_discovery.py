"""MAX_DEPTH is accepted by config but must limit which files indexing discovers."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from codegraphcontext.core.watcher import RepositoryEventHandler

from codegraphcontext.tools.indexing.discovery import discover_files_to_index


def _tree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "root.py").write_text("def root():\n    pass\n", encoding="utf-8")
    (repo / "a").mkdir()
    (repo / "a" / "one.py").write_text("def one():\n    pass\n", encoding="utf-8")
    (repo / "a" / "b").mkdir()
    (repo / "a" / "b" / "two.py").write_text("def two():\n    pass\n", encoding="utf-8")
    return repo


def _indexed(repo: Path, max_depth, monkeypatch) -> list[str]:
    monkeypatch.setenv("MAX_DEPTH", max_depth)
    monkeypatch.setenv("IGNORE_DIRS", "")
    monkeypatch.setenv("IGNORE_HIDDEN_FILES", "false")
    monkeypatch.setenv("IGNORE_TEST_FILES", "false")
    files, _ = discover_files_to_index(repo, supported_extensions={".py"})
    return [path.relative_to(repo).as_posix() for path in files]


def test_max_depth_skips_files_below_the_limit(tmp_path, monkeypatch):
    repo = _tree(tmp_path)
    # 1 = files in the indexed directory only; 2 also includes immediate children.
    assert _indexed(repo, "1", monkeypatch) == ["root.py"]
    assert _indexed(repo, "2", monkeypatch) == ["a/one.py", "root.py"]


def test_unlimited_and_invalid_depth_keep_the_whole_tree(tmp_path, monkeypatch):
    repo = _tree(tmp_path)
    everything = ["a/b/two.py", "a/one.py", "root.py"]
    assert _indexed(repo, "unlimited", monkeypatch) == everything
    assert _indexed(repo, "", monkeypatch) == everything
    assert _indexed(repo, "0", monkeypatch) == everything
    assert _indexed(repo, "nope", monkeypatch) == everything


def test_subtree_discovery_counts_depth_from_the_repository_root(tmp_path, monkeypatch):
    repo = _tree(tmp_path)
    assert _indexed(repo, "2", monkeypatch) == ["a/one.py", "root.py"]
    files, ignore_root = discover_files_to_index(repo, supported_extensions={".py"}, subtree=repo / "a")
    assert files == [repo / "a" / "one.py"]
    assert ignore_root == repo


def test_sync_and_live_updates_apply_the_same_depth(tmp_path, monkeypatch):
    repo = _tree(tmp_path)
    assert _indexed(repo, "2", monkeypatch) == ["a/one.py", "root.py"]
    deep = repo / "a/b/two.py"
    visible = repo / "a/one.py"
    builder = MagicMock()
    builder.parsers = {".py": object()}
    builder.get_repo_file_paths.return_value = [deep.as_posix()]
    builder.update_file_in_graph.return_value = None
    handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
    handler.synchronize_with_disk()
    builder.delete_file_from_graph.assert_called_once_with(deep.as_posix())
    assert {call.args[0] for call in builder.update_file_in_graph.call_args_list} == {
        visible, repo / "root.py",
    }

    handler._debounce = MagicMock()
    handler.on_modified(SimpleNamespace(is_directory=False, src_path=str(deep)))
    handler._debounce.assert_not_called()
    handler.on_modified(SimpleNamespace(is_directory=False, src_path=str(visible)))
    assert handler._debounce.call_args.args[0] == str(visible)
