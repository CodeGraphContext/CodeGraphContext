from __future__ import annotations

from hashlib import blake2b
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Optional

_SIZE = 32


def _code(package_root: Path) -> Optional[bytes]:
    """This package as it is installed, and the versions of what it parses with. The parsers import helpers from all
    over it. None where there is no source to tell one build from another, as in a standalone binary."""
    digest = blake2b(digest_size=_SIZE)
    files = sorted(package_root.rglob("*.py"))
    if not files:
        return None
    for file in files:
        digest.update(file.relative_to(package_root).as_posix().encode() + file.read_bytes())
    for package in ("tree-sitter", "tree-sitter-language-pack", "nbconvert"):
        try:
            digest.update(version(package).encode())
        except PackageNotFoundError:
            digest.update(b"?")
    return digest.digest()


# Read on import: a process that runs on after an upgrade must not keep its results as those of the new version.
CODE = _code(Path(__file__).resolve().parents[2])
