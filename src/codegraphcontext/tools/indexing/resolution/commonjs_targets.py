"""Resolve calls to names a JavaScript file gets from ``require()``.

The parser records which module and property a callee comes from and what each
file exports (``languages/js_commonjs.py``). This module finds the required file
the way Node does and follows the exports to the function or class, through
re-exports. Only indexed files are considered; anything it cannot follow is left
to the general resolver.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .python_import_targets import _resolved_posix

# Node tries these in order; `.jsx` and `.cjs` are what bundlers add.
_SUFFIXES = (".js", ".jsx", ".cjs")
_MAX_MODULES = 32


class CommonjsTargets:
    def __init__(self, files: List[Dict[str, Any]]):
        self._files = {
            _resolved_posix(f["path"]): f for f in files if f.get("lang") == "javascript" and "error" not in f
        }
        self._modules: Dict[Tuple[Path, str], Optional[str]] = {}

    # -- modules -------------------------------------------------------------------------

    def module(self, importer: str, specifier: str) -> Optional[str]:
        """The indexed file a relative ``require()`` loads."""
        if specifier not in (".", "..") and not specifier.startswith(("./", "../")):
            return None
        key = (Path(importer).parent, specifier)
        if key not in self._modules:
            self._modules[key] = self._find_module(*key)
        return self._modules[key]

    def _find_module(self, folder: Path, specifier: str) -> Optional[str]:
        path = Path(_resolved_posix(str(folder / specifier)))
        # `./`, `.` and `..` name a folder, never a file beside it.
        if not specifier.endswith(("/", ".")):
            found = self._file(path)
            if found:
                return found
        try:
            main = json.loads((path / "package.json").read_text(encoding="utf-8")).get("main")
        except (OSError, ValueError, AttributeError):
            main = None
        if isinstance(main, str) and main:
            entry = Path(_resolved_posix(str(path / main)))
            found = self._file(entry) or self._file(entry / "index")
            if found:
                return found
        return self._file(path / "index")

    def _file(self, path: Path) -> Optional[str]:
        for candidate in (path.as_posix(), *(path.as_posix() + suffix for suffix in _SUFFIXES)):
            if candidate in self._files:
                return candidate
        return None

    # -- exports -------------------------------------------------------------------------

    def _exported(self, path: str, members: Tuple[str, ...], seen: frozenset):
        """``(file, definition)`` of what ``require(path).a.b`` is."""
        if (path, members) in seen or len(seen) >= _MAX_MODULES:
            return None
        return self._follow(
            path, self._files[path].get("commonjs_exports"), members, seen | {(path, members)})

    def _follow(self, path: str, value, members: Tuple[str, ...], seen: frozenset):
        if not value:
            return None
        if "require" in value:
            specifier, inner = value["require"]
            module = self.module(path, specifier)
            return self._exported(module, (*inner, *members), seen) if module else None
        definition = value.get("definition")
        if not members:
            return (path, definition) if definition else None
        own = value.get("members", {})
        if members[0] in own:
            return self._follow(path, own[members[0]], members[1:], seen)
        for spread in reversed(value.get("spreads", ())):
            found = self._follow(path, spread, members, seen)
            if found:
                return found
        if definition and definition[0] == "Class" and len(members) == 1:
            return self._static_method(path, definition, members[0])
        return None

    def _static_method(self, path: str, owner, name: str):
        found = [
            f for f in self._files[path].get("functions", [])
            if f["name"] == name and f.get("type") == "static"
            and f.get("class_context") == owner[1] and f.get("class_context_line") == owner[2]
        ]
        return (path, ("Function", name, found[0]["line_number"])) if len(found) == 1 else None

    # -- results -------------------------------------------------------------------------

    def edge(self, file_data: Dict[str, Any], call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The CALLS row of a call whose callee was required, or None if it can't be followed."""
        path = _resolved_posix(file_data["path"])
        specifier, members = call["require_target"]
        module = self.module(path, specifier)
        found = self._exported(module, tuple(members), frozenset()) if module else None
        if found is None:
            return None
        target_path, (label, name, line) = found
        caller_name, _, caller_line = call.get("context") or (None, None, None)
        row = {"type": "file", "caller_name": Path(path).name, "caller_file_path": path, "caller_line_number": 0}
        if any(f["name"] == caller_name and f["line_number"] == caller_line for f in file_data.get("functions", [])):
            row.update(type="function", caller_name=caller_name, caller_line_number=caller_line)
        return {
            **row,
            "called_name": name, "called_file_path": target_path, "called_line_number": line,
            "target_label": label, "line_number": call["line_number"], "args": call.get("args", []),
            "full_call_name": call.get("full_name", name),
            "confidence": 0.95, "confidence_label": "EXTRACTED", "resolution_tier": 3,
        }
