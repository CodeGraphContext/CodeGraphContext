"""IMPLEMENTS of Go in a real embedded database, also after the file with the interface or the type changes."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = """
import asyncio, json, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.tools.graph_builder import GraphBuilder

repo = Path(sys.argv[1])
manager = get_database_manager(db_path=str(repo.parent / "db"))
states = {}


def write(name, text):
    (repo / name).write_text("package app\\n\\n" + text)


def look(step):
    with manager.get_driver().session() as session:
        rows = session.run("MATCH (s:Struct)-[r:IMPLEMENTS]->(i:Interface) RETURN s.name AS s, i.name AS i").data()
    states[step] = sorted(f"{row['s']} > {row['i']}" for row in rows)


async def index():
    jobs = JobManager()
    builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
    await builder.build_graph_from_path_async(repo, job_id=jobs.create_job(str(repo), is_dependency=False))
    return builder


try:
    write("store.go", "type Store interface{ Get() int }\\n")
    write("db.go", "type db struct{}\\n\\nfunc (db) Get() int { return 1 }\\n")
    write("cache.go", "type cache struct{}\\n\\nfunc (*cache) Get() int { return 1 }\\n")
    write("put.go", "func (*cache) Put(int) {}\\n")
    builder = asyncio.run(index())
    look("indexed")
    handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
    handler.imports_map = builder.pre_scan_imports(list(repo.glob("*.go")))
    handler._resolution_context(repo / "store.go")
    for step, name, text in (
        ("the same again", "store.go", "type Store interface{ Get() int }\\n"),
        ("one more method", "store.go", "type Store interface{ Get() int; Put(int) }\\n"),
        ("the type has it", "db.go", "type db struct{}\\n\\nfunc (db) Get() int { return 1 }\\nfunc (db) Put(int) {}\\n"),
        ("another signature", "put.go", "func (*cache) Put(string) {}\\n"),
    ):
        write(name, text)
        handler._handle_modification(str(repo / name))
        look(step)
    handler.cancel_timers()
    print("STATES " + json.dumps(states))
finally:
    manager.close_driver()
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend, module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug"), ("falkordb", "redislite")])
def test_implements_follows_the_files(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ, "CGC_RUNTIME_DB_TYPE": backend, "SCIP_INDEXER": "false",
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
    }
    result = subprocess.run([sys.executable, "-c", SCRIPT, str(repo)], env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    cache, db = "cache > Store", "db > Store"
    assert json.loads(next(line for line in result.stdout.splitlines() if line.startswith("STATES "))[7:]) == {
        "indexed": [cache, db],
        "the same again": [cache, db],
        "one more method": [cache],
        "the type has it": [cache, db],
        "another signature": [db],
    }
