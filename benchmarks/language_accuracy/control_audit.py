#!/usr/bin/env python3
"""Hand-authored semantic and watcher/fresh-build controls for every grammar."""

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

from audit import save


def run_control(case, root):
    from codegraphcontext.core import get_database_manager
    from codegraphcontext.core.jobs import JobManager
    from codegraphcontext.core.watcher import RepositoryEventHandler
    from codegraphcontext.tools.graph_builder import GraphBuilder

    repo = root / "repo"
    repo.mkdir(parents=True)
    path = repo / case["file"]
    path.write_text(case["source"])
    manager = get_database_manager(db_path=str(root / "initial.kuzu"))
    assert manager.get_backend_type() == "kuzudb"

    async def index():
        jobs = JobManager()
        builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
        await builder.build_graph_from_path_async(repo, job_id=jobs.create_job(str(repo), is_dependency=False))
        return builder

    def graph():
        with manager.get_driver().session() as session:
            nodes = [row["n"] for row in session.run("MATCH (n) RETURN n").data()]
            edges = session.run(
                "MATCH (a)-[r]->(b) RETURN label(a) AS a_label, a.name AS a_name, "
                "coalesce(a.uid,a.path,a.name) AS a, label(r) AS rel, "
                "label(b) AS b_label, b.name AS b_name, coalesce(b.uid,b.path,b.name) AS b"
            ).data()
        return nodes, edges

    def shape(snapshot):
        nodes, edges = snapshot
        return (
            Counter((n["_label"], n.get("name"), n.get("path"), n.get("line_number"), n.get("uid")) for n in nodes),
            Counter(tuple(sorted(e.items())) for e in edges),
        )

    checks = []
    handler = None
    try:
        builder = asyncio.run(index())
        nodes, edges = graph()
        for label, names in (("Function", case.get("functions", [])),):
            for name in names:
                checks.append(
                    dict(
                        check="declaration",
                        label=label,
                        name=name,
                        passed=any(n["_label"] == label and n.get("name") == name for n in nodes),
                    )
                )
        for name in case.get("types", []):
            checks.append(
                dict(
                    check="type",
                    name=name,
                    passed=any(
                        n["_label"] in {"Class", "Struct", "Object", "Module"} and n.get("name") == name for n in nodes
                    ),
                )
            )
        for name in case.get("imports", []):
            checks.append(
                dict(
                    check="raw_import",
                    name=name,
                    passed=any(e["rel"] == "IMPORTS" and e["b_name"] == name for e in edges),
                )
            )
        for kind, key in (("CALLS", "calls"), ("CONTAINS", "owns")):
            for caller, callee in case.get(key, []):
                checks.append(
                    dict(
                        check=kind,
                        caller=caller,
                        callee=callee,
                        passed=any(e["rel"] == kind and e["a_name"] == caller and e["b_name"] == callee for e in edges),
                    )
                )
        handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
        path.write_text(case["source"].replace("helper", "updatedHelper"))
        handler._handle_modification(str(path))
        checks.append(
            dict(
                check="old_declaration_removed",
                passed=not any(n.get("name") == "helper" and n["_label"] == "Function" for n in graph()[0]),
            )
        )
        moved = path.with_name("Moved" + path.name)
        path.rename(moved)
        handler._handle_removal(str(path))
        handler._handle_modification(str(moved))
        incremental = shape(graph())
        handler.cancel_timers()
        manager.close_driver()
        manager = get_database_manager(db_path=str(root / "fresh.kuzu"))
        assert manager.get_backend_type() == "kuzudb"
        asyncio.run(index())
        fresh = shape(graph())
        checks.append(
            dict(
                check="edit_move_vs_fresh",
                passed=incremental == fresh,
                missing_nodes=list((fresh[0] - incremental[0]).elements()),
                extra_nodes=list((incremental[0] - fresh[0]).elements()),
                missing_edges=list((fresh[1] - incremental[1]).elements()),
                extra_edges=list((incremental[1] - fresh[1]).elements()),
            )
        )
        return dict(
            language=case["language"],
            checks=checks,
            graph_nodes=dict(Counter(n["_label"] for n in nodes)),
            graph_edges=dict(Counter(e["rel"] for e in edges)),
        )
    finally:
        if handler:
            handler.cancel_timers()
        manager.close_driver()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--language")
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    cases = json.loads(Path(__file__).with_name("controls.json").read_text())
    if args.worker:
        case = next(c for c in cases if c["language"] == args.language)
        result = run_control(case, args.output)
        save(args.output / "summary.json", result)
        print(json.dumps(result), flush=True)
        return
    rows = []
    env = {
        **os.environ,
        "CGC_RUNTIME_DB_TYPE": "kuzudb",
        "CGC_EMBEDDED_BUFFER_POOL_MB": "256",
        "SCIP_INDEXER": "false",
        "ENABLE_VECTOR_RESOLVE": "false",
        "ENABLE_INHERIT_RESOLVE": "true",
    }
    for case in cases:
        if args.language and case["language"] != args.language:
            continue
        out = args.output / case["language"]
        out.mkdir(parents=True, exist_ok=True)
        with (out / "index.log").open("w") as stream:
            result = subprocess.run(
                [sys.executable, __file__, "--worker", "--language", case["language"], "--output", str(out)],
                env=env,
                stdout=stream,
                stderr=stream,
                timeout=90,
            )
        summary = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else {}
        row = dict(
            language=case["language"],
            exit_code=result.returncode,
            failed=[r for r in summary.get("checks", []) if not r["passed"]],
        )
        rows.append(row)
        save(args.output / "runs.json", rows)
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
