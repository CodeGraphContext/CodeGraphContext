"""Results of parsing, kept between runs and used again while the content of the file is the same.

There is one entry per path, so an edited file replaces its entry, and a full index drops the entries of files that are
gone. An entry holds the hash of all that the result
depends on: the content, the options and the installed code. The parsers of Lua and Solidity look at other files
as well, so their results are not kept.
"""

from __future__ import annotations

import marshal
import os
import shutil
import tempfile
import zlib
from contextlib import contextmanager
from hashlib import blake2b
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Optional, Set

from ...cli.config_manager import CONFIG_DIR, get_config_value

_UNKEPT = frozenset({"lua", "solidity"})
_SIZE = 32
_LIMIT = 1 << 30  # bytes of all repositories together
ROOT = CONFIG_DIR / "cache" / "parse"


_off = False


@contextmanager
def switched_off() -> Iterator[None]:
    """Neither use nor keep results meanwhile, in any thread."""
    global _off
    before, _off = _off, True
    try:
        yield
    finally:
        _off = before


def redacts() -> bool:
    """Secrets are redacted when the graph is written, a kept result would still have them."""
    return (get_config_value("REDACT_SECRETS") or "false").lower() == "true"


def enabled() -> bool:
    return not _off and (get_config_value("CACHE_ENABLED") or "true").lower() == "true" and not redacts()


def _name(path: Path) -> str:
    return blake2b(str(path).encode("utf-8", "surrogateescape"), digest_size=16).hexdigest()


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


class ParseCache:
    """The entries of one repository."""

    def __init__(self, repo_path: Path, root: Optional[Path] = None) -> None:
        self.root = root or ROOT
        self.directory = self.root / _name(repo_path)

    def key(self, path: Path, language: str, *options: Any) -> Optional[bytes]:
        """The hash a kept result of *path* must have, None if it must not be kept."""
        if language in _UNKEPT or CODE is None:
            return None
        try:
            content = path.read_bytes()
        except OSError:
            return None
        return blake2b(content + repr((str(path), language, options)).encode() + CODE, digest_size=_SIZE).digest()

    def get(self, path: Path, key: Optional[bytes]) -> Optional[Dict[str, Any]]:
        if key is None:
            return None
        file = self.directory / _name(path)
        try:
            entry = file.read_bytes()
            if entry[:_SIZE] != key:
                return None
            # Not `pickle`, which runs code that an entry names. An older Python may not read what a newer one wrote.
            result = marshal.loads(zlib.decompress(entry[_SIZE:]))
            os.utime(file)  # `trim` drops what was used the longest ago
            return result
        except (OSError, ValueError, EOFError, TypeError, zlib.error):
            return None  # absent or damaged: the file is parsed

    def put(self, path: Path, key: Optional[bytes], result: Dict[str, Any]) -> None:
        if key is None or "error" in result:
            return
        try:
            data = key + zlib.compress(marshal.dumps(result), 1)
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)  # the entries hold what the source does
            self.directory.mkdir(exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=self.directory)
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.replace(temporary, self.directory / _name(path))
        except (OSError, ValueError):
            pass  # it is only a cache

    def clear(self) -> None:
        shutil.rmtree(self.directory, ignore_errors=True)

    def trim(self, files: Iterable[Path], limit: int = _LIMIT) -> None:
        """Drop the entries of files that are not among *files*, all the repository has, then the entries of any
        repository that were used the longest ago, until *limit* bytes are left."""
        try:
            self._trim({_name(Path(file).resolve()) for file in files}, limit)
        except OSError:
            pass  # absent, not readable, or another process was faster

    def _trim(self, names: Set[str], limit: int) -> None:
        entries, total = [], 0
        for directory in sorted(self.root.iterdir()):
            for entry in sorted(directory.iterdir()) if directory.is_dir() else ():
                try:
                    if directory == self.directory and entry.name not in names:
                        entry.unlink()
                        continue
                    stat = entry.stat()
                except OSError:
                    continue  # another process was faster
                entries.append((stat.st_mtime_ns, stat.st_size, entry))
                total += stat.st_size
        for _, size, entry in sorted(entries, key=lambda item: item[0]):
            if total <= limit:
                break
            entry.unlink(missing_ok=True)
            total -= size
