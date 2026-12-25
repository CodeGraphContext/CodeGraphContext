# src/codegraphcontext/tools/indexing/resolution/go_types.py
"""Which function or method a Go call reaches, from the static types of the program.

`languages/go_type_facts.py` records what each file declares; here a callee such as `s.repo.Find`
is given a type step by step, over all files of the run, the way the Go type checker does it: the
variable, its struct field, promoted through embedded structs, and the method of that type. A type
that cannot be told (it comes from a package that is not indexed, for example) makes no target:
a call has the right edge or none. Calls through an interface are the matter of `go_interfaces.py`.

Types here are tuples like the recorded ones, with the names resolved:

    ("named", _Type, (argument, ...))  ("basic", name)  ("tparam", _File, index)
    ("ptr", T) ("slice", T) ("map", K, V) ("chan", T, direction)
    ("array", T, length)   a number, or ("untold", ...) for one that is not known, equal only if it is the same constant
    ("func", (parameter, ...), (result, ...), is variadic)
    ("struct", recorded type, _File, environment)  ("iface", recorded type, _File, environment)

An environment maps a type parameter, (_File, index), to its argument. None is an unknown type.
An expression may also be a ("package", _Package), a ("type", T), a ("tuple", (T, ...)), an
("untyped", name) constant, a ("builtin", name), a ("function", _Function, environment) or a method of an
interface, ("interface", func type, iface type); the one of `error` has no iface type.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Tuple

from ...languages.go_type_facts import calculated
from ...languages.packed import unpack
from .go_build import GoBuild
from .go_packages import GoPackages
from .go_stdlib import STANDARD_PACKAGES, go_standard_package
from .python_import_targets import _resolved_posix

_BASIC = frozenset(
    "bool byte complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string"
    " uint uint8 uint16 uint32 uint64 uintptr comparable".split()
)
_BUILTINS = frozenset(
    "append cap clear close complex copy delete imag len make max min new panic print println real recover".split()
)
_ANY = ("iface", ("iface", (), ()), None, {})
_ERROR = ("basic", "error")
# Expressions that are what the first one in them makes of itself: nothing if that is unknown.
_CHAINED = frozenset({"sel", "call", "index", "slicing", "star", "recv"})
# Types and values nested deeper than any a person writes, within the depth Python recurses.
_MAX_DEPTH = 60


class _File:
    def __init__(self, path: str, data: Dict[str, Any]):
        self.path = path
        self.directory = path.rpartition("/")[0]
        self.package: Optional["_Package"] = None
        self.facts = data.get("go_types") or {}
        self.declared: Dict[str, Any] = unpack(self.facts["declared"]) if self.facts else {}
        self.is_test = path.endswith("_test.go")
        self.build = GoBuild(path, self.facts.get("build"))
        imports = [(imp.get("alias"), imp["source"]) for imp in data.get("imports") or () if imp.get("source")]
        self.sources = [source for _, source in imports]
        self.imports = [(alias, source) for alias, source in imports if alias not in (".", "_")]
        self.dots = [source for alias, source in imports if alias == "."]
        self.scope: Optional[Dict[str, Optional["_Package"]]] = None


class _Type(NamedTuple):
    name: str
    file: _File
    tparams: tuple
    declared: Optional[tuple]
    is_alias: bool

    __hash__ = object.__hash__
    __eq__ = object.__eq__


class _Function(NamedTuple):
    name: str
    file: _File
    tparams: tuple
    signature: tuple
    line: int
    receiver: Optional[str]
    by_pointer: bool = False  # `func (t *T)`: a T that is not addressable does not have it


class _Package:
    def __init__(self, directory: str, name: str):
        self.directory, self.name = directory, name
        self.standard: Optional[str] = None  # the import path of a package of the standard library
        self.files: List[_File] = []
        self.types: Dict[str, List[_Type]] = defaultdict(list)
        self.functions: Dict[str, List[_Function]] = defaultdict(list)
        self.methods: Dict[Tuple[str, str], List[_Function]] = defaultdict(list)
        self.values: Dict[str, List[Tuple[_File, int]]] = defaultdict(list)
        self.constants: Dict[str, List[Tuple[_File, Any]]] = defaultdict(list)
        self.names: set = set()  # of all but the methods

    def add(self, file: _File) -> None:
        file.package = self
        self.files.append(file)
        declared = file.declared
        for name, (tparams, underlying, is_alias) in declared.get("types", {}).items():
            self.types[name].append(_Type(name, file, tparams, underlying, is_alias))
        for name, (tparams, signature, line) in declared.get("funcs", {}).items():
            self.functions[name].append(_Function(name, file, tparams, signature, line, None))
        for receiver, methods in declared.get("methods", {}).items():
            for name, (tparams, signature, line, by_pointer) in methods.items():
                self.methods[(receiver, name)].append(_Function(name, file, tparams, signature, line, receiver, by_pointer))
        for table in ("types", "funcs", "values"):
            self.names.update(declared.get(table, ()))
        for table in ("values", "constants"):
            for name, value in declared.get(table, {}).items():
                getattr(self, table)[name].append((file, value))

    def settle(self) -> None:
        """Gives the methods declared on `type Impl = impl` to impl, for every twin of Impl that is an alias."""
        for (receiver, name), declared in list(self.methods.items()):
            names, queue = {receiver}, [receiver]
            while queue:
                for type_ in self.types.get(queue.pop(), ()):
                    base = type_.declared if type_.is_alias else None
                    while base and base[0] == "ptr":
                        base = base[1]
                    if base and base[:2] == ("name", None) and base[2] not in names:
                        names.add(base[2])
                        queue.append(base[2])
                        self.methods[(base[2], name)].extend(declared)


# What the constants of a package are made with. One that declares such a name itself means something else by it.
_OF_CONSTANTS = frozenset("iota int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr byte rune".split())
_NO_VERSION = re.compile(r"(?:/v\d+|\.v\d+)$")


def source_of(qualifier: str, file: _File) -> str:
    """The import path of a package that is not indexed, whose name only its path hints at: `go-memdb` for `memdb`."""
    likely = qualifier
    for alias, source in file.imports:
        last = alias or _NO_VERSION.sub("", source).rpartition("/")[2]
        if last == qualifier or not alias and source.rpartition("/")[2] == qualifier:  # k8s.io/api/core/v1
            return source
        if not alias and qualifier in last.replace("-", "").replace("_", ""):
            likely = source
    return likely


def _once(level: List[tuple]) -> List[tuple]:
    """The embedded types of one depth, [(type, whether it is there twice, whether a pointer leads to it)], pointers as
    what they point to."""
    found: List[tuple] = []
    for type_, is_twice, by_pointer in level:
        if type_ is not None and type_[0] == "ptr":
            type_ = type_[1]
        same = next((i for i, (other, *_) in enumerate(found) if other is not None and other == type_), None)
        if same is None:
            found.append((type_, is_twice, by_pointer))
        else:
            found[same] = type_, True, by_pointer
    return found


class GoTypes:
    def __init__(self, all_file_data: List[Dict[str, Any]]):
        # what the functions of a file have inside; nearly always of the file whose calls are resolved
        self.body = lru_cache(maxsize=64)(lambda file: unpack(file.facts["body"]))
        self.modules = GoPackages()
        self.files: Dict[str, _File] = {}
        self.packages: Dict[str, Dict[str, _Package]] = defaultdict(dict)
        for data in sorted((d for d in all_file_data if d.get("lang") == "go"), key=lambda d: str(d["path"])):
            file = _File(_resolved_posix(data["path"]), data)
            self.files[file.path] = file
            packages = self.packages[file.directory]
            name = data.get("package_name") or ""
            packages.setdefault(name, _Package(file.directory, name)).add(file)
        for packages in self.packages.values():
            for package in packages.values():
                package.settle()
        self._standard: Dict[str, Optional[_Package]] = {}
        self._directories: Dict[Tuple[str, str], Optional[str]] = {}
        self._import_paths: Optional[Dict[str, str]] = None
        for file in self.files.values():
            if "machine" in file.sources and self._uses_tinygo_machine(file.directory):
                file.build = GoBuild(file.path, file.facts.get("build"), tinygo=True)
        self._caller = GoBuild("", None)  # of the file whose call is resolved; what is known is so for its tags
        self._variables: Dict[Tuple[_File, int, FrozenSet[str]], Any] = {}
        self._numbers: Dict[Tuple[_File, Any, FrozenSet[str]], Optional[int]] = {}  # of constants
        self._depth = self._type_depth = 0
        self._open: set = set()  # variables whose type is being told, and aliases
        self._cycles = 0
        self._cut: Optional[Tuple[tuple, _File]] = None  # the expression that was nested too deep

    # --- the call ------------------------------------------------------------
    def function(self, path: str, expression: Optional[tuple]) -> Tuple[Optional[_Function], str]:
        """(the function or method *expression* in *path* names, "") or (None, what it is instead)."""
        found = self._told(path, expression)
        if found is None:
            return None, "unknown"
        if found[0] == "function":
            return (found[1], "") if found[1].file.path else (None, "external")
        return None, {"type": "conversion", "builtin": "builtin", "interface": "interface_method"}.get(found[0], "value")

    def parameters(self, path: str) -> Dict[int, Tuple[str, int]]:
        """The variables of the file that are parameters: index -> (name, line of the function)."""
        return self.body(self.files[path])["params"]

    def is_assigned(self, path: str, parameter: int) -> bool:
        """Whether a parameter gets another value anywhere in its function."""
        return parameter in self.body(self.files[path])["assigned"]

    def standard_package(self, path: str, expression: Optional[tuple]) -> Optional[str]:
        """The import path of the standard package that declares the function or method *expression* names."""
        found = self._told(path, expression)
        return found[1].file.package.standard if found and found[0] == "function" else None

    def is_pointer(self, path: str, expression: Optional[tuple]) -> Optional[bool]:
        """Whether *expression* is a pointer, None if its type is not known."""
        type_ = self._default(self._told(path, expression))
        return type_ and type_[0] == "ptr"

    def type_of(self, path: str, expression: Optional[tuple]) -> Optional[_Type]:
        """The type declared in the index that *expression* in *path*, or what it points to, has."""
        type_ = self._default(self._told(path, expression))
        while type_ and type_[0] == "ptr":
            type_ = type_[1]
        return type_[1] if type_ and type_[0] == "named" and type_[1].file.path else None

    def method_of(self, path: str, struct: str, name: str) -> Optional[Tuple[str, int]]:
        """(path, line) of the method *name* of the type *struct* declared in *path*, its own or a promoted one."""
        file = self.files.get(path)
        type_ = next((t for t in file.package.types.get(struct, ()) if t.file is file), None) if file else None
        if type_ is None:
            return None
        self._caller = file.build
        try:
            found = self._selected(("named", type_, ()), name, file)
        except RecursionError:  # types without an end, which no compiler takes
            return None
        return (found[1].file.path, found[1].line) if found and found[0] == "function" and found[1].file.path else None

    def is_method_expression(self, path: str, expression: Optional[tuple]) -> bool:
        """Whether *expression* is `T.Method`, a function that takes the receiver first."""
        operand = self._told(path, expression[1]) if expression and expression[0] == "sel" else None
        return operand is not None and operand[0] == "type"

    def _told(self, path: str, expression: Optional[tuple]):
        """The value of *expression* in the file at *path*, for a build that has this file."""
        file = self.files.get(path)
        if file is None:
            return None
        self._caller = file.build
        # `var a = b.Next()`, `var b = c.Next()` and so on: what is too deep first, then the rest from there
        pending, seen = [(expression, file)], {(path, expression)}
        try:
            while True:
                self._cut = None
                expression, file = pending[-1]
                value = self._value(expression, file)
                if self._cut and (key := (self._cut[1].path, self._cut[0])) not in seen:
                    seen.add(key)
                    pending.append(self._cut)
                    continue
                pending.pop()
                if not pending:
                    return value
                # also when it is None, in a circle of variables, or its value would be asked for again
                self.body(file).setdefault(self._caller.tags, {})[id(expression)] = expression, value
        except RecursionError:  # types without an end, which no compiler takes
            return None

    def closures(self, path: str, expression: Optional[tuple], seen: FrozenSet[tuple] = frozenset()) -> List[Tuple[str, str, int]]:
        """[(path, name, line)] of the functions bound to the variable *expression* names, literals and others."""
        file = self.files.get(path)
        if file is None or expression is None or (path, expression) in seen:
            return []
        seen |= {(path, expression)}
        if expression[0] == "var":
            found = [(file, bound) for bound in self.body(file)["closures"].get(expression[1], ())]
        else:
            package, name = file.package, expression[-1]
            if expression[0] == "sel":
                operand = self._told(path, expression[1])
                package = operand[1] if operand and operand[0] == "package" else None
            elif expression[0] != "id":
                return []
            found = [
                (other, bound)
                for other in (package.files if package else ())
                if other.declared and (not other.is_test or file.is_test)
                for bound in other.declared["package_closures"].get(name, ())
            ]
            if any(other.build.included(file.build.tags) for other, _ in found):
                found = [(other, bound) for other, bound in found if other.build.included(file.build.tags)]
        functions = []
        for other, (value, line) in found:
            if line:
                functions.append((other.path, value, line))
                continue
            function, _ = self.function(other.path, value)
            if function:
                functions.append((function.file.path, function.name, function.line))
            elif value and value[0] in ("var", "id", "sel"):  # another variable
                functions += self.closures(other.path, value, seen)
        return list(dict.fromkeys(functions))

    # --- packages ------------------------------------------------------------
    def directory_of(self, importer: str, source: str) -> Optional[str]:
        """The directory of the package a Go file in *importer* imports as *source*, if it is known."""
        key = (importer, source)
        if key not in self._directories:
            self._directories[key] = self._directory_of(importer, source)
        return self._directories[key]

    def _directory_of(self, importer: str, source: str) -> Optional[str]:
        if source.startswith(("./", "../")):
            return posixpath.normpath(f"{importer}/{source}")
        above = importer
        while above:
            if f"{above}/vendor/{source}" in self.packages:
                return f"{above}/vendor/{source}"
            above = above.rpartition("/")[0]
        located = self.modules.locate(Path(importer), source)
        if located:
            return located.as_posix()
        # The TinyGo compiler module's src tree is an overlay of GOROOT. Keep
        # the short names scoped to that tree so a nearby Go module cannot
        # accidentally import its own src/ tree or the TinyGo standard library.
        importer_path = Path(importer)
        if root := self.modules.tinygo_root(importer_path):
            overlay = root / "src"
            first_segment = source.partition("/")[0]
            if importer_path.is_relative_to(overlay) and first_segment and "." not in first_segment:
                package = overlay / source
                if package.as_posix() in self.packages and self.modules.root(package) == root:
                    return package.as_posix()
        if self._import_paths is None:
            self._import_paths = {}
            for directory in sorted(self.packages, key=lambda d: (len(d), d)):
                import_path = self.modules.import_path(Path(directory))
                if import_path is None:  # GOPATH, or GOROOT before it was a module
                    names = [
                        directory[at.end() + 5 :]
                        for at in re.finditer(r"(?=/src/)", directory)
                        if directory[at.end() + 5 :] not in STANDARD_PACKAGES
                        or f"{directory[: at.end()]}/src/runtime" in self.packages
                    ]
                else:  # the standard library in its own repository is the module `std`
                    names = [import_path, import_path.removeprefix("std/")]
                for name in names:
                    self._import_paths.setdefault(name, directory)
        return self._import_paths.get(source)

    def _uses_tinygo_machine(self, importer: str) -> bool:
        directory = self.directory_of(importer, "machine")
        if directory is None:
            return True  # the TinyGo package is outside the index
        package = Path(directory)
        root = self.modules.tinygo_root(package)
        return bool(root and package == root / "src" / "machine")

    def _imported(self, file: _File, source: str) -> Optional[_Package]:
        directory = self.directory_of(file.directory, source)
        packages = self.packages.get(directory) if directory else None
        if not packages:
            return self._standard_package(source)
        importable = [p for p in packages.values() if not all(f.is_test for f in p.files) or directory == file.directory]
        if directory == file.directory:  # `package x_test` imports `package x`
            importable = [p for p in importable if p is not file.package]
        if len(importable) < 2:
            return importable[0] if importable else None

        # beside the package there may be generators with `//go:build ignore`
        def built(package: _Package) -> int:
            return sum(f.build.included(file.build.tags) for f in package.files)

        return max(importable, key=lambda p: (p.name != "main", built(p), len(p.files)))

    def _standard_package(self, source: str) -> Optional[_Package]:
        if source not in self._standard:
            data = go_standard_package(source)
            package = _Package("", data["package_name"]) if data else None
            if package:
                package.add(_File("", data))
                package.standard = source
            self._standard[source] = package
        return self._standard[source]

    def _import_scope(self, file: _File) -> Dict[str, Optional[_Package]]:
        if file.scope is None:
            file.scope = {}
            for alias, source in file.imports:
                # `unsafe` is a part of the compiler, its file only documents it
                package = self._imported(file, source) if source != "unsafe" else None
                last = re.sub(r"/v\d+$", "", source).rpartition("/")[2]
                file.scope[alias or (package.name if package else last)] = package
        return file.scope

    def _declared(self, table: str, name, package: Optional[_Package], file: _File):
        """The declaration of *name* in *package* that *file* sees."""
        candidates = getattr(package, table).get(name) if package else None
        if not candidates:
            return None
        file_of = (lambda c: c[0]) if table in ("values", "constants") else (lambda c: c.file)
        if not (file.is_test and file.directory == package.directory):
            candidates = [c for c in candidates if not file_of(c).is_test]
        if len(candidates) > 1:
            build = self._build_of(file)
            return max(candidates, key=lambda c: file_of(c).build.preference(build, file_of(c) is file))
        return candidates[0] if candidates else None

    def _build_of(self, file: _File) -> GoBuild:
        """The build *file* is seen in: that of the caller, if it has the file."""
        return self._caller if file.build.included(self._caller.tags) else file.build

    def _in_scope(self, table: str, name: str, file: _File):
        """The declaration an unqualified *name* means: of the own package, then of the ones imported with a dot."""
        found = self._declared(table, name, file.package, file)
        if found is None and name[:1].isupper():
            for source in file.dots:
                found = found or self._declared(table, name, self._imported(file, source), file)
        return found

    # --- types ---------------------------------------------------------------
    def _type(self, declared: Optional[tuple], file: _File, env: dict):
        """The type a recorded type means in *file*, its type parameters replaced by *env*."""
        if declared is None or self._type_depth > _MAX_DEPTH:
            return None
        self._type_depth += 1
        try:
            return self._resolved_type(declared, file, env)
        finally:
            self._type_depth -= 1

    def _resolved_type(self, declared: tuple, file: _File, env: dict):
        kind = declared[0]
        if kind == "name":
            return self._named(declared, (), file)
        if kind == "tparam":
            key = (file, declared[1])
            return env[key] if key in env else ("tparam", file, declared[1])
        if kind in ("ptr", "slice"):
            return kind, self._type(declared[1], file, env)
        if kind == "chan":
            return kind, self._type(declared[1], file, env), declared[2]
        if kind == "array":
            return kind, self._type(declared[1], file, env), self._length(declared[2], file)
        if kind == "map":
            return kind, self._type(declared[1], file, env), self._type(declared[2], file, env)
        if kind == "func":
            _, parameters, results, variadic = declared
            return (
                kind,
                tuple(self._type(p, file, env) for p in parameters),
                tuple(self._type(r, file, env) for r in results),
                variadic,
            )
        if kind == "inst":
            arguments = tuple(self._type(argument, file, env) for argument in declared[2])
            return self._named(declared[1], arguments, file) if declared[1] else None
        if kind in ("struct", "iface"):
            return kind, declared, file, env
        return None

    def _length(self, constant: Any, file: _File) -> Any:
        """The length of an array: a number, or ("untold", ...), which tells what is the same constant."""
        length = self._integer(constant, file)
        if length is not None or not constant or constant[0] not in ("id", "sel", "local"):
            return ("untold",) if length is None else length
        if constant[0] == "local":
            return "untold", file, constant[1]
        if constant[0] == "id":
            return "untold", file.package, constant[1]
        return "untold", self._import_scope(file).get(constant[1]) or source_of(constant[1], file), constant[2]

    def _integer(self, constant: Any, file: _File) -> Optional[int]:
        """The value of a recorded constant. Each one is told once: `B = A + A`, `C = B + B` and so on."""
        if constant is None or isinstance(constant, int):
            return constant
        if len(constant) == 3 and constant[0] != "sel":
            left, right = self._integer(constant[1], file), self._integer(constant[2], file)
            return None if left is None or right is None else calculated(constant[0], left, right)
        key = file, constant, self._caller.tags
        if key not in self._numbers:
            self._numbers[key] = None  # `const A = A`
            if constant[0] == "local":
                found = file, file.declared["local_constants"].get(constant[1])
            elif constant[0] == "id":
                found = self._in_scope("constants", constant[1], file)
            else:
                found = self._declared("constants", constant[2], self._import_scope(file).get(constant[1]), file)
            if found and _OF_CONSTANTS.isdisjoint(found[0].package.names):
                self._numbers[key] = self._integer(found[1], found[0])
        return self._numbers[key]

    def _named(self, declared: tuple, arguments: tuple, file: _File):
        found = self._declaration_of_type(declared, file)
        if found is not None:
            return self._instance_of(found, arguments)
        if declared[:2] != ("name", None) or declared[2] not in _BASIC:
            return _ANY if declared == ("name", None, "any") else None
        return "basic", declared[2]

    def _declaration_of_type(self, declared: Optional[tuple], file: _File) -> Optional[_Type]:
        """The type or alias a recorded name means in *file*."""
        if declared is None or declared[0] != "name":
            return None
        _, qualifier, name = declared
        if qualifier:
            return self._declared("types", name, self._import_scope(file).get(qualifier), file)
        return self._in_scope("types", name, file)

    def _instance_of(self, type_: _Type, arguments: tuple):
        if not type_.is_alias:
            return "named", type_, arguments
        if type_ in self._open:  # `type A = map[A]A` is no type
            return None
        self._open.add(type_)
        try:
            return self._type(type_.declared, type_.file, self._environment(type_.file, type_.tparams, arguments))
        finally:
            self._open.discard(type_)

    @staticmethod
    def _environment(file: _File, tparams: tuple, arguments: tuple) -> dict:
        return {(file, index): argument for index, argument in zip(tparams, arguments)}

    def _underlying(self, type_):
        for _ in range(_MAX_DEPTH):
            if type_ is None or type_[0] != "named":
                return type_
            _, named, arguments = type_
            type_ = self._type(named.declared, named.file, self._environment(named.file, named.tparams, arguments))
        return None

    def _constraint(self, type_):
        """The interface that constrains a type parameter."""
        return self._underlying(self._declared_constraint(type_))

    def _declared_constraint(self, type_):
        _, file, index = type_
        declared, env = self.body(file)["tparams"][index][1], {}
        if declared and declared[0] == "of":  # a type parameter of the receiver
            _, name, position = declared
            named = self._declared("types", name, file.package, file)
            if named is None or position >= len(named.tparams):
                return None
            env = {(named.file, own): ("tparam", file, index - position + at) for at, own in enumerate(named.tparams)}
            declared, file = self.body(named.file)["tparams"][named.tparams[position]][1], named.file
        return self._type(declared, file, env)

    def _core(self, type_):
        """The underlying type, for a type parameter the one all types of its constraint share."""
        type_ = self._underlying(type_)
        if type_ is None or type_[0] != "tparam":
            return type_
        constraint = self._constraint(type_)
        if constraint is None or constraint[0] != "iface":
            return constraint
        _, (_, _, elements), file, env = constraint
        for terms in elements:
            shared = [self._underlying(self._type(term[1] if term[0] == "tilde" else term, file, env)) for term in terms if term]
            if shared and all(s is not None and s[0] == shared[0][0] for s in shared) and shared[0][0] != "iface":
                return shared[0]
        return None

    # --- fields and methods --------------------------------------------------
    def _member(self, type_, name: str, file: _File):
        """The field or method *name* of a value of *type_*. A field gives its type."""
        found = self._selected(type_, name, file)
        if found is None and type_ is not None and type_[0] == "named":
            pointer = self._underlying(type_)
            if pointer is not None and pointer[0] == "ptr":  # `type P *T`: a P has the fields of T
                found = self._selected(pointer, name, file)
                return found if found and found[0] == "value" else None
        return found

    def _selected(self, type_, name: str, file: _File, package: Optional[_Package] = None):
        """The member of the type, else the one promoted from the shallowest embedded field that has it; two
        at one depth are ambiguous, also those of one type that is embedded in two ways, and nothing is promoted past
        a type that is not known, which may have it.
        A name that is not exported is that of *package*, the one of *file* if not told: others may have the like.
        With a method comes whether a pointer leads to its receiver: `struct{ *T }` has what is declared on *T."""
        level, seen, other_build = [(type_, False, False)], set(), None
        package = package or file.package

        def visible(declared_in: _File) -> bool:
            return name[:1].isupper() or declared_in.package is package

        while level:
            found, below, unknown, here = [], [], False, set()
            for current, is_twice, by_pointer in _once(level):
                if current is None:
                    unknown = True
                    continue
                before = len(found)
                if current[0] == "named":
                    named, arguments = current[1], current[2]
                    if named in seen:  # less deep
                        continue
                    here.add(named)
                    method = self._declared("methods", (named.name, name), named.file.package, file)
                    if method and visible(named.file):
                        is_own = self._is_of(method, named)
                        method = "function", method, self._environment(method.file, method.tparams, arguments), by_pointer
                        if is_own and method[1].file.build.included(self._build_of(file).tags):
                            found.extend([method] * (1 + is_twice))
                            continue
                        # a twin of the type for another platform declares it, this one may have it promoted
                        other_build = other_build or method
                    current = self._underlying(current)
                elif current[0] == "tparam":
                    current = self._constraint(current)
                if current is None:
                    unknown = True
                elif current[0] == "struct":
                    _, (_, fields, _), declared_in, env = current
                    for field, declared, embedded in fields:
                        if field == name and visible(declared_in):
                            found.append(("value", self._type(declared, declared_in, env)))
                        elif embedded:
                            inner = self._type(declared, declared_in, env)
                            below.append((inner, is_twice, by_pointer or bool(inner) and inner[0] == "ptr"))
                elif current[0] == "iface":
                    signature, is_whole = self._interface_method(current, name, set(), visible)
                    if signature:
                        found.append(("interface", signature, current))
                    unknown = unknown or not is_whole
                elif current == _ERROR and name == "Error":
                    found.append(("interface", ("func", (), (("basic", "string"),), False)))
                if is_twice:
                    found.extend(found[before:])
            if found:
                return found[0] if len(found) == 1 else None
            seen |= here
            if unknown and name[:1].isupper():  # what is not exported is not of another package
                return None
            level = below
        return other_build

    def _is_of(self, method: _Function, named: _Type) -> bool:
        """Whether *method* is declared for this one of the types with its name, twins for other builds."""
        twins = named.file.package.types[named.name]
        return len(twins) < 2 or self._declared("types", named.name, named.file.package, method.file) is named

    def _interface_method(self, interface, name: str, seen: set, visible=lambda file: True) -> Tuple[Optional[tuple], bool]:
        """(the signature of the method *name*, whether all interfaces embedded in *interface* are known)."""
        _, recorded, file, env = interface
        _, methods, elements = recorded
        if id(recorded) in seen:
            return None, True
        seen.add(id(recorded))
        for method, signature in methods:
            if method == name and visible(file):
                return self._type(signature, file, env), True
        is_whole = True
        for terms in elements:
            if len(terms) == 1 and terms[0] and terms[0][0] != "tilde":
                embedded = self._underlying(self._type(terms[0], file, env))
                if embedded == _ERROR and name == "Error":
                    return ("func", (), (("basic", "string"),), False), True
                if embedded is None:
                    is_whole = False
                elif embedded[0] == "iface":
                    found, whole = self._interface_method(embedded, name, seen, visible)
                    if found:
                        return found, True
                    is_whole = is_whole and whole
        return None, is_whole

    # --- expressions ---------------------------------------------------------
    def _value(self, expression: Optional[tuple], file: _File):
        if expression is None:
            return None
        # equal expressions of a file are one object, see _Walker._same; the entry keeps it alive
        known = self.body(file).setdefault(self._caller.tags, {})
        if id(expression) in known:
            return known[id(expression)][1]
        if self._cut or self._depth > _MAX_DEPTH:  # what is told after a cut is told again
            self._cycles += 1
            self._cut = self._cut or (expression, file)
            return None
        # `a.B().C()...` nests deeper than Python recurses: from the inside out
        chain = [expression]
        while chain[-1][0] in _CHAINED and (inner := chain[-1][1]) is not None and id(inner) not in known:
            chain.append(inner)
        self._depth += 1
        try:
            while chain:
                expression, cycles = chain.pop(), self._cycles
                value = getattr(self, f"_value_of_{expression[0]}")(expression, file)
                if cycles == self._cycles or value is not None and not self._cut:
                    known[id(expression)] = expression, value
                else:
                    return None  # and so is all that is made of it
        finally:
            self._depth -= 1
        return value

    def _typed(self, expression: Optional[tuple], file: _File):
        """The type of the one value of *expression*, a constant's default type; None if it is not a value."""
        return self._default(self._value(expression, file))

    def _default(self, value):
        if value is None or value[0] in ("package", "type", "tuple", "builtin"):
            return None
        if value[0] == "untyped":
            return "basic", value[1]
        if value[0] == "function":
            return self._type(value[1].signature, value[1].file, value[2])
        return value[1] if value[0] == "interface" else value

    def _value_of_var(self, expression, file):
        return self._variable(file, expression[1])

    def _variable(self, file: _File, index: int):
        key, how = (file, index, self._caller.tags), self.body(file)["vars"][index]
        if key in self._variables or how is None:
            return self._variables.get(key)
        if key in self._open:
            # unknown only on this way round: what depends on it here is not remembered
            self._cycles += 1
            return None
        cycles = self._cycles
        self._open.add(key)
        try:
            if how[0] == "type":
                value = self._type(how[1], file, {})
            else:
                value = self._assigned(how, file) if how[0] == "expr" else self._ranged(how, file)
        finally:
            self._open.discard(key)
        if cycles == self._cycles or not self._cut and (value is not None or not self._open):
            self._variables[key] = value
        return value

    def _assigned(self, how, file):
        _, expression, position, count = how
        if count == 1:
            return self._typed(expression, file)
        value = self._value(expression, file)
        if value is not None and value[0] == "tuple":
            return value[1][position] if position < len(value[1]) else None
        # `v, ok := m[k]`, `x.(T)` or `<-c`
        return self._default(value) if position == 0 else ("basic", "bool")

    def _ranged(self, how, file):
        _, expression, position = how
        ranged = self._typed(expression, file)
        type_ = self._core(ranged)
        if type_ is None:
            return None
        if type_[0] == "ptr":
            type_ = self._core(type_[1])
        kind = type_[0] if type_ else None
        if kind in ("slice", "array"):
            return ("basic", "int") if position == 0 else type_[1]
        if kind == "map":
            return type_[1 + position]
        if kind == "chan":
            return type_[1]
        if kind == "func":  # range over a function: the parameters of its yield
            yields = self._core(type_[1][0]) if type_[1] else None
            return yields[1][position] if yields and yields[0] == "func" and position < len(yields[1]) else None
        if type_ == ("basic", "string"):
            return ("basic", "rune") if position else ("basic", "int")
        if kind == "basic":  # `for i := range n`
            return ranged
        return None

    def _value_of_id(self, expression, file):
        name = expression[1]
        package = self._import_scope(file)
        if name in package:
            return "package", package[name]
        found, value = self._declaration(lambda table: self._in_scope(table, name, file), file)
        return value if found else self._predeclared(name)

    def _declaration(self, declared, file: _File) -> tuple:
        """(whether a name is declared, what it is). For another platform it may be a function where it is a variable here."""
        function, value, type_ = (declared(table) for table in ("functions", "values", "types"))
        files = {id(function): function.file} if function else {}
        files.update({id(value): value[0]} if value else {})
        files.update({id(type_): type_.file} if type_ else {})
        found = [one for one in (function, value, type_) if one]
        if not found:
            return False, None
        build, chosen = self._build_of(file), found[0]
        if len(found) > 1:
            chosen = max(found, key=lambda one: files[id(one)].build.preference(build, files[id(one)] is file))
        if chosen is function:
            return True, ("function", function, {})
        return True, self._variable(*value) if chosen is value else ("type", self._instance_of(type_, ()))

    @staticmethod
    def _predeclared(name: str):
        if name in _BUILTINS:
            return "builtin", name
        if name in _BASIC:
            return "type", ("basic", name)
        return ("type", _ANY) if name == "any" else None

    def _value_of_sel(self, expression, file):
        _, operand, name = expression
        value = self._value(operand, file)
        if value is None:
            return None
        if value[0] == "package":
            package = value[1]
            return self._declaration(lambda table: self._declared(table, name, package, file), file)[1] if package else None
        is_type = value[0] == "type"
        found = self._member(value[1] if is_type else self._default(value), name, file)
        if found is None or found[0] != "value":
            # `T.Method` is a function whose first parameter is the receiver
            return found
        return None if is_type else found[1]

    def _value_of_type(self, expression, file):
        return "type", self._type(expression[1], file, {})

    def _value_of_conv(self, expression, file):
        return self._type(expression[1], file, {})

    def _value_of_lit(self, expression, _file):
        return "untyped", expression[1]

    def _value_of_addr(self, expression, file):
        return "ptr", self._typed(expression[1], file)

    def _value_of_star(self, expression, file):
        value = self._value(expression[1], file)
        if value is not None and value[0] == "type":
            return "type", ("ptr", value[1])
        type_ = self._core(self._default(value))
        return type_[1] if type_ and type_[0] == "ptr" else None

    def _value_of_recv(self, expression, file):
        type_ = self._core(self._typed(expression[1], file))
        return type_[1] if type_ and type_[0] == "chan" else None

    def _value_of_slicing(self, expression, file):
        type_ = self._typed(expression[1], file)
        core = self._core(type_)
        if core and core[0] == "ptr":
            core = self._core(core[1])
        return ("slice", core[1]) if core and core[0] == "array" else type_

    def _value_of_bin(self, expression, file):
        value = None
        for operand in expression[1]:
            value = self._value(operand, file) or value
            if value is not None and value[0] != "untyped":
                break
        return value

    def _value_of_index(self, expression, file):
        _, operand, indexes = expression
        value = self._value(operand, file)
        if value is None:
            return None
        if value[0] == "function":
            function, env = value[1:3]
            arguments = tuple(self._type_argument(index, file) for index in indexes)
            told = tuple(index for index in function.tparams if (function.file, index) not in env)  # not by the receiver
            return "function", function, {**env, **self._environment(function.file, told, arguments)}
        if value[0] == "type":
            type_ = value[1]
            if type_ is None or type_[0] != "named":
                return None
            return "type", self._instance_of(type_[1], tuple(self._type_argument(index, file) for index in indexes))
        type_ = self._core(self._default(value))
        if type_ and type_[0] == "ptr":
            type_ = self._core(type_[1])
        if type_ is None:
            return None
        if type_[0] == "map":
            return type_[2]
        if type_[0] in ("slice", "array"):
            return type_[1]
        return ("basic", "byte") if type_ == ("basic", "string") else None

    def _type_argument(self, expression, file):
        value = self._value(expression, file)
        return value[1] if value is not None and value[0] == "type" else None

    def _value_of_call(self, expression, file):
        _, callee, arguments = expression
        value = self._value(callee, file)
        if value is None:
            return None
        if value[0] == "type":
            return value[1]
        if value[0] == "builtin":
            return self._builtin(value[1], arguments, file)
        if value[0] == "function":
            function, env = value[1:3]
            if any((function.file, index) not in env for index in function.tparams):
                env = self._inferred(function, env, arguments, file)
            results = tuple(self._type(r, function.file, env) for r in function.signature[2])
        else:
            type_ = self._core(self._default(value))
            if type_ is None or type_[0] != "func":
                return None
            results = type_[2]
        return results[0] if len(results) == 1 else ("tuple", results)

    def _builtin(self, name: str, arguments: tuple, file):
        first = self._value(arguments[0], file) if arguments else None
        if name in ("new", "make"):
            type_ = first[1] if first is not None and first[0] == "type" else self._default(first)
            return ("ptr", type_) if name == "new" else type_
        if name in ("append", "min", "max"):
            return first
        return ("basic", "int") if name in ("len", "cap", "copy") else None

    # --- type arguments ------------------------------------------------------
    def _inferred(self, function: _Function, env: dict, arguments: tuple, file: _File) -> dict:
        """*env* with the type arguments a call leaves out, told by the types of its arguments."""
        env = dict(env)
        values = [self._value(argument, file) for argument in arguments]
        if len(values) == 1 and values[0] is not None and values[0][0] == "tuple":  # f(g())
            values = list(values[0][1])
        _, parameters, _, variadic = function.signature
        pairs = []
        for position, value in enumerate(values):
            if variadic and position >= len(parameters) - 1:
                last = parameters[-1]
                pairs.append((last[1] if last else None, value))
            elif position < len(parameters):
                pairs.append((parameters[position], value))
        # a constant decides only what no typed argument does
        pairs.sort(key=lambda pair: pair[1] is not None and pair[1][0] == "untyped")
        wanted = {(function.file, index) for index in function.tparams}
        for declared, value in pairs:
            self._unify(declared, self._default(value), function.file, env, wanted)
        for _ in range(2):  # `[S ~[]E, E any]`: S tells E
            for index in function.tparams:
                constraint = self.body(function.file)["tparams"][index][1]
                terms = constraint[2][0] if constraint and constraint[0] == "iface" and len(constraint[2]) == 1 else ()
                if len(terms) != 1 or not terms[0]:
                    continue
                core = terms[0][1] if terms[0][0] == "tilde" else terms[0]
                if (function.file, index) in env:
                    self._unify(core, self._underlying(env[(function.file, index)]), function.file, env, wanted)
                else:
                    env[(function.file, index)] = self._type(core, function.file, env)
        return env

    def _unify(self, declared, type_, file: _File, env: dict, wanted: set) -> None:
        """Binds the *wanted* type parameters in the recorded type *declared* so that it is *type_*."""
        if declared is None or type_ is None:
            return
        kind = declared[0]
        if kind == "tparam":
            if (file, declared[1]) in wanted:
                env.setdefault((file, declared[1]), type_)
            return
        if kind == "inst":
            generic = self._declaration_of_type(declared[1], file)
            if generic is None:
                return
            if generic.is_alias or type_[0] != "named":
                # `Seq[V]` against a func type: the type parameters of Seq first, then the arguments they stand for
                inner: dict = {}
                self._unify(generic.declared, type_, generic.file, inner, {(generic.file, i) for i in generic.tparams})
                for index, argument in zip(generic.tparams, declared[2]):
                    self._unify(argument, inner.get((generic.file, index)), file, env, wanted)
            elif generic is type_[1]:
                for argument, actual in zip(declared[2], type_[2]):
                    self._unify(argument, actual, file, env, wanted)
            return
        if type_[0] == "named" and kind != "name":
            type_ = self._underlying(type_)
        if type_ is None or type_[0] != kind:
            return
        if kind in ("ptr", "slice", "array", "chan"):
            self._unify(declared[1], type_[1], file, env, wanted)
        elif kind == "map":
            self._unify(declared[1], type_[1], file, env, wanted)
            self._unify(declared[2], type_[2], file, env, wanted)
        elif kind == "func":
            for recorded, actual in zip(declared[1] + declared[2], type_[1] + type_[2]):
                self._unify(recorded, actual, file, env, wanted)
