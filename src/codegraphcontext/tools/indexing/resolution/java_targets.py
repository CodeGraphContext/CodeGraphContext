# src/codegraphcontext/tools/indexing/resolution/java_targets.py
"""Which method or class a Java call reaches, from the types the code declares.

The parser records declarations, variables and calls (``languages/java_scopes.py``). Here
the receiver and the arguments of a call are typed from those facts, across files, and the
method is chosen the way Java does it: looked up along the receiver's supertypes, then
among its overloads by the number and types of the arguments. A call without a receiver
belongs to the innermost enclosing class that has a method of that name.

Nothing is guessed. A type that cannot be worked out is None. Such an argument fits any
parameter, but where it would decide between two overloads the call stays unresolved.

A call on a type that another JVM language declares is left to the general resolution.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

#: Nested evaluations followed for one value; a chained call takes two.
MAX_DEPTH = 200
#: With more classes than this behind a library type, a call on it says too little about which one runs.
MAX_LIBRARY_IMPLEMENTATIONS = 10
_JVM_LANGUAGES = frozenset({"kotlin", "scala", "groovy"})

_OBJECT = "java.lang.Object"
_STRING = "java.lang.String"
_WIDER = {
    "byte": ("short", "int", "long", "float", "double"), "short": ("int", "long", "float", "double"),
    "char": ("int", "long", "float", "double"), "int": ("long", "float", "double"),
    "long": ("float", "double"), "float": ("double",), "double": (), "boolean": (),
}
_BOXES = {
    "byte": "java.lang.Byte", "short": "java.lang.Short", "char": "java.lang.Character", "int": "java.lang.Integer",
    "long": "java.lang.Long", "float": "java.lang.Float", "double": "java.lang.Double", "boolean": "java.lang.Boolean",
}
_UNBOXED = {box: primitive for primitive, box in _BOXES.items()}
_VALUE_SUPERS = frozenset({_OBJECT, "java.lang.Comparable", "java.io.Serializable"})
#: JDK types whose supertypes are all listed, so "is not a" can be told from "do not know".
_JDK_SUPERS = {
    _OBJECT: frozenset(), _STRING: _VALUE_SUPERS | {"java.lang.CharSequence"},
    "java.lang.Boolean": _VALUE_SUPERS, "java.lang.Character": _VALUE_SUPERS,
    **dict.fromkeys(("java.lang.Comparable", "java.lang.CharSequence", "java.lang.Cloneable", "java.lang.Iterable",
                     "java.lang.Runnable", "java.lang.AutoCloseable", "java.lang.Appendable", "java.io.Serializable"),
                    frozenset()),
    "java.io.Closeable": frozenset({"java.lang.AutoCloseable"}), "java.io.Flushable": frozenset(),
    **dict.fromkeys(("java.lang.StringBuilder", "java.lang.StringBuffer"),
                    _VALUE_SUPERS | {"java.lang.CharSequence", "java.lang.Appendable"}),
    "java.lang.Class": frozenset({
        _OBJECT, "java.io.Serializable", "java.lang.reflect.Type", "java.lang.reflect.GenericDeclaration",
        "java.lang.reflect.AnnotatedElement", "java.lang.constant.Constable", "java.lang.invoke.TypeDescriptor",
        "java.lang.invoke.TypeDescriptor.OfField",
    }),
    **{_BOXES[p]: _VALUE_SUPERS | {"java.lang.Number"} for p in ("byte", "short", "int", "long", "float", "double")},
}
#: JDK classes nothing can extend.
_FINAL = frozenset({
    _STRING, "java.lang.Class", "java.lang.StringBuilder", "java.lang.StringBuffer", *_BOXES.values(),
})
_JAVA_LANG = frozenset(
    "Appendable ArithmeticException ArrayIndexOutOfBoundsException AssertionError AutoCloseable Boolean Byte "
    "CharSequence Character Class ClassCastException ClassLoader ClassNotFoundException CloneNotSupportedException "
    "Cloneable Comparable Double Enum Error Exception Float IllegalAccessException IllegalArgumentException "
    "IllegalStateException IndexOutOfBoundsException InstantiationException Integer InterruptedException Iterable "
    "LinkageError Long Math NoSuchFieldException NoSuchMethodException NullPointerException Number "
    "NumberFormatException Object Process Readable Record ReflectiveOperationException Runnable Runtime "
    "RuntimeException SecurityException Short StackTraceElement StrictMath String StringBuffer StringBuilder System "
    "Thread ThreadLocal Throwable UnsupportedOperationException Void".split())
#: Methods every object has, with the same return type everywhere.
_OBJECT_RETURNS = {("toString", 0): _STRING, ("hashCode", 0): "int", ("equals", 1): "boolean"}
_STRING_RETURNS = {
    **dict.fromkeys(("length", "indexOf", "lastIndexOf", "compareTo", "compareToIgnoreCase", "codePointAt"), "int"),
    **dict.fromkeys(("isEmpty", "isBlank", "contains", "startsWith", "endsWith", "equalsIgnoreCase", "matches"), "boolean"),
    **dict.fromkeys(("substring", "trim", "strip", "toLowerCase", "toUpperCase", "replace", "replaceAll",
                     "replaceFirst", "concat", "intern", "repeat", "valueOf", "format", "join"), _STRING),
    "charAt": "char", "toCharArray": "char[]", "split": _STRING + "[]", "getBytes": "byte[]",
}
#: JDK generic types that hold values of their first type argument.
_CONTAINERS = frozenset({
    "java.lang.Iterable", "java.util.Collection", "java.util.List", "java.util.Set", "java.util.Queue",
    "java.util.Deque", "java.util.SortedSet", "java.util.NavigableSet", "java.util.ArrayList", "java.util.LinkedList",
    "java.util.HashSet", "java.util.LinkedHashSet", "java.util.TreeSet", "java.util.ArrayDeque", "java.util.Iterator",
    "java.util.ListIterator", "java.util.Optional", "java.util.stream.Stream",
})
#: What the names of all types in java.util.function end with.
_FUNCTIONAL = ("Function", "Consumer", "Predicate", "Supplier", "Operator")
_MAPS = frozenset({
    "java.util.Map", "java.util.HashMap", "java.util.LinkedHashMap", "java.util.TreeMap", "java.util.SortedMap",
    "java.util.NavigableMap", "java.util.concurrent.ConcurrentMap", "java.util.concurrent.ConcurrentHashMap",
})
_GIVES_ELEMENT = frozenset({
    "get", "next", "previous", "remove", "getFirst", "getLast", "removeFirst", "removeLast", "peek", "poll", "pop",
    "element", "first", "last", "orElse", "orElseThrow", "orElseGet",
})
_GIVES_SAME = frozenset({"filter", "sorted", "distinct", "limit", "skip", "peek", "takeWhile", "dropWhile"})
_TAKES_ELEMENT = frozenset({
    "forEach", "forEachOrdered", "filter", "map", "mapToInt", "mapToLong", "mapToDouble", "flatMap", "anyMatch",
    "allMatch", "noneMatch", "peek", "removeIf", "ifPresent", "takeWhile", "dropWhile",
})
_COMPARES_ELEMENTS = frozenset({"sort", "sorted", "min", "max", "reduce"})


@dataclass(frozen=True)
class JavaType:
    """A type by qualified name; for a primitive, its keyword."""
    name: str
    args: Tuple[Optional["JavaType"], ...] = ()
    dims: int = 0

    @property
    def is_primitive(self) -> bool:
        return self.dims == 0 and self.name in _WIDER

    def resized(self, by: int) -> "JavaType":
        return JavaType(self.name, self.args, self.dims + by)


_NULL = JavaType("<null>")
#: A lambda or a method reference: fits any interface, says nothing about which.
_FUNCTION = JavaType("<function>")
Variables = Dict[str, Optional[JavaType]]

# How an argument fits a parameter.
_FITS, _BOXED, _NO, _UNKNOWN = 1, 2, 0, -1


@dataclass(eq=False)
class _File:
    path: str
    root: str  # the source root the package directories start in
    repo: Optional[str]
    package: str
    scopes: Dict[str, Any]
    imports: Dict[str, str] = field(default_factory=dict)
    wildcards: List[str] = field(default_factory=list)
    static_members: List[Tuple[str, str]] = field(default_factory=list)  # (type, member or "*")
    bindings: Dict[str, List[Dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    nodes: Set[Tuple[str, int]] = field(default_factory=set)  # (name, line) of the declarations in the graph

    def node(self, facts: Dict[str, Any]) -> Tuple[str, int]:
        """The name and line the graph has a declaration under.

        A SCIP index may leave out annotations above the name, and calls a constructor <init>."""
        lines = range(facts["line"], facts["name_line"] + 1)
        under = ((name, line) for name in (facts["name"], "<init>") for line in lines)
        return next((node for node in under if node in self.nodes), (facts["name"], facts["line"]))


@dataclass(eq=False)
class _Type:
    file: _File
    facts: Dict[str, Any]
    methods: Dict[str, List[Dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    constructors: List[Dict[str, Any]] = field(default_factory=list)
    fields: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def fqn(self) -> str:
        return self.facts["fqn"]


@dataclass(frozen=True)
class Target:
    """What a call reaches. *exact* is False for an implementation the call may run."""
    path: str
    name: str
    line: int
    label: str
    exact: bool = True


@dataclass(eq=False)
class _Method:
    owner: _Type
    facts: Dict[str, Any]
    params: List[Optional[JavaType]]
    variables: Variables  # type parameters of the owner, as the receiver fixes them
    receiver: JavaType


@lru_cache(maxsize=8192)
def _parse_type(text: str) -> Tuple[str, Tuple[str, ...], int]:
    """`Map<K, List<V>>[]` -> ("Map", ("K", "List<V>"), 1)"""
    text = re.sub(r"@[\w.]+(?:\([^)]*\))?\s*", "", text or "").strip()
    text = re.sub(r"^\?\s*extends\s+", "", text)
    dims = 0
    while text.endswith("]") and "[" in text:
        text, dims = text[:text.rindex("[")].rstrip(), dims + 1
    start = text.find("<")
    if start < 0:
        return re.sub(r"\s+", "", text), (), dims
    args, depth, current = [], 0, ""
    end = len(text)
    for index in range(start + 1, len(text)):
        char = text[index]
        if char == ">" and depth == 0:
            end = index
            break
        if char == "," and depth == 0:
            args.append(current.strip())
            current = ""
            continue
        depth += (char == "<") - (char == ">")
        current += char
    if current.strip():
        args.append(current.strip())
    rest = text[end + 1:].strip()  # `Outer<T>.Inner`
    if rest.startswith("."):
        name, inner_args, _ = _parse_type(text[:start].strip() + rest)
        return name, inner_args, dims
    return re.sub(r"\s+", "", text[:start]), tuple(args), dims


class JavaTargets:
    """Call targets for one link run, built from the run's parsed files."""

    def __init__(self, all_file_data: Iterable[Dict[str, Any]]):
        self._files: Dict[str, _File] = {}
        self._types: Dict[str, List[_Type]] = defaultdict(list)
        self._packages: Set[str] = set()
        self._foreign: Set[str] = set()  # types declared in Kotlin, Scala, …
        for data in all_file_data:
            if data.get("lang") == "java" and data.get("java_scopes"):
                self._add(data)
            elif data.get("lang") in _JVM_LANGUAGES:
                package = data.get("package_name") or data.get("package")
                self._foreign.update(
                    f"{package}.{item['name']}" if package else item["name"]
                    for kind in ("classes", "interfaces", "traits", "objects", "enums") for item in data.get(kind, ()))
        self._declared_cache: Dict[Tuple[str, str], Optional[_Type]] = {}
        self._qualified: Dict[Tuple[str, str, Optional[str]], Optional[str]] = {}
        self._supertypes_cache: Dict[Tuple[JavaType, str], List[JavaType]] = {}
        self._calls: Dict[Tuple[str, int], Tuple[Optional[_Method], Optional[JavaType]]] = {}
        self._undecided: Set[Tuple[str, int]] = set()  # calls that several overloads may take
        self._subtypes: Optional[Dict[Any, List[_Type]]] = None

    # -- index ---------------------------------------------------------------------------

    def _add(self, data: Dict[str, Any]) -> None:
        scopes = data["java_scopes"]
        package = data.get("package_name") or ""
        folder = Path(data["path"]).parent.as_posix()
        suffix = "/" + package.replace(".", "/")
        root = folder[:-len(suffix)] if package and folder.endswith(suffix) else folder
        file = _File(data["path"], root, data.get("repo_path"), package, scopes)
        file.nodes.update(
            (node["name"], node["line_number"])
            for kind in ("functions", "classes", "interfaces", "enums", "records") for node in data.get(kind, ()))
        for item in data.get("imports", []):
            name = item.get("name") or ""
            owner, _, last = name.rpartition(".")
            if item.get("is_static"):
                file.static_members.append((owner, last))
            elif last == "*":
                file.wildcards.append(owner)
            else:
                file.imports[last] = name
        types = {}
        for facts in scopes["types"]:
            types[facts["fqn"]] = _Type(file, facts)
            self._types[facts["fqn"]].append(types[facts["fqn"]])
        for facts in scopes["functions"]:
            if facts["owner"] in types:
                owner = types[facts["owner"]]
                (owner.constructors if facts["constructor"] else owner.methods[facts["name"]]).append(facts)
        for binding in scopes["bindings"]:
            if binding["field_of"] in types:
                types[binding["field_of"]].fields[binding["name"]] = binding
            file.bindings[binding["name"]].append(binding)
        self._files[file.path] = file
        self._packages.add(package)

    def _declared(self, name: Optional[str], file: _File) -> Optional[_Type]:
        """The repository's declaration of *name*, as *file* sees it."""
        if name not in self._types:
            return None
        key = (name, file.path)
        if key not in self._declared_cache:
            found = [t for t in self._types[name] if t.file.repo == file.repo]
            for closer in (lambda t: t.file is file, lambda t: t.file.root == file.root):
                # Another source root may hold a class of the same name, such as a test double.
                found = [t for t in found if closer(t)] or found
            self._declared_cache[key] = found[0] if len(found) == 1 else None
        return self._declared_cache[key]

    # -- types ---------------------------------------------------------------------------

    def _outward(self, owner: Optional[str], file: _File) -> Iterable[_Type]:
        """The type *owner* and the types it is written in, innermost first."""
        current = self._declared(owner, file)
        while current is not None:
            yield current
            current = self._declared(current.facts["outer"], file)

    def _qualify(self, name: str, file: _File, owner: Optional[str]) -> Optional[str]:
        key = (name, file.path, owner)
        if key not in self._qualified:
            self._qualified[key] = None  # a type that is looked up through itself
            self._qualified[key] = self._find_qualified(name, file, owner)
        return self._qualified[key]

    def _find_qualified(self, name: str, file: _File, owner: Optional[str]) -> Optional[str]:
        head, _, rest = name.partition(".")
        if rest:
            if head[:1].islower():  # a package
                return name
            outer = self._qualify(head, file, owner)
            return f"{outer}.{rest}" if outer else None
        for scope in self._outward(owner, file):
            if scope.facts["name"] == name:
                return scope.fqn
            for base in self._supertypes(JavaType(scope.fqn), file):
                if self._declared(f"{base.name}.{name}", file):
                    return f"{base.name}.{name}"
        if name in file.imports:
            return file.imports[name]
        for type_name, member in file.static_members:
            if member in (name, "*") and self._declared(f"{type_name}.{name}", file):
                return f"{type_name}.{name}"
        local = f"{file.package}.{name}" if file.package else name
        if self._declared(local, file) or local in self._foreign:
            return local
        on_demand = [f"{package}.{name}" for package in file.wildcards]
        declared = [c for c in on_demand if self._declared(c, file) or c in self._foreign]
        if declared:
            return declared[0] if len(declared) == 1 else None
        if name in _JAVA_LANG:
            return f"java.lang.{name}"
        # The packages of this repository are known not to have it.
        library = [c for c, package in zip(on_demand, file.wildcards) if package not in self._packages]
        known = [
            c for c in library if c in _CONTAINERS or c in _MAPS or c == "java.util.Comparator"
            or c.startswith("java.util.function.") and name.endswith(_FUNCTIONAL)
        ]
        library = known or library
        return library[0] if len(library) == 1 else None

    def _type(self, text: str, file: _File, owner: Optional[str], variables: Variables) -> Optional[JavaType]:
        if text == _NULL.name:
            return _NULL
        name, args, dims = _parse_type(text)
        if not name or name.startswith("?"):
            return None
        if name in variables:
            known = variables[name]
            return known.resized(dims) if known else None
        if name in _WIDER or name == "void":
            return JavaType(name, (), dims)
        qualified = self._qualify(name, file, owner)
        if not qualified:
            return None
        return JavaType(qualified, tuple(self._type(arg, file, owner, variables) for arg in args), dims)

    def _bounds(self, params: Dict[str, str], file: _File, owner: Optional[str], known: Variables) -> Variables:
        """Type parameters as the types their bounds allow for certain."""
        result: Variables = dict(known)
        for name, bound in params.items():
            result[name] = JavaType(_OBJECT)  # `T extends Comparable<T>`
            result[name] = self._type(bound, file, owner, result)
        return result

    def _variables(self, declared: _Type, args: Sequence[Optional[JavaType]]) -> Variables:
        params = declared.facts["type_params"]
        result = self._bounds(params, declared.file, declared.facts["outer"], {})
        if len(args) == len(params):
            result.update(zip(params, args))
        return result

    def _supertypes(self, of: JavaType, file: _File) -> List[JavaType]:
        """*of* and everything it extends or implements, nearest first, with type arguments."""
        key = (of, file.path)
        if key not in self._supertypes_cache:
            self._supertypes_cache[key] = [of]
            found: Dict[str, JavaType] = {}
            queue = [of]
            while queue:
                current = queue.pop(0)
                if current.name in found:
                    continue
                found[current.name] = current
                declared = self._declared(current.name, file)
                if declared is not None:
                    variables = self._variables(declared, current.args)
                    bases = (
                        self._type(base, declared.file, declared.facts["outer"], variables)
                        for base in declared.facts["bases"]
                    )
                    queue.extend(base for base in bases if base)
            self._supertypes_cache[key] = list(found.values())
        return self._supertypes_cache[key]

    def _knows_supertypes(self, of: JavaType, file: _File) -> bool:
        for current in self._supertypes(of, file):
            declared = self._declared(current.name, file)
            if declared is None and current.name not in _JDK_SUPERS:
                return False
            if declared is not None and any(
                self._type(base, declared.file, declared.facts["outer"], {}) is None
                for base in declared.facts["bases"]
            ):
                return False
        return True

    def _fit(self, actual: Optional[JavaType], formal: Optional[JavaType], file: _File) -> int:
        if actual is None or formal is None:
            return _UNKNOWN
        if actual == _FUNCTION:
            declared = self._declared(formal.name, file)
            impossible = formal.dims or formal.is_primitive or formal.name in _JDK_SUPERS or (
                declared is not None and declared.facts["label"] != "Interface")
            return _NO if impossible else _UNKNOWN
        if (actual.name, actual.dims) == (formal.name, formal.dims):
            return _FITS
        if actual == _NULL:
            return _NO if formal.is_primitive else _FITS
        if actual.is_primitive:
            if formal.is_primitive:
                return _FITS if formal.name in _WIDER[actual.name] else _NO
            boxed = self._fit(JavaType(_BOXES[actual.name]), formal, file)
            return _BOXED if boxed == _FITS else boxed
        if formal.is_primitive:
            unboxed = _UNBOXED.get(actual.name) if not actual.dims else None
            return _BOXED if unboxed and (unboxed == formal.name or formal.name in _WIDER[unboxed]) else _NO
        if formal.name == _OBJECT and formal.dims <= actual.dims and not (
            formal.dims == actual.dims and actual.name in _WIDER
        ):
            return _FITS
        if formal.name in _FINAL and not formal.dims:
            return _NO
        if actual.dims or formal.dims:
            if actual.dims == formal.dims and actual.name not in _WIDER and formal.name not in _WIDER:
                return self._fit(JavaType(actual.name, actual.args), JavaType(formal.name, formal.args), file)
            if not formal.dims and formal.name in {"java.lang.Cloneable", "java.io.Serializable"}:
                return _FITS
            return _NO
        supertypes = self._supertypes(actual, file)
        if any(formal.name == t.name or formal.name in _JDK_SUPERS.get(t.name, ()) for t in supertypes):
            return _FITS
        if self._declared(formal.name, file) and not self._declared(actual.name, file):
            return _NO  # a library type does not extend one of ours
        return _NO if self._knows_supertypes(actual, file) else _UNKNOWN

    # -- members -------------------------------------------------------------------------

    def _methods(self, of: JavaType, name: str, file: _File) -> List[_Method]:
        found: List[_Method] = []
        if of.dims:  # an array has none of its elements' methods
            return found
        for current in self._supertypes(of, file):
            declared = self._declared(current.name, file)
            if declared is None:
                continue
            for facts in declared.methods.get(name, ()):
                variables = self._variables(declared, current.args)
                scope = self._bounds(facts["type_params"], declared.file, declared.fqn, variables)
                params = [self._type(text, declared.file, declared.fqn, scope) for text in facts["params"]]
                overridden = any(
                    len(m.params) == len(params) and all(
                        a is not None and b is not None and (a.name, a.dims) == (b.name, b.dims)
                        for a, b in zip(m.params, params))
                    for m in found
                )
                if not overridden:
                    found.append(_Method(declared, facts, params, variables, of))
        return found

    def _choose(self, methods: List[_Method], args: List[Optional[JavaType]], file: _File) -> Optional[_Method]:
        """The overload Java picks for *args*, or None when a missing type leaves it open."""
        count = len(args)
        options = [(m, m.params) for m in methods if len(m.params) == count]
        spread = [
            (m, m.params[:-1] + [m.params[-1] and m.params[-1].resized(-1)] * (count - len(m.params) + 1))
            for m in methods if m.facts["varargs"] and count >= len(m.params) - 1
        ]
        if len({id(m) for m, _ in options + spread}) == 1:
            return (options or spread)[0][0]  # the code compiles, so it is this one
        for group in (options, spread):
            fits = [(m, params, [self._fit(a, p, file) for a, p in zip(args, params)]) for m, params in group]
            fits = [option for option in fits if _NO not in option[2]]
            if not fits:
                continue
            if len(fits) == 1:
                return fits[0][0]
            deciding = [
                i for i in range(count)
                if len({params[i] and (params[i].name, params[i].dims) for _, params, _ in fits}) > 1
            ]
            # No overload is more specific than one that takes exactly the argument's type.
            exact = [m for m, params, _ in fits if all(
                args[i] and params[i] and (args[i].name, args[i].dims) == (params[i].name, params[i].dims)
                for i in deciding)]
            if len(exact) == 1:
                return exact[0]
            if any(fit[i] == _UNKNOWN for _, _, fit in fits for i in deciding):
                return None
            if any(_BOXED not in fit for _, _, fit in fits):
                fits = [option for option in fits if _BOXED not in option[2]]
            best = [
                m for m, params, _ in fits
                if all(all(self._fit(a, b, file) == _FITS for a, b in zip(params, other)) for _, other, _ in fits)
            ]
            return best[0] if len(best) == 1 else None
        return None

    def _returned(self, method: _Method, args: List[Optional[JavaType]]) -> Optional[JavaType]:
        facts, declared = method.facts, method.owner
        variables = self._bounds(facts["type_params"], declared.file, declared.fqn, method.variables)
        inferred: Variables = {}

        def match(formal: str, actual: Optional[JavaType]) -> None:
            name, formal_args, dims = _parse_type(formal)
            if actual is None or actual in (_NULL, _FUNCTION) or actual.dims < dims:
                return
            if name in facts["type_params"]:
                element = actual.resized(-dims)
                inferred.setdefault(name, JavaType(_BOXES[element.name]) if element.is_primitive else element)
            elif len(formal_args) == len(actual.args):
                for formal_arg, actual_arg in zip(formal_args, actual.args):
                    match(formal_arg, actual_arg)

        for formal, actual in zip(facts["params"], args):
            match(formal, actual)
        return self._type(facts["returns"], declared.file, declared.fqn, {**variables, **inferred})

    def _field(self, of: Optional[JavaType], name: str, file: _File) -> Optional[JavaType]:
        if of is None:
            return None
        if of.dims:
            return JavaType("int") if name == "length" else None
        for current in self._supertypes(of, file):
            declared = self._declared(current.name, file)
            if declared is not None and name in declared.fields:
                return self._type(
                    declared.fields[name]["type"], declared.file, declared.fqn, self._variables(declared, current.args))
        return None

    def _element(self, of: Optional[JavaType], file: _File) -> Optional[JavaType]:
        if of is None:
            return None
        if of.dims:
            return of.resized(-1)
        for current in self._supertypes(of, file):
            if current.name in _CONTAINERS:
                return current.args[0] if current.args else None
        return None

    # -- expressions ---------------------------------------------------------------------

    def _call(self, file: _File, key: int, depth: int) -> Tuple[Optional[_Method], Optional[JavaType]]:
        """The method a call reaches (None for `new`) and the type of its value."""
        cache_key = (file.path, key)
        if cache_key not in self._calls:
            facts = file.scopes["calls"].get(key)
            if facts is None or depth > MAX_DEPTH:
                return None, None
            self._calls[cache_key] = (None, None)  # a value that depends on itself
            self._calls[cache_key] = self._evaluate_call(file, key, facts, depth)
        return self._calls[cache_key]

    def _evaluate_call(
        self, file: _File, key: int, facts: Dict[str, Any], depth: int,
    ) -> Tuple[Optional[_Method], Optional[JavaType]]:
        expression = facts["expression"]
        if expression["kind"] == "new":
            outer = self._value(file, facts, expression["outer"], depth + 1)
            for holder in self._supertypes(outer, file) if outer else ():
                inner = f"{holder.name}.{_parse_type(expression['type'])[0]}"
                if self._declared(inner, file):
                    return None, JavaType(inner)
            return None, self._type(expression["type"], file, facts["owner"], self._scope_variables(file, facts))
        args = [self._value(file, facts, argument, depth + 1) for argument in expression["args"]]
        if expression["kind"] == "construct":
            return self._constructor(file, key, facts, args)
        name = expression["name"]
        if expression["receiver"] is not None:
            receiver = self._value(file, facts, expression["receiver"], depth + 1)
            methods = self._methods(receiver, name, file) if receiver else []
        else:
            receiver, methods = None, []
            for scope in self._outward(facts["owner"], file):
                methods = self._methods(JavaType(scope.fqn), name, file)
                if methods:
                    break
            else:
                methods = [
                    m for type_name, member in file.static_members if member in (name, "*")
                    for m in self._methods(JavaType(type_name), name, file)
                ]
        method = self._choose(methods, args, file)
        if method is not None:
            return method, self._returned(method, args)
        if methods:
            self._undecided.add((file.path, key))
        return None, self._library_result(receiver, name, len(args), file)

    def _constructor(
        self, file: _File, key: int, facts: Dict[str, Any], args: List[Optional[JavaType]],
    ) -> Tuple[Optional[_Method], Optional[JavaType]]:
        """The constructor `this(…)`, `super(…)` or an enum constant runs; the class, if it declares none."""
        declared = self._declared(facts["owner"], file)
        if declared is not None and facts["expression"]["of"] == "super":
            bases = (self._declared(t.name, file) for t in self._supertypes(JavaType(declared.fqn), file)[1:])
            declared = next((t for t in bases if t is not None and t.facts["label"] != "Interface"), None)
        if declared is None:
            return None, None
        of = JavaType(declared.fqn)
        if not declared.constructors:
            return None, of if facts["expression"]["of"] == "super" else None
        variables = self._variables(declared, ())
        method = self._choose([
            _Method(declared, constructor, self._parameters(declared, constructor, variables), variables, of)
            for constructor in declared.constructors
        ], args, file)
        if method is None:
            self._undecided.add((file.path, key))
        return method, None

    def _library_result(self, receiver: Optional[JavaType], name: str, count: int, file: _File) -> Optional[JavaType]:
        """What a JDK method returns, for the few that calls are commonly chained on."""
        text = _OBJECT_RETURNS.get((name, count))
        if text is None and receiver is not None and receiver.name == _STRING:
            text = _STRING_RETURNS.get(name)
        if text is None and receiver is not None and receiver.name == "java.lang.Class":
            text = _STRING if name in {"getName", "getSimpleName", "getTypeName", "getCanonicalName"} else None
        if text is not None:
            base, _, dims = _parse_type(text)
            return JavaType(base, (), dims)
        if receiver is None:
            return None
        if receiver.name in _UNBOXED:
            if name == "valueOf":
                return receiver
            if name.endswith("Value") and name[:-5] in _WIDER:
                return JavaType(name[:-5])
        if name == "getClass" and not count:
            return JavaType("java.lang.Class", (receiver,))
        if receiver.name in _MAPS and len(receiver.args) == 2:
            key, value = receiver.args
            return {
                "get": value, "getOrDefault": value, "remove": value, "put": value, "computeIfAbsent": value,
                "values": JavaType("java.util.Collection", (value,)), "keySet": JavaType("java.util.Set", (key,)),
                "entrySet": JavaType("java.util.Set", (JavaType("java.util.Map.Entry", (key, value)),)),
            }.get(name)
        if receiver.name == "java.util.Map.Entry" and len(receiver.args) == 2:
            return {"getKey": receiver.args[0], "getValue": receiver.args[1]}.get(name)
        element = self._element(receiver, file)
        if element is None:
            return None
        if name in {"stream", "parallelStream"}:
            return JavaType("java.util.stream.Stream", (element,))
        if name in {"iterator", "listIterator"}:
            return JavaType("java.util.Iterator", (element,))
        if receiver.name == "java.util.stream.Stream":
            if name in _GIVES_SAME:
                return receiver
            if name in {"findFirst", "findAny", "min", "max"}:
                return JavaType("java.util.Optional", (element,))
            return JavaType("java.util.List", (element,)) if name == "toList" else None
        if receiver.name == "java.util.Optional" and name == "filter":
            return receiver
        return element if name in _GIVES_ELEMENT and receiver.name in _CONTAINERS else None

    def _scope_variables(self, file: _File, facts: Dict[str, Any]) -> Variables:
        return self._bounds(facts["type_params"], file, facts["owner"], {}) if facts["type_params"] else {}

    def _value(self, file: _File, facts: Dict[str, Any], expression: Optional[Dict[str, Any]],
               depth: int) -> Optional[JavaType]:
        """The type of an expression written where the call *facts* describes is."""
        if not expression or depth > MAX_DEPTH:
            return None
        kind = expression["kind"]
        if kind == "typed":
            return self._type(expression["type"], file, facts["owner"], self._scope_variables(file, facts))
        if kind == "call":
            return self._call(file, expression["key"], depth + 1)[1]
        if kind == "name":
            return self._name(file, facts, expression["name"], depth)
        if kind == "function":
            return _FUNCTION
        if kind == "class_literal":
            named = self._type(expression["type"], file, facts["owner"], self._scope_variables(file, facts))
            return JavaType("java.lang.Class", (named,))
        if kind == "field":
            if expression["name"] == "this":
                return self._value(file, facts, expression["of"], depth + 1)
            found = self._field(self._value(file, facts, expression["of"], depth + 1), expression["name"], file)
            return found or self._named_type(file, facts, expression)
        if kind == "element":
            return self._element(self._value(file, facts, expression["of"], depth + 1), file)
        if kind == "lambda_parameter":
            method, count = expression["method"], expression["count"]
            if (method in _TAKES_ELEMENT and count == 1) or method in _COMPARES_ELEMENTS:
                holder = self._value(file, facts, expression["of"], depth + 1)
                return self._element(holder, file) if holder and holder.name in _CONTAINERS else None
            return None
        if kind == "functional_parameter":  # `Function<Option, String> f = o -> …`
            holder = self._type(expression["type"], file, facts["owner"], self._scope_variables(file, facts))
            if holder and holder.args and (
                holder.name.startswith("java.util.function.") or holder.name == "java.util.Comparator"
            ):
                return holder.args[min(expression["index"], len(holder.args) - 1)]
            return None
        if kind == "either":
            return self._common([self._value(file, facts, option, depth + 1) for option in expression["options"]], file)
        if kind == "arithmetic":
            return self._arithmetic(
                expression["operator"], [self._value(file, facts, side, depth + 1) for side in expression["operands"]])
        return None

    def _named_type(self, file: _File, facts: Dict[str, Any], expression: Dict[str, Any]) -> Optional[JavaType]:
        """`a.b.Type` or `Outer.Inner`, where it stands for a type."""
        names = []
        while expression["kind"] == "field":
            names.append(expression["name"])
            expression = expression["of"]
        if expression["kind"] != "name":
            return None
        qualified = self._qualify(".".join([expression["name"], *reversed(names)]), file, facts["owner"])
        return JavaType(qualified) if qualified and self._declared(qualified, file) else None

    def _name(self, file: _File, facts: Dict[str, Any], name: str, depth: int) -> Optional[JavaType]:
        owner = self._declared(facts["owner"], file)
        if name == "this":
            return JavaType(owner.fqn) if owner else None
        if name == "super":
            supertypes = self._supertypes(JavaType(owner.fqn), file) if owner else []
            return supertypes[1] if len(supertypes) > 1 else None
        offset = facts["offset"]
        visible = [b for b in file.bindings.get(name, ()) if b["start"] <= offset <= b["end"]]
        if visible:
            binding = min(visible, key=lambda b: (b["end"] - b["start"], -b["start"]))
            if binding["type"]:
                return self._type(binding["type"], file, facts["owner"], self._scope_variables(file, facts))
            return self._value(file, {**facts, "offset": binding["start"] - 1}, binding["value"], depth + 1)
        for scope in self._outward(facts["owner"], file):
            found = self._field(JavaType(scope.fqn), name, file)
            if found:
                return found
        for type_name, member in file.static_members:
            found = self._field(JavaType(type_name), name, file) if member in (name, "*") else None
            if found:
                return found
        qualified = self._qualify(name, file, facts["owner"]) if name[:1].isupper() else None
        return JavaType(qualified) if qualified else None

    def _common(self, types: List[Optional[JavaType]], file: _File) -> Optional[JavaType]:
        """The type of `c ? a : b`: the wider of the two."""
        if any(t is None for t in types):
            return None
        first, second = types
        if first == second or second == _NULL:
            return first
        if first == _NULL or self._fit(first, second, file) == _FITS:
            return second
        return first if self._fit(second, first, file) == _FITS else None

    @staticmethod
    def _arithmetic(operator: str, operands: List[Optional[JavaType]]) -> Optional[JavaType]:
        if operator == "+" and any(t == JavaType(_STRING) for t in operands):
            return JavaType(_STRING)
        names = [_UNBOXED.get(t.name, t.name) if t and not t.dims else None for t in operands]
        if operator in {"<<", ">>", ">>>"}:
            names = names[:1]
        if any(name not in _WIDER for name in names):
            return None
        if "boolean" in names:
            return JavaType("boolean")
        return JavaType(next((wide for wide in ("double", "float", "long") if wide in names), "int"))

    # -- results -------------------------------------------------------------------------

    def edges(
        self, path: str, call: Dict[str, Any], diagnostics: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[List[Dict[str, Any]]]:
        """The CALLS rows of one call the parser recorded in the file at *path*.

        None when the call may reach a type of another language."""
        caller, targets = self.targets(path, call["java_call"])
        if self._foreign and not any(t.exact for t in targets) and self._leaves_java(path, call["java_call"]):
            return None
        if diagnostics is not None and (path, call["java_call"]) in self._undecided:
            diagnostics.append({
                "reason": "unresolved_overloaded_call", "caller_name": caller and caller["name"],
                "caller_file_path": path, "line_number": call["line_number"],
                "full_call_name": call.get("full_name"), "call_kind": "call",
            })
        source = {"type": "file", "caller_name": Path(path).name, "caller_file_path": path, "caller_line_number": 0}
        if caller is not None:
            name, line = self._files[path].node(caller)
            source.update(type="function", caller_label=caller["label"], caller_name=name, caller_line_number=line)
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

    def targets(self, path: str, key: int) -> Tuple[Optional[Dict[str, Any]], List[Target]]:
        """The node a call is made from (None for the file) and what it reaches."""
        file = self._files.get(path)
        facts = file.scopes["calls"].get(key) if file else None
        if facts is None:
            return None, []
        method, value = self._call(file, key, 0)
        if method is not None:
            replacements = [] if facts["expression"].get("super") else self._replacements(method, file)
            return facts["caller"], [self._target(method.owner, method.facts), *replacements]
        if facts["expression"]["kind"] == "invoke":
            return facts["caller"], self._implementations(file, key, facts)
        if value is not None:
            declared = self._declared(value.name, file)
            # `new Reader() {…}` on an interface runs no constructor of it.
            if declared is not None and declared.facts["label"] != "Interface":
                target = Target(declared.file.path, *declared.file.node(declared.facts), declared.facts["label"])
                return facts["caller"], [target]
        return facts["caller"], []

    def _leaves_java(self, path: str, key: int) -> bool:
        file = self._files[path]
        facts = file.scopes["calls"][key]
        expression = facts["expression"]
        if expression["kind"] == "construct":
            return False
        if expression["kind"] == "new":
            types = [self._call(file, key, 0)[1]]
        elif expression["receiver"] is not None:
            types = [self._value(file, facts, expression["receiver"], 0)]
        else:
            types = [JavaType(scope.fqn) for scope in self._outward(facts["owner"], file)]
        return any(
            current.name in self._foreign for of in types if of for current in self._supertypes(of, file))

    @staticmethod
    def _target(owner: _Type, facts: Dict[str, Any], exact: bool = True) -> Target:
        return Target(owner.file.path, *owner.file.node(facts), "Function", exact)

    def _subtypes_of(self, name: str, file: _File) -> List[_Type]:
        """The declared types that extend or implement *name*, which may be a library's."""
        if self._subtypes is None:
            self._subtypes = defaultdict(list)
            for declared in (t for found in self._types.values() for t in found):
                for base in self._supertypes(JavaType(declared.fqn), declared.file)[1:]:
                    self._subtypes[self._declared(base.name, declared.file) or base.name].append(declared)
        return self._subtypes.get(self._declared(name, file) or name, [])

    def _replacements(self, method: _Method, file: _File) -> List[Target]:
        """The methods of subtypes that may run instead of *method*."""
        if not method.facts["overridable"]:
            return []
        owner = method.owner
        result = []
        for declared in self._subtypes_of(method.receiver.name, file):
            base = next(
                (t for t in self._supertypes(JavaType(declared.fqn), declared.file) if t.name == owner.fqn), None)
            if base is None:
                continue
            wanted = self._parameters(owner, method.facts, self._variables(owner, base.args))
            for facts in declared.methods.get(method.facts["name"], ()):
                actual = self._parameters(declared, facts, self._variables(declared, ()))
                if facts is method.facts:  # declarations that extend each other
                    continue
                if facts["overridable"] and not facts["abstract"] and len(actual) == len(wanted) and all(
                    a is None or b is None or (a.name, a.dims) == (b.name, b.dims) for a, b in zip(actual, wanted)
                ):
                    result.append(self._target(declared, facts, exact=False))
        return result

    def _implementations(self, file: _File, key: int, facts: Dict[str, Any]) -> List[Target]:
        """The methods that may run when a library's type is called, such as `Iterator.next()`.

        None for an Object, which every class is, or a type that many classes implement: in a
        collections library, each `next()` would be linked to a hundred iterators."""
        expression = facts["expression"]
        if expression["super"] or (file.path, key) in self._undecided:
            return []
        receiver = (
            JavaType(facts["owner"]) if expression["receiver"] is None
            else self._value(file, facts, expression["receiver"], 0))
        if receiver is None or receiver.dims or receiver.name == _OBJECT:
            return []
        args = [self._value(file, facts, argument, 0) for argument in expression["args"]]
        result = []
        for declared in self._subtypes_of(receiver.name, file):
            for method in declared.methods.get(expression["name"], ()):
                params = self._parameters(declared, method, self._variables(declared, ()))
                # An argument may be of a type variable, and so wider than what this class takes for it.
                if method["overridable"] and not method["abstract"] and len(params) == len(args) and all(
                    self._fit(a, p, file) != _NO or self._fit(p, a, file) != _NO for a, p in zip(args, params)
                ):
                    result.append(self._target(declared, method, exact=False))
        return result if len(result) <= MAX_LIBRARY_IMPLEMENTATIONS else []

    def _parameters(self, owner: _Type, facts: Dict[str, Any], variables: Variables) -> List[Optional[JavaType]]:
        scope = self._bounds(facts["type_params"], owner.file, owner.fqn, variables)
        return [self._type(text, owner.file, owner.fqn, scope) for text in facts["params"]]
