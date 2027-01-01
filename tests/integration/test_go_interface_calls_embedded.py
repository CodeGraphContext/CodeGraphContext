"""Calls through a Go interface in a real embedded database, also after a file with an implementation changes."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

APP = """package app

type Store interface{ Get() int }

type db struct{}

func (db) Get() int { return 1 }

func Run(s Store) { s.Get() }
"""
CACHE = "package app\n\ntype cache struct{}\n\nfunc (*cache) Get() int { return 2 }\n"
OTHER = "package app\n\ntype cache struct{}\n\nfunc (*cache) Get() string { return \"\" }\n"

SCRIPT = """
import asyncio, json, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.tools.graph_builder import GraphBuilder

repo, cache, other = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
manager = get_database_manager(db_path=str(repo.parent / "db"))

async def index():
    jobs = JobManager()
    builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
    await builder.build_graph_from_path_async(repo, job_id=jobs.create_job(str(repo), is_dependency=False))
    return builder

def edges():
    found = []
    with manager.get_driver().session() as session:
        for kind in ("CALLS", "HEURISTIC_CALLS"):
            rows = session.run(
                f"MATCH (:Function {{name: 'Run'}})-[r:{kind}]->(f:Function) "
                "RETURN f.path AS path, r.resolution_method AS method, r.confidence_label AS label"
            ).data()
            found.extend([kind, Path(row["path"]).name, row["method"], row["label"]] for row in rows)
    return sorted(found)

try:
    builder = asyncio.run(index())
    states = [edges()]
    handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
    handler.imports_map = builder.pre_scan_imports(list(repo.glob("*.go")))
    handler._resolution_context(repo / "app.go")
    for text in (cache, other):
        (repo / "cache.go").write_text(text)
        handler._handle_modification(str(repo / "cache.go"))
        states.append(edges())
    handler.cancel_timers()
    print("STATES " + json.dumps(states))
finally:
    manager.close_driver()
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend, module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug"), ("falkordb", "redislite")])
def test_implementations_follow_the_files(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.go").write_text(APP)
    env = {
        **os.environ,
        "CGC_RUNTIME_DB_TYPE": backend,
        "SCIP_INDEXER": "false",
        "ENABLE_INHERIT_RESOLVE": "true",  # it looks for a better target of a guess, which these edges are not
        "ENABLE_VECTOR_RESOLVE": "false",
        "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
    }
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(repo), CACHE, OTHER], env=env, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr
    states = json.loads(next(line for line in result.stdout.splitlines() if line.startswith("STATES "))[7:])
    only = [["CALLS", "app.go", "go_interface", "INFERRED"]]
    assert states == [
        only,
        [
            ["HEURISTIC_CALLS", "app.go", "go_interface", "AMBIGUOUS"],
            ["HEURISTIC_CALLS", "cache.go", "go_interface", "AMBIGUOUS"],
        ],
        only,
    ]
