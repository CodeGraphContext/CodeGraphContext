# src/codegraphcontext/utils/path_ignore.py
"""
Path segment helpers aligned with IGNORE_DIRS indexing rules.

`is_dependency` on graph nodes marks separately indexed packages, not vendored
dirs inside a repo (e.g. node_modules). Analysis queries must also exclude
those paths when IGNORE_DIRS would skip them during indexing.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from ..cli.config_manager import DEFAULT_CONFIG, get_config_value, load_config


def _index_depth_limit(raw: Optional[str]) -> Optional[int]:
    """Positive ``MAX_DEPTH``, or None when the walk stays unbounded.

    Depth is the number of directories from the indexed path down to the
    file: 1 keeps files in that directory only, 2 also keeps files in its
    immediate subdirectories. ``unlimited``, blank, and non-positive or
    non-numeric values do not cap the walk (the historical default).
    """
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in ("", "unlimited"):
        return None
    try:
        depth = int(text)
    except ValueError:
        return None
    if depth <= 0:
        return None
    return depth


@dataclass(frozen=True)
class IndexPathFilter:
    """Shared file scope for directory walks, watch events and SCIP documents."""

    max_depth: Optional[int]
    ignore_hidden: bool
    ignore_tests: bool

    @classmethod
    def from_config(cls) -> "IndexPathFilter":
        config = load_config()
        return cls(
            max_depth=_index_depth_limit(config.get("MAX_DEPTH")),
            ignore_hidden=config.get("IGNORE_HIDDEN_FILES", "").strip().lower() == "true",
            ignore_tests=config.get("IGNORE_TEST_FILES", "").strip().lower() == "true",
        )

    @property
    def active(self) -> bool:
        return self.max_depth is not None or self.ignore_hidden or self.ignore_tests

    def excludes(self, relative_path: Path) -> bool:
        if self.max_depth is not None and len(relative_path.parts) > self.max_depth:
            return True
        if self.ignore_hidden and any(part.startswith(".") for part in relative_path.parts):
            return True
        return self.ignore_tests and is_test_file(relative_path)


def is_test_file(relative_path: Path) -> bool:
    """Recognize conventional test directories and file names within an index root."""
    test_dirs = {"test", "tests", "__tests__"}
    if any(part.lower() in test_dirs for part in relative_path.parent.parts):
        return True
    stem = relative_path.stem.lower()
    return stem.startswith("test_") or stem.endswith(("_test", ".test", ".spec"))


def is_python_env(directory: Path) -> bool:
    """True for a virtualenv or conda environment named ``env``.

    Projects also use that name for their own code, so the name alone is not enough.
    """
    return directory.name.lower() == "env" and any(
        (directory / marker).exists() for marker in ("pyvenv.cfg", "conda-meta")
    )


def is_in_python_env(file_path: Path, index_root: Path) -> bool:
    """True if a folder between *index_root* and *file_path* is a Python environment."""
    return any(
        is_python_env(folder)
        for folder in file_path.parents
        if folder != index_root and folder.is_relative_to(index_root)
    )


def parse_ignore_dir_names() -> List[str]:
    """Directory names from IGNORE_DIRS, falling back to defaults when unset or empty."""
    raw = (get_config_value("IGNORE_DIRS") or "").strip()
    if not raw:
        raw = DEFAULT_CONFIG["IGNORE_DIRS"]
    return [d.strip() for d in raw.split(",") if d.strip()]


def cypher_path_not_under_ignore_dirs(path_var: str, ignore_dir_names: Optional[List[str]] = None) -> str:
    """
    Match IGNORE_DIRS case-insensitively like file discovery, excluding whole segments
    (Unix `/name/` or Windows `\\name\\`).
    """
    names = ignore_dir_names if ignore_dir_names is not None else parse_ignore_dir_names()
    if not names:
        return ""
    parts: List[str] = []
    for d in names:
        esc = d.lower().replace("\\", "\\\\").replace("'", "\\'")
        parts.append(f"toLower({path_var}) CONTAINS '/{esc}/'")
        parts.append(f"toLower({path_var}) CONTAINS '\\\\{esc}\\\\'")
    return " AND NOT (" + " OR ".join(parts) + ")"


def file_path_has_ignore_dir_segment(file_path: Path, index_root: Path) -> bool:
    """
    True if any directory segment of file_path relative to index_root matches
    IGNORE_DIRS or is a Python environment (same logic as Tree-sitter indexing).
    """
    ignore_dirs_str = (get_config_value("IGNORE_DIRS") or "").strip()
    if not ignore_dirs_str:
        ignore_dirs_str = DEFAULT_CONFIG["IGNORE_DIRS"]
    ignore_dirs = {d.strip().lower() for d in ignore_dirs_str.split(",") if d.strip()}
    if not ignore_dirs:
        return False
    try:
        file_path, index_root = file_path.resolve(), index_root.resolve()
        parts = {p.lower() for p in file_path.relative_to(index_root).parent.parts}
        return bool(parts.intersection(ignore_dirs)) or is_in_python_env(file_path, index_root)
    except ValueError:
        return False
