"""Native graph regression for calls that shadow an imported function with a lambda."""
import os
import subprocess
import sys

import pytest


SCRIPT = r'''
import asyncio
import importlib.util
import os
import sys
from pathlib import Path

if importlib.util.find_spec("kuzu") is None:
    raise SystemExit(77)
os.environ.update({"DEFAULT_DATABASE": "kuzudb", "CGC_RUNTIME_DB_TYPE": "kuzudb",
                   "CGC_EMBEDDED_BUFFER_POOL_MB": "256", "SCIP_INDEXER": "false",
                   "ENABLE_VECTOR_RESOLVE": "false", "ENABLE_INHERIT_RESOLVE": "false"})
from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.core.jobs import JobManager, JobStatus
from codegraphcontext.tools.graph_builder import GraphBuilder

root = Path(sys.argv[1])
repo = root / "repo"
repo.mkdir()
(repo / "util.py").write_text("def helper():\n    return 0\n", encoding="utf-8")
(repo / "main.py").write_text(
    "from util import helper\ndef one():\n    helper = lambda: 1\n    return helper()\ndef two():\n    return helper()\n",
    encoding="utf-8",
)
manager = KuzuDBManager(str(root / "db"))
try:
    jobs = JobManager()
    async def index():
        builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
        job = jobs.create_job(str(repo), is_dependency=False)
        await builder.build_graph_from_path_async(repo, job_id=job)
        assert jobs.get_job(job).status == JobStatus.COMPLETED
    asyncio.run(index())
    with manager.get_driver().session() as session:
        rows = session.run("""MATCH (a:Function)-[:CALLS]->(b:Function)
            WHERE a.name IN ['one', 'two']
            RETURN a.name AS caller, b.path AS target, b.line_number AS line""").data()
    actual = {(row["caller"], Path(row["target"]).name, row["line"]) for row in rows}
    assert actual == {("one", "main.py", 3), ("two", "util.py", 1)}, actual
finally:
    manager.close_driver()
'''


@pytest.mark.integration
def test_shadowed_lambda_and_import_in_native_graph(tmp_path):
    result = subprocess.run(
        [sys.executable, '-c', SCRIPT, str(tmp_path)], capture_output=True,
        text=True, timeout=90, env=os.environ.copy(),
    )
    if result.returncode == 77:
        pytest.skip('Kuzu is unavailable')
    assert result.returncode == 0, result.stdout + result.stderr
