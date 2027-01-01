"""Which indexed file a JavaScript or TypeScript module specifier loads.

Follows relative paths, the ``paths`` and ``baseUrl`` of a tsconfig.json, and the names of
packages that live in the repository. Only indexed files count; anything else is external.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: A .d.ts comes last: the code it describes, when that is indexed too, is what runs.
EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs", ".d.ts")
#: TypeScript spells the extension of the file it will emit.
_EMITTED = {".js": (".ts", ".tsx", ".d.ts"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
_CONFIGS = ("tsconfig.json", "jsconfig.json")
_COMMENTS = re.compile(r'("(?:\\.|[^"\\])*")|/\*.*?\*/|//[^\n]*', re.S)
_TRAILING_COMMAS = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])')


def _read_json(path: Path) -> Dict[str, Any]:
    """The object in *path*, which may have comments and trailing commas as a tsconfig.json does."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        for pattern in (_COMMENTS, _TRAILING_COMMAS):
            text = pattern.sub(lambda match: match[1] or "", text)
        found = json.loads(text)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


class JsModules:
    def __init__(self, paths: Iterable[str], roots: Iterable[str]):
        self._files = frozenset(paths)
        self._roots = frozenset(roots)
        self._found: Dict[Tuple[str, str], Optional[str]] = {}
        self._mappings: Dict[str, List[Tuple[str, List[str]]]] = {}
        self._packages: Optional[Dict[str, str]] = None

    def find(self, importer: str, specifier: str) -> Optional[str]:
        """The indexed file *specifier* loads in *importer*, or None when it is external."""
        key = (os.path.dirname(importer), specifier)
        if key not in self._found:
            self._found[key] = self._find(*key)
        return self._found[key]

    def is_relative(self, specifier: str) -> bool:
        return specifier in (".", "..") or specifier.startswith(("./", "../", "/"))

    def _find(self, folder: str, specifier: str) -> Optional[str]:
        if self.is_relative(specifier):
            return self._at(os.path.normpath(os.path.join(folder, specifier)), specifier.endswith(("/", ".")))
        for pattern, targets in self._mapping(folder):
            prefix, star, suffix = pattern.partition("*")
            if not (specifier.startswith(prefix) and specifier.endswith(suffix) if star else specifier == pattern):
                continue
            middle = specifier[len(prefix):len(specifier) - len(suffix)] if star else ""
            for target in targets:
                found = self._at(os.path.normpath(target.replace("*", middle)))
                if found:
                    return found
        return self._in_package(specifier)

    def _at(self, path: str, is_folder: bool = False) -> Optional[str]:
        """The file at *path* the way Node and TypeScript look: itself, with an extension, or a folder's entry."""
        if not is_folder:
            stem, extension = os.path.splitext(path)
            for candidate in (path, *(stem + emitted for emitted in _EMITTED.get(extension, ())),
                              *(path + known for known in EXTENSIONS)):
                if candidate in self._files:
                    return candidate
        main = self._entry(path)
        return main or next(
            (f"{path}/index{known}" for known in EXTENSIONS if f"{path}/index{known}" in self._files), None)

    def _entry(self, folder: str) -> Optional[str]:
        """The file the ``main`` of a folder's package.json names."""
        main = _read_json(Path(folder, "package.json")).get("main")
        if not isinstance(main, str):
            return None
        entry = os.path.normpath(os.path.join(folder, main))
        return next((candidate for candidate in (
            entry, *(entry + known for known in EXTENSIONS), *(f"{entry}/index{known}" for known in EXTENSIONS)
        ) if candidate in self._files), None)

    # -- tsconfig.json -------------------------------------------------------------------

    def _mapping(self, folder: str) -> List[Tuple[str, List[str]]]:
        """The ``paths`` that apply in *folder*, from the nearest configuration that has any."""
        if folder not in self._mappings:
            self._mappings[folder] = []  # a configuration that extends itself ends here
            found = next(
                (paths for paths in (self._configured(Path(folder, name), 0) for name in _CONFIGS) if paths), None)
            parent = os.path.dirname(folder)
            if found is None and folder not in self._roots and parent != folder:
                found = self._mapping(parent)
            self._mappings[folder] = found or []
        return self._mappings[folder]

    def _configured(self, config: Path, depth: int) -> List[Tuple[str, List[str]]]:
        settings = _read_json(config)
        options = settings.get("compilerOptions")
        options = options if isinstance(options, dict) else {}
        base = options.get("baseUrl")
        folder = os.path.join(config.parent, base if isinstance(base, str) else "")
        paths = options.get("paths")
        found = [
            (pattern, [os.path.join(folder, target) for target in targets if isinstance(target, str)])
            for pattern, targets in paths.items() if isinstance(targets, list)
        ] if isinstance(paths, dict) else []
        if isinstance(base, str):
            found.append(("*", [os.path.join(folder, "*")]))
        extended = settings.get("extends")
        if not found and isinstance(extended, str) and self.is_relative(extended) and depth < 8:
            target = os.path.normpath(os.path.join(config.parent, extended))
            return self._configured(Path(target if target.endswith(".json") else target + ".json"), depth + 1)
        return found

    # -- packages of the repository ------------------------------------------------------

    def _in_package(self, specifier: str) -> Optional[str]:
        if self._packages is None:
            self._packages = {}
            for folder in sorted({parent for path in self._files for parent in self._folders(path)}):
                name = _read_json(Path(folder, "package.json")).get("name")
                if isinstance(name, str):
                    self._packages.setdefault(name, folder)
        parts = specifier.split("/")
        size = 2 if specifier.startswith("@") else 1
        folder = self._packages.get("/".join(parts[:size]))
        if folder is None:
            return None
        inside = "/".join(parts[size:])
        for source in ("", "src", "source", "lib"):
            found = self._at(os.path.normpath(os.path.join(folder, source, inside)), not inside)
            if found:
                return found
        return None

    def _folders(self, path: str) -> Iterable[str]:
        """The folders above *path*, up to the root of its repository."""
        folder = os.path.dirname(path)
        while True:
            yield folder
            parent = os.path.dirname(folder)
            if folder in self._roots or parent == folder:
                return
            folder = parent
