"""An edit of go.mod, tsconfig.json and the like can change the edges of files that were not touched."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.watcher import PROJECT_CONFIG_EVENT, CodeWatcher, RepositoryEventHandler

GO_MOD = "module example.com/app\n\nrequire example.com/lib v1.0.0\n"
TSCONFIG = {"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}


@pytest.fixture
def handler(tmp_path, monkeypatch):
    for name, text in {
        "main.go": "package main\n",
        "web/src/app.ts": "export const a = 1\n",
        "go.mod": GO_MOD,
        "web/tsconfig.json": json.dumps(TSCONFIG),
        "web/package.json": json.dumps({"main": "src/app.ts", "dependencies": {"vue": "2"}}),
        "web/wails.json": '{"name": "app"}',
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    files = [tmp_path / "main.go", tmp_path / "web/src/app.ts"]
    builder = MagicMock()
    builder.parsers = {".go": "go", ".ts": "typescript"}
    builder.pre_scan_imports.return_value = {}
    builder.parse_file.side_effect = lambda _root, path: {"path": str(path)}
    monkeypatch.setattr(RepositoryEventHandler, "_iter_supported_files", lambda self: files)
    handler = RepositoryEventHandler(builder, tmp_path)
    builder.reset_mock()
    handler._debounce = lambda key, action: handler.timers.update({key: (0, action)})
    return handler


def _event(path, kind="modified", dest=""):
    return SimpleNamespace(is_directory=False, src_path=str(path), dest_path=str(dest), event_type=kind)


def _run_pending(handler):
    key, (_when, action) = handler.timers.popitem()
    assert key == PROJECT_CONFIG_EVENT
    action()


@pytest.mark.parametrize(
    "name, text, relinked",
    [
        ("go.mod", GO_MOD + "\nreplace example.com/lib => ./lib\n", True),
        ("go.mod", GO_MOD.replace("v1.0.0", "v1.1.0"), False),
        ("web/tsconfig.json", json.dumps({"compilerOptions": {"paths": {"~/*": ["./src/*"]}}}), True),
        ("web/tsconfig.json", json.dumps({**TSCONFIG, "include": ["src"]}), False),
        # another key, the same entry
        ("web/package.json", json.dumps({"module": "src/app.ts", "dependencies": {"vue": "2"}}), False),
        ("web/package.json", json.dumps({"main": "src/other.ts"}), True),
        ("web/package.json", json.dumps({"main": "src/app.ts", "dependencies": {"vue": "3"}}), False),
        # `import { load } from "dep"` leads out of the repository since then
        ("web/package.json", json.dumps({"main": "src/app.ts", "dependencies": {"vue": "2", "dep": "1"}}), True),
        ("web/package.json", json.dumps({"main": "src/app.ts", "name": "web"}), True),
        ("web/package.json", json.dumps({"main": "src/app.ts", "exports": "./src/app.ts"}), True),
        ("wails.json", "{}", True),
        ("web/wails.json", '{"name": "renamed"}', False),
        ("web/wails.json", '{"bindings": {"ts_generation": {"suffix": "Dto"}}}', True),
    ],
)
def test_a_change_the_resolvers_see_relinks_every_file(handler, name, text, relinked):
    path = handler.repo_path / name
    path.write_text(text, encoding="utf-8")
    handler.on_modified(_event(path))
    _run_pending(handler)
    builder = handler.graph_builder
    if not relinked:
        builder.link_function_calls.assert_not_called()
        builder.delete_outgoing_calls_from_files.assert_not_called()
        return
    everything = {(handler.repo_path / f).as_posix() for f in ("main.go", "web/src/app.ts")}
    assert set(builder.delete_outgoing_calls_from_files.call_args.args[0]) == everything
    assert set(builder.delete_inherits_for_files.call_args.args[0]) == everything
    assert set(builder.delete_model_links_for_files.call_args.args[0]) == everything
    assert builder.link_function_calls.call_args.kwargs["emit_paths"] == everything
    assert builder.link_inheritance.call_args.kwargs["emit_paths"] == everything
    builder.update_file_in_graph.assert_not_called()

    builder.reset_mock()
    handler.on_modified(_event(path))  # saved again without a change
    _run_pending(handler)
    builder.link_function_calls.assert_not_called()


def test_a_go_mod_that_counts_since_a_file_was_added_beside_it(handler, tmp_path):
    module, source = tmp_path / "sub/go.mod", tmp_path / "sub/s.go"
    module.parent.mkdir()
    module.write_text("module example.com/sub\n", encoding="utf-8")
    handler.on_created(_event(module, "created"))
    _run_pending(handler)
    assert not handler.graph_builder.link_function_calls.called  # nothing is there yet
    source.write_text("package sub\n", encoding="utf-8")
    handler._iter_supported_files().append(source)
    handler._handle_modification(str(source))
    handler.graph_builder.reset_mock()
    module.unlink()
    handler.on_deleted(_event(module, "deleted"))
    _run_pending(handler)
    assert handler.graph_builder.link_function_calls.called


def test_every_kind_of_event_counts(handler):
    manifest = handler.repo_path / "go.mod"
    away = handler.repo_path / "go.mod.bak"
    for send, event in (
        (handler.on_created, _event(manifest)),
        (handler.on_deleted, _event(manifest)),
        (handler.on_moved, _event(manifest, "moved", away)),
        (handler.on_moved, _event(away, "moved", manifest)),
    ):
        send(event)
        assert set(handler.timers) == {PROJECT_CONFIG_EVENT}
        handler.timers.clear()
    handler.on_modified(_event(handler.repo_path / "node_modules/vue/package.json"))
    handler.on_modified(_event(handler.repo_path / "data.json"))
    assert not handler.timers


def test_pending_source_updates_go_first(handler):
    # a checkout changes both: an edge is written between the current nodes of the two files
    (handler.repo_path / "go.mod").write_text("module example.com/renamed\n", encoding="utf-8")
    handler.on_modified(_event(handler.repo_path / "go.mod"))
    handler.on_modified(_event(handler.repo_path / "main.go"))
    handler.timers.pop(PROJECT_CONFIG_EVENT)[1]()
    handler.graph_builder.link_function_calls.assert_not_called()
    assert set(handler.timers) == {PROJECT_CONFIG_EVENT, str(handler.repo_path / "main.go")}
    handler.timers.pop(str(handler.repo_path / "main.go"))
    _run_pending(handler)
    handler.graph_builder.link_function_calls.assert_called_once()


def test_a_failed_relinking_is_tried_again(handler):
    path = Path(handler.repo_path / "go.mod")
    path.write_text("module example.com/renamed\n", encoding="utf-8")
    handler.graph_builder.link_function_calls.side_effect = RuntimeError("write failed")
    handler.on_modified(_event(path))
    with pytest.raises(RuntimeError, match="write failed"):
        _run_pending(handler)
    handler.graph_builder.link_function_calls.side_effect = None
    handler.on_modified(_event(path))
    _run_pending(handler)
    assert handler.graph_builder.link_function_calls.call_count == 2


def test_a_parent_config_of_any_name_counts(handler):
    parent, config = handler.repo_path / "web/base.json", handler.repo_path / "web/tsconfig.json"
    parent.write_text(json.dumps(TSCONFIG), encoding="utf-8")
    config.write_text(json.dumps({"extends": "./base.json"}), encoding="utf-8")
    handler.on_created(_event(parent))
    assert not handler.timers  # nothing extended it when the repository was linked
    handler.on_modified(_event(config))
    _run_pending(handler)
    handler.graph_builder.reset_mock()
    parent.write_text(json.dumps({"compilerOptions": {"baseUrl": "."}}), encoding="utf-8")
    handler.on_modified(_event(parent))
    _run_pending(handler)
    handler.graph_builder.link_function_calls.assert_called_once()


def test_the_configs_of_an_indexed_repository_are_known_without_a_scan(handler, monkeypatch):
    parent = handler.repo_path / "web/base.json"
    parent.write_text(json.dumps(TSCONFIG), encoding="utf-8")
    (handler.repo_path / "web/tsconfig.json").write_text(json.dumps({"extends": "./base.json"}), encoding="utf-8")
    monkeypatch.setattr("codegraphcontext.core.watcher.Observer", MagicMock())
    watcher = CodeWatcher(handler.graph_builder)
    watcher.watch_directory(str(handler.repo_path), perform_initial_scan=False)
    (started,) = watcher.handlers.values()
    started._debounce = lambda key, action: started.timers.update({key: (0, action)})
    started.on_modified(_event(handler.repo_path / "web/data.json"))
    assert not started.timers
    started.on_modified(_event(parent))
    _run_pending(started)  # what the stored edges were made with is not known
    handler.graph_builder.link_function_calls.assert_called_once()


@pytest.mark.parametrize("warm", [True, False])
def test_a_file_saved_during_the_relinking_is_still_a_change(handler, warm):
    source, calls = handler.repo_path / "main.go", [{"name": "old"}]
    handler.graph_builder.parse_file.side_effect = lambda _root, path: {
        "path": str(path),
        "function_calls": list(calls),
    }
    if warm:
        handler._resolution_context(source)
    calls[:] = [{"name": "new"}]
    source.write_text("package main\n\nfunc main() { new() }\n", encoding="utf-8")
    (handler.repo_path / "go.mod").write_text("module example.com/renamed\n", encoding="utf-8")
    handler.on_modified(_event(handler.repo_path / "go.mod"))
    _run_pending(handler)
    linked = handler.graph_builder.link_function_calls.call_args.args[0]
    assert {"name": "new"} in [call for data in linked for call in data["function_calls"]]

    handler._resolution_context(source)  # the event of the file itself
    assert handler._resolution_context_changed
    handler._resolution_context(source)
    assert not handler._resolution_context_changed


def test_inheritance_is_improved_after_a_relinking_too(handler, monkeypatch):
    from codegraphcontext.core import watcher
    from codegraphcontext.tools.indexing.resolution import post_resolution

    improve = MagicMock(return_value=0)
    monkeypatch.setattr(post_resolution, "run_inheritance_reresolve", improve)
    monkeypatch.setattr(watcher, "get_config_value", lambda key: "true" if key == "ENABLE_INHERIT_RESOLVE" else None)
    (handler.repo_path / "go.mod").write_text("module example.com/renamed\n", encoding="utf-8")
    handler.on_modified(_event(handler.repo_path / "go.mod"))
    _run_pending(handler)
    improve.assert_called_once_with(handler.graph_builder.driver, str(handler.repo_path), None)


def test_a_burst_of_edits_links_the_repository_once(tmp_path):
    files = [tmp_path / f"f{i}.ts" for i in range(6)]
    for path in files:
        path.write_text("export const a = 1\n", encoding="utf-8")
    builder = MagicMock()
    builder.parsers = {".ts": "typescript"}
    builder.pre_scan_imports.return_value = {}
    builder.get_repo_file_paths.return_value = {path.as_posix() for path in files}
    builder.get_caller_file_paths.return_value = builder.get_inheritance_neighbor_paths.return_value = []

    def parse(_root, path, *_rest):
        return {"path": str(path), "functions": [{"name": path.read_text(encoding="utf-8")}]}

    builder.parse_file.side_effect = parse
    builder.update_file_in_graph.side_effect = lambda path, root, _imports: parse(root, path)
    handler = RepositoryEventHandler(builder, tmp_path, perform_initial_scan=False)
    handler._resolution_context(files[0])
    for path in files:
        path.write_text("export const other = 1\n", encoding="utf-8")
    for path in files:
        handler.timers[str(path)] = (0, None)
    for path in files:
        del handler.timers[str(path)]
        handler._handle_modification(str(path))
    emitted = [len(call.kwargs["emit_paths"]) for call in builder.link_function_calls.call_args_list]
    assert emitted == [6, 1, 1, 1, 1, 1]
