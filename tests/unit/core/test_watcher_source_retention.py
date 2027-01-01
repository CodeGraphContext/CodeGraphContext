"""Keep indexed source in the graph, without pinning it in watcher memory (#1876)."""

import weakref
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


class _Source(str):
    """Allow checking source lifetime without relying on allocator or RSS behaviour."""


def _parsed(path, source):
    return {
        "path": str(path),
        "functions": [{"name": "run", "source": source}],
        "classes": [{"name": "Service", "source": source}],
        "imports": [{"name": "client", "source": "./api"}],
        "function_calls": [{"name": "client", "line_number": 2}],
    }


@pytest.mark.parametrize("sync", [False, True])
def test_scan_releases_written_source_before_next_file(tmp_path, monkeypatch, sync):
    paths = [tmp_path / "a.ts", tmp_path / "b.ts"]
    builder = MagicMock()
    builder.pre_scan_imports.return_value = {}
    builder.get_repo_file_paths.return_value = set()
    written = []
    linked = []

    def parse(_root, path):
        assert all(ref() is None for ref in written)
        return _parsed(path, _Source(path.name))

    def write(data, *args, **kwargs):
        source = data["functions"][0]["source"]
        assert source == paths[len(written)].name
        written.append(weakref.ref(source))

    def update(path, root, imports):
        data = parse(root, path)
        write(data)
        return data

    def link(records, imports):
        assert len(written) == len(paths)
        assert all(ref() is None for ref in written)
        assert [item["path"] for item in records] == [str(path) for path in paths]
        for item in records:
            assert item["functions"] == [{"name": "run"}]
            assert item["classes"] == [{"name": "Service"}]
            assert item["imports"][0]["source"] == "./api"
            assert item["function_calls"][0]["line_number"] == 2
        linked.append(True)

    builder.parse_file = parse
    builder.add_file_to_graph = write
    builder.update_file_in_graph = update
    builder.link_function_calls = builder.link_inheritance = link
    monkeypatch.setattr(RepositoryEventHandler, "_iter_supported_files", lambda self: paths)
    RepositoryEventHandler(builder, tmp_path, sync_on_start=sync)
    assert len(linked) == 2


def test_cache_drops_source_but_detects_source_only_edits(tmp_path, monkeypatch):
    path = tmp_path / "a.ts"
    path.touch()
    handler = RepositoryEventHandler(MagicMock(), tmp_path, perform_initial_scan=False)
    monkeypatch.setattr(handler, "_iter_supported_files", lambda: [path])

    data = _parsed(path, _Source("first"))
    source = weakref.ref(data["classes"][0]["source"])
    result = handler._resolution_context(path, data)
    assert handler._resolution_context_changed
    assert "source" not in result[0]["functions"][0]
    assert result[0]["imports"][0]["source"] == "./api"
    assert data["classes"][0]["source"] == "first"
    del data
    assert source() is None

    handler._resolution_context(path, _parsed(path, "first"))
    assert not handler._resolution_context_changed
    handler._resolution_context(path, _parsed(path, "other"))
    assert handler._resolution_context_changed


def test_failed_scan_drops_partial_context(tmp_path, monkeypatch):
    path = tmp_path / "a.ts"
    builder = MagicMock()
    builder.parse_file.return_value = _parsed(path, "body")
    builder.link_function_calls.side_effect = RuntimeError("write failed")
    handler = RepositoryEventHandler(builder, tmp_path, perform_initial_scan=False)
    monkeypatch.setattr(handler, "_iter_supported_files", lambda: [path])
    with pytest.raises(RuntimeError, match="write failed"):
        handler._initial_scan()
    assert handler.all_file_data == []


@pytest.mark.parametrize(
    "before, after, changed",
    [
        ("type Name string", "type Name int", True),
        ("func List(req A) {}", "func List(req B) {}", True),
        ("func Serve() { s := &V1{}; rpc.Register(s) }", "func Serve() { s := &V2{}; rpc.Register(s) }", True),
        ("type Name string", "type Name string // a comment", False),
    ],
)
def test_go_types_that_link_rpc_calls_are_facts(tmp_path, monkeypatch, before, after, changed):
    # neither a type declaration nor a parameter type is part of the parsed symbols without INDEX_SOURCE
    path = tmp_path / "contract.go"
    handler = RepositoryEventHandler(MagicMock(), tmp_path, perform_initial_scan=False)
    monkeypatch.setattr(handler, "_iter_supported_files", lambda: [path])

    def save(declaration):
        path.write_text(f"package contract\n\n{declaration}\n", encoding="utf-8")
        parsed = TreeSitterParser("go").parse(path, False, index_source=False)
        handler._resolution_context(path, parsed)
        return handler._resolution_context_changed

    save(before)
    assert save(after) is changed
