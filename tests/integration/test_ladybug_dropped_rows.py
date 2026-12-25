"""LadybugDB drops rows of a batch of links without an error (#1710). A third of them is dropped here on purpose, also in
the query that looks for them, and the graph must not lack anything. In processes of its own: the library cannot be
loaded beside that of KuzuDB."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INDEX = """
import asyncio, json, random, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.database_embedded_kuzu import EmbeddedSessionWrapper
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder

chance, execute = random.Random(7), EmbeddedSessionWrapper._execute_bound
dropped = one_by_one = 0

def drop(self, query, parameters):
    global dropped, one_by_one
    rows = parameters.get("batch")
    nodes = any(f"({name}" in query for name in ("m:Module", "p:Parameter"))
    if "UNWIND $batch" in query and ("]->" in query or nodes) and isinstance(rows, list):
        if len(rows) == 1:
            one_by_one += 1
        elif sys.argv[3] == "drop":
            kept = [row for row in rows if chance.random() > 0.33] or rows[:1]
            dropped += len(rows) - len(kept)
            parameters = {**parameters, "batch": kept}
    return execute(self, query, parameters)

EmbeddedSessionWrapper._execute_bound = drop
manager = get_database_manager(db_path=sys.argv[2])
assert manager.get_backend_type() == "ladybugdb", manager.get_backend_type()
loop = asyncio.new_event_loop()
loop.run_until_complete(GraphBuilder(manager, JobManager(), loop).build_graph_from_path_async(Path(sys.argv[1])))
with manager.get_driver().session() as session:
    links = session.run(
        "MATCH (a)-[r]->(b) RETURN label(r) AS t, label(a) AS al, a.name AS an, label(b) AS bl, b.name AS bn, "
        "b.line_number AS line, r.line_number AS at, r.confidence_label AS label, r.resolution_tier AS tier"
    ).data()
print("RESULT", json.dumps([dropped, one_by_one, sorted(json.dumps(link, sort_keys=True) for link in links)]))
"""

SESSIONS = """
import json, sys
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.database_embedded_kuzu import EmbeddedSessionWrapper

LINKS = (
    "UNWIND $batch AS row MATCH (a:Function {name: row.a, path: row.path}), (b:Function {name: row.b, path: row.path}) "
    "MERGE (a)-[r:CALLS {line_number: row.line}]->(b)"
)
execute = EmbeddedSessionWrapper._execute_bound


def drop_first(self, query, parameters):
    rows = parameters.get("batch", [])
    return execute(self, query, {**parameters, "batch": rows[1:]} if "MERGE" in query and len(rows) > 1 else parameters)


def rows(callee):
    return [{"a": "A", "b": callee, "path": f"/pkg/{i}", "line": 7} for i in range(60)]


def make(session, name):
    session.run("CREATE (f:Function {uid: $name, name: $name, path: '/pkg/0', line_number: 1})", name=name)


driver = get_database_manager(db_path=sys.argv[2]).get_driver()
EmbeddedSessionWrapper._execute_bound = drop_first
with driver.session() as session:
    make(session, "A")
    make(session, "B")
    session.run(LINKS, batch=rows("B"))  # which reads the nodes and keeps them
    with driver.session() as other:
        make(other, "C")
    session.run(LINKS, batch=rows("C"))
    found = session.run("MATCH (:Function)-[:CALLS]->(f:Function) RETURN f.name AS name ORDER BY name").data()
print("RESULT", json.dumps([row["name"] for row in found]))
"""


def _index(tmp_path, mode, script=INDEX):
    home = tmp_path / mode
    (home / ".cache").mkdir(parents=True)
    grammars = Path.home() / ".cache" / "tree-sitter-language-pack"
    if grammars.is_dir():
        (home / ".cache" / "tree-sitter-language-pack").symlink_to(grammars)
    environment = dict(os.environ, HOME=str(home), SCIP_INDEXER="false", PYTHONPATH=str(ROOT / "src"),
                       DEFAULT_DATABASE="ladybugdb", CGC_RUNTIME_DB_TYPE="ladybugdb")
    done = subprocess.run([sys.executable, "-c", script, str(tmp_path / "project"), str(home / "db"), mode],
                          env=environment, cwd=home, capture_output=True, text=True, timeout=180)
    [result] = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")] or [done.stderr[-1500:]]
    return json.loads(result.removeprefix("RESULT "))


@pytest.mark.integration
@pytest.mark.skipif(importlib.util.find_spec("ladybug") is None, reason="ladybug unavailable")
def test_the_graph_has_what_the_batches_dropped(tmp_path):
    for name in "abc":
        folder = tmp_path / "project" / name
        folder.mkdir(parents=True)
        (folder / f"{name}.py").write_text(
            "class Base:\n    def run(self):\n        return helper()\n\n\n"
            "class Child(Base):\n    def stop(self):\n        return self.run()\n\n\n"
            "def helper():\n    def inner():\n        return 1\n    return inner()\n", encoding="utf-8")
    nothing, few, whole = _index(tmp_path, "whole")
    dropped, repeated, links = _index(tmp_path, "drop")
    assert not nothing and dropped > 20
    assert links == whole and len(links) > 30
    assert repeated > few  # and a batch that lost nothing is not written twice
    assert few < len(whole) / 2


@pytest.mark.integration
@pytest.mark.skipif(importlib.util.find_spec("ladybug") is None, reason="ladybug unavailable")
def test_a_node_that_another_session_made(tmp_path):
    assert _index(tmp_path, "sessions", SESSIONS) == ["B", "C"]
