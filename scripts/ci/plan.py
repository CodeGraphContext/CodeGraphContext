"""Select CI suites from the complete Git diff, with a conservative fallback."""

import json
import os
from pathlib import Path
import subprocess

ALL = {
    "security",
    "python",
    "wheel",
    "e2e",
    "macos",
    "relate",
    "parity",
    "timings",
    "binary",
    "docker",
    "docs",
    "website",
    "vscode",
}
DOC_INPUTS = {
    "scripts/check_documentation.py",
    "src/codegraphcontext/cli/config_manager.py",
    "src/codegraphcontext/core/backend_defaults.py",
    "src/codegraphcontext/tool_definitions.py",
    "src/codegraphcontext/tools/graph_builder.py",
}
IMAGE_INPUTS = {"Dockerfile", ".dockerignore", "scripts/docker-entrypoint.sh"}
SHARED = {
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "MANIFEST.in",
    "tests/conftest.py",
    "tests/run_tests.sh",
    "scripts/sync_viz_dist.sh",
    ".github/workflows/ci.yml",
}


def select(paths, *, full=False):
    suites = {"security"}
    arm = windows = False
    publish_docs = publish_image = False
    for path in paths:
        if (
            path.startswith(("docs/docs/", "docs/hooks/", "docs/custom_theme/"))
            or path
            in {
                "docs/mkdocs.yml",
                ".github/workflows/deploy-root-docs.yml",
            }
            or path in DOC_INPUTS
        ):
            publish_docs = True
            suites.add("docs")
        if path.startswith(("src/", "website/")) or path in IMAGE_INPUTS | {
            "pyproject.toml",
            "MANIFEST.in",
            "LICENSE",
            ".github/workflows/docker-publish.yml",
        }:
            publish_image = True
            suites.add("docker")
        if path in SHARED or path.startswith(("scripts/ci/", "requirements")):
            full = True
        elif path.startswith(("docs/", ".github/CONTRIBUTING")) or path == "scripts/check_documentation.py":
            suites.add("docs")
        elif path == "README.md":
            suites.update(("docs", "wheel"))
        elif path.startswith("website/"):
            suites.update(("website", "docs"))
        elif path.startswith("extensions/vscode/"):
            suites.add("vscode")
            if path.startswith(("extensions/vscode/src/mcp/", "extensions/vscode/scripts/")) or path.endswith(
                ("package.json", "package-lock.json", ".vscodeignore")
            ):
                windows = True
                suites.add("binary")
        elif path == "docker-compose.yml":
            suites.add("docker")
        elif path in IMAGE_INPUTS or path.startswith("docker/"):
            arm = True
            suites.add("docker")
        elif path == "cgc.spec":
            suites.update(("wheel", "binary", "macos"))
        elif path.startswith(("src/", "tests/", "benchmarks/databases/", "examples/relate_impact/")):
            suites.add("python")
            if path.startswith(("src/", "tests/e2e/")):
                suites.add("e2e")
            if path.startswith(
                (
                    "src/codegraphcontext/core/",
                    "src/codegraphcontext/tools/indexing/",
                    "src/codegraphcontext/tools/languages/",
                    "src/codegraphcontext/tools/graph_builder",
                    "src/codegraphcontext/tools/code_finder",
                    "tests/fixtures/",
                    "tests/e2e/",
                    "benchmarks/databases/",
                    "examples/relate_impact/",
                )
            ) or any(
                key in path
                for key in (
                    "parity",
                    "database",
                    "indexing",
                    "parser",
                    "resolver",
                    "relate",
                    "kuzu",
                    "ladybug",
                    "falkordb",
                )
            ):
                suites.update(("parity", "timings", "relate"))
            if path.startswith("src/codegraphcontext/cli/") or path.endswith(("/__main__.py", "/server.py")):
                suites.add("binary")
            if any(
                key in path.lower()
                for key in (
                    "watcher",
                    "shutdown",
                    "native",
                    "database_",
                    "migration",
                    "mcp_startup",
                    "process",
                )
            ):
                suites.update(("macos", "binary", "relate", "e2e"))
                windows = True
            if any(key in path.lower() for key in ("windows", "path", "wsl")):
                windows = True
                suites.add("e2e")
        elif path.startswith(".github/workflows/"):
            # Exercise the reusable workflow itself, including all its matrix entries.
            full = True
        elif (
            path.startswith((".github/", "research_notes/"))
            or path.endswith(".md")
            or path
            in {
                "funding.json",
                ".gitignore",
                "LICENSE",
            }
        ):
            continue
        else:
            full = True
    if full:
        suites = ALL.copy()
    return {
        "suites": sorted(suites),
        "full": full,
        "arm": arm or full,
        "windows": windows or full,
        "publish_docs": publish_docs,
        "publish_image": publish_image,
    }


def changed_paths(base, head, pull_request):
    if not base or not head or not base.strip("0"):
        return []
    # A rename must select both the previous component and the new component.
    revision = f"{base}...{head}" if pull_request else f"{base}..{head}"
    try:
        raw = subprocess.check_output(["git", "diff", "--name-only", "--no-renames", "-z", revision, "--"])
    except subprocess.CalledProcessError:
        print("::warning::Diff unavailable, running all checks")
        return []
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pr = event.get("pull_request")
    base = pr["base"]["sha"] if pr else event.get("before")
    head = pr["head"]["sha"] if pr else event.get("after")
    forced = os.environ["GITHUB_EVENT_NAME"] in {"schedule", "workflow_dispatch"} or (
        os.environ["GITHUB_REF"].startswith("refs/tags/")
    )
    paths = [] if forced else changed_paths(base, head, bool(pr))
    plan = select(paths, full=not paths)
    plan["workflows"] = plan["full"] or any(p.startswith(".github/") for p in paths)
    print(json.dumps(plan, indent=2))
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        for key, value in plan.items():
            print(f"{key}={json.dumps(value)}", file=output)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("### Selected checks", ", ".join(plan["suites"]), sep="\n\n", file=summary)
    # Preserve every filename, including spaces and newlines, without shell expansion.
    files = [p for p in paths if p.endswith(".py") and Path(p).is_file() and not Path(p).is_symlink()]
    Path(os.environ["RUNNER_TEMP"], "changed-python").write_bytes(b"".join(os.fsencode(p) + b"\0" for p in files))


if __name__ == "__main__":
    main()
