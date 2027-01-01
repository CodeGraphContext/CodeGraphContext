"""`cgc index` and `cgc update` compare the content of the files with what the graph was written from, and
`cgc watch` the version of the code."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT = """
import asyncio, json, os, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools import graph_builder as module
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.indexing import index_state

repo = Path(sys.argv[1])
manager = get_database_manager()
assert manager.get_backend_type() == sys.argv[2], manager.get_backend_type()
loop = asyncio.new_event_loop()
builder = module.GraphBuilder(manager, JobManager(), loop)
finder = CodeFinder(manager)
seen, outdated = {}, {}


def index(path=repo, delete=True):
    if delete:
        builder.delete_repository_from_graph(str(path))
    loop.run_until_complete(builder.build_graph_from_path_async(path))


def look(step):
    changes = builder.changes_since_index(repo)
    names = lambda paths: [Path(path).name for path in paths]
    seen[step] = changes and [names(changes.changed), names(changes.added), names(changes.deleted), changes.other]
    if changes is not None and not changes:
        seen[step] = "same"
    outdated[step] = [
        f"{Path(row['path']).name} {row.get('outdated') and 'outdated' or row['unfinished']}"
        for row in finder.list_indexed_repositories() if row.get("outdated") or row.get("unfinished")
    ]


index(); look("indexed")
(repo / "a.go").write_text("package a\\nfunc A(x, y int) {}\\n"); look("edited")
index(); look("indexed again")
(repo / "c.go").write_text("package a\\n"); (repo / "b.go").unlink(); look("added and deleted")
index(); look("rebuilt")
(repo / "go.mod").write_text("module example.com/other\\n"); look("project file")
index(); look("project file indexed")
os.environ["SKIP_EXTERNAL_RESOLUTION"] = "true"; look("setting")
del os.environ["SKIP_EXTERNAL_RESOLUTION"]; look("setting back")
builder.update_file_in_graph(repo / "a.go", repo, {}); look("one file updated")
code, index_state.CODE = index_state.CODE, "another version"; look("another version")
builder.update_file_in_graph(repo / "a.go", repo, {}); look("one file updated by it")
index(); look("indexed by it")
index_state.CODE = code; look("this version again")
index(); look("indexed after the update")


def fail(*args, **kwargs):
    raise RuntimeError("interrupted")


run, module.run_tree_sitter_index_async = module.run_tree_sitter_index_async, fail
try:
    index()
except RuntimeError:
    pass
look("interrupted")
module.run_tree_sitter_index_async = run
index(); look("indexed after the interruption")
index(delete=False); look("written over"); index()
index(repo / "a.go", delete=False); look("one file indexed"); index()
index(repo / "inner"); look("a repository inside it"); index()
work, builder._writer._get_all_node_labels = builder._writer._get_all_node_labels, fail
try:
    builder.delete_repository_from_graph(str(repo))
except RuntimeError:
    pass
builder._writer._get_all_node_labels = work
look("deletion interrupted"); index()
(repo / "notes.xml").write_text("<project/>"); look("any XML")
(repo / "pom.xml").write_text("<project/>"); look("a build"); index()
(repo.parent / "go.mod").write_text("module example.com/above\\n"); look("configuration above"); index()
other = module.GraphBuilder(manager, JobManager(), loop)
add = other._writer.add_repository_to_graph


def late(*args, **kwargs):
    add(*args, **kwargs)
    builder._writer.forget_index_state(repo, "unfinished another run")


other._writer.add_repository_to_graph = late
builder.delete_repository_from_graph(str(repo))
try:
    loop.run_until_complete(other.build_graph_from_path_async(repo))
except index_state.IndexTakenOver:
    look("another run began meanwhile")
builder._writer.finish_run("unfinished another run")
index()
with manager.get_driver().session() as session:
    session.run("MATCH (r:Repository {path: $path}) SET r.index_state = $run", path=repo.as_posix(), run=index_state.new_run())
look("another process indexes")
index_state._RUNS.clear(); look("that process is gone")
parse = builder.parse_file
builder.parse_file = lambda root, path, *rest, **options: (
    {"path": str(path), "error": "no grammar", "parse_failed": True} if path.name == "a.go" else parse(root, path, *rest, **options)
)
index(); look("a file was not parsed")
builder.parse_file = parse; index(); look("parsed again")
print("SEEN", json.dumps([seen, {step: marks for step, marks in outdated.items() if marks}]))
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend, library", [("falkordb", "redislite"), ("kuzudb", "kuzu")])
def test_what_changed_since_the_last_index(backend, library):
    if importlib.util.find_spec(library) is None:
        pytest.skip(f"{library} unavailable")
    root = Path(tempfile.mkdtemp(prefix="cgc")).resolve()  # short: the path of a socket has a limit
    try:
        repo = root / "repo"
        (repo / "inner").mkdir(parents=True)
        (repo / "inner" / "i.go").write_text("package inner\nfunc I() {}\n", encoding="utf-8")
        (repo / "go.mod").write_text("module example.com/a\n", encoding="utf-8")
        (repo / "a.go").write_text("package a\nfunc A(x int) {}\n", encoding="utf-8")
        (repo / "b.go").write_text("package a\nfunc B() { A(1) }\n", encoding="utf-8")
        environment = dict(
            os.environ, HOME=str(root), SCIP_INDEXER="false", PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
            DEFAULT_DATABASE=backend, CGC_RUNTIME_DB_TYPE=backend,
        )
        grammars = Path.home() / ".cache" / "tree-sitter-language-pack"
        if grammars.is_dir():
            (root / ".cache").mkdir()
            (root / ".cache" / "tree-sitter-language-pack").symlink_to(grammars)
        done = subprocess.run(
            [sys.executable, "-c", SCRIPT, str(repo), backend], env=environment, capture_output=True, text=True, timeout=120,
        )
        lines = [line for line in done.stdout.splitlines() if line.startswith("SEEN ")]
        assert lines, done.stdout[-1500:] + done.stderr[-1500:]
        seen, outdated = json.loads(lines[0][5:])
        assert outdated == {
            "setting": ["repo outdated"],
            "another version": ["repo outdated"],
            "one file updated by it": ["repo outdated"],
            "this version again": ["repo outdated"],
            "deletion interrupted": ["repo interrupted"],
            "another run began meanwhile": ["repo running"],
            "another process indexes": ["repo running"],
            "that process is gone": ["repo interrupted"],
        }
        assert seen == {
            "indexed": "same",
            "edited": [["a.go"], [], [], True],
            "indexed again": "same",
            "added and deleted": [[], ["c.go"], ["b.go"], True],
            "rebuilt": "same",
            "project file": [[], [], [], True],
            "project file indexed": "same",
            "setting": [[], [], [], True],
            "setting back": "same",
            "one file updated": None,
            "another version": None,
            "one file updated by it": None,
            "indexed by it": "same",
            "this version again": [[], [], [], True],
            "indexed after the update": "same",
            "interrupted": None,
            "indexed after the interruption": "same",
            "written over": None,
            "one file indexed": None,
            "a repository inside it": None,
            "deletion interrupted": None,
            "any XML": "same",
            "a build": [[], [], [], True],
            "configuration above": [[], [], [], True],
            "another run began meanwhile": None,
            "another process indexes": None,
            "that process is gone": None,
            "a file was not parsed": None,
            "parsed again": "same",
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)
