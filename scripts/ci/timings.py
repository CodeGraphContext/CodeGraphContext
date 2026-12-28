"""Summarize completed GitHub jobs without exposing API payloads in logs."""

from datetime import datetime
import json
import os
from pathlib import Path
import sys


def seconds(start, end):
    return int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())


def summarize(jobs):
    yield "### Runner timings"
    yield "| Job | Result | Wait (s) | Run (s) |"
    yield "| --- | --- | ---: | ---: |"
    for job in jobs:
        if not job["completed_at"] or job["conclusion"] == "skipped":
            continue
        name = job["name"].replace("|", "\\|").replace("\n", " ")
        wait = run = "unassigned"
        if job["runner_id"] and job["started_at"]:
            wait = seconds(job["created_at"], job["started_at"])
            run = seconds(job["started_at"], job["completed_at"])
            if wait >= 1200:
                print(f"::warning::Runner wait exceeded 20 minutes for job {job['id']}")
        yield f"| [{name}]({job['html_url']}) | {job['conclusion']} | {wait} | {run} |"


if __name__ == "__main__":
    jobs = json.loads(Path(sys.argv[1]).read_text())["jobs"]
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print(*summarize(jobs), sep="\n", file=summary)
