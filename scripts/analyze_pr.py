#!/usr/bin/env python3
"""Offline PR report using CGC snapshots and the existing TS insight engine.

Run with the CGC installation (Python 3.10+) and Node 22.18+ or Node 24.
See docs/docs/guides/pr-analysis.md for indexing and snapshot preparation.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

from codegraphcontext.tools.pr_analysis import analyze, load_bundle, markdown_report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--base", required=True, help="Indexed merge-base commit")
    parser.add_argument("--head", required=True, help="Indexed PR head commit")
    parser.add_argument("--base-bundle", type=Path, required=True)
    parser.add_argument("--head-bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="A new/empty output directory")
    parser.add_argument("--pr-url", default="")
    parser.add_argument("--evidence", type=Path, help="Optional JSON containing independently run tests and review findings")
    parser.add_argument("--depth", type=int, default=3, choices=range(1, 9))
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Output directory must be empty; existing reports are never overwritten")
    report = analyze(args.repo.resolve(), args.base, args.head, load_bundle(args.base_bundle),
                     load_bundle(args.head_bundle), depth=args.depth)
    import re
    match = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", args.pr_url)
    if args.pr_url and not match:
        parser.error("--pr-url must be a GitHub pull request URL")
    if match:
        report["pr_url"] = args.pr_url
        report["graph"]["metadata"].update(repo=match[1], prNumber=int(match[2]))
    if args.evidence:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        if not isinstance(evidence, dict):
            parser.error("--evidence must contain a JSON object")
        report["external_evidence"] = evidence
        report["limitations"].append("External test results and manual findings are supplied evidence, not inferred from graph edges.")
    root = Path(__file__).resolve().parents[1]
    # Reuse the user's existing computePRInsights implementation unchanged.
    # Node's type stripping erases its type-only imports; no npm install needed.
    bridge = """
      import fs from 'node:fs';
      const {computePRInsights} = await import(process.argv[1]);
      const graph = JSON.parse(fs.readFileSync(0, 'utf8'));
      process.stdout.write(JSON.stringify(computePRInsights(graph)));
    """
    try:
        output = subprocess.run(
            ["node", "--experimental-strip-types", "--input-type=module", "-e", bridge,
             (root / "website/src/lib/pr-insights.ts").as_uri()],
            input=json.dumps(report["graph"]), capture_output=True, text=True, check=True,
        )
        report["legacy_insights"] = json.loads(output.stdout)
        report["legacy_insights_note"] = (
            "Original heuristic score, not a merge decision. It does not include runtime tests, "
            "security review, dynamic dispatch, or a complete graph-coverage guarantee."
        )
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        report["legacy_insights_error"] = str(error)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "analysis.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (args.output / "pr-graph.json").write_text(json.dumps(report["graph"], indent=2), encoding="utf-8")
    (args.output / "report.md").write_text(markdown_report(report), encoding="utf-8")
    template = (Path(__file__).parent / "pr_report.html").read_text(encoding="utf-8")
    # JSON is embedded as inert text, never as JavaScript or unescaped HTML.
    payload = json.dumps(report).replace("<", "\\u003c").replace("&", "\\u0026")
    (args.output / "report.html").write_text(template.replace("__CGC_REPORT_JSON__", payload), encoding="utf-8")
    print(json.dumps({"output": str(args.output.resolve()), "checks": len(report["checks"]),
                      "changed_symbols": len(report["changes"]),
                      "primary_callers": len(report["impact"]["primary"]),
                      "secondary_callers": len(report["impact"]["secondary"]),
                      "legacy_insights_available": "legacy_insights" in report}))


if __name__ == "__main__":
    main()
