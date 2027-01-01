"""Regression tests for watcher rename handling and concurrent updates."""
import inspect
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core import watcher as watcher_mod
from codegraphcontext.core.watcher import RepositoryEventHandler


def _handler(tmp_path):
    handler = RepositoryEventHandler.__new__(RepositoryEventHandler)
    handler.graph_builder = MagicMock()
    handler.graph_builder.parsers = {".py": "python"}
    handler.repo_path = Path(tmp_path)
    handler.debounce_interval = 0.01
    handler.timers = {}
    handler._timers_lock = threading.Lock()
    handler._debounce_condition = threading.Condition(handler._timers_lock)
    handler._debounce_thread = None
    handler._stopped = False
    handler._update_lock = threading.RLock()
    handler.imports_map = {}
    handler.all_file_data = []
    handler.ignore_spec = None
    handler.ignore_root = Path(tmp_path)
    return handler


def test_on_moved_handles_both_endpoints(tmp_path):
    """Only dest_path was processed, so the node for the *old* path and all of
    its symbols stayed in the graph forever. Every rename duplicated every
    symbol in the file; a refactoring session or a `git checkout` between
    branches accumulated them indefinitely."""
    handler = _handler(tmp_path)
    seen = []
    handler._debounce = lambda path, action: seen.append(path)

    handler.on_moved(SimpleNamespace(
        is_directory=False,
        src_path=str(tmp_path / "oldname.py"),
        dest_path=str(tmp_path / "newname.py"),
    ))

    assert str(tmp_path / "oldname.py") in seen, "source path must be processed"
    assert str(tmp_path / "newname.py") in seen, "destination path must be processed"


def _handle_directory_events(handler, *events):
    """Deliver only the directory events and drain the queued file work."""
    pending, updated = [], []
    handler._debounce = lambda _path, action: pending.append(action)
    handler._handle_modification = updated.append
    handler._handle_project_config_change = MagicMock()
    for method, fields in events:
        getattr(handler, method)(SimpleNamespace(**{"is_directory": True, **fields}))
    while pending:
        pending.pop(0)()
    return set(updated)


@pytest.mark.parametrize("is_directory", [True, False])
def test_on_moved_processes_both_directory_trees_without_child_events(tmp_path, is_directory):
    handler = _handler(tmp_path)
    old = tmp_path / "blue"
    new = tmp_path / "stacks" / "indigo"
    (new / "sub").mkdir(parents=True)
    (new / "sub" / "hue.py").write_text("", encoding="utf-8")
    (new / "README.md").write_text("", encoding="utf-8")
    gone = old / "sub" / "hue.py"
    handler.graph_builder.get_repo_file_paths.return_value = {gone.as_posix()}

    event = "on_moved", {"is_directory": is_directory, "src_path": str(old), "dest_path": str(new)}
    assert _handle_directory_events(handler, event) == {
        str(gone),
        str(new / "sub" / "hue.py"),
        str(new / "README.md"),
    }


def test_created_directory_indexes_moved_in_children_and_respects_ignore_rules(tmp_path):
    handler = _handler(tmp_path)
    new = tmp_path / "stacks"
    (new / "indigo").mkdir(parents=True)
    (new / "generated").mkdir()
    (new / "indigo" / "hue.py").write_text("", encoding="utf-8")
    (new / "generated" / "asset.py").write_text("", encoding="utf-8")
    (tmp_path / ".cgcignore").write_text("/stacks/generated/\n", encoding="utf-8")

    assert _handle_directory_events(handler, ("on_created", {"src_path": str(new)})) == {str(new / "indigo" / "hue.py")}


def test_moving_a_directory_into_an_ignored_parent_only_removes_old_paths(tmp_path):
    handler = _handler(tmp_path)
    old = tmp_path / "old"
    new = tmp_path / "ignored" / "new"
    new.mkdir(parents=True)
    (new / "app.py").write_text("", encoding="utf-8")
    (tmp_path / ".cgcignore").write_text("/ignored/\n", encoding="utf-8")
    old_file = old / "app.py"
    handler.graph_builder.get_repo_file_paths.return_value = {old_file.as_posix()}

    event = "on_moved", {"src_path": str(old), "dest_path": str(new)}
    assert _handle_directory_events(handler, event) == {str(old_file)}


def test_directory_move_does_not_follow_links_outside_the_repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    incoming = repo / "incoming"
    incoming.mkdir(parents=True)
    external = tmp_path / "other"
    external.mkdir()
    outside = external / "other.py"
    outside.write_text("", encoding="utf-8")
    try:
        (incoming / "linked.py").symlink_to(outside)
        (incoming / "linked").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks")
    monkeypatch.setenv("CGC_ALLOW_ALL_PATHS", "true")
    handler = _handler(repo)

    assert _handle_directory_events(handler, ("on_created", {"src_path": str(incoming)})) == set()


def test_moving_the_repository_root_does_not_remove_its_index(tmp_path):
    handler = _handler(tmp_path)
    handler.graph_builder.get_repo_file_paths.return_value = {(tmp_path / "file.py").as_posix()}

    event = "on_moved", {"src_path": str(tmp_path), "dest_path": str(tmp_path.with_name("moved"))}
    assert _handle_directory_events(handler, event) == set()
    handler.graph_builder.get_repo_file_paths.assert_not_called()


def test_on_deleted_and_on_moved_skip_non_code_files(tmp_path):
    handler = _handler(tmp_path)
    seen = []
    handler._debounce = lambda path, action: seen.append(path)

    handler.on_moved(SimpleNamespace(
        is_directory=False,
        src_path=str(tmp_path / "build.tmp"),
        dest_path=str(tmp_path / "build.log"),
    ))
    assert seen == []

    handler.on_deleted(SimpleNamespace(is_directory=False, src_path=str(tmp_path / "gone.py")))
    assert seen == [str(tmp_path / "gone.py")]


def _deleted(handler, path, is_directory):
    """Deliver a delete event and run what it queued, without the debounce delay."""
    updated = []
    pending = []
    handler._debounce = lambda _path, action: pending.append(action)
    handler._handle_modification = updated.append
    handler.on_deleted(SimpleNamespace(is_directory=is_directory, src_path=str(path)))
    while pending:
        pending.pop(0)()
    return updated


def test_deleting_a_non_code_file_updates_nothing(tmp_path):
    handler = _handler(tmp_path)
    handler.graph_builder.get_repo_file_paths.return_value = set()

    assert _deleted(handler, tmp_path / "app.log", is_directory=False) == []


@pytest.mark.parametrize("name", ["pkg", "My.Project", "chart.py"])
@pytest.mark.parametrize("is_directory", [True, False])
def test_removed_directory_updates_its_indexed_files(tmp_path, name, is_directory):
    """Moving a directory out of the repo or to the trash is one event for the
    directory and none for its files; Windows does not flag it as a directory."""
    handler = _handler(tmp_path)
    kept = tmp_path / name / "back_again.py"
    kept.parent.mkdir()
    kept.write_text("", encoding="utf-8")
    gone = tmp_path / name / "sub" / "gone.py"
    handler.graph_builder.get_repo_file_paths.return_value = {gone.as_posix(), kept.as_posix()}

    updated = _deleted(handler, tmp_path / name, is_directory)

    handler.graph_builder.get_repo_file_paths.assert_called_once_with(tmp_path / name)
    assert str(gone) in updated
    assert str(kept) not in updated


def test_losing_the_repository_root_keeps_the_graph(tmp_path):
    handler = _handler(tmp_path)
    handler.graph_builder.get_repo_file_paths.return_value = {(tmp_path / "gone.py").as_posix()}

    assert _deleted(handler, tmp_path, is_directory=True) == []


def test_removed_ignored_directory_is_skipped(tmp_path):
    handler = _handler(tmp_path)
    handler._should_ignore = lambda path: True

    assert _deleted(handler, tmp_path / "node_modules", is_directory=True) == []
    handler.graph_builder.get_repo_file_paths.assert_not_called()


def test_handle_removal_relinks_after_removing_the_stale_node(tmp_path):
    handler = _handler(tmp_path)
    old = tmp_path / "oldname.py"

    handler._handle_modification_locked = MagicMock()
    handler._handle_removal(str(old))
    handler._handle_modification_locked.assert_called_once_with(str(old))


def test_handle_removal_survives_a_failing_delete(tmp_path):
    handler = _handler(tmp_path)
    handler._handle_modification_locked = MagicMock(side_effect=RuntimeError("boom"))

    handler._handle_removal(str(tmp_path / "x.py"))   # must not raise


def test_fired_timers_are_removed_from_the_registry(tmp_path):
    """Timers were never removed after firing, so self.timers grew without
    bound for the life of the watcher."""
    handler = _handler(tmp_path)
    fired = threading.Event()
    handler._debounce("a.py", fired.set)

    assert fired.wait(timeout=5), "debounced action did not run"
    for _ in range(100):
        if not handler.timers:
            break
        time.sleep(0.01)

    assert handler.timers == {}, "fired timer left behind in self.timers"
    handler.cancel_timers()


def test_debounce_replaces_a_pending_timer(tmp_path):
    handler = _handler(tmp_path)
    calls = []
    handler._debounce("a.py", lambda: calls.append(1))
    handler._debounce("a.py", lambda: calls.append(2))
    time.sleep(0.3)

    assert calls == [2], "the superseded timer should have been cancelled"
    handler.cancel_timers()


def test_modification_handler_is_serialised(tmp_path):
    """Debounce is keyed per path, so N files changed inside the window fire N
    handler threads. They did read-modify-write on the shared imports_map and
    interleaved delete/add for overlapping caller sets, so one could delete
    edges another had just created."""
    handler = _handler(tmp_path)
    concurrent = []
    active = []
    lock = threading.Lock()

    def _slow(_path):
        with lock:
            active.append(1)
            concurrent.append(len(active))
        time.sleep(0.05)
        with lock:
            active.pop()

    handler._handle_modification_locked = _slow
    threads = [
        threading.Thread(target=handler._handle_modification, args=(f"f{i}.py",))
        for i in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert max(concurrent) == 1, f"handlers ran concurrently (max {max(concurrent)})"


def test_cancel_timers_is_lock_guarded():
    source = inspect.getsource(watcher_mod.RepositoryEventHandler.cancel_timers)
    assert "_timers_lock" in source
