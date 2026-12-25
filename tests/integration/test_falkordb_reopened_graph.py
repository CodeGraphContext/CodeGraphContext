"""A FalkorDB graph that is loaded from disk takes a new index as well as an empty one does."""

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
from codegraphcontext.core.database_falkordb import FalkorDBManager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder
repo, m = Path(sys.argv[1]), FalkorDBManager(db_path=sys.argv[2])
try:
    if sys.argv[3] == 'old':  # as earlier versions did
        with m.get_driver().session() as s:
            s.run('CREATE INDEX FOR (f:Function) ON (f.name, f.path, f.line_number, f.occurrence_index)')
    async def index():
        jobs = JobManager()
        builder = GraphBuilder(m, jobs, asyncio.get_running_loop())
        builder.delete_repository_from_graph(str(repo))
        await builder.build_graph_from_path_async(repo, job_id=jobs.create_job(str(repo), is_dependency=False))
    asyncio.run(index())
    with m.get_driver().session() as s:
        count = lambda pattern: s.run(f'MATCH {pattern} RETURN count(*) AS c').single()['c']
        print('RESULT ' + json.dumps([
            count('(:Function)'), count('(:File)-[:CONTAINS]->(:Function)'), count('(:Function)-[:HAS_PARAMETER]->()')
        ]))
finally:
    m.close_driver()
"""


@pytest.mark.integration
@pytest.mark.skipif(importlib.util.find_spec("redislite") is None, reason="falkordblite unavailable")
def test_functions_are_linked_in_a_graph_loaded_from_disk():
    # not tmp_path: the path of a unix socket may have some 100 characters
    root = Path(tempfile.mkdtemp(prefix="cgc")).resolve()
    try:
        (root / "repo").mkdir()
        (root / "repo/a.py").write_text("def one(x, y):\n    pass\n\n\ndef two(z):\n    pass\n", encoding="utf-8")
        env = dict(
            os.environ, HOME=str(root), SCIP_INDEXER="false", PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src")
        )
        for schema in ("old", "new", "new"):
            command = [sys.executable, "-c", SCRIPT, str(root / "repo"), str(root / "db/graph"), schema]
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=120)
            assert result.returncode == 0, result.stdout + result.stderr
            (line,) = [line for line in result.stdout.splitlines() if line.startswith("RESULT ")]
            functions, linked, parameters = json.loads(line[7:])
            assert functions >= 2 and (linked, parameters) == (functions, 3)
    finally:
        shutil.rmtree(root)
