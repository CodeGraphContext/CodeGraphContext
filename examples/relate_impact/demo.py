"""A small, key-free CGC + Relate demo. Run from a source checkout."""

import argparse
import asyncio
from importlib.metadata import version
import json
from pathlib import Path
import shutil
import time

from codegraphcontext.core.database_relate import RelateDBManager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder


async def demonstrate(output: Path):
    output = output.resolve()
    source = Path(__file__).parent / "sample_project"
    repo = output / "sample_project"
    if (output / "graph").exists():
        raise SystemExit("Choose a new --output directory; this demo never overwrites an existing graph.")
    shutil.copytree(source, repo)
    manager = RelateDBManager(output / "graph")
    try:
        jobs = JobManager()
        builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
        job_id = jobs.create_job(str(repo), is_dependency=False)
        started = time.perf_counter()
        await builder.build_graph_from_path_async(repo, job_id=job_id)
        job = jobs.get_job(job_id)
        if job.status.value != "completed":
            raise RuntimeError(f"Indexing failed: {job.errors}")
        elapsed = time.perf_counter() - started
        finder = CodeFinder(manager)
        direct = finder.who_calls_function("apply_discount")
        upstream = finder.find_all_callers("apply_discount", depth=5)
        chains = finder.find_function_call_chain("handle_order", "apply_discount")
        assert {row["caller_function"] for row in direct} == {"calculate_total"}
        assert {row["caller_name"] for row in upstream} == {"handle_order", "checkout", "calculate_total"}
        chain = [node["name"] for node in chains[0]["function_chain"]]
        assert chain == ["handle_order", "checkout", "calculate_total", "apply_discount"]
        with manager.get_driver().session() as session:
            nodes = session.run("MATCH (n) RETURN count(n) AS n").single()["n"]
            edges = session.run("MATCH ()-[r]->() RETURN count(r) AS n").single()["n"]
        manager.close_driver()
        reopened = RelateDBManager(output / "graph", read_only=True)
        try:
            persisted = CodeFinder(reopened).find_function_call_chain("handle_order", "apply_discount")
            assert persisted == chains
        finally:
            reopened.close_driver()
        result = {
            "backend": "relate",
            "relate_version": version("relate-db"),
            "indexed_files": builder.last_index_summary["total_scanned_files"],
            "nodes": nodes,
            "relationships": edges,
            "index_seconds": round(elapsed, 3),
            "direct_callers": sorted(row["caller_function"] for row in direct),
            "upstream_callers": sorted({row["caller_name"] for row in upstream}),
            "call_chain": chain,
            "persisted_after_reopen": True,
        }
        (output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"CGC + Relate {result['relate_version']}: {result['indexed_files']} source files")
        print(f"Indexed {nodes} nodes and {edges} relationships in {elapsed:.3f}s")
        print("Question: what code should I review if apply_discount changes?")
        print("Direct caller: " + ", ".join(result["direct_callers"]))
        print("Upstream callers: " + ", ".join(result["upstream_callers"]))
        print("Connected path: " + " -> ".join(chain))
        print("Persistence: the same path was verified after closing and reopening Relate.")
        print(f"Store: {output / 'graph'}")
        print(f"Results: {output / 'results.json'}")
    finally:
        manager.close_driver()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory for the sample, store and results")
    asyncio.run(demonstrate(parser.parse_args().output))
