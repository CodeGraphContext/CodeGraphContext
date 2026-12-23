"""Concurrent watcher updates must not mutate imports_map mid-resolution (#1876).

On 0.5.1 every debounced path fired its own threading.Timer, so one update
could rewrite ``self.imports_map`` while another was iterating it inside
``link_function_calls`` and raise
``RuntimeError: dictionary changed size during iteration``.
"""
import itertools
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.watcher import RepositoryEventHandler

# How long the first update keeps iterating imports_map while it waits for a
# competing update to mutate it. Only a serialised watcher waits this long.
WAIT_FOR_MUTATION = 0.5


def _handler(tmp_path):
    handler = RepositoryEventHandler.__new__(RepositoryEventHandler)
    handler.graph_builder = MagicMock()
    handler.graph_builder.parsers = {".py": "python"}
    handler.repo_path = Path(tmp_path).resolve()
    handler.debounce_interval = 0.01
    handler.timers = {}
    handler._timers_lock = threading.Lock()
    handler._debounce_condition = threading.Condition(handler._timers_lock)
    handler._debounce_thread = None
    handler._stopped = False
    handler._update_lock = threading.RLock()
    handler.imports_map = {}
    handler._resolution_cache = {}
    handler.all_file_data = []
    handler.ignore_spec = None
    handler.ignore_root = handler.repo_path
    handler.cgcignore_path = None
    return handler


@pytest.mark.parametrize("second_update", ["_handle_modification", "_handle_removal"])
def test_update_cannot_mutate_imports_map_while_another_resolves_calls(tmp_path, second_update):
    first_file = tmp_path / "a.py"
    second_file = tmp_path / "b.py"
    first_file.write_text("def a():\n    pass\n")
    second_file.write_text("def b():\n    pass\n")

    handler = _handler(tmp_path)
    builder = handler.graph_builder
    builder.get_repo_file_paths.return_value = []
    builder.get_caller_file_paths.return_value = []
    builder.get_inheritance_neighbor_paths.return_value = []
    builder.get_repo_class_lookup.return_value = {}
    builder.parse_file.side_effect = lambda _repo, path: {"path": str(path)}

    versions = itertools.count()

    def pre_scan_imports(paths):
        paths = list(paths)
        if len(paths) == 1:
            # A single-file rescan adds symbols, so an unserialised update
            # resizes the dict that the first update is iterating.
            stem = Path(paths[0]).stem
            n = next(versions)
            return {f"{stem}_v{n}": [str(paths[0])], f"{stem}_w{n}": [str(paths[0])]}
        return {Path(p).stem: [str(p)] for p in paths}

    builder.pre_scan_imports.side_effect = pre_scan_imports

    first_iterating = threading.Event()
    second_mutated = threading.Event()
    mutated_during_iteration = []
    errors = []

    def update_file_in_graph(path, _repo, _imports_map):
        # Runs right after _update_imports_map_for_file mutated the map in place.
        if Path(path).name == second_file.name:
            second_mutated.set()
        return {"path": str(path)}

    builder.update_file_in_graph.side_effect = update_file_in_graph

    def link_function_calls(_file_data, imports_map, *_args, **_kwargs):
        if threading.current_thread().name != "first-update":
            return
        # Same loop shape as calls._get_lang_imports on 0.5.1.
        for _name, _paths in imports_map.items():
            if not first_iterating.is_set():
                first_iterating.set()
                if second_mutated.wait(WAIT_FOR_MUTATION):
                    mutated_during_iteration.append(True)

    builder.link_function_calls.side_effect = link_function_calls

    def run(name, fn, path):
        try:
            fn(str(path))
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertions
            errors.append((name, exc))

    first = threading.Thread(
        target=run, name="first-update",
        args=("first", handler._handle_modification, first_file),
    )
    second = threading.Thread(
        target=run, name="second-update",
        args=("second", getattr(handler, second_update), second_file),
    )

    first.start()
    assert first_iterating.wait(5), "first update never reached link_function_calls"
    second.start()
    first.join(10)
    second.join(10)

    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    assert mutated_during_iteration == [], "imports_map was mutated while being iterated"
    assert second_mutated.is_set(), "second update did not run after the first finished"
