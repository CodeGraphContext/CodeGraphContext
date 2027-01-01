"""KuzuDB 0.11 may drop links of other repositories when it deletes the last ones of a table. CGC cannot prevent that, but
the next index has to notice it. And it must not run a checkpoint to find out at once: the process crashes afterwards."""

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
import asyncio, json, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder

root, manager = Path(sys.argv[1]), get_database_manager()
one, inner, two = root / "one", root / "one" / "node_modules" / "inner", root / "two"
driver, seen = manager.get_driver(), []
assert manager.get_backend_type() == sys.argv[2], manager.get_backend_type()
builder, finder = GraphBuilder(manager, JobManager(), asyncio.new_event_loop()), CodeFinder(manager)


def index(path):
    asyncio.run(builder.build_graph_from_path_async(path))


def look():
    changes = builder.changes_since_index(one)
    row = next(row for row in finder.list_indexed_repositories() if row["path"] == one.as_posix())
    seen.append([str(changes) if changes else changes is not None, row.get("lost_links"), row.get("outdated")])


for _ in range(5):  # with a checkpoint after each deletion this ends in a segmentation fault
    for path in (one, two):
        builder.delete_repository_from_graph(str(path))
    for path in (one, two):
        index(path)
look()
index(inner)  # its links are its own
look()
builder.delete_repository_from_graph(str(inner))
look()
with driver.session() as session:  # what the defect does
    session.run("MATCH (a:Function {name: 'A'})-[r:CALLS]->(b:Function) DELETE r")
look()
builder.delete_for_rebuild(one)
index(one)
look()
print("SEEN", json.dumps(seen))
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend, library", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug")])
def test_links_that_the_engine_lost(backend, library):
    if importlib.util.find_spec(library) is None:
        pytest.skip(f"{library} unavailable")
    root = Path(tempfile.mkdtemp(prefix="cgc")).resolve()
    try:
        for name, text in {
            "one": "package a\nfunc A() { B(); C() }\nfunc B() { C() }\nfunc C() {}\n",
            "one/node_modules/inner": "package i\nfunc I() { J() }\nfunc J() {}\n",
            "two": "package x\nfunc X() {}\n",
        }.items():
            (root / name).mkdir(parents=True, exist_ok=True)
            (root / name / "a.go").write_text(text, encoding="utf-8")
        environment = dict(
            os.environ, HOME=str(root), SCIP_INDEXER="false", PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
            DEFAULT_DATABASE=backend, CGC_RUNTIME_DB_TYPE=backend,
        )
        grammars = Path.home() / ".cache" / "tree-sitter-language-pack"
        if grammars.is_dir():
            (root / ".cache").mkdir()
            (root / ".cache" / "tree-sitter-language-pack").symlink_to(grammars)
        done = subprocess.run(
            [sys.executable, "-c", SCRIPT, str(root), backend], env=environment, capture_output=True, text=True, timeout=300
        )
        lines = [line for line in done.stdout.splitlines() if line.startswith("SEEN ")]
        assert lines, f"{done.returncode}: {done.stdout[-1500:]}{done.stderr[-1500:]}"
        same = [True, None, None]
        lost = ["KuzuDB lost 2 links when it deleted those of another repository", 2, True]
        assert json.loads(lines[0][5:]) == [same, same, same, lost if backend == "kuzudb" else same, same]
    finally:
        shutil.rmtree(root, ignore_errors=True)
