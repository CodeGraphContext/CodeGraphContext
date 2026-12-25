# src/codegraphcontext/tools/indexing/resolution/cgo.py
"""What a call between Go and C reaches: `C.name(...)` a C function, a call in C a Go function with `//export name`.

cgo compiles the code above `import "C"` together with the C and C++ files of the directory, so a
name is looked up in what the compiler would see: that code and the files it includes, the other
files of the package, and a C function elsewhere in the index whose header is included. Of several
definitions of a name the one a build of the caller's platform compiles is taken.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Collection, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from ...languages.go_type_facts import build_constraint
from ...languages.packed import unpack
from .c_conditions import CompiledLines, without_comments
from .go_build import GoBuild
from .python_import_targets import _resolved_posix

Target = Tuple[str, str, int]  # (path, name, line)
C_FAMILY = frozenset({"c", "cpp"})
_HEADERS = (".h", ".hh", ".hpp", ".hxx", ".inl", ".inc")
_FLAGS = re.compile(r"#\s*cgo\s+([^:]*?)\s*\b(CFLAGS|CPPFLAGS|CXXFLAGS)\s*:(.*)")
_FLAG = re.compile(r"-([ID])\s*(\w+=\"[^\"]*\"|\S+)")
_CPP = (".cc", ".cpp", ".cxx")
_MACRO = re.compile(r"^[ \t]*#[ \t]*define[ \t]+\w+(?:\(([^)\n]*)\))?((?:\\\n|[^\n])*)", re.MULTILINE)
_STRING = re.compile(r'"(?:\\.|[^"\\\n])*"' + r"|'(?:\\.|[^'\\\n])+'")
_ATTRIBUTE = re.compile(r"\b__attribute__\s*\(\(.*?\)\)|\b__declspec\s*\([^()]*\)|\[\[.*?\]\]")
_TYPE = r"\b(?:extern|static|const|struct|void|char|short|int|long|signed|unsigned|float|double)\b"
# before a name that is not called: `x->f(`, `x##f(`, `ns::f(`, and the declarations `T f(`, `extern T *f(`
_BEFORE_A_CALL = "return|else|do|throw|co_await|co_return|co_yield"
_NOT_CALLED = re.compile(rf"(?:->|\.|##|>\s*::|\b(?!(?:{_BEFORE_A_CALL})\b)[A-Za-z_]\w*(?:\s*::)?|{_TYPE}[^()=]*\*)$")
_DECLARED = re.compile(r"\s*(?!return\b)(\w+)\s*\*+")  # the statement `T *f(`
_OF_TYPES = re.compile(rf"\(\s*{_TYPE}(?!\s*[({{])")  # the parameters of a declaration, `f(int)`


def _c_code(go_code: str, comments: Iterable[Iterable[int]]) -> str:
    """The *comments*, (first line, last line), of a Go file without their marks, at the lines they have in it."""
    lines = go_code.split("\n")
    code = [""] * len(lines)
    for first, last in comments:
        comment = "\n".join(lines[first : last + 1]).strip()
        code[first : last + 1] = comment[2:].removesuffix("*/" if comment.startswith("/*") else "").split("\n")
    return "\n".join(code)


class Cgo:
    def __init__(self, all_file_data: Iterable[Dict[str, Any]]):
        self.defined: Dict[str, List[Target]] = defaultdict(list)
        self.exports: Dict[str, List[Target]] = defaultdict(list)
        self.parameters: Dict[Target, List[str]] = {}
        self.includes: Dict[str, List[str]] = {}
        # package directory -> [(path, condition, CFLAGS or the like, "I" or "D", value)] of its #cgo lines
        self.flags: Dict[str, List[Tuple[str, str, str, str, str]]] = defaultdict(list)
        self.comments: Dict[str, List[List[int]]] = {}
        self.compiled: Dict[str, List[str]] = defaultdict(list)
        self._visible: Dict[Tuple[str, str], FrozenSet[str]] = {}
        self._packages: Dict[str, FrozenSet[str]] = {}
        self._texts: Dict[str, str] = {}
        self._builds: Dict[str, GoBuild] = {}
        self._lines: Dict[Tuple[str, str, FrozenSet[str]], CompiledLines] = {}
        directories = set()
        # name -> [(path, parameter types)] in `extern "C"`, and those of C++ functions defined outside of it
        self.in_c: Dict[str, List[Tuple[str, tuple]]] = defaultdict(list)
        self.types: Dict[Target, tuple] = {}
        self.with_references: Set[Target] = set()
        for data in all_file_data:
            path, facts = _resolved_posix(data["path"]), data.get("cgo")
            directory = posixpath.dirname(path)
            if data.get("lang") in C_FAMILY:
                self.includes[path] = [str(imp.get("name") or "").strip('<>"') for imp in data.get("imports") or ()]
                hidden = set()
                declared = unpack(data["cpp_types"]["declared"])["functions"] if data.get("cpp_types") else ()
                for names, _, _, types, _, line, _, linkage, _ in declared:
                    if linkage == "C":
                        self.in_c[names[-1]].append((path, types))
                    elif len(names) > 1 or linkage == "anonymous":  # of a class or a namespace: C cannot call it
                        hidden.add(line)
                    else:
                        self.types[(path, names[-1], line)] = types
                functions = [fn for fn in data.get("functions") or () if fn["line_number"] not in hidden]
            elif facts:
                directories.add(directory)
                self.includes[path], self.comments[path] = facts["includes"], facts["comments"]
                functions = [fn for fn in data["functions"] if fn.get("lang") == "c"]
                for name, (go_name, line) in facts["exports"].items():
                    self.exports[name].append((path, go_name, line))
                for condition, variable, flags in _FLAGS.findall("\n".join(facts["directives"])):
                    for kind, value in _FLAG.findall(flags.replace("${SRCDIR}", directory)):
                        self.flags[directory].append((path, condition, variable, kind, value))
            else:
                continue
            if not path.endswith(_HEADERS):
                self.compiled[directory].append(path)
            for fn in functions:
                target = (path, fn["name"], fn["line_number"])
                self.defined[fn["name"]].append(target)
                # with "" for a parameter without a name
                self.parameters[target] = [arg["name"] for arg in fn.get("detailed_args") or ()] or fn.get("args") or []
                if target in self.types and any("&" in str(arg) for arg in fn.get("args") or ()):
                    self.with_references.add(target)
        # C file -> the directories of the packages it is compiled for
        self.packages_of: Dict[str, List[str]] = defaultdict(list)
        for directory in sorted(directories):
            for path in self._package(directory):
                self.packages_of[path].append(directory)

    def target(self, path: str, name: str) -> Optional[Tuple[Target, int]]:
        """(function, resolution tier) of `C.name` in the Go file *path*, or of a call of *name* in its C code."""
        return self._target(path, posixpath.dirname(path), name)

    def targets_from_c(self, path: str, name: str) -> Optional[Tuple[List[Target], int]]:
        """The same for a call of *name* in a C file, where that is a matter of a cgo package.

        Each of several packages the file is compiled for may have a function with this name: all those that Go
        exports are told, and one of those in C. Next to an exported one, that has to be in the code of a package.
        """
        packages, exports = self.packages_of.get(path, ()), self.exports.get(name, ())
        found = [(*found, d) for d in packages if (found := self._target(path, d, name))]
        if found:
            exported = [target for target, _, _ in found if target in exports]
            in_c = [
                target
                for target, _, d in found
                if target not in exports
                and (not exported or target[0] in self._package(d) or target[0] in self._visible_from(path, d))
            ]
            return list(dict.fromkeys(in_c[:1] + exported)), found[0][1]
        if name not in self.defined and len({posixpath.dirname(target[0]) for target in exports}) == 1:
            return [self._best(list(exports), path, posixpath.dirname(exports[0][0]))], 5
        return None

    def _target(self, path: str, directory: str, name: str) -> Optional[Tuple[Target, int]]:
        defined, exports = self.defined.get(name, ()), self.exports.get(name, ())
        if not defined and not exports:
            return None
        visible, package = self._visible_from(path, directory), self._package(directory)
        found = [target for target in defined if target[0] in visible]
        found += [t for t in defined if t[0] in package and t[0] not in visible and not self._is_static(t)]
        found += [target for target in exports if target[0] in package]
        declared = {types for file, types in self.in_c.get(name, ()) if file in visible or file in package}
        found = self._of_c(found, declared)
        if found:
            best = self._best(found, path, directory)
            return best, 2 if best[0] == path else 6 if best[0] in visible else 5
        found = self._of_c([target for target in defined if not self._is_static(target)], declared)
        if len({target[0] for target in found}) == 1 and any(self._mentions(file, name) for file in visible):
            return self._best(found, path, (self.packages_of.get(found[0][0]) or [directory])[0]), 5
        return None

    def _of_c(self, found: List[Target], declared: Set[tuple]) -> List[Target]:
        """*found* without the overloads of C++: `extern "C"` declares a function with the types in *declared*."""
        if len(found) > 1:  # C has no references
            found = [target for target in found if target not in self.with_references] or found
        if not declared:
            return found
        sizes = {len(types) for types in declared}

        def likeness(target: Target) -> int:
            types = self.types.get(target)
            # the definition may spell the types in another way
            return 2 if types is None or types in declared else int(len(types) in sizes)

        chosen = []
        for path in dict.fromkeys(target[0] for target in found):
            own = [target for target in found if target[0] == path]
            best = max(map(likeness, own))
            own = [target for target in own if likeness(target) == best]
            if best == 2 or len({self.types[target] for target in own}) == 1:
                chosen += own
        if any(target in self.types and likeness(target) == 2 for target in chosen):
            chosen = [target for target in chosen if likeness(target) == 2]
        return chosen

    def calls_in_macros(self, emitted: Optional[Collection[str]] = None) -> List[Dict[str, Any]]:
        """A CALLS edge from the file for each macro of a cgo package whose code calls a Go function."""
        edges = []
        for path in sorted(self.packages_of) if self.exports else ():
            if emitted is not None and path not in emitted:
                continue
            text = self._text(path)
            for macro in _MACRO.finditer(text):
                parameters = {name.strip() for name in (macro[1] or "").split(",")}
                code = macro[2].replace("\\\n", " \n")
                for unread in (_STRING, _ATTRIBUTE):
                    code = unread.sub(lambda text: " " * len(text[0]), code)
                for call in re.finditer(r"\b(\w+)\s*(?=\()", code):
                    if call[1] not in self.exports or call[1] in parameters:
                        continue
                    # the statement up to the call; no further back, as this is read again for each call of a long macro
                    statement = re.split(r"[;{}]", code[max(call.start() - 400, 0) : call.start()])[-1]
                    before = statement.rstrip()
                    pointer = _DECLARED.fullmatch(before)
                    if _NOT_CALLED.search(before) or _OF_TYPES.match(code, call.end()):
                        continue
                    if pointer and pointer[1] not in parameters | set(re.findall(r"\w+", code[: call.start() - len(statement)])):
                        continue  # a type, not a variable the macro has named before
                    if path.endswith(".go"):
                        found = self.target(path, call[1])
                        targets, tier = ([found[0]], found[1]) if found else ([], 0)
                    else:
                        targets, tier = self.targets_from_c(path, call[1]) or ([], 0)
                    edges += [
                        {
                            "type": "file",
                            "caller_file_path": path,
                            "called_name": name,
                            "called_file_path": called_path,
                            "called_line_number": line,
                            "called_context": None,
                            "line_number": text.count("\n", 0, macro.start(2) + call.start()) + 1,
                            "args": [],
                            "full_call_name": call[1],
                            "resolution_tier": tier,
                        }
                        for called_path, name, line in targets
                        if (called_path, name, line) in self.exports[call[1]]
                    ]
        return edges

    # --- files ---------------------------------------------------------------

    def _include(self, directory: str, includer: str, name: str) -> Optional[str]:
        """The indexed file that `#include "name"` in *includer* is, compiled for the package in *directory*."""
        folders = [posixpath.dirname(includer), directory]
        folders += [value for *_, kind, value in self.flags.get(directory, ()) if kind == "I"]
        for folder in folders:
            file = posixpath.normpath(posixpath.join(directory, folder, name))
            if file in self.includes:
                return file
        return None

    def _visible_from(self, path: str, directory: str) -> FrozenSet[str]:
        """*path* and the indexed files it includes, under any condition."""
        key = (path, directory)
        if key not in self._visible:
            seen, queue = {path}, [path]
            while queue:
                current = queue.pop()
                for name in self.includes.get(current, ()):
                    file = self._include(directory, current, name)
                    if file and file not in seen:
                        seen.add(file)
                        queue.append(file)
            self._visible[key] = frozenset(seen)
        return self._visible[key]

    def _package(self, directory: str) -> FrozenSet[str]:
        """The files compiled for the package in *directory*, those they include among them."""
        if directory not in self._packages:
            files = (self._visible_from(path, directory) for path in self.compiled.get(directory, ()))
            self._packages[directory] = frozenset().union(*files)
        return self._packages[directory]

    def _text(self, path: str) -> str:
        if path not in self._texts:
            try:
                text = Path(path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""
            self._builds[path] = GoBuild(str(Path(path).with_suffix(".go")), build_constraint(text[:8192]))
            self._texts[path] = without_comments(_c_code(text, self.comments.get(path, ())) if path.endswith(".go") else text)
        return self._texts[path]

    def _mentions(self, path: str, name: str) -> bool:
        """Whether the C code of *path* declares or calls *name*."""
        return re.search(rf"\b{re.escape(name)}\s*\(", self._text(path)) is not None

    def _is_static(self, target: Target) -> bool:
        path, name, line = target
        above = " ".join(self._text(path).split("\n")[max(line - 4, 0) : line])  # the result may stand on lines of its own
        return re.search(rf"\bstatic\b[^;{{}}]*\b{re.escape(name)}\s*\(", above) is not None

    # --- twins ---------------------------------------------------------------

    def compiled_one(self, caller: str, targets: List[Target]) -> Optional[Target]:
        """The one of *targets* compiled with the C file *caller*, None if that is in no cgo package."""
        packages = self.packages_of.get(caller, [])
        for directory in packages:
            near = self._package(directory) | self._visible_from(caller, directory)
            if any(target[0] in near for target in targets):
                return self._best(targets, caller, directory)
        # of another package: the one a build of that has
        homes = {self.packages_of.get(target[0], packages)[0] for target in targets} if packages else ()
        return self._best(targets, caller, homes.pop()) if len(homes) == 1 else None

    def _best(self, targets: List[Target], caller: str, directory: str) -> Target:
        """The one of several definitions that a build with *caller* compiles."""
        if len(targets) == 1:
            return targets[0]
        build = self._build(caller)
        starts = [s for s in self.compiled.get(directory, ()) if self._build(s).included(build.tags)]
        # a header is compiled as a part of the files that include it
        own = [caller] if caller in starts else [s for s in starts if caller in self._visible_from(s, directory)]

        def is_compiled(target: Target, files: List[str]) -> bool:
            path, _, line = target
            return any(
                (path, line) in self._compiled_lines(start, directory, build.tags)
                for start in files
                if path in self._visible_from(start, directory)
            )

        def rank(target: Target) -> tuple:
            path = target[0]
            compiled = 2 if is_compiled(target, own) else int(is_compiled(target, starts))
            return compiled, *self._build(path).preference(build, path == caller)

        return max(targets, key=rank)

    def _compiled_lines(self, start: str, directory: str, tags: FrozenSet[str]) -> CompiledLines:
        key = (start, directory, tags)
        if key not in self._lines:
            defines, other = {}, "CFLAGS" if start.endswith(_CPP) else "CXXFLAGS"
            for path, condition, variable, kind, value in self.flags.get(directory, ()):
                # a space is "or", a comma is "and"
                wanted = condition.split()
                holds = not wanted or any(self._has(tags, terms) for terms in wanted)
                if kind == "D" and variable != other and holds and self._build(path).included(tags):
                    macro, _, replacement = value.partition("=")
                    defines[macro] = replacement or "1"
            self._lines[key] = CompiledLines(
                start, tags, defines, self._text, lambda file, name: self._include(directory, file, name)
            )
        return self._lines[key]

    @staticmethod
    def _has(tags: FrozenSet[str], terms: str) -> bool:
        return all((term.lstrip("!") in tags) != term.startswith("!") for term in terms.split(","))

    def _build(self, path: str) -> GoBuild:
        self._text(path)
        return self._builds[path]
