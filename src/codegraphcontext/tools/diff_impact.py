# src/codegraphcontext/tools/diff_impact.py
"""Git-diff / PR blast-radius analysis using the indexed code graph."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .code_finder import CodeFinder

_DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$")
_DIFF_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(diff_text: str) -> Dict[str, List[Tuple[int, int]]]:
    """Parse ``git diff -U0`` output into ``{rel_posix_path: [(start, end), ...]}``."""
    hunks_by_file: Dict[str, List[Tuple[int, int]]] = {}
    current_file: Optional[str] = None

    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            if line == "+++ /dev/null":
                current_file = None
                continue
            match = _DIFF_FILE_RE.match(line)
            if match:
                current_file = match.group(1).strip()
                hunks_by_file.setdefault(current_file, [])
            else:
                current_file = None
            continue

        if current_file is None or not line.startswith("@@ "):
            continue

        hunk = _DIFF_HUNK_RE.match(line)
        if not hunk:
            continue
        start = int(hunk.group(1))
        count = int(hunk.group(2)) if hunk.group(2) is not None else 1
        end = start if count <= 1 else start + count - 1
        hunks_by_file[current_file].append((start, end))

    return {path: ranges for path, ranges in hunks_by_file.items() if ranges}


def get_git_diff_hunks(
    repo_path: Path,
    base_ref: Optional[str] = None,
    staged: bool = False,
) -> Dict[str, List[Tuple[int, int]]]:
    """Run ``git diff -U0`` in *repo_path* and return changed line ranges per file."""
    if base_ref is not None:
        base_ref = base_ref.strip()
        if not base_ref:
            base_ref = None
        elif base_ref.startswith("-"):
            raise ValueError(f"Invalid base_ref {base_ref!r}: must not start with '-'.")

    cmd = ["git", "diff", "-U0", "--no-color"]
    if staged:
        cmd.append("--cached")
    if base_ref:
        cmd.append(base_ref)

    try:
        res = subprocess.run(
            cmd,
            cwd=repo_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found on PATH.") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise ValueError(f"git diff failed in '{repo_path}': {stderr or exc}") from exc

    return parse_unified_diff(res.stdout)


def _ranges_overlap(
    start_a: int,
    end_a: int,
    hunks: List[Tuple[int, int]],
) -> bool:
    return any(start_a <= h_end and end_a >= h_start for h_start, h_end in hunks)


def _is_test_caller(name: str, file_path: str) -> bool:
    lower_name = (name or "").lower()
    lower_path = (file_path or "").replace("\\", "/").lower()
    if lower_name.startswith("test_") or lower_name.startswith("_test"):
        return True
    if "/tests/" in lower_path or "/test/" in lower_path or lower_path.startswith("tests/"):
        return True
    filename = lower_path.rsplit("/", 1)[-1]
    return (
        filename.startswith("test_")
        or "_test." in filename
        or ".test." in filename
        or ".spec." in filename
    )


def analyze_diff_impact(
    code_finder: CodeFinder,
    repo_path: str,
    base_ref: Optional[str] = None,
    staged: bool = False,
    depth: int = 3,
    graph_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Map changed git diff line ranges to graph symbols and compute their blast radius."""
    repo_root = Path(repo_path).resolve()
    repo_posix = repo_root.as_posix()
    clamped_depth = max(1, min(int(depth), 10))

    hunks_by_file = get_git_diff_hunks(repo_root, base_ref=base_ref, staged=staged)
    if not hunks_by_file:
        return {
            "success": True,
            "repo_path": repo_posix,
            "base_ref": base_ref,
            "staged": staged,
            "depth": clamped_depth,
            "changed_files": [],
            "impacted_symbols": [],
            "impacted_callers": [],
            "affected_tests": [],
            "summary": {
                "changed_files_count": 0,
                "impacted_symbols_count": 0,
                "impacted_callers_count": 0,
                "affected_tests_count": 0,
            },
        }

    impacted_symbols: List[Dict[str, Any]] = []
    seen_callers: Dict[Tuple[str, str, Optional[int]], Dict[str, Any]] = {}

    if graph_name:
        code_finder._graph_context.set(graph_name)

    with code_finder.driver.session() as session:
        for rel_path, hunks in sorted(hunks_by_file.items()):
            abs_path = (repo_root / rel_path).resolve().as_posix()
            rows = session.run(
                """
                MATCH (n)
                WHERE (n:Function OR n:Class) AND n.path = $path
                RETURN labels(n)[0] AS kind,
                       n.name AS name,
                       n.line_number AS line_number,
                       n.end_line AS end_line
                ORDER BY n.line_number
                """,
                path=abs_path,
            ).data()

            for row in rows:
                line_start = row.get("line_number")
                if line_start is None:
                    continue
                line_end = row.get("end_line") or line_start
                if not _ranges_overlap(int(line_start), int(line_end), hunks):
                    continue

                symbol_entry = {
                    "kind": row.get("kind") or "Function",
                    "name": row.get("name"),
                    "path": abs_path,
                    "relative_path": rel_path,
                    "line_number": line_start,
                    "end_line": line_end,
                }
                impacted_symbols.append(symbol_entry)

                if symbol_entry["kind"] == "Function" and symbol_entry["name"]:
                    callers = code_finder.find_all_callers(
                        symbol_entry["name"],
                        path=abs_path,
                        repo_path=repo_posix,
                        depth=clamped_depth,
                    )
                    for caller in callers:
                        cname = caller.get("caller_name") or caller.get("caller_function") or ""
                        cpath = caller.get("caller_path") or caller.get("caller_file_path") or ""
                        cline = caller.get("line") if caller.get("line") is not None else caller.get("caller_line_number")
                        key = (cname, cpath, cline)
                        if key not in seen_callers:
                            seen_callers[key] = {
                                "caller_name": cname,
                                "caller_file_path": cpath,
                                "caller_line_number": cline,
                                "distance": caller.get("distance", 1),
                                "impacts_symbol": symbol_entry["name"],
                                "is_test": _is_test_caller(cname, cpath),
                            }

    impacted_callers = sorted(
        seen_callers.values(),
        key=lambda c: (c.get("distance") or 1, c.get("caller_file_path") or "", c.get("caller_line_number") or 0),
    )
    affected_tests = [c for c in impacted_callers if c["is_test"]]

    return {
        "success": True,
        "repo_path": repo_posix,
        "base_ref": base_ref,
        "staged": staged,
        "depth": clamped_depth,
        "changed_files": sorted(hunks_by_file.keys()),
        "impacted_symbols": impacted_symbols,
        "impacted_callers": impacted_callers,
        "affected_tests": affected_tests,
        "summary": {
            "changed_files_count": len(hunks_by_file),
            "impacted_symbols_count": len(impacted_symbols),
            "impacted_callers_count": len(impacted_callers),
            "affected_tests_count": len(affected_tests),
        },
    }
