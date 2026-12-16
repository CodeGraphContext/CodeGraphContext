#!/usr/bin/env python3
"""Native project-graph audit. No project build scripts or project code are run.

Storage checks compare parser facts with persisted nodes; they are NOT semantic
accuracy scores. Python AST provides a separate declaration oracle. Reviewed
relationship assertions live in oracles.json and never derive from CGC output.
Run each project in a separate process to isolate native database lifetimes.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
from collections import Counter
import gzip
import logging
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

BUCKETS = {
    "functions": "Function",
    "classes": "Class",
    "traits": "Trait",
    "interfaces": "Interface",
    "macros": "Macro",
    "structs": "Struct",
    "enums": "Enum",
    "unions": "Union",
    "records": "Record",
    "properties": "Property",
    "mixins": "Mixin",
    "extensions": "Extension",
    "objects": "Object",
    "enum_members": "EnumMember",
}


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, default=str) + "\n")


def worker(repo, output, keep_db=False):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from codegraphcontext.core import get_database_manager
    from codegraphcontext.core.jobs import JobManager
    from codegraphcontext.tools.graph_builder import GraphBuilder
    from codegraphcontext.tools.indexing.discovery import discover_files_to_index

    repo = repo.resolve()
    output.mkdir(parents=True, exist_ok=True)
    db = output / "graph.kuzu"
    if db.exists():
        raise ValueError(f"Refusing to overwrite existing database {db}")
    manager = get_database_manager(db_path=str(db))
    result = {
        "repository": str(repo),
        "backend": manager.get_backend_type(),
        "checks": {},
        "limitations": [
            "Parser-to-storage checks establish persistence consistency only.",
            "Python AST checks declarations only; relationship accuracy uses reviewed assertions.",
            "Tree-sitter recovery is reported, not interpreted as a CGC error automatically.",
        ],
    }
    assert result["backend"] == "kuzudb", result
    try:

        async def index():
            jobs = JobManager()
            builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
            job_id = jobs.create_job(str(repo), is_dependency=False)
            started = time.perf_counter()
            await builder.build_graph_from_path_async(repo, job_id=job_id)
            result["index_seconds"] = round(time.perf_counter() - started, 3)
            result["index_summary"] = builder.last_index_summary
            result["job"] = str(jobs.get_job(job_id))
            save(output / "index_complete.json", result)
            save(output / "call_diagnostics.json", builder.last_call_resolution_diagnostics)
            return builder

        builder = asyncio.run(index())
        files, _ = discover_files_to_index(repo, supported_extensions=set(builder.parsers))
        with manager.get_driver().session() as session:
            nodes = session.run("MATCH (n) RETURN n").data()
            edges = session.run(
                "MATCH (a)-[r]->(b) RETURN label(a) AS source_label, "
                "coalesce(a.uid,a.path,a.name) AS source, label(r) AS relation, "
                "label(b) AS target_label, coalesce(b.uid,b.path,b.name) AS target"
            ).data()
        nodes = [r["n"] for r in nodes]
        with gzip.open(output / "graph.json.gz", "wt") as stream:
            json.dump(dict(nodes=nodes, edges=edges), stream, default=str)
        result["nodes"] = dict(Counter(n["_label"] for n in nodes))
        result["edges"] = dict(Counter(e["relation"] for e in edges))
        graph_files = {n["path"] for n in nodes if n["_label"] == "File"}
        expected_files = {p.resolve().as_posix() for p in files}
        result["checks"]["discovery_to_storage"] = {
            "expected": len(expected_files),
            "actual": len(graph_files),
            "missing": sorted(expected_files - graph_files),
            "unexpected": sorted(graph_files - expected_files),
        }
        stored = {(n["_label"], n.get("path"), n.get("name"), n.get("line_number")) for n in nodes}
        parser_missing, ast_missing, recovery, errors = [], [], [], []
        ast_expected = 0
        parsed = []
        for path in files:
            parser = builder.get_parser(path.suffix)
            if not parser:
                continue
            try:
                fd = parser.parse(path)
                parsed.append(fd)
                if fd.get("error"):
                    errors.append(dict(path=str(path), error=fd["error"]))
                if path.suffix != ".ipynb" and parser.parser.parse(path.read_bytes()).root_node.has_error:
                    recovery.append(str(path.relative_to(repo)))
                for key, label in BUCKETS.items():
                    for fact in fd.get(key) or ():
                        # Global module/import identity and variable mentions are
                        # deliberately excluded from positional storage checks.
                        expected = (label, str(path.resolve()), fact.get("name"), fact.get("line_number"))
                        if expected not in stored:
                            parser_missing.append(expected)
                if path.suffix == ".py":
                    tree = ast.parse(path.read_bytes(), filename=str(path))
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            label = "Class" if isinstance(node, ast.ClassDef) else "Function"
                            expected = (label, str(path.resolve()), node.name, node.lineno)
                            ast_expected += 1
                            if expected not in stored:
                                ast_missing.append(expected)
            except Exception as exc:
                errors.append(dict(path=str(path), error=repr(exc)))
        with gzip.open(output / "parsed.json.gz", "wt") as stream:
            json.dump(parsed, stream, default=str)
        result["checks"]["parser_to_storage_missing"] = parser_missing
        result["checks"]["python_ast_declarations"] = {"expected": ast_expected, "missing": ast_missing}
        result["grammar_recovery_files"] = recovery
        result["parse_exceptions"] = errors
        result["source_extensions"] = dict(
            Counter(p.suffix for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts)
        )
        # A count is evidence of activity, never an assertion of correctness.
        result["languages_indexed"] = dict(Counter(fd.get("lang", "unknown") for fd in parsed))
    finally:
        manager.close_driver()
    save(output / "summary.json", result)
    print(
        json.dumps({k: result[k] for k in ("backend", "index_seconds", "languages_indexed", "nodes", "edges")}),
        flush=True,
    )
    if not keep_db:
        for path in output.glob("graph.kuzu*"):
            if path.is_file():
                path.unlink()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repos", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--worker", action="store_true")
    ap.add_argument(
        "--keep-db", action="store_true", help="Keep native databases in addition to compressed graph evidence"
    )
    args = ap.parse_args()
    if args.worker:
        try:
            worker(args.repos, args.output, args.keep_db)
        except Exception:
            save(args.output / "fatal.json", {"traceback": traceback.format_exc()})
            raise
        return
    manifest = json.loads(Path(__file__).with_name("corpus.json").read_text())
    env = {
        **os.environ,
        "CGC_RUNTIME_DB_TYPE": "kuzudb",
        "CGC_EMBEDDED_BUFFER_POOL_MB": "512",
        "SCIP_INDEXER": "false",
        "ENABLE_VECTOR_RESOLVE": "false",
        "ENABLE_INHERIT_RESOLVE": "true",
    }
    rows = []
    for entry in manifest:
        if args.only and entry["id"] not in args.only:
            continue
        output = args.output / entry["id"]
        output.mkdir(parents=True, exist_ok=True)
        if (output / "summary.json").exists():
            continue
        started = time.perf_counter()
        try:
            with (output / "index.log").open("w") as stream:
                completed = subprocess.run(
                    [
                        sys.executable,
                        __file__,
                        "--worker",
                        "--repos",
                        str(args.repos / entry["id"]),
                        "--output",
                        str(output),
                        *(["--keep-db"] if args.keep_db else []),
                    ],
                    env=env,
                    stdout=stream,
                    stderr=stream,
                    timeout=900,
                )
            row = dict(
                id=entry["id"], exit_code=completed.returncode, wall_seconds=round(time.perf_counter() - started, 3)
            )
        except subprocess.TimeoutExpired:
            row = dict(id=entry["id"], error="timeout after 900 seconds")
        rows.append(row)
        save(args.output / "runs.json", rows)
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
