"""A result of parsing is used again only while all it depends on is the same."""

import os
from types import SimpleNamespace

import pytest

from codegraphcontext.tools import graph_builder
from codegraphcontext.tools.indexing import parse_cache
from codegraphcontext.tools.indexing.parse_cache import ParseCache

RESULT = {"functions": [{"name": "f", "context": ("C", "class", 1), "args": ["x"]}], "imports": []}


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "a.go"
    path.write_text("package a\n", encoding="utf-8")
    return path


def test_a_kept_result_comes_back_as_it_was(tmp_path, source):
    cache = ParseCache(tmp_path, tmp_path / "cache")
    key = cache.key(source, "go", False)
    assert cache.get(source, key) is None
    cache.put(source, key, RESULT)
    found = cache.get(source, cache.key(source, "go", False))
    assert found == RESULT and isinstance(found["functions"][0]["context"], tuple)
    found["functions"].clear()  # later stages change what they get
    assert cache.get(source, key) == RESULT


def test_other_content_options_or_language_are_another_result(tmp_path, source):
    cache = ParseCache(tmp_path, tmp_path / "cache")
    key = cache.key(source, "go", False)
    cache.put(source, key, RESULT)
    assert cache.get(source, cache.key(source, "go", True)) is None
    assert cache.get(source, cache.key(source, "c", False)) is None
    source.write_text("package b\n", encoding="utf-8")
    changed = cache.key(source, "go", False)
    assert cache.get(source, changed) is None
    cache.put(source, changed, {**RESULT, "functions": []})
    assert len([p for p in (tmp_path / "cache").rglob("*") if p.is_file()]) == 1  # an edit replaces the entry


def test_what_must_not_be_kept(tmp_path, source):
    cache = ParseCache(tmp_path, tmp_path / "cache")
    assert cache.key(source, "lua") is None and cache.key(source, "solidity") is None  # they read other files as well
    cache.put(source, None, RESULT)
    cache.put(source, cache.key(source, "go"), {"path": "a", "error": "bad"})
    cache.put(source, cache.key(source, "go"), {"value": object()})
    assert not (tmp_path / "cache").exists() or not [p for p in (tmp_path / "cache").rglob("*") if p.is_file()]


def test_a_damaged_entry_is_parsed_again(tmp_path, source):
    cache = ParseCache(tmp_path, tmp_path / "cache")
    key = cache.key(source, "go")
    cache.put(source, key, RESULT)
    [entry] = [p for p in (tmp_path / "cache").rglob("*") if p.is_file()]
    for damaged in (b"", key, key + b"xx", entry.read_bytes()[:-9]):
        entry.write_bytes(damaged)
        assert cache.get(source, key) is None


def test_a_directory_that_cannot_be_written_is_no_error(tmp_path, source):
    (tmp_path / "file").write_text("", encoding="utf-8")
    cache = ParseCache(tmp_path, tmp_path / "file" / "cache")
    cache.put(source, cache.key(source, "go"), RESULT)
    assert cache.get(source, cache.key(source, "go")) is None


def test_a_full_index_drops_deleted_files_and_what_was_used_the_longest_ago(tmp_path):
    root = tmp_path / "cache"
    caches = {name: ParseCache(tmp_path / name, root) for name in ("old", "new")}
    files = {}
    for name, cache in caches.items():
        (tmp_path / name).mkdir()
        files[name] = [tmp_path / name / f"{i}.go" for i in range(3)]
        for file in files[name]:
            file.write_text(name, encoding="utf-8")
            cache.put(file, cache.key(file, "go"), RESULT)

    def kept(name):
        return [i for i, file in enumerate(files[name]) if caches[name].get(file, caches[name].key(file, "go"))]

    caches["new"].trim(files["new"][:2])
    assert kept("new") == [0, 1] and kept("old") == [0, 1, 2]  # only the repository that was indexed
    for entry in caches["old"].directory.iterdir():
        os.utime(entry, (1, 1))
    size = next(caches["new"].directory.iterdir()).stat().st_size
    caches["new"].trim(files["new"][:2], limit=2 * size)
    assert kept("new") == [0, 1] and kept("old") == []


def test_a_build_without_source_keeps_nothing(tmp_path, source, monkeypatch):
    assert parse_cache._code(tmp_path / "nothing here") is None
    monkeypatch.setattr(parse_cache, "CODE", None)  # as in a standalone binary
    assert ParseCache(tmp_path, tmp_path / "cache").key(source, "go") is None


def _parse_with(monkeypatch, tmp_path, source, parse, **config):
    monkeypatch.setattr(parse_cache, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(graph_builder, "get_config_value", config.get)
    monkeypatch.setattr(parse_cache, "get_config_value", config.get)
    parser = SimpleNamespace(language_name="go", parse=parse)
    builder = SimpleNamespace(generic_extensions=(), generic_filenames=(), get_parser=lambda ext: parser)
    return graph_builder.GraphBuilder.parse_file(builder, tmp_path, source)


@pytest.mark.parametrize(
    "config, parsed", [({}, 1), ({"CACHE_ENABLED": "false"}, 2), ({"REDACT_SECRETS": "true"}, 2)]
)
def test_the_settings_that_turn_it_off(tmp_path, source, monkeypatch, config, parsed):
    calls = []

    def parse(path, is_dependency, index_source):
        calls.append(path)
        return {"path": str(path)}

    for _ in range(2):
        _parse_with(monkeypatch, tmp_path, source, parse, **config)
    assert len(calls) == parsed
    assert (tmp_path / "cache").exists() == (parsed == 1)


def test_a_file_edited_while_it_is_parsed_is_not_kept(tmp_path, source, monkeypatch):
    texts = ["package edited\n"]

    def parse(path, is_dependency, index_source):
        text = path.read_text(encoding="utf-8")
        if texts:
            path.write_text(texts.pop(), encoding="utf-8")
        return {"path": str(path), "text": text}

    assert _parse_with(monkeypatch, tmp_path, source, parse)["text"] == "package a\n"
    assert not (tmp_path / "cache").exists()
    assert _parse_with(monkeypatch, tmp_path, source, parse)["text"] == "package edited\n"
    assert (tmp_path / "cache").exists()


def test_it_is_on_again_after_an_error(monkeypatch):
    monkeypatch.setattr(parse_cache, "get_config_value", {}.get)
    with pytest.raises(RuntimeError), parse_cache.switched_off():
        assert not parse_cache.enabled()
        raise RuntimeError
    assert parse_cache.enabled()


@pytest.mark.parametrize("broken", ["iterdir", "unlink"])
def test_a_directory_that_cannot_be_read_does_not_stop_an_index(tmp_path, source, monkeypatch, broken):
    cache = ParseCache(tmp_path, tmp_path / "cache")
    cache.put(source, cache.key(source, "go"), RESULT)

    def fail(*_, **__):
        raise PermissionError

    monkeypatch.setattr(type(tmp_path), broken, fail)
    cache.trim([source], limit=0)


@pytest.mark.parametrize("config, left", [({}, 1), ({"CACHE_ENABLED": "false"}, 2), ({"REDACT_SECRETS": "true"}, 0)])
def test_what_a_full_index_leaves(tmp_path, monkeypatch, config, left):
    """The entry of a deleted file goes; switched off, nothing is touched; redacting, nothing stays."""
    import asyncio
    from unittest.mock import MagicMock

    from codegraphcontext.tools.indexing.pipeline import run_tree_sitter_index_async

    monkeypatch.setattr(parse_cache, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(parse_cache, "get_config_value", config.get)
    project = tmp_path / "project"
    project.mkdir()
    for name in ("there.go", "gone.go"):
        (project / name).write_text("package a\n", encoding="utf-8")
        ParseCache(project).put(project / name, ParseCache(project).key(project / name, "go"), RESULT)
    (project / "gone.go").unlink()
    writer = MagicMock()
    writer.driver.get_backend_type.return_value = "kuzudb"
    writer._db_manager = None
    jobs = MagicMock()
    asyncio.run(
        run_tree_sitter_index_async(
            project, False, None, None, writer, jobs, {".go": "go"}, lambda *_: None,
            lambda repo, file, dependency: {"path": str(file), "error": "not of interest", "unsupported": True},
            lambda *_: None,
        )
    )
    directory = ParseCache(project).directory
    assert (len(list(directory.iterdir())) if directory.exists() else 0) == left


@pytest.mark.parametrize("command", ["index", "i"])
@pytest.mark.parametrize(
    "options, used, left", [([], True, True), (["--no-cache"], False, True), (["--clear-cache"], False, False)]
)
@pytest.mark.parametrize("force", [[], ["--force"]])
def test_the_options_of_the_command(tmp_path, monkeypatch, command, options, used, left, force):
    from typer.testing import CliRunner

    from codegraphcontext.cli import main

    monkeypatch.setattr(parse_cache, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(main, "_load_credentials", lambda: None)
    sources = []
    for name in ("project", "other"):
        (tmp_path / name).mkdir()
        sources.append(tmp_path / name / "a.go")
        sources[-1].write_text("package a\n", encoding="utf-8")
        cache = ParseCache(tmp_path / name)
        cache.put(sources[-1], cache.key(sources[-1], "go"), RESULT)
    found = []

    def helper(path, context, no_progress):
        cache = ParseCache(tmp_path / "project")
        key = cache.key(sources[0], "go") if parse_cache.enabled() else None
        found.append(cache.get(sources[0], key) == RESULT)

    monkeypatch.setattr(main, "index_helper", helper)
    monkeypatch.setattr(main, "reindex_helper", helper)
    done = CliRunner().invoke(main.app, [command, str(tmp_path / "project"), *force, *options])
    assert done.exit_code == 0, done.output
    assert found == [used]
    assert ParseCache(tmp_path / "project").directory.exists() == left
    assert ParseCache(tmp_path / "other").directory.exists()  # another repository keeps its entries
