"""Resolve explicitly imported Go package functions inside indexed modules.

Module paths come from go.mod, and package names from source declarations.
External dependencies, dot imports and exported methods need separate models.
No basename or repository-wide function-name fallback is used here.
"""

from collections import defaultdict
from pathlib import Path
import re

from .python_import_targets import External, Found, Unresolved, _resolved_posix


class GoImportTargets:
    def __init__(self, files):
        self.packages = defaultdict(list)
        self.modules = {}
        for fd in files:
            if fd.get("lang") != "go" or fd["path"].endswith("_test.go"):
                continue
            directory = Path(fd["path"]).resolve().parent
            module = self.module(directory)
            if module:
                root, name = module
                relative = directory.relative_to(root).as_posix()
                self.packages[name + ("/" + relative if relative != "." else "")].append(fd)

    def module(self, directory):
        if directory in self.modules:
            return self.modules[directory]
        found = None
        for parent in (directory, *directory.parents):
            manifest = parent / "go.mod"
            if manifest.is_file():
                try:
                    match = re.search(r'^\s*module\s+(?:"([^"]+)"|([^\s]+))', manifest.read_text(), re.MULTILINE)
                except (OSError, UnicodeError):
                    match = None
                if match:
                    found = (parent, match.group(1) or match.group(2))
                break
        self.modules[directory] = found
        return found

    def resolve_call(self, fd, call):
        full = call.get("full_name") or ""
        match = re.fullmatch(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)", full)
        if not match or call.get("go_receiver_bound"):
            return None
        alias, name = match.groups()
        bindings = []
        for imp in fd.get("imports") or ():
            package = self.packages.get(imp.get("source"), [])
            names = {p.get("package_name") for p in package}
            bound = imp.get("alias") or (next(iter(names)) if len(names) == 1 else imp.get("name"))
            if bound == alias:
                bindings.append((imp, package))
        if len(bindings) != 1:
            return None
        _, package = bindings[0]
        if not package:
            return External(name)
        targets = [
            Found(_resolved_posix(p["path"]), fn["name"], "Function", fn.get("line_number"))
            for p in package
            for fn in p.get("functions") or ()
            if fn.get("name") == name and not fn.get("class_context") and not fn.get("context")
        ]
        return targets[0] if len(targets) == 1 else Unresolved(name)
