"""Reproduce a Relate-backed impact probe using a new store and public CGC source.

CGC's normal indexer may create .cgcignore in the indexed source directory.
"""
import argparse
import ast
import asyncio
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import time

os.environ["SCIP_INDEXER"] = "false"
os.environ["ENABLE_VECTOR_RESOLVE"] = "false"

from codegraphcontext.core.database_relate import RelateDBManager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder


async def main(repo: Path, output: Path):
    repo, output = repo.resolve(), output.resolve()
    if output.exists():
        raise SystemExit("Use a new output directory; existing stores are never overwritten.")
    output.mkdir(parents=True)
    manager = RelateDBManager(output / "graph")
    try:
        jobs = JobManager()
        builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
        job_id = jobs.create_job(str(repo), is_dependency=False)
        start = time.perf_counter()
        await builder.build_graph_from_path_async(repo, job_id=job_id)
        elapsed = time.perf_counter() - start
        job = jobs.get_job(job_id)
        assert job.status.value == "completed", job.errors
        assert builder.last_index_summary["failed_files"] == 0, builder.last_index_summary
        finder = CodeFinder(manager)
        target_file = repo / "core/backend_defaults.py"
        direct = finder.who_calls_function("default_database", path=str(target_file), limit=50)
        upstream = finder.find_all_callers("default_database", path=str(target_file), depth=3)
        chain = finder.find_function_call_chain(
            "create_context", "default_database", max_depth=3,
            start_file=str(repo / "cli/config_manager.py"), end_file=str(target_file), limit=10,
        )
        expected = set()
        for path in repo.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
                if isinstance(node, ast.Call) and (
                    isinstance(node.func, ast.Name) and node.func.id == "default_database"
                    or isinstance(node.func, ast.Attribute) and node.func.attr == "default_database"
                ):
                    expected.add((str(path), node.lineno))
        observed = {(row["caller_file_path"], row["call_line_number"]) for row in direct}
        oracle = {
            "expected_call_sites": len(expected), "observed_call_sites": len(observed),
            "missing": sorted(expected - observed), "extra": sorted(observed - expected),
            "files": len({path for path, line in observed}),
            "unique_caller_scopes": len({(row["caller_file_path"], row["caller_function"]) for row in direct}),
            "scope": "Only direct calls named default_database in this pinned source tree; not overall graph accuracy, callbacks, runtime reachability or indirect caller completeness.",
        }
        assert expected == observed, oracle
        real_chains = {
            name: finder.find_function_call_chain(
                name, "default_database", max_depth=5,
                start_file=str(repo / "cli/main.py"), end_file=str(target_file), limit=5,
            )
            for name in ("context_create", "index")
        }
        with manager.get_driver().session() as session:
            nodes = session.run("MATCH (n) RETURN count(n) AS n").single()["n"]
            edges = session.run("MATCH ()-[r]->() RETURN count(r) AS n").single()["n"]
        manager.close_driver()
        reopened = RelateDBManager(output / "graph", read_only=True)
        try:
            persisted = CodeFinder(reopened).who_calls_function("default_database", path=str(target_file), limit=50)
            assert persisted == direct
        finally:
            reopened.close_driver()
        result = {
            "source_commit": subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip(),
            "source_scope": "src/codegraphcontext production Python source; tests and website excluded",
            "source_root": str(repo),
            "cgc_version": version("codegraphcontext"), "relate_version": version("relate-db"),
            "backend": "relate", "indexed_files": builder.last_index_summary["total_scanned_files"],
            "failed_files": builder.last_index_summary["failed_files"],
            "nodes": nodes, "relationships": edges, "index_seconds": round(elapsed, 3),
            "direct_callers": direct, "upstream_callers_depth3": upstream, "example_chain": chain,
            "independent_ast_callsite_check": oracle, "real_repository_chains": real_chains,
            "persisted_after_reopen": True,
            "limits": "Static candidates, including heuristic resolution; not proof of runtime impact or complete caller coverage. Depth and result limits apply. One Linux run, not a general speed benchmark.",
        }
        (output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: value for key, value in result.items() if key not in {"direct_callers", "upstream_callers_depth3", "example_chain"}}, indent=2))
        print("Direct caller rows:", len(direct), "Upstream rows:", len(upstream), "Chain results:", len(chain))
        for row in direct:
            print(row["caller_function"], row["caller_file_path"], row.get("call_line_number"))
    finally:
        manager.close_driver()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(main(args.repo, args.output))
