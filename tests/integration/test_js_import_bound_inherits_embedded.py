"""Exercise exact INHERITS edges on the native embedded backends."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.unit.tools.test_js_import_bound_inheritance import FILES

SCRIPT = """
import asyncio, json, os, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder
m = get_database_manager(db_path=os.environ['CGC_RUNTIME_DB_PATH'])
try:
    async def index():
        jobs = JobManager()
        builder = GraphBuilder(m, jobs, asyncio.get_running_loop())
        await builder.build_graph_from_path_async(Path(sys.argv[1]), job_id=jobs.create_job(sys.argv[1], is_dependency=False))
    asyncio.run(index())
    rows = []
    with m.get_driver().session() as s:
        for label in ['Class', 'ExternalClass']:
            for r in s.run(f'MATCH (c:Class)-[:INHERITS]->(p:{label}) RETURN c.name AS c, p.name AS p, p.path AS path').data():
                rows.append([r['c'], label, r['p'], r['path']])
    print('RESULT ' + json.dumps(rows))
finally:
    m.close_driver()
"""


@pytest.mark.integration
@pytest.mark.parametrize(
    "backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug")]
)
def test_js_inheritance_edges(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} unavailable")
    repo = (tmp_path / "repo").resolve()
    for rel, source in FILES.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(source, encoding="utf8")
    env = dict(
        os.environ,
        CGC_RUNTIME_DB_TYPE=backend,
        CGC_RUNTIME_DB_PATH=str(tmp_path / "graph.db"),
        SCIP_INDEXER="false",
        ENABLE_INHERIT_RESOLVE="false",
        ENABLE_VECTOR_RESOLVE="false",
        PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
    )
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(repo)],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = json.loads(
        next(x[7:] for x in result.stdout.splitlines() if x.startswith("RESULT "))
    )
    for child, parent, file in [
        ("A", "Base", "base.js"),
        ("D", "Named", "base.js"),
        ("E", "Named", "base.js"),
        ("F", "Base", "base.js"),
        ("G", "Named", "base.js"),
        ("H", "Named", "base.js"),
        ("K", "Local", "child.js"),
        ("TC", "Typed", "typed.ts"),
    ]:
        assert [r[1:] for r in rows if r[0] == child] == [
            ["Class", parent, (repo / file).as_posix()]
        ]
    for child, parent in [
        ("I", "Hidden"),
        ("J", "Component"),
        ("UsageError", "Error"),
        ("Cyclic", "Unknown"),
    ]:
        matches = [r for r in rows if r[0] == child]
        assert len(matches) == 1 and matches[0][1:3] == ["ExternalClass", parent]
