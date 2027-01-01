"""An index that is rebuilt or watched leaves the graphs of others, and nothing that was saved meanwhile gets lost."""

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
import asyncio, json, os, sys, time
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.core.watcher import CodeWatcher
from codegraphcontext.tools import graph_builder
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder

root = Path(sys.argv[1])
manager = get_database_manager()
assert manager.get_backend_type() == sys.argv[2], manager.get_backend_type()
loop = asyncio.new_event_loop()
builder, finder = GraphBuilder(manager, JobManager(), loop), CodeFinder(manager)
seen = {}


def write(name, text):
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)


def index(name, **kwargs):
    loop.run_until_complete(builder.build_graph_from_path_async(root / name, **kwargs))


def names():
    with manager.get_driver().session() as session:
        return sorted(row["name"] for row in session.run("MATCH (f:Function) RETURN f.name AS name").data()
                      if row["name"] != "<module>")


def look(step):
    listed = {
        Path(row["path"]).name: [key for key in ("outdated", "unfinished") if row.get(key)]
        for row in finder.list_indexed_repositories()
    }
    seen[step] = [listed, names()]


def up_to_date(*repositories):
    # whether `cgc index` would leave the graph as it is, None if that is not known
    return [changes if changes is None else not changes for changes in map(builder.changes_since_index, (root / r for r in repositories))]


# a package in the project that its own index leaves out
write("web/app.js", "function app() {}\\n"); write("web/node_modules/pad/index.js", "function pad() {}\\n")
index("web"); index("web/node_modules/pad", is_dependency=True); look("a package")
seen["the package is apart"] = up_to_date("web", "web/node_modules/pad")
seen["gone with it"] = builder.delete_for_rebuild(root / "web"); index("web"); look("rebuilt")
seen["still apart"] = up_to_date("web", "web/node_modules/pad")
seen["files to watch"] = sorted(Path(path).name for path in builder.get_repo_file_paths(root / "web"))
builder.delete_repository_from_graph(str(root / "web")); builder.delete_repository_from_graph(str(root / "web/node_modules/pad"))

# a repository inside of another one, whose files are those of both
write("mono/main.py", "def main(): pass\\n"); write("mono/api/api.py", "def api(): pass\\n")
index("mono/api"); index("mono"); look("a repository inside")
seen["both have its files"] = up_to_date("mono", "mono/api")
seen["gone with the outer one"] = [Path(path).name for path in builder.delete_for_rebuild(root / "mono")]

# a file whose name no database takes is no reason to index again and again
index("mono")
with open(os.fsencode(root / "mono") + b"/caf\\xe9.py", "w") as file:
    file.write("def cafe(): pass\\n")
builder.delete_for_rebuild(root / "mono"); index("mono"); look("a name that is not UTF-8")
os.unlink(os.fsencode(root / "mono") + b"/caf\\xe9.py")

# saved, added and deleted between the index and the watcher
write("mono/old.py", "def old(): pass\\n")
builder.delete_for_rebuild(root / "mono"); began = time.time() - 1; index("mono")
write("mono/main.py", "def main(): pass\\ndef saved(): pass\\n"); write("mono/new.py", "def added(): pass\\n"); (root / "mono/old.py").unlink()
write("mono/moved.py", "def moved(): pass\\n"); os.utime(root / "mono/moved.py", (1e9, 1e9))  # `mv` keeps the time
watcher = CodeWatcher(builder, JobManager()); watcher.start()
watcher.watch_directory(str(root / "mono"), perform_initial_scan=False, changed_since=began)
wanted, until = ["added", "api", "main", "moved", "saved"], time.time() + 40
while names() != wanted and time.time() < until:
    time.sleep(0.3)
look("saved meanwhile"); watcher.stop()

# an index that fails is not one that runs, for another process either
async def fail(path, *_args, **_kwargs):
    builder._writer.add_repository_to_graph(path)
    raise OSError("no space left")


graph_builder.run_tree_sitter_index_async = fail
builder.delete_for_rebuild(root / "mono"); index("mono")
with manager.get_driver().session() as session:
    seen["failed"] = session.run("MATCH (r:Repository) RETURN r.index_state AS state").data()
print("SEEN", json.dumps(seen))
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend, library", [("falkordb", "redislite"), ("kuzudb", "kuzu")])
def test_other_graphs_and_files_saved_meanwhile(backend, library):
    if importlib.util.find_spec(library) is None:
        pytest.skip(f"{library} unavailable")
    root = Path(tempfile.mkdtemp(prefix="cgc")).resolve()  # short: the path of a socket has a limit
    try:
        environment = dict(
            os.environ, HOME=str(root), SCIP_INDEXER="false", PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
            DEFAULT_DATABASE=backend, CGC_RUNTIME_DB_TYPE=backend,
        )
        grammars = Path.home() / ".cache" / "tree-sitter-language-pack"
        if grammars.is_dir():
            (root / ".cache").mkdir()
            (root / ".cache" / "tree-sitter-language-pack").symlink_to(grammars)
        done = subprocess.run(
            [sys.executable, "-c", SCRIPT, str(root / "code"), backend], env=environment, capture_output=True, text=True, timeout=170,
        )
        lines = [line for line in done.stdout.splitlines() if line.startswith("SEEN ")]
        assert lines, done.stdout[-1500:] + done.stderr[-1500:]
        assert json.loads(lines[0][5:]) == {
            "a package": [{"pad": [], "web": []}, ["app", "pad"]],
            "the package is apart": [True, True],
            "gone with it": [],
            "rebuilt": [{"pad": [], "web": []}, ["app", "pad"]],
            "still apart": [True, True],
            "files to watch": ["app.js"],
            "both have its files": [None, None],
            "a repository inside": [{"api": [], "mono": []}, ["api", "main"]],
            "gone with the outer one": ["api"],
            "a name that is not UTF-8": [{"mono": []}, ["api", "main"]],
            "saved meanwhile": [{"mono": []}, ["added", "api", "main", "moved", "saved"]],
            "failed": [{"state": "unfinished and failed"}],
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)
