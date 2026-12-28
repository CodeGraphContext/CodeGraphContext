"""Accept only successful planned checks and deliberate skips."""

import json
import os
import sys


def problems(needs):
    if needs.get("plan", {}).get("result") != "success":
        return ["The change selection job did not succeed"]
    selected = set(json.loads(needs["plan"]["outputs"]["suites"]))
    if "security" not in selected:
        return ["The security checks were not selected"]
    errors = []
    for job in sorted(selected | (needs.keys() - {"plan"})):
        actual = needs.get(job, {}).get("result", "missing")
        expected = "success" if job in selected else "skipped"
        if actual != expected:
            errors.append(f"{job} was {actual}, expected {expected}")
    return errors


if __name__ == "__main__":
    errors = problems(json.loads(os.environ["NEEDS"]))
    if errors:
        sys.exit("\n".join(errors))
    print("All selected checks passed.")
