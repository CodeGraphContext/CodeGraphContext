#!/usr/bin/env python3
"""Compare a native graph dump with a separately obtained compiler reference.

Call recall covers only reference-resolved repository-local calls. Extra graph
pairs are reported as disagreements, not automatically called false positives:
CGC may expand callbacks/dispatch or include inactive build variants.
"""

import argparse
import gzip
import json
from pathlib import Path


def compare(graph_path, reference_path, root):
    graph = json.load(gzip.open(graph_path, "rt"))
    ref = json.loads(reference_path.read_text())
    root = str(root.resolve()) + "/"

    def node_key(n):
        return ((n.get("path") or "").removeprefix(root), n.get("name"), n.get("line_number"))

    def fact_key(n):
        return (n["path"], n["name"], n["line"])

    nodes = {n.get("uid") or n.get("path") or n.get("name"): n for n in graph["nodes"]}
    actual = {(n["_label"], *node_key(n)) for n in graph["nodes"]}
    expected = ref.get("all_declarations", ref.get("declarations", []))
    missing = [n for n in expected if (n["label"], *fact_key(n)) not in actual]
    calls = {(fact_key(c["from"]), fact_key(c["to"])) for c in ref["calls"]}
    actual_calls = set()
    for edge in graph["edges"]:
        if edge["relation"] != "CALLS":
            continue
        a, b = nodes.get(edge["source"], {}), nodes.get(edge["target"], {})
        if a.get("_label") == b.get("_label") == "Function":
            actual_calls.add((node_key(a), node_key(b)))
    comparable = {c for c in actual_calls if c[0] in {x[0] for x in calls}}
    return dict(
        reference=str(reference_path),
        declarations=len(expected),
        missing_declarations=missing,
        local_call_pairs=len(calls),
        matched_call_pairs=len(calls & actual_calls),
        local_call_recall=(len(calls & actual_calls) / len(calls) if calls else None),
        missing_call_pairs=sorted(calls - actual_calls),
        extra_call_pairs_in_reference_callers=sorted(comparable - calls),
        reference_diagnostic_count=len(ref.get("diagnostics", [])),
        limitation="Only compiler-resolved local calls; extra pairs require source review. No universal precision score.",
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("graph", type=Path)
    ap.add_argument("reference", type=Path)
    ap.add_argument("root", type=Path)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    result = compare(args.graph, args.reference, args.root)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(
        json.dumps(
            {
                k: v
                for k, v in result.items()
                if k not in {"missing_declarations", "missing_call_pairs", "extra_call_pairs_in_reference_callers"}
            }
        )
    )
