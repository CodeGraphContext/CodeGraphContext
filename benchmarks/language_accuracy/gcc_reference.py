#!/usr/bin/env python3
"""Read GCC's pre-optimization call graph for one C translation unit.

Use GCC -O0 -c -fdump-ipa-cgraph SOURCE -o /scratch/unit.o. Compilation
does not execute subject code. Conditional inactive definitions are outside
this oracle. Call comparison uses (file, name), since cgraph omits source lines.
"""

import argparse
import gzip
import json
from pathlib import Path
import re
import subprocess


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dump", type=Path, required=True)
    ap.add_argument("--graph", type=Path, required=True)
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--object", type=Path, required=True)
    args = ap.parse_args()
    text = args.dump.read_text()
    text = text.split("Initial Symbol table:", 1)[1].split("Removing unused symbols:", 1)[0]
    headers = list(re.finditer(r"^([^\s/]+)/\d+ \(([^\n]+)\)\s*$", text, re.MULTILINE))
    definitions = set()
    calls = {}
    for index, match in enumerate(headers):
        block = text[match.end() : headers[index + 1].start() if index + 1 < len(headers) else len(text)]
        if not re.search(r"Type: function definition", block):
            continue
        name = match.group(2)
        definitions.add(name)
        line = re.search(r"^\s+Calls:([^\n]*)", block, re.MULTILINE)
        calls[name] = set(re.findall(r"([^\s/]+)/\d+", line.group(1))) if line else set()
    # Unused system-header inline functions also occur in the initial cgraph.
    # The object symbol table independently restricts this oracle to emitted
    # functions, excluding those header-only records without hand-picked names.
    symbols = subprocess.check_output(["nm", "--defined-only", "--format=posix", str(args.object)], text=True)
    emitted = {parts[0] for line in symbols.splitlines() if len(parts := line.split()) >= 2 and parts[1] in {"t", "T"}}
    definitions &= emitted
    expected = {(a, b) for a, bs in calls.items() if a in definitions for b in bs if b in definitions}
    graph = json.load(gzip.open(args.graph, "rt"))
    source = str(args.source.resolve())
    nodes = {n.get("uid") or n.get("path") or n.get("name"): n for n in graph["nodes"]}
    actual_definitions = {
        n.get("name") for n in graph["nodes"] if n["_label"] == "Function" and n.get("path") == source
    }
    actual = set()
    for edge in graph["edges"]:
        a, b = nodes.get(edge["source"], {}), nodes.get(edge["target"], {})
        if (
            edge["relation"] == "CALLS"
            and a.get("path") == b.get("path") == source
            and a.get("name") in definitions
            and b.get("name") in definitions
        ):
            actual.add((a["name"], b["name"]))
    result = dict(
        active_definitions=len(definitions),
        missing_active_definitions=sorted(definitions - actual_definitions),
        active_local_call_pairs=len(expected),
        matched_call_pairs=len(expected & actual),
        missing_call_pairs=sorted(expected - actual),
        extra_call_pairs=sorted(actual - expected),
        limitation="One compiler configuration. Names within one C file; conditional inactive code and callback dispatch are excluded.",
    )
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
