#!/usr/bin/env python3
"""Independent tracked-file and parent-directory oracle for documented policy.

Uses git's tracked-file inventory, an explicit extension list, and documented
ignore patterns. Does not call CGC discovery, parsing, or graph construction.
Unparsed formats outside this policy are not claimed as supported languages.
"""

import argparse
import gzip
import json
from pathlib import Path
import subprocess

import pathspec

SOURCE = set(
    ".py .ipynb .js .jsx .mjs .cjs .go .ts .mts .cts .tsx .cpp .cc .cxx .c++ .C .h .hpp .hh .hxx .h++ .ipp .tpp .inl .rs .c .java .rb .cs .php .kt .kts .scala .sc .swift .hs .dart .pl .pm .t .psgi .lua .ex .exs .el .sol .html .htm .css .svelte .vue .tf .tfvars .hcl".split()
)
GENERIC = set(".toml .sh .yaml .yml .json .ini .cfg .md .txt .bat .ps1".split())
NAMES = {"Dockerfile", "Makefile", ".gitignore", ".dockerignore", ".env"}
IGNORES = [
    "node_modules/",
    "venv/",
    ".venv/",
    "env/",
    ".env/",
    "dist/",
    "build/",
    "target/",
    "out/",
    "obj/",
    ".terraform/",
    ".terragrunt-cache/",
    "*.lock.hcl",
    ".git/",
    "__pycache__/",
]


def check(repo, graph):
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=repo).decode().split("\0")
    patterns = list(IGNORES)
    gitignore = repo / ".gitignore"
    if gitignore.exists():
        patterns.extend(gitignore.read_text().splitlines())
    custom = repo / ".cgcignore"
    if custom.exists():
        patterns.extend(custom.read_text().splitlines())
    spec = pathspec.GitIgnoreSpec.from_lines(patterns)
    expected = set()
    aliases = []
    for relative in paths:
        p = Path(relative)
        if not relative or not (repo / p).is_file() or not (p.suffix in SOURCE | GENERIC or p.name in NAMES):
            continue
        if any(part.lower() in {".idea", ".vscode"} for part in p.parts):
            continue
        if spec.match_file(relative) or any(
            spec.match_file(parent.as_posix() + "/") for parent in p.parents if str(parent) != "."
        ):
            continue
        canonical = (repo / p).resolve()
        if canonical != (repo / p):
            aliases.append(dict(path=relative, target=str(canonical)))
        expected.add(canonical.as_posix())
    actual = {n["path"] for n in graph["nodes"] if n["_label"] == "File"}
    directories = {n["path"] for n in graph["nodes"] if n["_label"] in {"Directory", "Repository"}}
    parents = {str(repo)}
    for path in expected:
        parent = Path(path).parent
        while parent != repo and parent.is_relative_to(repo):
            parents.add(str(parent))
            parent = parent.parent
    return dict(
        eligible_tracked_files=len(expected),
        missing_tracked_files=sorted(expected - actual),
        expected_directories=len(parents),
        missing_directories=sorted(parents - directories),
        graph_files=len(actual),
        extra_files=sorted(actual - expected),
        canonicalized_symlink_aliases=aliases,
        limitation="Finite documented source/generic-file policy; excluded formats are not checked as source code.",
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repos", type=Path, required=True)
    ap.add_argument("--graphs", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    manifest = json.loads(Path(__file__).with_name("corpus.json").read_text())
    rows = []
    for entry in manifest:
        path = args.graphs / entry["id"] / "graph.json.gz"
        if not path.exists():
            continue
        rows.append(
            dict(project=entry["id"], **check((args.repos / entry["id"]).resolve(), json.load(gzip.open(path, "rt"))))
        )
    args.output.write_text(json.dumps(rows, indent=2) + "\n")
    print(
        json.dumps(
            dict(
                projects=len(rows),
                files=sum(r["eligible_tracked_files"] for r in rows),
                missing_files=sum(len(r["missing_tracked_files"]) for r in rows),
                missing_directories=sum(len(r["missing_directories"]) for r in rows),
            )
        )
    )


if __name__ == "__main__":
    main()
