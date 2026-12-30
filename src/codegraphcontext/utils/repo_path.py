# src/codegraphcontext/utils/repo_path.py
"""Helpers for comparing indexed repository records to filesystem paths.

Rows with *no* path are skipped so the CLI never raises on ``Path(None)``. That is
intentional: corrupted graph data should not block indexing. When the graph is
queried, ``CodeFinder.list_indexed_repositories`` emits a ``logging`` warning if
any ``Repository`` row has a missing path, so the issue is visible in normal CLI
runs (see application logging configuration in ``cli.main``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable


def repository_directory_prefix(repo_path: str | None) -> str | None:
    """Return a slash-delimited prefix for the indexed files below a repo root."""
    if not repo_path:
        return None
    return Path(repo_path).as_posix().rstrip("/") + "/"


def indexed_drive_scope(candidate: str, roots: Iterable[str]) -> str | None:
    """Translate an absolute drive or WSL path only under a known indexed root.

    Drive letters are case-insensitive. Preserve every other component because
    WSL trees may contain files and directories differing only by case.
    """
    drive = re.fullmatch(r"([a-zA-Z]):/(.*)", candidate.replace("\\", "/"))
    mount = re.fullmatch(r"/mnt/([a-z])/(.*)", candidate)
    match = drive or mount
    if not match:
        return None
    letter, tail = match.groups()
    if any(part in {".", ".."} for part in tail.split("/")):
        return None
    tail = tail.rstrip("/")
    native = [f"{letter.upper()}:/{tail}", f"{letter.lower()}:/{tail}"]
    wsl = f"/mnt/{letter.lower()}/{tail}"
    # Prefer the caller's spelling when both representations were indexed.
    if drive:
        options = ([candidate.replace("\\", "/").rstrip("/")], native, [wsl])
    else:
        options = ([wsl], native)
    roots = tuple(root.rstrip("/") for root in roots)
    for spellings in options:
        matches = {
            value for value in spellings
            if any(value == root or value.startswith(root + "/") for root in roots)
        }
        if matches:
            return matches.pop() if len(matches) == 1 else None
    return None


def repo_record_matches_path(repo: Dict[str, Any], path_obj: Path) -> bool:
    """True if *repo* has a resolvable path equal to *path_obj* (resolved)."""
    raw = repo.get("path")
    if raw is None or raw == "":
        return False
    try:
        return Path(raw).resolve() == path_obj
    except (TypeError, OSError, ValueError):
        return False


def any_repo_matches_path(repos: Iterable[Dict[str, Any]], path_obj: Path) -> bool:
    return any(repo_record_matches_path(r, path_obj) for r in repos)
