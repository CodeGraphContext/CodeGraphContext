"""Relate indexing, lifecycle, bundle, CLI and independent backend parity."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from codegraphcontext.core.cgc_bundle import CGCBundle
from codegraphcontext.core.database_relate import RelateDBManager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder


def _build(manager, repo):
    async def run():
        jobs = JobManager()
        builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
        job_id = jobs.create_job(str(repo), is_dependency=False)
        await builder.build_graph_from_path_async(repo, job_id=job_id)
        job = jobs.get_job(job_id)
        assert job.status.value == "completed", job.errors
        assert builder.last_index_summary["failed_files"] == 0
        return builder

    return asyncio.run(run())


def _snapshot(manager):
    with manager.get_driver().session() as session:
        nodes = session.run(
            "MATCH (n) RETURN labels(n) AS labels,n.name AS name,n.path AS path,"
            "n.line_number AS line,n.occurrence_index AS occurrence"
        ).data()
        edges = session.run(
            "MATCH (a)-[r]->(b) RETURN labels(a) AS al,a.name AS an,a.path AS ap,"
            "a.line_number AS aline,a.occurrence_index AS ao,type(r) AS type,"
            "labels(b) AS bl,b.name AS bn,b.path AS bp,b.line_number AS bline,"
            "b.occurrence_index AS bo,r.line_number AS line"
        ).data()

    def canonical(rows):
        for row in rows:
            for key in ("labels", "al", "bl"):
                if key in row:
                    row[key] = sorted([row[key]] if isinstance(row[key], str) else row[key])
        return sorted(json.dumps(row, sort_keys=True) for row in rows)

    return {"nodes": canonical(nodes), "edges": canonical(edges)}


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    pytest.importorskip("relate")
    monkeypatch.setenv("SCIP_INDEXER", "false")
    monkeypatch.setenv("ENABLE_VECTOR_RESOLVE", "false")
    repo = tmp_path / "repo"
    sample = Path(__file__).resolve().parents[2] / "examples/relate_impact/sample_project"
    shutil.copytree(sample, repo)
    manager = RelateDBManager(tmp_path / "graph")
    try:
        builder = _build(manager, repo)
        yield manager, builder, repo
    finally:
        manager.close_driver()


def test_indexing_call_paths_and_repeat_index_are_stable(indexed):
    manager, _, repo = indexed
    finder = CodeFinder(manager)
    assert {r["caller_function"] for r in finder.who_calls_function("apply_discount")} == {"calculate_total"}
    assert {r["caller_name"] for r in finder.find_all_callers("apply_discount")} == {
        "handle_order",
        "checkout",
        "calculate_total",
    }
    chains = finder.find_function_call_chain("handle_order", "apply_discount")
    assert [n["name"] for n in chains[0]["function_chain"]] == [
        "handle_order",
        "checkout",
        "calculate_total",
        "apply_discount",
    ]
    before = _snapshot(manager)
    _build(manager, repo)
    assert _snapshot(manager) == before


def test_watcher_updates_and_removes_call_edges(indexed):
    manager, builder, repo = indexed
    handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
    try:
        orders = repo / "orders.py"
        orders.write_text("def checkout(prices):\n    return {'total': 0}\n", encoding="utf-8")
        handler._handle_modification(str(orders))
        assert CodeFinder(manager).who_calls_function("calculate_total") == []
        assert CodeFinder(manager).who_calls_function("checkout")
        orders.unlink()
        handler._handle_removal(str(orders))
        with manager.get_driver().session() as session:
            assert (
                session.run("MATCH (n) WHERE n.path=$path RETURN count(n) AS n", path=orders.as_posix()).single()["n"]
                == 0
            )
        assert CodeFinder(manager).find_all_callers("apply_discount") == [
            {
                "caller_name": "calculate_total",
                "caller_path": (repo / "pricing.py").as_posix(),
                "callee_name": "apply_discount",
                "callee_path": (repo / "pricing.py").as_posix(),
                "line": 9,
            }
        ]
    finally:
        handler.cancel_timers()


def test_bundle_roundtrip_keeps_nodes_and_relationships(indexed, tmp_path):
    manager, _, repo = indexed
    before = _snapshot(manager)
    bundle = tmp_path / "sample.cgc"
    ok, message = CGCBundle(manager).export_to_bundle(bundle)
    assert ok, message
    target = RelateDBManager(tmp_path / "imported")
    try:
        ok, message = CGCBundle(target).import_from_bundle(bundle, destination_root=repo)
        assert ok, message
        assert _snapshot(target) == before
    finally:
        target.close_driver()


def test_cli_reads_native_snapshot_beside_writer(indexed):
    manager, _, repo = indexed
    env = {**os.environ, "SCIP_INDEXER": "false", "NO_COLOR": "1", "PYTHONUTF8": "1"}
    command = [sys.executable, "-m", "codegraphcontext", "--database", "relate", "--db-path", manager.db_path]
    result = subprocess.run(
        command + ["analyze", "callers", "apply_discount"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "calculate_total" in result.stdout
    result = subprocess.run(
        command + ["query", "MATCH (f:Function) RETURN f.name AS name"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "handle_order" in result.stdout


def test_mcp_dispatch_uses_relate_and_rejects_mutations(indexed, monkeypatch):
    from codegraphcontext.server import MCPServer

    manager, _, repo = indexed
    manager.close_driver()
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "relate")
    monkeypatch.setenv("CGC_RUNTIME_DB_PATH", manager.db_path)

    async def run():
        server = MCPServer(loop=asyncio.get_running_loop(), cwd=repo)
        try:
            assert server.db_manager.get_backend_type() == "relate"
            result = await server.handle_tool_call(
                "analyze_code_relationships", {"query_type": "find_all_callers", "target": "apply_discount", "depth": 5}
            )
            assert result.get("success"), result
            assert "handle_order" in json.dumps(result)
            result = await server.handle_tool_call(
                "execute_cypher_query",
                {
                    "cypher_query": "MATCH (f:Function {name:$name}) RETURN f.name AS name",
                    "params": {"name": "calculate_total"},
                },
            )
            assert result["results"] == [{"name": "calculate_total"}]
            result = await server.handle_tool_call("execute_cypher_query", {"cypher_query": "CREATE (:Forbidden)"})
            assert "error" in result
        finally:
            await server.shutdown_async()

    asyncio.run(run())


def test_python_and_javascript_graph_matches_kuzu(indexed, tmp_path):
    if importlib.util.find_spec("kuzu") is None:
        pytest.skip("Kuzu reference backend is not installed")
    manager, _, repo = indexed
    (repo / "helper.js").write_text("export function double(x) { return x * 2; }\n", encoding="utf-8")
    (repo / "main.js").write_text(
        "import { double } from './helper.js';\nexport function run(x) { return double(x); }\n", encoding="utf-8"
    )
    _build(manager, repo)
    expected = _snapshot(manager)
    script = """
import json,runpy,sys
from pathlib import Path
from codegraphcontext.core.database_kuzu import KuzuDBManager
helpers=runpy.run_path(sys.argv[1])
m=KuzuDBManager(db_path=sys.argv[2])
try:
    helpers['_build'](m,Path(sys.argv[3]))
    print('SNAPSHOT:'+json.dumps(helpers['_snapshot'](m),sort_keys=True))
finally:
    m.close_driver()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(Path(__file__).resolve()), str(tmp_path / "kuzu"), str(repo)],
        env={**os.environ, "CGC_EMBEDDED_BUFFER_POOL_MB": "128"},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    reference = next(
        line.removeprefix("SNAPSHOT:") for line in result.stdout.splitlines() if line.startswith("SNAPSHOT:")
    )
    assert expected == json.loads(reference)
