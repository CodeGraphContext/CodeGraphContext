#!/usr/bin/env python3
"""Keep the registry's bundles of well-known repositories up to date.

.github/workflows/index-popular-repos.yml runs the three commands in turn:

    plan                  find the repositories whose latest release is not published yet
    check BUNDLE CHECKOUT refuse a bundle that is missing much of the repository's code
    publish               publish every bundle that was built and passed the check

The repositories come from website/src/data/popular-repos.json, which the website's
Popular tab reads too.
"""
import base64
import json
import os
import re
import subprocess
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version as installed_version
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPOS_FILE = Path(__file__).resolve().parents[1] / "website" / "src" / "data" / "popular-repos.json"

# Languages whose files nearly always define something, so a file without any symbol is a bad sign
CODE_SUFFIXES = {
    ".c", ".cjs", ".cpp", ".cs", ".cts", ".go", ".h", ".hpp", ".java", ".js", ".jsx", ".kt", ".mjs", ".mts",
    ".php", ".py", ".rb", ".rs", ".scala", ".svelte", ".swift", ".ts", ".tsx", ".vue",
}
MIN_DEFINITIONS = 10
MIN_LISTED = 0.95
# Per language, and only for those with enough files for the share to mean something
MIN_PARSED = 0.25
MIN_FILES_PER_LANGUAGE = 20

# Many files with these suffixes rightly have no symbols: configuration, generated icons, and
# data (sktime's time series end in .ts). Only those that declare something say how parsing went.
SCRIPT_SUFFIXES = {".cjs", ".cts", ".js", ".jsx", ".mjs", ".mts", ".ts", ".tsx"}
DECLARATION = re.compile(
    r"^[ \t]*(?:(?:export|default|declare|abstract|async)[ \t]+)*"
    r"(?:(?:function|class|interface|enum)\b[ \t*]*[\w$]|(?:const|let|var)[ \t]+[\w$]+[ \t]*=[ \t]*(?:async\b|function\b|\([^()]*\)[ \t]*=>))",
    re.MULTILINE,
)


class BundleError(RuntimeError):
    """A repository or its bundle cannot be used."""


# --- plan -------------------------------------------------------------------

def weekly_repos(only=""):
    """Return the names of the repositories to keep up to date, or just *only* if it is one of them."""
    repos = [entry["repo"] for entry in json.loads(REPOS_FILE.read_text(encoding="utf-8"))["repos"] if entry.get("weekly", True)]
    if not only:
        return repos
    chosen = [repo for repo in repos if repo.lower() == only.lower()]
    if not chosen:
        raise BundleError(f"{only!r} is not indexed weekly according to {REPOS_FILE.name}")
    return chosen


def github(path):
    headers = {"Accept": "application/vnd.github+json"}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    with urlopen(Request(f"https://api.github.com/{path}", headers=headers), timeout=30) as response:
        return json.load(response)


def list_tags(repo):
    """Return {tag: commit}."""
    output = subprocess.run(
        ["git", "ls-remote", "--tags", f"https://github.com/{repo}"],
        check=True, capture_output=True, text=True, timeout=60,
    ).stdout
    tags = {}
    for line in output.splitlines():
        commit, ref = line.split("\t")
        tag = ref.removeprefix("refs/tags/")
        # An annotated tag is listed twice; the line ending in ^{} has the commit it points to
        if tag.endswith("^{}") or tag not in tags:
            tags[tag.removesuffix("^{}")] = commit
    return tags


def newest_stable(tags):
    """Return the highest plain version number in *tags*, for repositories without GitHub releases."""
    versions = {tag: match for tag in tags if (match := re.fullmatch(r"v?(\d+(?:\.\d+)+)", tag))}
    if not versions:
        raise BundleError("it has neither a release nor a version tag")
    return max(versions, key=lambda tag: [int(part) for part in versions[tag][1].split(".")])


def latest_release(repo):
    """Return (version, commit). The version only has characters that are allowed in a bundle name."""
    tags = list_tags(repo)
    try:
        tag = github(f"repos/{repo}/releases/latest")["tag_name"]
    except HTTPError as error:
        if error.code != 404:
            raise
        tag = newest_stable(tags)
    if tag not in tags:
        raise BundleError(f"its latest release has no tag {tag!r}")
    return re.sub(r"[^A-Za-z0-9._-]", "-", tag), tags[tag]


def plan_repo(repo, published_commit, force=False):
    """Return what the workflow needs to index *repo*, or None if its latest release is already published."""
    owner, name = repo.split("/")
    try:
        version, commit = latest_release(repo)
        if commit == published_commit and not force:
            return None
        stars = github(f"repos/{repo}")["stargazers_count"]
    except (BundleError, OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        # Leave out the commit: the repository's own job then fails, and the others go on
        print(f"::warning::Could not look up {repo}: {error}")
        return {"owner": owner, "repo": name, "commit": ""}
    return {
        "owner": owner, "repo": name, "version": version, "commit": commit, "stars": stars,
        "bundle": f"cgc__{owner}__{name}__{version}__{commit[:7]}.cgc",
    }


def plan():
    from huggingface_hub import HfApi
    from publish_bundle import fetch_manifest

    registry, api = os.environ["HF_REGISTRY_REPO"], HfApi(token=False)
    manifest = fetch_manifest(api, registry, api.dataset_info(registry).sha)
    published = {entry["repo"].lower(): entry.get("commit") for entry in manifest["bundles"] if entry.get("weekly")}

    repos = weekly_repos(os.environ.get("ONLY_REPO", "").strip())
    force = os.environ.get("FORCE") == "true"
    with ThreadPoolExecutor(6) as pool:
        planned = pool.map(lambda repo: plan_repo(repo, published.get(repo.lower()), force), repos)
        items = [item for item in planned if item]

    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"items={json.dumps(items)}\ncount={len(items)}\n")
    summarize([
        f"## {len(items)} of {len(repos)} repositories to index", "",
        *(f"- {item['owner']}/{item['repo']}: {item.get('version', 'could not be looked up')}" for item in items),
    ])


# --- check ------------------------------------------------------------------

def read_bundle(path):
    """Return (stats, files listed in the bundle, files that some symbol was found in)."""
    listed, parsed = set(), set()
    with zipfile.ZipFile(path) as bundle:
        stats = json.loads(bundle.read("stats.json"))
        with bundle.open("nodes.jsonl") as nodes:
            for line in nodes:
                node = json.loads(line)
                if not node.get("path"):
                    continue
                kind = node["_labels"][0]
                if kind == "File":
                    listed.add(os.path.normpath(node["path"]))
                elif kind not in ("Repository", "Directory"):
                    parsed.add(os.path.normpath(node["path"]))
    return stats, listed, parsed


def should_have_symbols(file):
    return file.suffix not in SCRIPT_SUFFIXES or bool(DECLARATION.search(file.read_text(encoding="utf-8", errors="replace")))


def find_problems(source, expected, listed, parsed, definitions):
    """Compare the code files of a repository (*source*) with what its bundle contains.

    *expected* are the ones that should have symbols.
    """
    problems = []
    if definitions < MIN_DEFINITIONS:
        problems.append(f"it has only {definitions} functions and classes")
    if source and len(source & listed) < MIN_LISTED * len(source):
        problems.append(f"it lists only {len(source & listed)} of {len(source)} code files")

    total = Counter(Path(file).suffix for file in expected)
    with_symbols = Counter(Path(file).suffix for file in expected & parsed)
    for suffix, count in sorted(total.items()):
        if count >= MIN_FILES_PER_LANGUAGE and with_symbols[suffix] < MIN_PARSED * count:
            problems.append(f"only {with_symbols[suffix]} of {count} {suffix} files have any symbols")
    return problems


def check(bundle, checkout):
    from codegraphcontext.tools.indexing.discovery import discover_files_to_index

    files, root = discover_files_to_index(Path(checkout), supported_extensions=CODE_SUFFIXES)
    source = {str(file.relative_to(root)) for file in files if file.suffix in CODE_SUFFIXES and file.stat().st_size}
    expected = {file for file in source if should_have_symbols(root / file)}
    stats, listed, parsed = read_bundle(bundle)
    kinds = stats["nodes_by_type"]
    functions = kinds.get("Function", 0)
    definitions = functions + kinds.get("Class", 0)

    print(f"{len(source)} code files, {len(source & listed)} listed, {len(source & parsed)} with symbols, {definitions} definitions")
    if problems := find_problems(source, expected, listed, parsed, definitions):
        raise BundleError(f"{Path(bundle).name} looks incomplete: " + "; ".join(problems))
    details = {"files": stats["files"], "functions": functions, "cgc_version": installed_version("codegraphcontext")}
    Path(f"{bundle}.json").write_text(json.dumps(details), encoding="utf-8")


# --- publish ----------------------------------------------------------------

def make_weekly_entry(registry, item, path):
    """Return the manifest entry for a bundle built from *item*, a result of plan_repo()."""
    from publish_bundle import make_entry

    details = json.loads(Path(f"{path}.json").read_text(encoding="utf-8"))
    size = f"{max(path.stat().st_size / 2**20, 0.1):.1f}M"
    # The details come from a job that handled third-party code, hence the conversions
    return {
        **make_entry(registry, item["owner"], item["repo"], item["version"], size, item["bundle"]),
        "commit": item["commit"],
        "stars": item["stars"],
        "files": int(details["files"]),
        "functions": int(details["functions"]),
        "cgc_version": str(details["cgc_version"])[:20],
        "weekly": True,
    }


def publish():
    from huggingface_hub import HfApi
    import publish_bundle

    token = os.environ.get("HF_TOKEN")
    if not token:
        raise BundleError("Hugging Face token is missing. Set HF_TOKEN in secrets.")

    registry, folder = os.environ["HF_REGISTRY_REPO"], Path(os.environ["BUNDLE_DIR"])
    entries, files, missing = [], {}, []
    for item in json.loads(os.environ["ITEMS"]):
        path = folder / item["bundle"] if item["commit"] else None
        if path is None or path.is_symlink() or not path.is_file():
            missing.append(f"{item['owner']}/{item['repo']}")
            continue
        entry = make_weekly_entry(registry, item, path)
        entries.append(entry)
        files[f"bundles/{entry['bundle_name']}"] = base64.b64encode(path.read_bytes())

    if entries:
        publish_bundle.publish(HfApi(token=token), registry, entries, files)
    summarize([
        f"## Published {len(entries)} bundles", "",
        *(f"- {entry['repo']} {entry['version']}: {entry['files']} files, {entry['size']}" for entry in entries),
        *(f"- {repo}: **not published**, see its job" for repo in missing),
    ])


def summarize(lines):
    text = "\n".join(lines)
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(text + "\n")


if __name__ == "__main__":
    command, *arguments = sys.argv[1:] or [""]
    if command not in ("plan", "check", "publish"):
        sys.exit(__doc__)
    try:
        {"plan": plan, "check": check, "publish": publish}[command](*arguments)
    except BundleError as error:
        print(f"::error::{error}")
        sys.exit(1)
