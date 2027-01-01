# src/codegraphcontext/tools/indexing/resolution/csharp_targets.py
"""Which method or type a C# call reaches, from the types the code declares.

The parser records declarations, variables and calls (``languages/csharp_scopes.py``). Here the
receiver and the arguments of a call are typed from those facts, across files, and the method is
chosen the way C# does it: looked up along the receiver's base types, then among the extension
methods, and among its overloads by the number and types of the arguments. Type arguments are
inferred, from lambdas too, so that a chain such as ``RuleFor(x => x.Name).NotNull()`` can be followed.

Nothing is guessed. A type that cannot be worked out is None and fits any parameter. Where that
leaves several overloads, the call is linked to each of them as one that may run.
"""

from __future__ import annotations

import os
import re
from collections import ChainMap, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

from .csharp_library import library_scopes

#: Nested evaluations followed for one value; a chained call takes two.
MAX_DEPTH = 200
#: Overloads a call is linked to when the types do not decide between them.
MAX_OVERLOADS = 4
#: With more classes than this behind a library type, a call on it says too little about which one runs.
MAX_LIBRARY_IMPLEMENTATIONS = 10
#: Lambdas inside lambdas that are looked into to tell overloads apart.
MAX_TRIALS = 2

_KEYWORDS = {
    "bool": "Boolean", "byte": "Byte", "sbyte": "SByte", "short": "Int16", "ushort": "UInt16", "int": "Int32",
    "uint": "UInt32", "long": "Int64", "ulong": "UInt64", "nint": "IntPtr", "nuint": "UIntPtr", "char": "Char",
    "float": "Single", "double": "Double", "decimal": "Decimal", "string": "String", "object": "Object",
}
_WIDER = {
    ".SByte": ("Int16", "Int32", "Int64", "Single", "Double", "Decimal", "IntPtr"),
    ".Byte": ("Int16", "UInt16", "Int32", "UInt32", "Int64", "UInt64", "Single", "Double", "Decimal", "IntPtr", "UIntPtr"),
    ".Int16": ("Int32", "Int64", "Single", "Double", "Decimal", "IntPtr"),
    ".UInt16": ("Int32", "UInt32", "Int64", "UInt64", "Single", "Double", "Decimal", "IntPtr", "UIntPtr"),
    ".Char": ("UInt16", "Int32", "UInt32", "Int64", "UInt64", "Single", "Double", "Decimal"),
    ".Int32": ("Int64", "Single", "Double", "Decimal", "IntPtr"), ".UInt32": ("Int64", "UInt64", "Single", "Double", "Decimal", "UIntPtr"),
    ".Int64": ("Single", "Double", "Decimal"), ".UInt64": ("Single", "Double", "Decimal"),
    ".Single": ("Double",), ".Double": (), ".Decimal": (),
}
#: Value types of the library that are known only by name.
_VALUE_TYPES = frozenset({*_WIDER, ".Boolean", ".IntPtr", ".UIntPtr", ".Half", ".Int128", ".UInt128"})
_VALUE_BASES = ("IComparable", "IFormattable")
_AWAITABLE = frozenset({".Task`1", ".ValueTask`1", ".ConfiguredTaskAwaitable`1"})
_TASKS = frozenset({".Task", ".ValueTask", ".Task`1", ".ValueTask`1"})


@dataclass(frozen=True)
class CsType:
    """A type by full name. A library's starts with a dot, a type parameter's with a quote
    (its arguments are the types it must extend) and one that is to be inferred with a question mark."""
    name: str
    args: Tuple[Optional["CsType"], ...] = ()
    dims: int = 0

    def resized(self, by: int) -> "CsType":
        return CsType(self.name, self.args, self.dims + by)


_NULL = CsType("<null>")
#: `[a, b]`, which becomes whatever collection is asked for.
_LIST = CsType("<list>")
_VOID = CsType("<void>")
#: The name of a method used as a value.
_GROUP = CsType("<method>")
_OBJECT = CsType(".Object")
_STRING = CsType(".String")
#: What a type parameter extends that stands for a value type.
_STRUCT = CsType(".ValueType")
Variables = Dict[str, Optional[CsType]]

# How an argument fits a parameter.
_FITS, _CONVERTS, _NO, _UNKNOWN = 1, 2, 0, -1


class _Written(NamedTuple):
    """A type as written: `N.Outer<A>.Inner[]?`"""
    parts: Tuple[Tuple[str, Tuple["_Written", ...]], ...] = ()
    dims: int = 0
    nullable: bool = False
    tuple_of: Optional[Tuple["_Written", ...]] = None


@lru_cache(maxsize=16384)
def _parse_type(text: str) -> Optional[_Written]:
    tokens = re.findall(r"[\w@]+|::|[.<>,?\[\]()*]", re.sub(r"/\*.*?\*/|//[^\n]*|\[\w+\]\s", "", text or ""))
    position = 0

    def peek() -> str:
        return tokens[position] if position < len(tokens) else ""

    def take() -> str:
        nonlocal position
        position += 1
        return tokens[position - 1]

    def listed(closing: str) -> Tuple[_Written, ...]:
        found = []
        while peek() and peek() != closing:
            if peek() == ",":
                take()
                if peek() in {",", closing}:
                    found.append(_Written())
                continue
            found.append(one())
            if re.match(r"[\w@]", peek() or " "):
                take()  # the name of a tuple's part
        if peek():
            take()
        return tuple(found)

    def one() -> _Written:
        parts: List[Tuple[str, Tuple[_Written, ...]]] = []
        tuple_of = None
        while peek() in {"ref", "readonly", "scoped", "in", "out"}:
            take()
        if peek() == "(":
            take()
            tuple_of = listed(")")
        elif re.match(r"[\w@]", peek() or " "):
            while True:
                name = take().lstrip("@")
                args: Tuple[_Written, ...] = ()
                if peek() == "::":
                    take()
                    if name != "global":
                        parts.append((name, ()))
                    continue
                if peek() == "<":
                    take()
                    args = listed(">")
                parts.append((name, args))
                if peek() != ".":
                    break
                take()
                if not re.match(r"[\w@]", peek() or " "):
                    break
        elif peek():
            take()
            return _Written()
        dims, nullable = 0, False
        while peek() in {"[", "?", "*"}:
            if take() == "[":
                while peek() and take() != "]":
                    pass
                dims += 1
            elif tokens[position - 1] == "?" and not dims:
                nullable = True
        return _Written(tuple(parts), dims, nullable, tuple_of)

    return one() if tokens else None


@dataclass(eq=False)
class _File:
    path: str
    repo: Optional[str]
    scopes: Dict[str, Any]
    usings: List[str] = field(default_factory=list)
    static_usings: List[str] = field(default_factory=list)
    aliases: Dict[str, str] = field(default_factory=dict)
    bindings: Dict[str, List[Dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    local_functions: Dict[str, List["_Function"]] = field(default_factory=lambda: defaultdict(list))

    @property
    def is_library(self) -> bool:
        return not self.path


@dataclass(eq=False)
class _Function:
    file: _File
    owner: Optional["_Type"]
    facts: Dict[str, Any]


@dataclass(eq=False)
class _Type:
    """A type; a partial one has several *parts*."""
    fqn: str
    parts: List[Tuple[_File, Dict[str, Any]]]
    params: Tuple[str, ...] = ()  # with those of the types around it
    methods: Dict[str, List[_Function]] = field(default_factory=lambda: defaultdict(list))
    constructors: List[_Function] = field(default_factory=list)
    fields: Dict[str, Tuple[_File, Dict[str, Any]]] = field(default_factory=dict)

    @property
    def file(self) -> _File:
        return self.parts[0][0]

    @property
    def facts(self) -> Dict[str, Any]:
        return self.parts[0][1]

    @property
    def label(self) -> str:
        return self.facts["label"]


class _Site(NamedTuple):
    """Where an expression is written."""
    file: _File
    owner: Optional[str]
    namespace: str
    offset: int
    type_params: Tuple[Tuple[str, Tuple[str, ...]], ...] = ()  # of the methods around it


@dataclass(eq=False)
class _Method:
    function: _Function
    variables: Variables  # type parameters of the owner, as the receiver fixes them
    receiver: Optional[CsType] = None
    level: int = 0  # how far up the base types it is declared
    extends: bool = False  # called as an extension method, so the receiver is the first argument


@dataclass
class _Argument:
    type: Optional[CsType]
    function: Optional[Dict[str, Any]] = None  # the facts of a lambda
    name: str = ""


@dataclass(eq=False)
class _Match:
    """One overload that takes the arguments."""
    method: _Method
    params: List[Optional[CsType]]  # the type each argument is passed for
    variables: Variables  # the inferred type parameters
    generic: List[Optional[CsType]]  # as *params*, with the type parameters still in
    fits: List[int]
    defaults: int
    spread: bool


@dataclass(frozen=True)
class Target:
    """What a call reaches. *exact* is False for a method the call may run."""
    path: str
    name: str
    line: int
    label: str
    exact: bool = True


class _Projects:
    """Which project file a source file belongs to, and which projects that one refers to."""

    def __init__(self) -> None:
        self._of_folder: Dict[str, Optional[str]] = {}
        self._visible: Dict[Optional[str], Dict[Optional[str], int]] = {}

    def of(self, path: str) -> Optional[str]:
        return self._in(os.path.dirname(path))

    def _in(self, folder: str) -> Optional[str]:
        if folder not in self._of_folder:
            try:
                found = sorted(name for name in os.listdir(folder) if name.endswith(".csproj"))
            except OSError:
                found = []
            above = os.path.dirname(folder)
            self._of_folder[folder] = os.path.join(folder, found[0]) if found else self._in(above) if above != folder else None
        return self._of_folder[folder]

    def visible_from(self, path: str) -> Dict[Optional[str], int]:
        """The project of *path* and those it refers to, directly or not, with the number of steps to each."""
        start = self.of(path)
        if start not in self._visible:
            result: Dict[Optional[str], int] = {start: 0}
            queue = [start] if start else []
            while queue:
                project = queue.pop(0)
                try:
                    text = Path(project).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for name in re.findall(r"<ProjectReference\s+Include=\"([^\"]+)\"", text):
                    other = os.path.normpath(os.path.join(os.path.dirname(project), name.replace("\\", "/")))
                    if other not in result:
                        result[other] = result[project] + 1
                        queue.append(other)
            self._visible[start] = result
        return self._visible[start]


class CSharpTargets:
    """Call targets for one link run, built from the run's parsed files."""

    def __init__(self, all_file_data: Iterable[Dict[str, Any]]):
        self._files: Dict[str, _File] = {}
        self._types: Dict[str, List[_Type]] = defaultdict(list)
        self._by_name: Dict[str, Set[str]] = defaultdict(set)
        self._extensions: Dict[str, List[_Function]] = defaultdict(list)
        self._instance_methods: Set[str] = set()
        self._global_usings: Dict[Optional[str], List[Dict[str, Any]]] = defaultdict(list)
        found = [d for d in all_file_data if d.get("lang") == "c_sharp" and d.get("csharp_scopes")]
        if found:
            self._add("", None, library_scopes())
        for data in found:
            self._add(data["path"], data.get("repo_path"), data["csharp_scopes"])
        for file in self._files.values():
            for using in self._global_usings[file.repo]:
                self._use(file, using)
        for declared in [t for types in self._types.values() for t in types]:
            declared.params = self._all_params(declared)
        self._projects = _Projects()
        self._declared_cache: Dict[Tuple[str, str], Optional[_Type]] = {}
        self._qualified: Dict[Tuple[Any, ...], Optional[str]] = {}
        self._supertypes_cache: Dict[Tuple[CsType, str], List[CsType]] = {}
        self._signatures: Dict[int, Tuple[List[Optional[CsType]], Optional[CsType]]] = {}
        self._matches: Dict[Tuple[str, int], List[_Match]] = {}
        self._values: Dict[Tuple[str, int], Optional[CsType]] = {}
        self._assumed: Dict[Tuple[str, int], List[Optional[CsType]]] = {}
        self._subtypes: Optional[Dict[Any, List[_Type]]] = None

    # -- index ---------------------------------------------------------------------------

    def _add(self, path: str, repo: Optional[str], scopes: Dict[str, Any]) -> None:
        file = self._files[path] = _File(path, repo, scopes)
        for using in scopes["usings"]:
            (self._global_usings[repo].append(using) if using["global"] else self._use(file, using))
        own: Dict[str, _Type] = {}
        for facts in scopes["types"]:
            known = self._types[facts["fqn"]]
            same = next((t for t in known if t.file.repo == repo and facts["partial"] and t.facts["partial"]), None)
            if same is None:
                same = _Type(facts["fqn"], [])
                known.append(same)
                if not file.is_library:
                    self._by_name[facts["fqn"].rsplit(".", 1)[-1]].add(facts["fqn"])
            same.parts.append((file, facts))
            own.setdefault(facts["fqn"], same)
        for facts in scopes["functions"]:
            owner = own.get(facts["owner"])
            function = _Function(file, owner, facts)
            if facts["start"] is not None:
                file.local_functions[facts["name"]].append(function)
            elif owner is not None and facts["constructor"]:
                owner.constructors.append(function)
            elif owner is not None:
                owner.methods[facts["name"]].append(function)
                if facts["params"] and facts["params"][0]["this"]:
                    self._extensions[facts["name"]].append(function)
                elif not facts["static"]:
                    self._instance_methods.add(facts["name"])
        for binding in scopes["bindings"]:
            owner = own.get(binding["field_of"]) if binding["field_of"] else None
            if owner is not None:
                owner.fields.setdefault(binding["name"], (file, binding))
            else:
                file.bindings[binding["name"]].append(binding)

    @staticmethod
    def _use(file: _File, using: Dict[str, Any]) -> None:
        name = using["name"].replace("global::", "")
        if using["alias"]:
            file.aliases[using["alias"]] = name
        elif using["static"]:
            file.static_usings.append(name)
        else:
            file.usings.append(name)

    def _all_params(self, declared: _Type) -> Tuple[str, ...]:
        outer = self._types.get(declared.facts["outer"]) if declared.facts["outer"] else None
        return (*(self._all_params(outer[0]) if outer else ()), *declared.facts["type_params"])

    def _declared(self, name: Optional[str], file: _File) -> Optional[_Type]:
        """The declaration of *name*, as *file* sees it.

        Of several, it is the one in its own project, else in one that the project refers to, else the closest."""
        if name not in self._types:
            return None
        key = (name, file.path)
        if key not in self._declared_cache:
            found = [t for t in self._types[name] if t.file.repo == file.repo or t.file.is_library or file.is_library]
            if len(found) > 1:
                visible = self._projects.visible_from(file.path)
                found.sort(key=lambda t: min(
                    (visible.get(self._projects.of(part.path), len(visible) + 1),
                     -len(os.path.commonprefix((part.path, file.path)))) for part, _ in t.parts))
            self._declared_cache[key] = found[0] if found else None
        return self._declared_cache[key]

    # -- types ---------------------------------------------------------------------------

    def _outward(self, owner: Optional[str], file: _File) -> Iterator[_Type]:
        """The type *owner* and the types it is written in, innermost first."""
        current = self._declared(owner, file)
        while current is not None:
            yield current
            current = self._declared(current.facts["outer"], file)

    def _qualify(self, name: str, file: _File, namespace: str, owner: Optional[str]) -> Optional[str]:
        """The full name of a type written as *name*, or None when neither the code nor the library has it."""
        key = (name, file.path, namespace, owner)
        if key not in self._qualified:
            self._qualified[key] = None  # a type that is looked up through itself
            self._qualified[key] = self._find_qualified(name, file, namespace, owner)
        return self._qualified[key]

    def _find_qualified(self, name: str, file: _File, namespace: str, owner: Optional[str]) -> Optional[str]:
        head, _, rest = name.partition(".")
        for scope in self._outward(owner, file):
            if scope.fqn.rsplit(".", 1)[-1] == head and self._declared(f"{scope.fqn}.{rest}" if rest else scope.fqn, file):
                return f"{scope.fqn}.{rest}" if rest else scope.fqn
            for base in self._supertypes(self._itself(scope), file):
                if self._declared(f"{base.name}.{name}", file):
                    return f"{base.name}.{name}"
        if head in file.aliases:
            full = ".".join(filter(None, (file.aliases[head], rest)))
            written = _parse_type(full)
            return self._qualify(self._plain(written), file, "", None) if written and written.parts else None
        around = namespace
        while around:
            if self._declared(f"{around}.{name}", file):
                return f"{around}.{name}"
            around = around.rpartition(".")[0]
        for used in file.usings:
            if self._declared(f"{used}.{name}", file):
                return f"{used}.{name}"
        for used in file.static_usings:
            full = self._qualify(used, file, namespace, None) if used != name else None
            if full and self._declared(f"{full}.{name}", file):
                return f"{full}.{name}"
        if self._declared(name, file):
            return name
        last = name.rsplit(".", 1)[-1]
        if "." + last in self._types:
            return "." + last
        # A project file can import a namespace for all its code.
        elsewhere = [f for f in self._by_name.get(last, ()) if f == name or f.endswith("." + name)]
        return elsewhere[0] if len(elsewhere) == 1 else None

    @staticmethod
    def _plain(written: _Written) -> str:
        return ".".join(name + (f"`{len(args)}" if args else "") for name, args in written.parts)

    def _type(self, text: Optional[str], file: _File, namespace: str, owner: Optional[str],
              variables: Variables) -> Optional[CsType]:
        if text == "null":
            return _NULL
        if text == "[]":
            return _LIST
        if text == "struct":
            return _STRUCT
        written = _parse_type(text or "")
        return self._typed(written, file, namespace, owner, variables) if written else None

    def _typed(self, written: _Written, file: _File, namespace: str, owner: Optional[str],
               variables: Variables) -> Optional[CsType]:
        def typed(inner: _Written) -> Optional[CsType]:
            return self._typed(inner, file, namespace, owner, variables)

        if written.tuple_of is not None:
            return CsType(".ValueTuple", tuple(map(typed, written.tuple_of)), written.dims)
        if not written.parts:
            return None
        first = written.parts[0][0]
        args = tuple(typed(arg) for _, listed in written.parts for arg in listed)
        if len(written.parts) == 1 and not args:
            if first == "void":
                return _VOID
            if first in {"dynamic", "var", "_"}:
                return None
            if first in variables:
                known = variables[first]
                if known is not None and written.nullable and self._is_value(known, file):
                    known = CsType(".Nullable`1", (known,))
                return known.resized(written.dims) if known else None
        if first in _KEYWORDS:
            result = CsType("." + _KEYWORDS[first])
        else:
            name = self._plain(written)
            qualified = self._qualify(name, file, namespace, owner)
            if qualified is None:
                qualified = "." + name.rsplit(".", 1)[-1]
            declared = self._declared(qualified, file)
            if declared is not None and len(args) < len(declared.params):  # inside `Outer<T>`, `Inner` is `Outer<T>.Inner`
                missing = declared.params[:len(declared.params) - len(args)]
                args = (*(variables.get(param) for param in missing), *args)
            result = CsType(qualified, args)
        if written.nullable and self._is_value(result, file):
            result = CsType(".Nullable`1", (result,))
        return result.resized(written.dims)

    def _is_value(self, of: CsType, file: _File) -> bool:
        if of.dims:
            return False
        declared = self._declared(of.name, file)
        return of.name in _VALUE_TYPES or of.name == ".ValueTuple" or of.name[0] in "'?" and _STRUCT in of.args or (
            declared is not None and declared.label in {"Struct", "Enum"})

    def _itself(self, declared: _Type) -> CsType:
        """The type of `this` in *declared*."""
        return CsType(declared.fqn, tuple(CsType("'" + param) for param in declared.params))

    def _own_variables(self, declared: Optional[_Type], file: _File) -> Variables:
        """The type parameters of a declaration inside of it, each as the types it must extend."""
        result: Variables = {}
        for scope in reversed(list(self._outward(declared.fqn, file)) if declared is not None else []):
            for part_file, facts in scope.parts:
                self._add_bounds(result, facts["type_params"], part_file, facts["namespace"], scope.fqn)
        return result

    def _add_bounds(self, result: Variables, params: Any, file: _File, namespace: str, owner: Optional[str]) -> None:
        for name in params:
            result.setdefault(name, CsType("'" + name))
        for name, bounds in (params.items() if isinstance(params, dict) else ()):
            known = tuple(filter(None, (self._type(bound, file, namespace, owner, dict(result)) for bound in bounds)))
            if known:
                result[name] = CsType("'" + name, known)

    def _supertypes(self, of: CsType, file: _File) -> List[CsType]:
        """*of* and everything it extends or implements, with type arguments; classes first."""
        key = (of, file.path if not file.is_library else "")
        if key not in self._supertypes_cache:
            self._supertypes_cache[key] = [of]
            self._supertypes_cache[key] = self._find_supertypes(of, file)
        return self._supertypes_cache[key]

    def _find_supertypes(self, of: CsType, file: _File) -> List[CsType]:
        if of.dims:
            element = of.resized(-1)
            return [of, CsType(".IList`1", (element,)), *self._supertypes(CsType(".IReadOnlyList`1", (element,)), file)[:],
                    CsType(".ICollection`1", (element,)), CsType(".IList"), CsType(".ICollection"), CsType(".Array"), _OBJECT]
        found: Dict[str, CsType] = {}
        queue = [of]
        while queue:
            current = queue.pop(0)
            if current.name in found:
                continue
            found[current.name] = current
            if current.name.startswith("'"):
                queue.extend(t for t in current.args if t)
                continue
            if current.name in _VALUE_TYPES or current.name == ".ValueTuple":
                queue.extend(CsType("." + base) for base in _VALUE_BASES if current.name in _VALUE_TYPES or base == "IComparable")
                queue.extend(CsType(f".{base}`1", (current,)) for base in ("IComparable", "IEquatable"))
                continue
            declared = self._declared(current.name, file)
            if declared is None:
                if current.name.endswith("Exception") and current.name != ".Exception":
                    queue.append(CsType(".Exception"))
                continue
            if declared.label == "Enum":
                queue.append(CsType(".Enum"))
            variables = dict(zip(declared.params, current.args))
            for part, facts in declared.parts:
                bases = (self._type(base, part, facts["namespace"], declared.facts["outer"], variables)
                         for base in facts["bases"])
                queue.extend(base for base in bases if base)
        result = sorted(found.values(), key=lambda t: self._is_interface(t, file))
        return [t for t in result if t != _OBJECT] + ([_OBJECT] if of not in (_NULL, _LIST) else [])

    def _is_interface(self, of: CsType, file: _File) -> bool:
        declared = self._declared(of.name, file)
        if declared is not None:
            return declared.label == "Interface"
        return re.match(r"\.I[A-Z]", of.name) is not None

    def _knows_supertypes(self, of: CsType, file: _File) -> bool:
        """Whether "is not a" can be told from "do not know"."""
        return all(
            t.name in _VALUE_TYPES or t.name[0] == "'" or t.dims or t.name == ".ValueTuple" or self._declared(t.name, file)
            for t in self._supertypes(of, file))

    def _fit(self, actual: Optional[CsType], formal: Optional[CsType], file: _File) -> int:
        """Whether a value of type *actual* can be passed for a *formal* parameter."""
        fit = self._fit_as_is(actual, formal, file)
        if fit == _NO and any(
                declared is not None and "operator implicit" in declared.methods
                for declared in (self._declared(t.name, file) for t in (actual, formal) if not t.dims)):
            return _UNKNOWN
        return fit

    def _fit_as_is(self, actual: Optional[CsType], formal: Optional[CsType], file: _File) -> int:
        if actual is None or formal is None or formal.name[0] == "?":
            return _UNKNOWN
        if actual == formal:
            return _FITS
        if actual == _GROUP:
            return _UNKNOWN if self._may_be_function(formal, file) else _NO
        if actual == _LIST:
            return _NO if formal in (_OBJECT, _STRING) or formal.name in _VALUE_TYPES or self._may_be_function(
                formal, file) and self._declared(formal.name, file) is not None else _FITS
        if actual == _NULL:
            return _NO if self._is_value(formal, file) and formal.name != ".Nullable`1" else _FITS
        if formal == _OBJECT or actual == _STRING and formal.name == ".FormattableString":  # `$"{x}"`
            return _CONVERTS
        if formal.name == ".Nullable`1" and formal.args:
            if actual.name == ".Nullable`1":
                return self._fit_all(actual.args, formal.args, file)
            inner = self._fit(actual, formal.args[0], file)
            return _CONVERTS if inner == _FITS else inner
        if actual.name in _WIDER and not actual.dims:
            if formal.name[1:] in _WIDER[actual.name] and not formal.dims:
                return _CONVERTS
            if formal.name in _VALUE_TYPES:
                return _NO
        unsure = False
        for base in self._supertypes(actual, file):
            if (base.name, base.dims) != (formal.name, formal.dims):
                continue
            fit = self._fit_all(base.args, formal.args, file)
            if fit == _FITS:
                return _FITS
            unsure |= fit == _UNKNOWN
        if unsure:
            return _UNKNOWN
        if actual.dims and formal.dims:
            return _NO if self._is_value(actual.resized(-1), file) else self._fit(actual.resized(-1), formal.resized(-1), file)
        ours = self._declared(formal.name, file)
        if ours is not None and not ours.file.is_library and actual.name[0] == "." :
            return _NO  # a library type does not extend one of ours
        if formal.name in _VALUE_TYPES or formal == _STRING or formal.name[0] == "'":
            return _NO if self._declared(actual.name, file) or actual.name in _VALUE_TYPES else _UNKNOWN
        return _NO if self._knows_supertypes(actual, file) else _UNKNOWN

    def _fit_all(self, actual: Sequence[Optional[CsType]], formal: Sequence[Optional[CsType]], file: _File) -> int:
        """Whether type arguments agree. `IEnumerable<Dog>` can stand for an `IEnumerable<Animal>`."""
        result = _FITS
        for a, b in zip(actual, formal):
            if a is None or b is None:
                result = _UNKNOWN
            elif a != b:
                fit = _NO if self._is_value(a, file) or self._is_value(b, file) else self._fit(a, b, file)
                if fit == _NO and self._fit(b, a, file) == _NO:
                    return _NO
                if fit != _FITS:
                    result = _UNKNOWN
        return result

    # -- functions as values ---------------------------------------------------------------

    def _delegate(self, of: Optional[CsType], file: _File) -> Optional[Tuple[List[Optional[CsType]], Optional[CsType]]]:
        """(parameters, result) of a delegate type."""
        if of is not None and of.name == ".Expression`1" and not of.dims:
            of = of.args[0]
        declared = self._declared(of.name, file) if of is not None and not of.dims else None
        if declared is None or declared.label != "Delegate":
            return None
        part, facts = declared.parts[0]
        variables = dict(zip(declared.params, of.args))
        return ([self._type(p["type"], part, facts["namespace"], facts["outer"], variables) for p in facts["params"]],
                self._type(facts["returns"], part, facts["namespace"], facts["outer"], variables))

    def _may_be_function(self, of: CsType, file: _File) -> bool:
        declared = self._declared(of.name, file)
        if of.name == ".Expression`1":
            return True
        return not of.dims and (declared.label == "Delegate" if declared is not None
                                else of.name not in _VALUE_TYPES and of.name[0] not in "'") or of.name == ".Object"

    def _fit_lambda(self, site: _Site, facts: Dict[str, Any], formal: Optional[CsType]) -> int:
        if formal is None or formal.name[0] == "?":
            return _UNKNOWN
        delegate = self._delegate(formal, site.file)
        if delegate is None:
            return _UNKNOWN if self._may_be_function(formal, site.file) and formal != _OBJECT else _NO
        params, result = delegate
        if facts["count"] is not None and facts["count"] != len(params):
            return _NO
        if facts["throws"]:
            return _UNKNOWN
        if facts["async"]:
            if result is not None and result != _VOID and result.name not in _TASKS and result.name[0] != "?":
                return _NO
            if result is not None and not facts["returns"] and result.name in {".Task`1", ".ValueTask`1"}:
                return _NO
            return _NO if facts["returns"] and not facts["statement"] and result is not None and result.name in {
                ".Task", ".ValueTask"} or result == _VOID and facts["returns"] and not facts["statement"] else _UNKNOWN
        if result == _VOID:
            return _FITS if not facts["returns"] else _CONVERTS if facts["statement"] else _NO
        if not facts["returns"]:
            return _NO
        given = self._try_body(site, facts, params)
        return _NO if given == _VOID else self._fit(given, result, site.file)

    def _try_body(self, site: _Site, facts: Dict[str, Any], params: List[Optional[CsType]]) -> Optional[CsType]:
        """What a lambda gives back if its parameters are of the types *params*. Nothing learned here is kept."""
        if len(self._assumed) >= MAX_TRIALS:
            return None
        key = (site.file.path, facts["start"])
        matches, values = self._matches, self._values
        self._matches, self._values = ChainMap({}, matches), ChainMap({}, values)
        self._assumed[key] = [None if self._is_open(p) else p for p in params]
        try:
            return self._value(site._replace(offset=facts["at"]), facts["body"], MAX_DEPTH // 2)
        finally:
            del self._assumed[key]
            self._matches, self._values = matches, values

    def _is_open(self, of: Optional[CsType]) -> bool:
        return of is not None and (of.name[0] == "?" or any(map(self._is_open, of.args)))

    # -- members -------------------------------------------------------------------------

    def _signature(self, function: _Function) -> Tuple[List[Optional[CsType]], Optional[CsType]]:
        """Parameter and result types, in which a type parameter T is the type `?T`."""
        key = id(function)
        if key not in self._signatures:
            owner, facts = function.owner, function.facts
            names = [*(owner.params if owner is not None else ()), *facts["type_params"]]
            variables = {
                name: CsType("?" + name, (_STRUCT,) if "struct" in facts["type_params"].get(name, ()) else ()) for name in names}
            fqn = owner.fqn if owner is not None else None
            namespace = owner.facts["namespace"] if owner is not None else ""
            self._signatures[key] = (
                [self._type(p["type"], function.file, namespace, fqn, variables) for p in facts["params"]],
                self._type(facts["returns"], function.file, namespace, fqn, variables) if facts["returns"] else None)
        return self._signatures[key]

    def _filled(self, of: Optional[CsType], variables: Variables) -> Optional[CsType]:
        """*of* with the known type parameters put in."""
        if of is None or not of.args and of.name[0] != "?":
            return of
        if of.name[0] == "?":
            if of.name[1:] not in variables:
                return of
            known = variables[of.name[1:]]
            return known.resized(of.dims) if known is not None else None
        return CsType(of.name, tuple(self._filled(arg, variables) for arg in of.args), of.dims)

    def _methods(self, of: CsType, name: str, file: _File, explicit: bool = False) -> List[_Method]:
        found: List[_Method] = []
        classes = False
        for level, current in enumerate(self._supertypes(of, file)):
            declared = self._declared(current.name, file) if not current.dims else None
            if declared is None or name not in declared.methods:
                continue
            if classes and declared.label == "Interface":
                break
            variables = dict(zip(declared.params, current.args))
            for function in declared.methods[name]:
                if function.facts["explicit"] and not explicit:
                    continue
                params = [self._filled(p, variables) for p in self._signature(function)[0]]
                hidden = next((m for m in found if len(m.function.facts["params"]) == len(params)
                               and len(m.function.facts["type_params"]) == len(function.facts["type_params"])
                               and self._same(self._filled_signature(m), params)), None)
                if hidden is None:
                    found.append(_Method(function, variables, of, level))
                elif hidden.function.facts["override"]:
                    hidden.level = level  # an override counts as declared where the method was first
                elif hidden.function.facts["partial"] and hidden.function.facts["abstract"]:
                    hidden.function = function
            classes |= declared.label != "Interface" and bool(found)
        return found

    def _filled_signature(self, method: _Method) -> List[Optional[CsType]]:
        return [self._filled(p, method.variables) for p in self._signature(method.function)[0]]

    @staticmethod
    def _same(first: Sequence[Optional[CsType]], second: Sequence[Optional[CsType]]) -> bool:
        def same(a: Optional[CsType], b: Optional[CsType]) -> bool:
            if a is None or b is None:
                return a is b
            if a.name[0] == "?" and b.name[0] == "?":
                return a.dims == b.dims
            return (a.name, a.dims) == (b.name, b.dims) and all(map(same, a.args, b.args))
        return len(first) == len(second) and all(map(same, first, second))

    def _infer(self, formal: Optional[CsType], actual: Optional[CsType], variables: Variables, file: _File) -> None:
        """Learn type parameters from a value of type *actual* passed for *formal*."""
        if formal is None or actual is None or actual in (_NULL, _LIST, _GROUP, _VOID):
            return
        if formal.name[0] == "?":
            if actual.dims < formal.dims:
                return
            element, name = actual.resized(-formal.dims), formal.name[1:]
            known = variables.get(name)
            if known is None or known != element and self._fit(known, element, file) in {_FITS, _CONVERTS}:
                variables[name] = element
            return
        if not formal.args:
            return
        if formal.name == ".Nullable`1" and actual.name != formal.name:
            self._infer(formal.args[0], actual, variables, file)
            return
        for base in self._supertypes(actual, file):
            if (base.name, base.dims) == (formal.name, formal.dims):
                for inner, given in zip(formal.args, base.args):
                    self._infer(inner, given, variables, file)
                return

    def _can_infer(self, name: str, formals: List[Optional[CsType]], args: List[_Argument], file: _File) -> bool:
        """Whether something says what the type parameter is, be it a value of a type not known here.

        The parameters of a lambda do not: `Add<T>(Action<Builder<T>> f)` cannot be called as `Add(b => …)`."""
        def mentions(of: Optional[CsType]) -> bool:
            return of is None or of.name == "?" + name or any(map(mentions, of.args))

        for formal, argument in zip(formals, args):
            delegate = self._delegate(formal, file) if argument.function is not None else None
            if argument.type is None and mentions(delegate[1] if delegate is not None else formal):
                return True
            if argument.type is not None and argument.type not in (_NULL, _LIST) and mentions(formal):
                return True
        return False

    def _match(self, site: _Site, method: _Method, args: List[_Argument], template: List[Optional[CsType]],
               spread: bool) -> Optional[_Match]:
        """How *method* takes the arguments, or None when it cannot."""
        facts, file = method.function.facts, site.file
        declared = facts["params"]
        signature = [self._filled(p, method.variables) for p in self._signature(method.function)[0]]
        if template and len(template) != len(facts["type_params"]):
            return None
        formals: List[Optional[CsType]] = []
        used = set()
        for index, argument in enumerate(args):
            if argument.name:
                position = next((i for i, p in enumerate(declared) if p["name"] == argument.name), None)
                if position is None:
                    return None
            else:
                position = index
            if spread and position >= len(declared) - 1 and not argument.name:
                last = signature[-1]
                formals.append(last.resized(-1) if last is not None and last.dims else last and (last.args or (None,))[0])
                used.add(len(declared) - 1)
                continue
            if position >= len(declared):
                return None
            formals.append(signature[position])
            used.add(position)
        missing = [p for i, p in enumerate(declared) if i not in used]
        if any(not p["optional"] and not (p["params"] and spread) for p in missing):
            return None
        variables: Variables = dict(zip(facts["type_params"], template))
        if not template and facts["type_params"]:
            for formal, argument in zip(formals, args):
                self._infer(formal, argument.type, variables, file)
            if any(variables.get(name) is None and not self._can_infer(name, formals, args, file)
                   for name in facts["type_params"]):
                return None
        params = [self._filled(formal, variables) for formal in formals]
        fits = [self._fit_lambda(site, a.function, p) if a.function else self._fit(a.type, p, file)
                for a, p in zip(args, params)]
        if _NO in fits:
            return None
        owner = method.function.owner
        for name, bounds in facts["type_params"].items():
            for bound in bounds if variables.get(name) else ():
                limit = self._type(bound, method.function.file, owner.facts["namespace"] if owner else "",
                                   owner.fqn if owner else None, {**method.variables, **variables})
                given = variables[name]
                if limit == _STRUCT:
                    if given.name == ".Nullable`1" or not self._is_value(given, file) and self._declared(given.name, file):
                        return None
                elif limit is not None and self._fit(given, limit, file) == _NO:
                    return None
        return _Match(method, params, variables, formals, fits, len(missing), spread)

    def _choose(self, site: _Site, methods: List[_Method], args: List[_Argument],
                template: List[Optional[CsType]]) -> List[_Match]:
        """The overload C# picks, or those that are left when a missing type leaves it open."""
        found: List[_Match] = []
        for level in sorted({m.level for m in methods}):
            for method in methods:
                if method.level != level:
                    continue
                params = method.function.facts["params"]
                given = [_Argument(method.receiver), *args] if method.extends else args
                for spread in (False, True) if params and params[-1]["params"] else (False,):
                    match = self._match(site, method, given, template, spread)
                    if match is not None:
                        found.append(match)
                        break
            # A base type's overloads are only looked at when the derived type has none.
            if any(_UNKNOWN not in match.fits for match in found):
                break
        if len(found) > 1 and any(a.function for a in args):
            possible = [m for m in found if self._has_bodies(site, m, args)]
            found = possible or found
        if len(found) < 2:
            return found
        best = [m for m in found if all(m is o or self._compare(site, m, o, args) > 0 for o in found)]
        if best:
            return best[:1]
        return [m for m in found if not any(self._compare(site, o, m, args) > 0 for o in found if o is not m)] or found

    def _has_bodies(self, site: _Site, match: _Match, args: List[_Argument]) -> bool:
        """Whether every lambda makes sense with the parameter types of *match*: `x => x.Street` does not for a list."""
        given = [_Argument(match.method.receiver), *args] if match.method.extends else args
        for argument, formal in zip(given, match.params):
            facts, delegate = argument.function, self._delegate(formal, site.file) if argument.function else None
            if delegate is None or facts["body"] is None or facts["body"]["kind"] != "field" or any(
                    p is None or self._is_open(p) for p in delegate[0]):
                continue
            if self._try_body(site, facts, delegate[0]) is None:
                return False
        return True

    def _compare(self, site: _Site, first: _Match, second: _Match, args: List[_Argument]) -> int:
        """1 when *first* takes the arguments better than *second*, -1 when worse, 0 when it cannot be told."""
        given = [_Argument(first.method.receiver), *args] if first.method.extends else args
        better = worse = unsure = False
        if len(first.params) == len(second.params):
            for argument, a, b, fit_a, fit_b in zip(given, first.params, second.params, first.fits, second.fits):
                if a == b:
                    unsure |= a is None and first.generic != second.generic
                    continue
                side = self._closer(site, argument, a, b, fit_a, fit_b)
                better |= side > 0
                worse |= side < 0
                unsure |= side == 0
        if better != worse:
            return 1 if better else -1
        if better:
            return 0
        specific = self._more_specific(first, second) - self._more_specific(second, first)
        if unsure and not specific:
            return 0
        for smaller, larger in (
            (first.spread, second.spread),
            (bool(first.method.function.facts["type_params"]), bool(second.method.function.facts["type_params"])),
            (first.defaults, second.defaults),
            (first.method.level, second.method.level),
        ):
            if smaller != larger:
                return 1 if smaller < larger else -1
        return specific

    def _more_specific(self, first: _Match, second: _Match) -> bool:
        """`Rule<T, string>` says more than `Rule<T, P>`, and `List<T>` more than `T`."""
        def count(of: Optional[CsType]) -> int:
            return 0 if of is None or of.name[0] == "?" else 1 + sum(map(count, of.args))
        pairs = [(count(a), count(b)) for a, b in zip(first.generic, second.generic)]
        return any(a > b for a, b in pairs) and all(a >= b for a, b in pairs)

    def _closer(self, site: _Site, argument: _Argument, a: Optional[CsType], b: Optional[CsType],
                fit_a: int, fit_b: int) -> int:
        """Which of two parameter types an argument fits better: 1 for *a*, -1 for *b*, 0 for no telling."""
        file = site.file
        if a is None or b is None:
            return 0
        if argument.function is not None:
            first, second = self._delegate(a, file), self._delegate(b, file)
            if first is None or second is None:
                return 0 if first is second else 1 if second is None else -1
            returns = [d[1] is not None and d[1] != _VOID for d in (first, second)]
            if returns[0] != returns[1]:
                return 1 if returns[0] else -1
            if fit_a != fit_b and _FITS in (fit_a, fit_b):
                return 1 if fit_a == _FITS else -1
            tasks = [d[1] is not None and d[1].name in _TASKS for d in (first, second)]
            if tasks[0] != tasks[1] and argument.function["async"]:
                return 1 if tasks[0] else -1
            return 0
        if argument.type is not None:
            if argument.type == a or argument.type == b:
                return 1 if argument.type == a else -1
        else:
            return 0
        if argument.type in (_NULL, _LIST) or _UNKNOWN not in (fit_a, fit_b) or fit_a == fit_b:
            to_b, to_a = self._fit(a, b, file) in {_FITS, _CONVERTS}, self._fit(b, a, file) in {_FITS, _CONVERTS}
            if to_a != to_b:
                return 1 if to_b else -1
        return 0

    def _field(self, of: Optional[CsType], name: str, file: _File) -> Tuple[bool, Optional[CsType]]:
        """(whether *of* has such a field or property, its type)"""
        if of is None:
            return False, None
        if of.dims:
            return name in {"Length", "Count"}, CsType(".Int32")
        for current in self._supertypes(of, file):
            declared = self._declared(current.name, file)
            if declared is not None and name in declared.fields:
                part, binding = declared.fields[name]
                return True, self._type(
                    binding["type"], part, declared.facts["namespace"], declared.fqn,
                    dict(zip(declared.params, current.args)))
        return False, None

    def _item(self, of: Optional[CsType], file: _File) -> Optional[CsType]:
        """What `foreach` takes out of *of*."""
        for current in self._supertypes(of, file) if of is not None else ():
            if current.name == ".IEnumerable`1" or current.name == ".IAsyncEnumerable`1":
                return current.args[0]
        if of is not None and not of.dims:
            methods = self._methods(of, "GetEnumerator", file)
            result = self._filled(self._signature(methods[0].function)[1], methods[0].variables) if methods else None
            return self._field(result, "Current", file)[1]
        return None

    def _added(self, of: Optional[CsType], index: int, count: int, file: _File) -> Optional[CsType]:
        """What can be put into a collection of type *of*."""
        if of is None or of.dims:
            return of and of.resized(-1)
        for method in self._methods(of, "Add", file):
            params = self._filled_signature(method)
            if len(params) == count:
                return params[index]
        # Of a library's collection that is not known, the type arguments are the best there is.
        return count == 1 and self._item(of, file) or (of.args[index] if len(of.args) == count else None)

    # -- calls ---------------------------------------------------------------------------

    def _site(self, file: _File, facts: Dict[str, Any]) -> _Site:
        return _Site(file, facts["owner"], facts["namespace"], facts["offset"],
                     tuple((name, tuple(bounds)) for name, bounds in facts["type_params"].items()))

    def _variables(self, site: _Site) -> Variables:
        result = self._own_variables(self._declared(site.owner, site.file), site.file)
        names = {name: list(bounds) for name, bounds in site.type_params}
        for name in names:
            result.pop(name, None)
        self._add_bounds(result, names, site.file, site.namespace, site.owner)
        return result

    def _arguments(self, site: _Site, expression: Dict[str, Any], depth: int) -> List[_Argument]:
        return [
            _Argument(None, argument, argument.get("named", "")) if argument["kind"] == "lambda"
            else _Argument(self._value(site, argument, depth + 1), None, argument.get("named", ""))
            for argument in expression["args"]]

    def _reached(self, file: _File, key: int, depth: int) -> List[_Match]:
        """The methods or constructors a call reaches: one, or several when its types leave that open."""
        cache_key = (file.path, key)
        if cache_key not in self._matches:
            facts = file.scopes["calls"].get(key)
            if facts is None or depth > MAX_DEPTH:
                return []
            self._matches[cache_key] = []  # a value that depends on itself
            self._matches[cache_key] = self._find_reached(self._site(file, facts), facts["expression"], depth)
        return self._matches[cache_key]

    def _find_reached(self, site: _Site, expression: Dict[str, Any], depth: int) -> List[_Match]:
        kind, file = expression["kind"], site.file
        if kind == "construct":
            declared = self._declared(site.owner, file)
            if declared is None:
                return []
            of = self._itself(declared)
            if expression["of"] == "base":
                of = self._base(declared, file)
                declared = self._declared(of.name, file) if of else None
            if declared is None:
                return []
            variables = dict(zip(declared.params, of.args))
            return self._choose(site, [_Method(c, variables, of) for c in declared.constructors],
                                self._arguments(site, expression, depth), [])
        if kind == "new":
            of = self._created(site, expression, depth)
            declared = self._declared(of.name, file) if of else None
            if declared is None:
                return []
            variables = dict(zip(declared.params, of.args))
            return self._choose(site, [_Method(c, variables, of) for c in declared.constructors],
                                self._arguments(site, expression, depth), [])
        if kind != "invoke":
            return []
        name = expression["name"]
        template: List[Optional[CsType]] = []
        if expression["template"]:
            variables = self._variables(site)
            template = [self._type(text, file, site.namespace, site.owner, variables) for text in expression["template"]]
        args = self._arguments(site, expression, depth)
        if expression["base"]:
            owner = self._declared(site.owner, file)
            base = self._base(owner, file) if owner is not None else None
            return self._choose(site, self._methods(base, name, file), args, template) if base else []
        if expression["receiver"] is None:
            return self._unqualified(site, name, args, template)
        receiver = self._value(site, expression["receiver"], depth + 1)
        methods = self._methods(receiver, name, file) if receiver is not None and receiver != _VOID else []
        found = self._choose(site, methods, args, template)
        if found or receiver == _VOID:
            return found
        if receiver is not None and self._delegate(self._field(receiver, name, file)[1], file):
            return []  # a property that holds a function
        if receiver is None and name in self._instance_methods:
            return []
        return self._extension(site, receiver, name, args, template)

    def _base(self, declared: _Type, file: _File) -> Optional[CsType]:
        supertypes = self._supertypes(self._itself(declared), file)[1:]
        return next((t for t in supertypes if not self._is_interface(t, file)), None)

    def _unqualified(self, site: _Site, name: str, args: List[_Argument],
                     template: List[Optional[CsType]]) -> List[_Match]:
        file = site.file
        local = [f for f in file.local_functions.get(name, ()) if f.facts["start"] <= site.offset <= f.facts["end"]]
        if local:
            nearest = min(local, key=lambda f: f.facts["end"] - f.facts["start"])
            return self._choose(site, [_Method(nearest, {})], args, template)
        if self._visible(site, name) is not None:
            return []  # a variable that holds a function
        for scope in self._outward(site.owner, file):
            methods = self._methods(self._itself(scope), name, file, explicit=False)
            if methods:
                return self._choose(site, methods, args, template)
        for used in file.static_usings:
            full = self._qualify(used, file, site.namespace, None)
            methods = self._methods(CsType(full), name, file) if full else []
            methods = [m for m in methods if m.function.facts["static"]]
            if methods:
                return self._choose(site, methods, args, template)
        return []

    def _extension(self, site: _Site, receiver: Optional[CsType], name: str, args: List[_Argument],
                   template: List[Optional[CsType]]) -> List[_Match]:
        functions = [f for f in self._extensions.get(name, ()) if f.file.repo == site.file.repo or f.file.is_library]
        if not functions:
            return []

        groups: Dict[Tuple[int, int], List[_Function]] = defaultdict(list)
        for function in functions:
            namespace = function.owner.facts["namespace"]
            if not function.file.is_library and (not namespace or (site.namespace + ".").startswith(namespace + ".")):
                groups[0, -len(namespace)].append(function)  # the namespaces around the call, from the inside out
            else:
                groups[1 if function.file.is_library or namespace in site.file.usings else 2, 0].append(function)
        for _, group in sorted(groups.items()):
            found = self._choose(
                site, [_Method(f, {}, receiver, extends=True) for f in group], args, template)
            if found:
                return found
        return []

    def _created(self, site: _Site, expression: Dict[str, Any], depth: int) -> Optional[CsType]:
        if expression["type"] is None:
            found = self._value(site, expression["expected"], depth + 1)
            return found.args[0] if found is not None and found.name == ".Nullable`1" and not found.dims else found
        return self._type(expression["type"], site.file, site.namespace, site.owner, self._variables(site))

    def _result(self, file: _File, key: int, depth: int) -> Optional[CsType]:
        """The type of a call's value."""
        cache_key = (file.path, key)
        if cache_key not in self._values:
            facts = file.scopes["calls"].get(key)
            if facts is None or depth > MAX_DEPTH:
                return None
            self._values[cache_key] = None
            self._values[cache_key] = self._find_result(file, key, facts, depth)
        return self._values[cache_key]

    def _find_result(self, file: _File, key: int, facts: Dict[str, Any], depth: int) -> Optional[CsType]:
        site, expression = self._site(file, facts), facts["expression"]
        if expression["kind"] == "new":
            return self._created(site, expression, depth)
        if expression["kind"] == "run":
            delegate = self._delegate(self._value(site, expression["of"], depth + 1), file)
            return delegate[1] if delegate else None
        if expression["kind"] != "invoke":
            return None
        matches = self._reached(file, key, depth)
        if not matches:
            return self._run_result(site, expression, depth)
        results = {self._returned(site, match, expression, depth) for match in matches[:MAX_OVERLOADS]}
        return next(iter(results)) if len(results) == 1 else None

    def _run_result(self, site: _Site, expression: Dict[str, Any], depth: int) -> Optional[CsType]:
        """What a function held by a variable or property gives back."""
        name = expression["name"]
        if name == "nameof" and expression["receiver"] is None:
            return _STRING
        if expression["receiver"] is not None:
            receiver = self._value(site, expression["receiver"], depth + 1)
            held = receiver if name == "Invoke" else self._field(receiver, name, site.file)[1]
        else:
            held = self._name(site, name, depth + 1)
        delegate = self._delegate(held, site.file)
        return delegate[1] if delegate else None

    def _returned(self, site: _Site, match: _Match, expression: Dict[str, Any], depth: int) -> Optional[CsType]:
        variables = dict(match.variables)
        lambdas = [a if a["kind"] == "lambda" else None for a in expression["args"]]
        if match.method.extends:
            lambdas.insert(0, None)
        names = match.method.function.facts["type_params"]
        if any(variables.get(name) is None for name in names):
            for facts, formal in zip(lambdas, match.generic):
                delegate = self._delegate(formal, site.file) if facts is not None else None
                if delegate is None or facts["body"] is None:
                    continue
                given = self._value(site._replace(offset=facts["at"]), facts["body"], depth + 1)
                if facts["async"] and given is not None and given != _VOID:
                    given = CsType(delegate[1].name if delegate[1] and delegate[1].name in _AWAITABLE else ".Task`1", (given,))
                self._infer(delegate[1], given, variables, site.file)
        result = self._filled(self._signature(match.method.function)[1], match.method.variables)
        result = self._filled(result, {**dict.fromkeys(names), **variables})
        return result if result is None or result.name[0] != "?" else None

    # -- expressions ---------------------------------------------------------------------

    def _visible(self, site: _Site, name: str) -> Optional[Dict[str, Any]]:
        """The variable *name* stands for, when it is not a member of a type."""
        found = [b for b in site.file.bindings.get(name, ()) if b["start"] <= site.offset <= b["end"]]
        return min(found, key=lambda b: (b["end"] - b["start"], -b["start"])) if found else None

    def _value(self, site: _Site, expression: Optional[Dict[str, Any]], depth: int) -> Optional[CsType]:
        """The type of an expression written at *site*."""
        if not expression or depth > MAX_DEPTH:
            return None
        kind, file = expression["kind"], site.file
        if kind in {"typed", "type_name"}:
            result = self._type(expression["type"], file, site.namespace, site.owner, self._variables(site))
            if expression.get("awaited") and result is not None and result.name in _AWAITABLE:
                return result.args[0]
            return result
        if kind == "call":
            return self._result(file, expression["key"], depth + 1)
        if kind == "name":
            return self._name(site, expression["name"], depth)
        if kind == "field":
            return self._member(site, expression, depth)
        if kind == "parameter":
            return self._expected(site, expression, depth)
        if kind == "lambda_parameter":
            assumed = self._assumed.get((file.path, expression["lambda"]))
            if assumed is not None:
                return assumed[expression["index"]] if expression["index"] < len(assumed) else None
            delegate = self._delegate(self._value(site, expression["of"], depth + 1), file)
            index = expression["index"]
            return delegate[0][index] if delegate and index < len(delegate[0]) else None
        if kind == "element":
            of = self._value(site, expression["of"], depth + 1)
            return of.resized(-1) if of is not None and of.dims else self._field(of, "this[]", file)[1]
        if kind == "added":
            return self._added(self._value(site, expression["of"], depth + 1), expression["index"], expression["count"], file)
        if kind == "item":
            return self._item(self._value(site, expression["of"], depth + 1), file)
        if kind == "part":
            return self._part(self._value(site, expression["of"], depth + 1), expression["index"], file)
        if kind == "tuple":
            return CsType(".ValueTuple", tuple(self._value(site, part, depth + 1) for part in expression["parts"]))
        if kind == "array":
            item = self._value(site, expression["of"], depth + 1)
            return item.resized(1) if item is not None and item not in (_NULL, _LIST, _GROUP) else None
        if kind == "await":
            of = self._value(site, expression["of"], depth + 1)
            if of is not None and of.name in _AWAITABLE:
                return of.args[0]
            return _VOID if of is not None and of.name in {".Task", ".ValueTask", ".ConfiguredTaskAwaitable"} else None
        if kind in {"either", "coalesce"}:
            return self._common([self._value(site, o, depth + 1) for o in expression["options"]], kind, file)
        if kind == "arithmetic":
            operands = [self._value(site, o, depth + 1) for o in expression["operands"]]
            return self._overloaded(site, operands, expression["operator"]) or self._arithmetic(operands, expression["operator"])
        return None

    def _name(self, site: _Site, name: str, depth: int) -> Optional[CsType]:
        file = site.file
        owner = self._declared(site.owner, file)
        if name == "this":
            return self._itself(owner) if owner is not None else None
        if name == "base":
            return self._base(owner, file) if owner is not None else None
        binding = self._visible(site, name)
        if binding is not None:
            if binding["type"]:
                return self._type(binding["type"], file, site.namespace, site.owner, self._variables(site))
            # Where the variable gets its value, an outer variable may have the same name.
            return self._value(site._replace(offset=binding["start"] - 1 if binding["value"] and binding["value"][
                "kind"] != "lambda_parameter" else site.offset), binding["value"], depth + 1)
        for scope in self._outward(site.owner, file):
            known, found = self._field(self._itself(scope), name, file)
            if known:
                return found
        for used in file.static_usings:
            full = self._qualify(used, file, site.namespace, None)
            known, found = self._field(CsType(full) if full else None, name, file)
            if known:
                return found
        if any(self._methods(self._itself(scope), name, file) for scope in self._outward(site.owner, file)) or any(
            f.facts["start"] <= site.offset <= f.facts["end"] for f in file.local_functions.get(name, ())
        ):
            return _GROUP
        qualified = self._qualify(name, file, site.namespace, site.owner)
        return CsType(qualified) if qualified else CsType("." + name) if name[:1].isupper() else None

    def _member(self, site: _Site, expression: Dict[str, Any], depth: int) -> Optional[CsType]:
        """The type of `a.B`, where `a` may be a value, a type or a namespace."""
        file, name = site.file, expression["name"]
        written = expression.get("written", "")
        if re.fullmatch(r"[\w.<>, ]+", written):
            head = re.match(r"\w+", written)[0]
            if self._visible(site, head) is None:
                parsed = _parse_type(written)
                full = self._plain(parsed) if parsed and parsed.parts else ""
                qualified = self._qualify(full, file, site.namespace, site.owner) if full else None
                if qualified and qualified[0] != "." and (qualified == full or qualified.endswith("." + full)):
                    return self._type(written, file, site.namespace, site.owner, self._variables(site))
        of = self._value(site, expression["of"], depth + 1)
        if of is not None and of.name == ".Nullable`1" and not of.dims and of.args[0] is not None:
            known, found = self._field(of.args[0], name, file)  # `a?.B`
            if known:
                return found
        known, found = self._field(of, name, file)
        if known:
            return found
        if of is not None and of.name == ".ValueTuple" and re.fullmatch(r"Item\d", name):
            return self._part(of, int(name[4:]) - 1, file)
        if of is not None and self._methods(of, name, file):
            return _GROUP
        return None

    def _expected(self, site: _Site, expression: Dict[str, Any], depth: int) -> Optional[CsType]:
        """The type of the parameter that an argument of a call is passed for."""
        facts = site.file.scopes["calls"].get(expression["call"])
        matches = self._reached(site.file, expression["call"], depth + 1)
        if facts is None or not matches:
            return None
        found = set()
        for match in matches[:MAX_OVERLOADS]:
            index = expression["index"] + match.method.extends
            found.add(match.params[index] if index < len(match.params) else None)
        if len(found) > 1:  # `Func<T, bool>` and `Func<T, Task<bool>>` still agree on T
            params = [self._delegate(f, site.file) for f in found]
            if None not in params and len({tuple(p[0]) for p in params}) == 1:
                return next(iter(found))
            return None
        return next(iter(found))

    def _part(self, of: Optional[CsType], index: int, file: _File) -> Optional[CsType]:
        """What `var (a, b) = …` takes out of *of*."""
        if of is None:
            return None
        if of.name in {".ValueTuple", ".KeyValuePair`2"}:
            return of.args[index] if index < len(of.args) else None
        methods = self._methods(of, "Deconstruct", file)
        if methods and index < len(methods[0].function.facts["params"]):
            return self._filled_signature(methods[0])[index]
        return None

    def _common(self, types: List[Optional[CsType]], kind: str, file: _File) -> Optional[CsType]:
        """The type of `c ? a : b` and `a ?? b`."""
        first, second = types
        if kind == "coalesce" and first is not None and first.name == ".Nullable`1" and not first.dims:
            first = first.args[0]
        if first is None or first == _NULL:
            return second if first == _NULL or kind == "coalesce" else None
        if second is None or second == _NULL or first == second:
            return first if second is not None or kind == "coalesce" else None
        return second if self._fit(first, second, file) in {_FITS, _CONVERTS} else first

    def _overloaded(self, site: _Site, operands: List[Optional[CsType]], operator: str) -> Optional[CsType]:
        """What an operator gives that the class of an operand declares."""
        for operand in operands:
            if operand is None or operand.dims or operand.name[0] in ".<'?":
                continue
            matches = self._choose(
                site, self._methods(operand, "operator " + operator, site.file), [_Argument(t) for t in operands], [])
            results = {self._filled(self._signature(m.method.function)[1], m.variables) for m in matches}
            if len(results) == 1:
                return results.pop()
        return None

    @staticmethod
    def _arithmetic(operands: List[Optional[CsType]], operator: str) -> Optional[CsType]:
        if operator == "+" and _STRING in operands:
            return _STRING
        if any(t is None for t in operands):
            return None
        names = [t.name for t in operands]
        if all(name in _WIDER for name in names):
            return CsType(next((wide for wide in (".Decimal", ".Double", ".Single", ".UInt64", ".Int64", ".UInt32")
                                if wide in names), ".Int32"))
        return operands[0] if names[0] == names[1] and names[0] != ".DateTime" else None

    # -- results -------------------------------------------------------------------------

    def edges(self, path: str, call: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The CALLS rows of one call the parser recorded in the file at *path*."""
        caller, targets = self.targets(path, call["csharp_call"])
        source = {"type": "file", "caller_name": Path(path).name, "caller_file_path": path, "caller_line_number": 0}
        if caller is not None:
            source.update(
                type="function", caller_label="Function", caller_name=caller["name"], caller_line_number=caller["line"])
        return [{
            **source,
            "called_name": target.name, "called_file_path": target.path, "called_line_number": target.line,
            "target_label": target.label, "line_number": call["line_number"], "args": call.get("args", []),
            "full_call_name": call.get("full_name", target.name),
            "confidence": 0.95 if target.exact else 0.72,
            "confidence_label": "EXTRACTED" if target.exact else "INFERRED",
            "resolution_tier": 3 if target.exact else 4,
            "may_run_instead": not target.exact,
        } for target in targets]

    def called_value(self, path: str, call: Dict[str, Any]) -> Optional[str]:
        """"parameter" when *call* runs the delegate a variable holds; the caller's parameters tell whether it is one."""
        file = self._files.get(path)
        facts = file.scopes["calls"].get(call["csharp_call"]) if file else None
        if facts is None or facts["expression"]["kind"] != "invoke" or facts["expression"].get("receiver") is not None:
            return None
        return "parameter" if self._visible(self._site(file, facts), facts["expression"]["name"]) else None

    def targets(self, path: str, key: int) -> Tuple[Optional[Dict[str, Any]], List[Target]]:
        """The node a call is made from (None for the file) and what it reaches."""
        file = self._files.get(path)
        facts = file.scopes["calls"].get(key) if file else None
        if facts is None:
            return None, []
        expression = facts["expression"]
        if expression["kind"] == "new":
            return facts["caller"], self._type_target(self._result(file, key, 0), file)
        matches = self._reached(file, key, 0)
        if any(m.method.function.file.is_library for m in matches):
            matches = []
        if not matches and expression["kind"] == "construct" and expression["of"] == "base":
            declared = self._declared(facts["owner"], file)
            return facts["caller"], self._type_target(self._base(declared, file) if declared else None, file)
        if not matches:
            return facts["caller"], self._implementations(file, key, facts) if expression["kind"] == "invoke" else []
        if len(matches) > MAX_OVERLOADS:
            return facts["caller"], []
        result: List[Target] = []
        for match in matches:
            result.append(self._target(match.method.function, exact=len(matches) == 1))
            if not expression.get("base"):
                result.extend(self._replacements(match.method, file))
        return facts["caller"], list(dict.fromkeys(result))

    def _type_target(self, of: Optional[CsType], file: _File) -> List[Target]:
        declared = self._declared(of.name, file) if of is not None and not of.dims else None
        if declared is None or declared.file.is_library or declared.label not in {"Class", "Struct", "Record"}:
            return []
        name = declared.facts["name"]
        part, facts = next((p for p in declared.parts if Path(p[0].path).stem == name), declared.parts[0])
        return [Target(part.path, name, facts["line"], declared.label)]

    @staticmethod
    def _target(function: _Function, exact: bool = True) -> Target:
        return Target(function.file.path, function.facts["name"], function.facts["line"], "Function", exact)

    def _subtypes_of(self, name: str, file: _File) -> List[_Type]:
        """The declared types that extend or implement *name*, which may be a library's."""
        if self._subtypes is None:
            self._subtypes = defaultdict(list)
            for declared in (t for found in self._types.values() for t in found):
                if not declared.file.is_library:
                    for base in self._supertypes(self._itself(declared), declared.file)[1:]:
                        self._subtypes[self._declared(base.name, declared.file) or base.name].append(declared)
        return self._subtypes.get(self._declared(name, file) or name, [])

    def _replacements(self, method: _Method, file: _File) -> List[Target]:
        """The methods of subtypes that may run instead of *method*."""
        function = method.function
        if method.extends or not function.facts["overridable"] or method.receiver is None or function.owner is None:
            return []
        result = []
        for declared in self._subtypes_of(method.receiver.name, file):
            base = next((t for t in self._supertypes(self._itself(declared), declared.file) if t.name == function.owner.fqn), None)
            if base is None:
                continue
            variables = dict(zip(function.owner.params, base.args))
            wanted = [self._filled(p, variables) for p in self._signature(function)[0]]
            own = {param: CsType("'" + param) for param in declared.params}
            for other in declared.methods.get(function.facts["name"], ()):
                if other is function or other.facts["abstract"] or other.facts["static"] or (
                    function.owner.label != "Interface" and not other.facts["override"]
                ):
                    continue
                actual = [self._filled(p, own) for p in self._signature(other)[0]]
                if len(actual) == len(wanted) and all(
                    a is None or b is None or a.name[0] in "'?" or b.name[0] in "'?" or (a.name, a.dims) == (b.name, b.dims)
                    for a, b in zip(actual, wanted)
                ):
                    result.append(self._target(other, exact=False))
        return result

    def _implementations(self, file: _File, key: int, facts: Dict[str, Any]) -> List[Target]:
        """The methods that may run when a library's type is called, such as `IDisposable.Dispose()`.

        None for an object, which every class is, or a type that many classes implement."""
        expression, site = facts["expression"], self._site(file, facts)
        if expression["base"] or expression["receiver"] is None:
            return []
        receiver = self._value(site, expression["receiver"], 0)
        if receiver is None or receiver.dims or receiver.name[0] != "." or receiver == _OBJECT:
            return []
        args = self._arguments(site, expression, 0)
        result = []
        for declared in self._subtypes_of(receiver.name, file):
            methods = [m for m in self._methods(self._itself(declared), expression["name"], file, explicit=True)
                       if m.function.owner is declared and not m.function.facts["static"] and not m.function.facts["abstract"]]
            result.extend(self._target(m.method.function, exact=False) for m in self._choose(site, methods, args, [])[:1])
        return result if len(result) <= MAX_LIBRARY_IMPLEMENTATIONS else []
