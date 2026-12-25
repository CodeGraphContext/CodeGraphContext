"""A module declared in several files is one node, and it must keep the members of all of them when files are written
together. Each run has its own process: the embedded database cannot share one with the other libraries."""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

RUBY = """module Shared
  def self.{0}
  end
end
"""

INDEX = """
import asyncio, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter

manager = get_database_manager()
assert manager.get_backend_type() == sys.argv[2], manager.get_backend_type()
together, write = [], GraphWriter.add_files_to_graph
def add_files_to_graph(self, files, *args):
    write(self, files, *args)
    together.append(len(files))
GraphWriter.add_files_to_graph = add_files_to_graph
loop = asyncio.new_event_loop()
builder = GraphBuilder(manager, JobManager(), loop)
loop.run_until_complete(builder.build_graph_from_path_async(Path(sys.argv[1])))
with manager.get_driver().session() as session:
    members = session.run("MATCH (:Module {name: 'Shared'})-[:CONTAINS]->(f:Function) RETURN f.name AS n ORDER BY n").data()
    parameters = session.run("MATCH (:Function {name: 'F'})-[r:HAS_PARAMETER]->() RETURN count(r) AS c").data()
print("MEMBERS", *[row["n"] for row in members], parameters[0]["c"], *together)
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend, library", [
    ("falkordb", "redislite"), ("kuzudb", "kuzu"), ("ladybugdb", "ladybug"), ("relate", "relate"),
])
def test_a_module_reopened_in_several_files_keeps_all_its_members(backend, library):
    if importlib.util.find_spec(library) is None:
        pytest.skip(f"{library} unavailable")
    root = Path(tempfile.mkdtemp(prefix="cgc")).resolve()  # short: the path of the socket has a limit
    try:
        project = root / "project"
        for name in ("a", "b", "c"):
            (project / name).mkdir(parents=True)
            (project / f"go_{name}").mkdir()
            (project / name / f"{name}.rb").write_text(RUBY.format(f"from_{name}"), encoding="utf-8")
            (project / f"go_{name}" / f"{name}.go").write_text(f"package {name}\nfunc F(x int) {{}}\n", encoding="utf-8")
        environment = dict(
            os.environ, HOME=str(root), SCIP_INDEXER="false", PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
            DEFAULT_DATABASE=backend, CGC_RUNTIME_DB_TYPE=backend,
        )
        grammars = Path.home() / ".cache" / "tree-sitter-language-pack"
        if grammars.is_dir():
            (root / ".cache").mkdir()
            (root / ".cache" / "tree-sitter-language-pack").symlink_to(grammars)
        done = subprocess.run(
            [sys.executable, "-c", INDEX, str(project), backend], env=environment, capture_output=True, text=True, timeout=120,
        )
        assert "MEMBERS from_a from_b from_c 3 3" in done.stdout, done.stdout[-1500:] + done.stderr[-1500:]
    finally:
        shutil.rmtree(root, ignore_errors=True)
