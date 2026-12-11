#!/usr/bin/env python3
"""Evaluate source-reviewed facts against complete persisted project graphs."""

import argparse
import gzip
import json
from pathlib import Path


def check(entry, graph, repo):
    prefix = str(repo.resolve()) + "/"
    nodes = graph["nodes"]
    lookup = {n.get("uid") or n.get("path") or n.get("name"): n for n in nodes}

    def endpoint(n, path, name):
        return n.get("path") == prefix + path and (name is None or n.get("name") == name)

    checks = []
    for path in entry.get("files", []):
        checks.append(
            dict(
                kind="file", expected=path, passed=any(n["_label"] == "File" and endpoint(n, path, None) for n in nodes)
            )
        )
    for path, label, name in entry.get("nodes", []):
        checks.append(
            dict(
                kind="node",
                expected=[path, label, name],
                passed=any(n["_label"] == label and endpoint(n, path, name) for n in nodes),
            )
        )
    for bucket in ["edges", "absent_edges"]:
        for relation, source, sname, target, tname in entry.get(bucket, []):
            found = any(
                e["relation"] == relation
                and endpoint(lookup.get(e["source"], {}), source, sname)
                and endpoint(lookup.get(e["target"], {}), target, tname)
                for e in graph["edges"]
            )
            checks.append(
                dict(
                    kind=bucket,
                    expected=[relation, source, sname, target, tname],
                    passed=found if bucket == "edges" else not found,
                )
            )
    return dict(project=entry["project"], language=entry["language"], checks=checks)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--graphs", type=Path, required=True)
    ap.add_argument("--repos", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    entries = json.loads(Path(__file__).with_name("oracles.json").read_text())
    rows = []
    for entry in entries:
        path = args.graphs / entry["project"] / "graph.json.gz"
        if not path.exists():
            rows.append(dict(project=entry["project"], error="native graph unavailable"))
            continue
        rows.append(check(entry, json.load(gzip.open(path, "rt")), args.repos / entry["project"]))
    args.output.write_text(json.dumps(rows, indent=2) + "\n")
    print(
        json.dumps(
            dict(
                checks=sum(len(r.get("checks", [])) for r in rows),
                failures=[
                    dict(project=r["project"], **c) for r in rows for c in r.get("checks", []) if not c["passed"]
                ],
                unavailable=[r for r in rows if "error" in r],
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
