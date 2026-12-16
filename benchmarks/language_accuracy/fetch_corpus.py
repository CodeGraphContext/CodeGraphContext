#!/usr/bin/env python3
"""Fetch public source trees without installing or executing their code.

Pass the checked-in corpus.lock.json to reproduce the exact revisions. Existing
checkouts must already match the lock; they are never reset or overwritten.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess


def fetch(entry, root):
    repo = entry["repository"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError(f"Invalid public repository name: {repo!r}")
    dest = root / entry["id"]
    expected = entry.get("commit")
    if not dest.exists():
        subprocess.run(
            ["git", "clone", "--quiet", "--depth", "1", "https://github.com/" + repo + ".git", str(dest)],
            check=True,
            timeout=180,
        )
        if expected:
            subprocess.run(
                ["git", "fetch", "--quiet", "--depth", "1", "origin", expected], cwd=dest, check=True, timeout=180
            )
            subprocess.run(["git", "checkout", "--quiet", "--detach", expected], cwd=dest, check=True)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=dest, text=True).strip()
    if expected and sha != expected:
        raise ValueError(f"{dest} is at {sha}, expected {expected}; existing checkout retained")
    return dict(id=entry["id"], languages=entry["languages"], repository=repo, commit=sha)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repos", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, default=Path(__file__).with_name("corpus.lock.json"))
    args = ap.parse_args()
    args.repos.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(args.manifest.read_text())
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda entry: fetch(entry, args.repos), manifest))
    (args.repos.parent / "corpus.lock.json").write_text(json.dumps(rows, indent=2) + "\n")
    for row in rows:
        print(row["id"], row["commit"])


if __name__ == "__main__":
    main()
