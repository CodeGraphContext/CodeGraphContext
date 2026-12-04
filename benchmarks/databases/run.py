"""Reproducible CGC indexing/query timings, with one native engine per process."""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
import time
import traceback

BACKENDS = ("relate", "falkordb", "kuzudb", "ladybugdb", "falkordb-remote", "neo4j", "nornic")
SERVERS = {"neo4j", "nornic", "falkordb-remote"}


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, default=str), encoding="utf-8")
    temporary.replace(path)


def query(driver, cypher, parameters=None):
    with driver.session() as session:
        return [dict(row) for row in session.run(cypher, **(parameters or {}))]


def digest(rows):
    lines = sorted(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows)
    return {"rows": len(lines), "sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest()}


NODE_IDENTITIES = (
    "MATCH (n) RETURN labels(n) AS labels,n.name AS name,n.path AS path,"
    "n.line_number AS line,n.occurrence_index AS occurrence"
)
EDGE_IDENTITIES = (
    "MATCH (a)-[r]->(b) RETURN id(a) AS source_id,type(r) AS type,id(b) AS target_id,r.line_number AS line"
)


def graph_fingerprint(driver):
    # Resolve endpoints in Python instead of projecting every node property
    # across the full typed relationship schema. This avoids a large planner
    # union on Kuzu/Ladybug. Native IDs never enter the final fingerprints.
    nodes = query(driver, NODE_IDENTITIES + ",id(n) AS native_id")
    lookup = {}
    for row in nodes:
        native_id = row.pop("native_id")
        labels = row["labels"]
        row["labels"] = sorted([labels] if isinstance(labels, str) else labels)
        lookup[json.dumps(native_id, sort_keys=True)] = row
    edges = []
    for row in query(driver, EDGE_IDENTITIES):
        source = lookup[json.dumps(row["source_id"], sort_keys=True)]
        target = lookup[json.dumps(row["target_id"], sort_keys=True)]
        edges.append(
            {
                "al": source["labels"],
                "an": source["name"],
                "ap": source["path"],
                "aline": source["line"],
                "ao": source["occurrence"],
                "type": row["type"],
                "bl": target["labels"],
                "bn": target["name"],
                "bp": target["path"],
                "bline": target["line"],
                "bo": target["occurrence"],
                "line": row["line"],
            }
        )
    return {"nodes": digest(nodes), "edges": digest(edges)}


def query_cases(symbols):
    cases = []
    for symbol in symbols:
        params = {"name": symbol}
        cases.extend(
            [
                (
                    "symbol_lookup",
                    symbol,
                    "MATCH (f:Function {name:$name}) RETURN f.name AS name,f.path AS path,"
                    "f.line_number AS line ORDER BY path,line",
                    params,
                ),
                (
                    "direct_callers",
                    symbol,
                    "MATCH (caller:Function)-[call_edge:CALLS]->(target:Function {name:$name}) "
                    "RETURN caller.name AS name,caller.path AS path,caller.line_number AS line,"
                    "call_edge.line_number AS call_line "
                    "ORDER BY path,line,name",
                    params,
                ),
                (
                    "direct_callees",
                    symbol,
                    "MATCH (source:Function {name:$name})-[call_edge:CALLS]->(callee:Function) "
                    "RETURN callee.name AS name,callee.path AS path,callee.line_number AS line,"
                    "call_edge.line_number AS call_line "
                    "ORDER BY path,line,name",
                    params,
                ),
                (
                    "two_hop_callers",
                    symbol,
                    "MATCH (caller:Function)-[:CALLS*1..2]->(target:Function {name:$name}) "
                    "RETURN DISTINCT caller.name AS name,caller.path AS path,caller.line_number AS line "
                    "ORDER BY path,line,name LIMIT 100",
                    params,
                ),
            ]
        )
    cases.extend(
        [
            (
                "complexity_top20",
                "repository",
                "MATCH (f:Function) WHERE f.cyclomatic_complexity IS NOT NULL "
                "RETURN f.name AS name,f.path AS path,f.line_number AS line,f.cyclomatic_complexity AS complexity "
                "ORDER BY complexity DESC,path,line,name LIMIT 20",
                {},
            ),
            (
                "imports_top100",
                "repository",
                "MATCH (f:File)-[:IMPORTS]->(m) RETURN DISTINCT f.path AS path,m.name AS name ORDER BY path,name LIMIT 100",
                {},
            ),
        ]
    )
    return cases


async def worker(args):
    from codegraphcontext.core import get_database_manager
    from codegraphcontext.core.jobs import JobManager
    from codegraphcontext.tools.graph_builder import GraphBuilder

    result = {"backend": args.worker, "status": "running", "queries": []}
    manager = None
    start = time.perf_counter()
    try:
        os.environ["CGC_RUNTIME_DB_TYPE"] = args.worker
        if args.worker == "falkordb" and args.lite_transport == "tcp":
            from lite_tcp import TCPManager

            manager = TCPManager(args.output / "store")
        else:
            manager = get_database_manager(db_path=str(args.output / "store") if args.worker not in SERVERS else None)
        if manager.get_backend_type() != args.worker:
            raise RuntimeError(f"Requested {args.worker}, got {manager.get_backend_type()}; refusing fallback")
        driver = manager.get_driver()
        result["startup_seconds"] = time.perf_counter() - start
        # A reset is deliberately opt-in and only for dedicated benchmark servers.
        if args.worker in SERVERS and args.reset_servers:
            query(driver, "MATCH (n) DETACH DELETE n")
        if query(driver, "MATCH (n) RETURN count(n) AS n")[0]["n"] != 0:
            raise RuntimeError("Benchmark requires a new empty store/dedicated server")
        jobs = JobManager()
        job_id = jobs.create_job(str(args.project))
        start = time.perf_counter()
        builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
        result["schema_seconds"] = time.perf_counter() - start
        await builder.build_graph_from_path_async(args.project, job_id=job_id)
        result["index_seconds"] = time.perf_counter() - start
        job = jobs.get_job(job_id)
        result["index_summary"] = builder.last_index_summary
        result["errors"] = job.errors
        if job.status.value != "completed" or job.errors or builder.last_index_summary.get("failed_files", 0):
            raise RuntimeError(f"Incomplete indexing: {job.status.value}: {job.errors}")
        result["graph"] = graph_fingerprint(driver)
        if not result["graph"]["nodes"]["rows"]:
            raise RuntimeError("Indexing produced an empty graph")
        selected = args.symbol or [
            row["name"]
            for row in query(
                driver, "MATCH (f:Function)-[:CALLS]->(:Function) RETURN DISTINCT f.name AS name ORDER BY name LIMIT 5"
            )
        ]
        if not selected:
            raise RuntimeError("No symbols for the query workload; supply --symbol")
        result["symbols"] = selected
        cases = query_cases(selected)
        expected, samples = {}, defaultdict(list)
        for index, (_category, _symbol, statement, params) in enumerate(cases):
            for _ in range(args.warmups):
                rows = query(driver, statement, params)
                expected[index] = digest(rows)
        order = list(range(len(cases))) * args.query_repeats
        random.Random(20261205).shuffle(order)
        for index in order:
            _category, _symbol, statement, params = cases[index]
            start = time.perf_counter()
            rows = query(driver, statement, params)
            elapsed = (time.perf_counter() - start) * 1000
            signature = digest(rows)
            if signature != expected[index]:
                raise RuntimeError(f"Unstable results for {cases[index][:2]}")
            samples[index].append(elapsed)
        for index, (category, symbol, statement, params) in enumerate(cases):
            values = sorted(samples[index])
            result["queries"].append(
                {
                    "category": category,
                    "symbol": symbol,
                    "cypher": statement,
                    "parameters": params,
                    **expected[index],
                    "samples_ms": samples[index],
                    "p50_ms": statistics.median(values),
                    "p95_ms": values[math.ceil(len(values) * 0.95) - 1],
                }
            )
        result["status"] = "completed"
    except Exception:
        result["status"] = "failed"
        result["error"] = traceback.format_exc()
    finally:
        if manager is not None:
            start = time.perf_counter()
            try:
                if args.worker == "falkordb" and args.lite_transport == "unix":
                    manager.close_driver(teardown=True)
                else:
                    manager.close_driver()
                result["close_seconds"] = time.perf_counter() - start
            except Exception:
                result["status"] = "failed"
                result["close_error"] = traceback.format_exc()
        write_json(args.output / "result.json", result)
    return result["status"] == "completed"


def provenance(args):
    packages = {}
    for package in (
        "codegraphcontext",
        "relate-db",
        "kuzu",
        "ladybug",
        "falkordblite",
        "falkordb",
        "redis",
        "neo4j",
        "tree-sitter",
        "tree-sitter-language-pack",
    ):
        try:
            packages[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            packages[package] = None

    def revision(path):
        r = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None

    import psutil

    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version,
        "cpu_count": os.cpu_count(),
        "memory_bytes": psutil.virtual_memory().total,
        "packages": packages,
        "cgc_commit": revision(Path(__file__).resolve().parents[2]),
        "project": str(args.project),
        "project_commit": revision(args.project),
        "settings": {
            key: os.environ.get(key)
            for key in (
                "INDEX_SOURCE",
                "INDEX_VARIABLES",
                "PARALLEL_WORKERS",
                "SCIP_INDEXER",
                "ENABLE_VECTOR_RESOLVE",
                "ENABLE_INHERIT_RESOLVE",
                "CGC_EMBEDDED_BUFFER_POOL_MB",
            )
        },
        "lite_transport": args.lite_transport,
        "repeats": args.repeats,
        "query_repeats": args.query_repeats,
        "warmups": args.warmups,
        "server_versions": {
            key: os.environ.get(key)
            for key in ("CGC_BENCH_NEO4J_VERSION", "CGC_BENCH_NORNIC_VERSION", "CGC_BENCH_FALKOR_REMOTE_VERSION")
        },
        "memory_note": "Worker and child-process RSS only; independently started servers excluded.",
    }


def summarize(output, results):
    complete = [r for r in results if r["status"] == "completed"]
    reference = complete[0] if complete else None
    reference_queries = (
        {(q["category"], q["symbol"]): (q["rows"], q["sha256"]) for q in reference["queries"]} if reference else {}
    )
    lines = [
        "# CGC database timings",
        "",
        "Same source tree; serial isolated workers. Pipeline timings include GraphBuilder schema work; native store/schema opening is recorded separately.",
        "",
        "| Backend | Runs passed | Open + schema + index median (s) | Pipeline median (s) | Graph parity | Query parity | Query median p50 (ms) |",
        "| --- | ---: | ---: | ---: | --- | --- | ---: |",
    ]
    for backend in dict.fromkeys(r["backend"] for r in results):
        runs = [r for r in results if r["backend"] == backend]
        passed = [r for r in runs if r["status"] == "completed"]
        parity = bool(passed) and all(r["graph"] == reference["graph"] for r in passed)
        query_parity = bool(passed) and all(
            {(q["category"], q["symbol"]): (q["rows"], q["sha256"]) for q in r["queries"]} == reference_queries
            for r in passed
        )
        for r in runs:
            r["graph_parity"] = parity if r["status"] == "completed" else None
            r["query_parity"] = query_parity if r["status"] == "completed" else None
        indexing = f"{statistics.median(r['index_seconds'] for r in passed):.3f}" if passed else "—"
        initial_indexing = (
            f"{statistics.median(r['startup_seconds'] + r['index_seconds'] for r in passed):.3f}" if passed else "—"
        )
        query_values = [q["p50_ms"] for r in passed for q in r["queries"]]
        querying = f"{statistics.median(query_values):.3f}" if query_values else "—"
        lines.append(
            f"| {backend} | {len(passed)}/{len(runs)} | {initial_indexing} | {indexing} | {'match' if parity else 'failed / unavailable'} | {'match' if query_parity else 'different / unavailable'} | {querying} |"
        )
    lines.extend(
        [
            "",
            "The overall query number summarizes different workloads; use per-category samples in results.json to compare query shapes. Zero-row cases are recorded explicitly. Graph parity hashes stable node/edge identities, excluding engine IDs and synthetic uid properties.",
            "",
            "Query samples use warm caches, include result materialization, and exclude network startup and digest computation. This is serial latency, not concurrent throughput. Indexing uses a fresh store each time but does not clear the OS page cache. Separate server RSS is excluded. Inspect failed entries and worker logs before drawing conclusions.",
            "",
        ]
    )
    (output / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    write_json(output / "results.json", results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", type=Path, default=Path(__file__).resolve().parents[2] / "tests/fixtures/sample_projects"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend", action="append", choices=BACKENDS)
    parser.add_argument("--symbol", action="append", help="Fixed function names, reused on every backend")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--query-repeats", type=int, default=15)
    parser.add_argument("--warmups", type=int, default=2)
    parser.add_argument("--lite-transport", choices=("unix", "tcp"), default="unix")
    parser.add_argument(
        "--reset-servers",
        action="store_true",
        help="Clear the selected, dedicated benchmark server graphs before each run",
    )
    parser.add_argument("--timeout", type=int, default=7200, help="Per-worker seconds")
    parser.add_argument("--worker", choices=BACKENDS, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.repeats, args.query_repeats, args.warmups, args.timeout) < 1:
        parser.error("repeat, warmup and timeout counts must be positive")
    args.project = args.project.resolve(strict=True)
    args.output = args.output.resolve()
    if args.worker:
        return 0 if asyncio.run(worker(args)) else 1
    args.output.mkdir(parents=True, exist_ok=False)
    for key, value in {
        "INDEX_SOURCE": "true",
        "INDEX_VARIABLES": "true",
        "PARALLEL_WORKERS": "4",
        "SCIP_INDEXER": "false",
        "ENABLE_VECTOR_RESOLVE": "false",
        "ENABLE_INHERIT_RESOLVE": "false",
        "CGC_EMBEDDED_BUFFER_POOL_MB": "1024",
    }.items():
        os.environ[key] = value
    write_json(args.output / "provenance.json", provenance(args))
    import psutil

    results = []
    selected = args.backend or BACKENDS
    for repeat in range(1, args.repeats + 1):
        # Rotate order to reduce systematic warm-cache/time-of-run bias.
        offset = (repeat - 1) % len(selected)
        order = list(selected[offset:]) + list(selected[:offset])
        for backend in order:
            directory = args.output / f"{backend}-{repeat}"
            directory.mkdir()
            command = [
                sys.executable,
                str(Path(__file__).resolve()),
                "--worker",
                backend,
                "--project",
                str(args.project),
                "--output",
                str(directory),
                "--query-repeats",
                str(args.query_repeats),
                "--warmups",
                str(args.warmups),
                "--lite-transport",
                args.lite_transport,
            ]
            for symbol in args.symbol or []:
                command.extend(["--symbol", symbol])
            if args.reset_servers:
                command.append("--reset-servers")
            print(f"Running {backend} {repeat}/{args.repeats}", flush=True)
            started = time.monotonic()
            peak = 0
            with (directory / "worker.log").open("w", encoding="utf-8") as log:
                process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
                monitored = psutil.Process(process.pid)
                while process.poll() is None:
                    try:
                        peak = max(
                            peak,
                            sum(
                                p.memory_info().rss
                                for p in [monitored, *monitored.children(recursive=True)]
                                if p.is_running()
                            ),
                        )
                    except psutil.Error:
                        pass
                    if time.monotonic() - started > args.timeout:
                        for child in monitored.children(recursive=True):
                            child.kill()
                        process.kill()
                        break
                    time.sleep(0.1)
                process.wait()
            result_path = directory / "result.json"
            result = (
                json.loads(result_path.read_text(encoding="utf-8"))
                if result_path.exists()
                else {
                    "backend": backend,
                    "status": "failed",
                    "error": f"Worker exited {process.returncode}; see {directory / 'worker.log'}",
                }
            )
            result.update(repeat=repeat, peak_worker_tree_rss_mib=peak / 2**20, wall_seconds=time.monotonic() - started)
            results.append(result)
            summarize(args.output, results)
            print(f"  {result['status']}; indexing {result.get('index_seconds', 'unavailable')} s", flush=True)
    return 0 if all(r["status"] == "completed" and r["graph_parity"] and r["query_parity"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
