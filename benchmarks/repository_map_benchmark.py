#!/usr/bin/env python3
"""Synthetic benchmark for repository-map ranking and budget selection (#1976).

Run from the repository root with the package importable:

    python benchmarks/repository_map_benchmark.py
    python benchmarks/repository_map_benchmark.py --sizes 100 1000 5000

The generator creates a sparse call graph (each file calls three later files
plus one back-edge) so PageRank has both hubs and cycles. It measures the pure
in-memory stages; database query time depends on the backend and repository.
"""

from __future__ import annotations

import argparse
import statistics
import time

from codegraphcontext.tools.repository_map import (
    estimate_tokens,
    rank_repository_files,
    select_budgeted_records,
    serialize_map,
)


def make_graph(files: int) -> tuple[list[str], list[tuple[str, str, float]]]:
    nodes = [f"pkg/module_{i:05d}/file_{i:05d}.py" for i in range(files)]
    edges: list[tuple[str, str, float]] = []
    for i in range(files):
        for step in (1, 7, 31):
            target = (i * 13 + step) % files
            if target != i:
                edges.append((nodes[i], nodes[target], 1.0))
        if i:
            edges.append((nodes[i], nodes[i - 1], 0.5))
    return nodes, edges


def make_records(nodes: list[str], scores: dict[str, float]) -> list[dict]:
    ranked = sorted(nodes, key=lambda path: (-scores[path], path))
    return [
        {
            "path": path,
            "score": round(scores[path], 4),
            "rank": index + 1,
            "reasons": ["central"],
            "symbols": [
                {"name": f"symbol_{n}", "type": "Function", "line": n * 10 + 1,
                 "score": 1.0, "in": 3, "out": 1, "why": "fan-in"}
                for n in range(5)
            ],
            "depends_on": [{"path": ranked[(index + 1) % len(ranked)], "edges": {"CALLS": 2}}],
        }
        for index, path in enumerate(ranked)
    ]


def run(files: int, repeats: int = 3) -> dict:
    nodes, edges = make_graph(files)
    timings = []
    for _ in range(repeats):
        started = time.perf_counter()
        ranking = rank_repository_files(nodes, edges, focus_files=nodes[:1])
        records = make_records(nodes, ranking.scores)
        base = {
            "repository": "/benchmark/repo",
            "budget": 4000,
            "estimated_tokens": 0,
            "truncated": False,
            "focus": None,
            "ranking": {"algorithm": ranking.algorithm, "files_considered": len(nodes)},
            "files": [],
            "relationships": [],
            "warnings": [],
        }
        payload = select_budgeted_records(base, records, [], 4000, max_files=40)
        timings.append(time.perf_counter() - started)
    payload_text = serialize_map(payload)
    return {
        "files": files,
        "edges": len(edges),
        "selected_files": len(payload["files"]),
        "selected_symbols": sum(len(entry["symbols"]) for entry in payload["files"]),
        "estimated_tokens": estimate_tokens(payload_text),
        "budget_utilization": round(estimate_tokens(payload_text) / 4000, 3),
        "median_seconds": round(statistics.median(timings), 4),
        "deterministic": serialize_map(payload) == payload_text,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 5000])
    arguments = parser.parse_args()
    for size in arguments.sizes:
        print(run(size))


if __name__ == "__main__":
    main()
