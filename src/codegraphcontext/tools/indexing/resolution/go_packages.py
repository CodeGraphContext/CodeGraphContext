"""Go package import paths, read from the nearest go.mod, and method receivers."""

import os
import re
from pathlib import Path
from typing import Any, Dict, NamedTuple, Optional, Tuple

_MODULE = re.compile(r"^\s*module\s+[\"`]?([^\s\"`]+)", re.MULTILINE)
_PATH = r"""(?:"([^"\n]+)"|`([^`\n]+)`|([^\s"`]+))"""
# `replace path [version] => ../directory`, alone or in a `replace (...)` block; `=>` stands nowhere else
_REPLACE = re.compile(rf"^[ \t]*(?:replace[ \t]+)?{_PATH}(?:[ \t]+(v\S+))?[ \t]*=>[ \t]*{_PATH}", re.MULTILINE)
_REQUIRE = re.compile(rf"^[ \t]*(?:require[ \t]+)?{_PATH}[ \t]+(v\S+)[ \t]*$", re.MULTILINE)
_EXCLUDE = re.compile(r"^[ \t]*exclude\b[ \t]*(?:\([^)]*\)|.*)", re.MULTILINE)
_COMMENT = re.compile(r"(?:^|(?<=\s))//.*", re.MULTILINE)
_LOCAL = re.compile(r"\.{1,2}(?:/|$)|/")


def receiver_type(fn: Dict[str, Any]) -> Optional[str]:
    """The bare type name a Go method is declared on (`*Box[T]` -> `Box`), None for a function."""
    receiver = fn.get("receiver_type")
    if not isinstance(receiver, str):
        return None
    return receiver.lstrip("*").split("[", 1)[0].strip() or None


class _Module(NamedTuple):
    root: Path
    path: str
    replaced: Dict[str, Path]  # module path -> the local directory that replaces it


def _local_replacements(directory: Path, manifest: str) -> Dict[str, Path]:
    """The modules a go.mod replaces by a local directory; one replaced at a version only if it requires that one."""
    manifest = _COMMENT.sub("", manifest)
    required = {next(filter(None, m.groups()[:3])): m.group(4) for m in _REQUIRE.finditer(_EXCLUDE.sub("", manifest))}
    replaced, at_version = {}, set()
    for match in _REPLACE.finditer(manifest):
        path, version = next(filter(None, match.groups()[:3])), match.group(4)
        target = next(filter(None, match.groups()[4:]))
        if (version and required.get(path, version) != version) or (not version and path in at_version):
            continue
        replaced.pop(path, None)  # a directive with the version goes before the one without
        if version:
            at_version.add(path)
        if _LOCAL.match(target):
            try:
                replaced[path] = (directory / target).resolve()
            except (OSError, RuntimeError, ValueError):  # a NUL in a damaged file, a loop of symbolic links
                continue
    return replaced


class GoPackages:
    def __init__(self):
        self._modules: Dict[Path, Optional[_Module]] = {}
        self._located: Dict[Tuple[Path, str], Optional[Path]] = {}

    def _module(self, directory: Path) -> Optional[_Module]:
        """The module *directory* belongs to."""
        if directory not in self._modules:
            found = None
            manifest = directory / "go.mod"
            if manifest.is_file():
                try:
                    text = manifest.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    text = ""
                match = _MODULE.search(text)
                if match:
                    found = _Module(directory, match.group(1), _local_replacements(directory, text))
            elif directory.parent != directory:
                found = self._module(directory.parent)
            self._modules[directory] = found
        return self._modules[directory]

    def root(self, directory: Path) -> Optional[Path]:
        """The directory of the module *directory* belongs to."""
        module = self._module(directory)
        return module and module.root

    def import_path(self, directory: Path) -> Optional[str]:
        """The path other Go packages import *directory* by, or None outside a module."""
        module = self._module(directory)
        if not module:
            return None
        relative = directory.relative_to(module.root).as_posix()
        return module.path if relative == "." else f"{module.path}/{relative}"

    def tinygo_root(self, directory: Path) -> Optional[Path]:
        """The root of the TinyGo compiler module, when it contains *directory*."""
        module = self._module(directory)
        return module.root if module and module.path == "github.com/tinygo-org/tinygo" else None

    def locate(self, importer: Path, import_path: str) -> Optional[Path]:
        """The directory of *import_path* as the go.mod above the *importer* directory tells it, if it does.

        It does for the packages of its own module and of a module a `replace` puts in a local directory.
        The latter may name itself otherwise, so its own go.mod is not enough to find it.
        """
        key = (importer, import_path)
        if key not in self._located:
            self._located[key] = self._locate(self._module(importer), import_path)
        return self._located[key]

    @staticmethod
    def _locate(module: Optional[_Module], import_path: str) -> Optional[Path]:
        parent = import_path if module else ""
        while parent:
            rest = import_path[len(parent) :].lstrip("/")
            if parent in module.replaced:
                return module.replaced[parent] / rest
            if parent == module.path and os.path.isdir(module.root / rest):
                return module.root / rest
            parent = parent.rpartition("/")[0]
        return None

    def facts(self, directory: Path) -> str:
        """What the go.mod in *directory* tells about import paths, to compare two states of it."""
        return repr(self._module(directory))
