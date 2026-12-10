"""The comparison adapter exports stored ownership, file calls and recursive calls."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.integration
def test_kuzu_accuracy_export_is_lossless_for_supported_edges(tmp_path):
    if importlib.util.find_spec("kuzu") is None:
        pytest.skip("kuzu is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    db = tmp_path / "graph.kuzu"
    script = '''
import sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
repo, path = sys.argv[1:]
a, b = str(Path(repo)/'a.py'), str(Path(repo)/'b.py')
manager = get_database_manager(db_path=path)
try:
    with manager.get_driver().session() as s:
        for p in (a,b):
            s.run('MERGE (f:File {path: $path}) SET f.name = $name', path=p, name=Path(p).name)
        for uid, name, line in [('recursive','recur',1),('method','method',6)]:
            s.run('MERGE (f:Function {uid: $uid}) SET f.name=$name, f.path=$path, f.line_number=$line',
                  uid=uid, name=name, path=a, line=line)
        s.run("MERGE (c:Class {uid: 'worker'}) SET c.name='Worker', c.path=$path, c.line_number=4, c.end_line=8", path=a)
        s.run("MATCH (c:Class {uid:'worker'}), (f:Function {uid:'method'}) MERGE (c)-[:CONTAINS]->(f)")
        s.run("MATCH (f:File {path:$path}), (g:Function {uid:'recursive'}) MERGE (f)-[:CALLS]->(g)", path=a)
        s.run("MATCH (f:Function {uid:'recursive'}), (g:Function {uid:'recursive'}) MERGE (f)-[:CALLS]->(g)")
        s.run("MATCH (f:Function {uid:'method'}), (g:Function {uid:'recursive'}) MERGE (f)-[:CALLS]->(g)")
        s.run("MATCH (f:File {path:$b}), (g:File {path:$a}) MERGE (f)-[:IMPORTS_FROM]->(g)", a=a,b=b)
        s.run("MATCH (f:File {path:$b}), (g:Function {uid:'recursive'}) MERGE (f)-[:IMPORTS_SYMBOL]->(g)", b=b)
finally:
    manager.close_driver()
'''
    env = {**os.environ, "CGC_RUNTIME_DB_TYPE": "kuzudb", "CGC_EMBEDDED_BUFFER_POOL_MB": "128",
           "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    created = subprocess.run([sys.executable, "-c", script, str(repo), str(db)], env=env,
                             capture_output=True, text=True, timeout=60)
    assert created.returncode == 0, created.stdout + created.stderr
    adapter = Path(__file__).resolve().parents[2] / "benchmarks/code_graph_accuracy/cgc_edges.py"
    out = tmp_path / "edges.jsonl"
    exported = subprocess.run([sys.executable, str(adapter), str(db), str(repo), str(out)],
                              capture_output=True, text=True, timeout=60)
    assert exported.returncode == 0, exported.stdout + exported.stderr
    edges = {(e["rel"], e["from"], e["to"]) for e in map(json.loads, out.read_text().splitlines())}
    assert edges == {
        ("CALLS", "a.py", "a.py::function:recur"),
        ("CALLS", "a.py::function:recur", "a.py::function:recur"),
        ("CALLS", "a.py::method:Worker.method", "a.py::function:recur"),
        ("IMPORTS_FROM", "b.py", "a.py"),
        ("IMPORTS", "b.py", "a.py::function:recur"),
    }
