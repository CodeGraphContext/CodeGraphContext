"""A Spring project is indexed whichever of its endpoint columns are empty.

The embedded databases type a column of an UNWIND batch from its values, and one
that is None in every row as STRING. A project with endpoints but no
@Transactional method sent `transactional` that way, and the whole index run
stopped with "STRUCT_EXTRACT(row,transactional) has data type STRING but
expected BOOL".

Each backend runs in a subprocess: kuzu and ladybug must not share a process.
"""

import json
import os
import subprocess
import sys

import pytest

INDEX_SCRIPT = r'''
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

backend, repo, db_path = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
if importlib.util.find_spec("kuzu" if backend == "kuzudb" else "ladybug") is None:
    raise SystemExit(77)
if backend == "ladybugdb":
    from codegraphcontext.core import ladybugdb_unavailable_reason
    reason = ladybugdb_unavailable_reason()
    if reason:
        print(reason)
        raise SystemExit(77)
    from codegraphcontext.core.database_ladybug import LadybugDBManager as Manager
else:
    from codegraphcontext.core.database_kuzu import KuzuDBManager as Manager
from codegraphcontext.core.jobs import JobManager, JobStatus
from codegraphcontext.tools.graph_builder import GraphBuilder

manager = Manager(db_path)
try:
    jobs = JobManager()

    async def index():
        builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
        job_id = jobs.create_job(str(repo), is_dependency=False)
        await builder.build_graph_from_path_async(repo, job_id=job_id)
        return jobs.get_job(job_id)

    # a failed write does not raise here: it is recorded on the job
    job = asyncio.run(index())
    assert job.status is JobStatus.COMPLETED, job.errors
    with manager.get_driver().session() as session:
        rows = session.run(
            "MATCH (f:Function) RETURN f.name AS name, f.http_method AS method, "
            "f.http_path AS path, f.transactional AS transactional"
        ).data()
    print("ROWS=" + json.dumps(
        {r["name"]: [r["method"], r["path"], r["transactional"]] for r in rows}))
finally:
    manager.close_driver()
'''

ENDPOINT = """package demo;
@RestController
public class HelloController {
    @GetMapping("/hello")
    public String hello() { return "hi"; }
}
"""

TRANSACTIONAL = """package demo;
@Service
public class OrderService {
    @Transactional
    public void place() { }
}
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend", ["kuzudb", "ladybugdb"])
@pytest.mark.parametrize(
    "sources, expected",
    [
        pytest.param(
            {"HelloController": ENDPOINT},
            {"hello": ["GET", "/hello", False]},
            id="endpoint-only",
        ),
        pytest.param(
            {"OrderService": TRANSACTIONAL},
            {"place": [None, None, True]},
            id="transactional-only",
        ),
    ],
)
def test_spring_project_is_indexed(tmp_path, backend, sources, expected):
    repo = tmp_path / "app"
    repo.mkdir()
    for name, source in sources.items():
        (repo / f"{name}.java").write_text(source, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-c", INDEX_SCRIPT, backend, str(repo), str(tmp_path / "db")],
        env={
            **os.environ,
            "CGC_RUNTIME_DB_TYPE": backend,
            "DEFAULT_DATABASE": backend,
            "SCIP_INDEXER": "false",
            "CGC_EMBEDDED_BUFFER_POOL_MB": "256",
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode == 77:
        pytest.skip(result.stdout.strip() or f"{backend} is unavailable")

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    rows = [line for line in result.stdout.splitlines() if line.startswith("ROWS=")]
    assert rows, output
    assert json.loads(rows[0][len("ROWS="):]) == expected
