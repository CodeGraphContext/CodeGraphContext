# src/codegraphcontext/tools/indexing/resolution/c_targets.py
"""Which function or class a C or C++ call reaches, from what the code declares.

The parsers record declarations, variables and calls (``languages/c_scopes.py``). Here the
receiver and the arguments of a call are typed from those facts, across files, and the
function is chosen the way the language does it: a member is looked up along the receiver's
bases, a plain name in the enclosing classes and namespaces, and the overload by the number
and types of the arguments. A call is linked to the definition, not to a prototype.

There is no compiler here, so two things are decided by the files themselves. Which of two
same-named declarations a file means follows from what it includes, and from where the
files are. When a name is defined once per platform, all of those definitions are linked.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

#: Nested evaluations followed for one value.
MAX_DEPTH = 60
#: More definitions of one function than this are not variants of it.
MAX_VARIANTS = 10
#: With more overrides than this, a virtual call says too little about which one runs.
MAX_OVERRIDES = 10
#: Files whose macros no other file sees.
_SOURCES = frozenset({".c", ".cc", ".cpp", ".cxx", ".c++"})

_INTEGERS = frozenset({
    "bool", "char", "short", "int", "long", "size_t", "ssize_t", "ptrdiff_t", "wchar_t", "char8_t", "char16_t",
    "char32_t", "unsigned", "signed", "intptr_t", "uintptr_t", "time_t", "off_t", "byte",
    *(f"{sign}int{bits}_t" for sign in ("", "u") for bits in (8, 16, 32, 64)),
})
_NUMBERS = _INTEGERS | {"float", "double"}
_POINTER_LIKE = frozenset({"unique_ptr", "shared_ptr", "optional", "reference_wrapper", "iterator"})
_CONTAINERS = frozenset({
    "vector", "list", "deque", "set", "array", "span", "initializer_list", "unordered_set", "multiset", "queue", "stack",
    "priority_queue", "forward_list", "basic_string", "string", "string_view", "basic_string_view",
})
_MAPS = frozenset({"map", "unordered_map", "multimap", "unordered_multimap"})
_GIVES_ELEMENT = frozenset({"at", "front", "back", "top"})
_GIVES_ITERATOR = frozenset({
    "begin", "end", "cbegin", "cend", "rbegin", "rend", "find", "lower_bound", "upper_bound", "insert", "erase",
})
_STRINGS = frozenset({"string", "string_view", "basic_string", "basic_string_view"})
_QUALIFIERS = re.compile(
    r"\b(?:const|volatile|struct|class|union|enum|typename|static|inline|constexpr|mutable|register|extern|restrict|"
    r"__restrict|consteval|constinit|thread_local)\b|\[\[.*?\]\]")


@dataclass(frozen=True)
class CType:
    """A type by name; *key* is set when the code declares it."""
    name: str
    args: Tuple[Optional["CType"], ...] = ()
    pointers: int = 0
    key: Optional[int] = None
    const: bool = field(default=False, compare=False)  # the object, behind any pointers

    def moved(self, by: int) -> "CType":
        return CType(self.name, self.args, self.pointers + by, self.key, self.const)

    def as_const(self, const: bool = True) -> "CType":
        return CType(self.name, self.args, self.pointers, self.key, True) if const and not self.const else self


#: `Widget &`, but not `Widget &&`
_FUNCTION = CType("<function>")
_NULL = CType("<null>")
#: A value whose type depends on a template parameter.
_DEPENDENT = CType("<dependent>")
Variables = Dict[str, Optional[CType]]

# How an argument fits a parameter, best first.
_EXACT, _CLOSE, _GENERIC, _CONVERTS, _UNKNOWN, _NO = range(6)


@dataclass(eq=False)
class _File:
    path: str
    repo: Optional[str]
    language: str
    scopes: Dict[str, Any]
    includes: List[str]
    bindings: Dict[str, List[Dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    aliases: Dict[str, List[Dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    namespaces: List[Dict[str, Any]] = field(default_factory=list)  # `using namespace …;`
    macros: Dict[str, List[Dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    types: List["_Type"] = field(default_factory=list)
    functions: List["_Function"] = field(default_factory=list)


@dataclass(eq=False)
class _Type:
    file: _File
    facts: Dict[str, Any]
    key: int
    members: Dict[str, List["_Function"]] = field(default_factory=lambda: defaultdict(list))
    fields: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.facts["name"]

    @property
    def path(self) -> Tuple[str, ...]:
        return tuple(self.facts["scope"]) + (self.name,)


@dataclass(eq=False)
class _Function:
    file: _File
    facts: Dict[str, Any]
    scope: Tuple[str, ...]
    owner: Optional[_Type] = None


@dataclass(frozen=True)
class Target:
    """What a call reaches. *exact* is False for a function the call may run."""
    path: str
    name: str
    line: int
    label: str
    exact: bool = True


@dataclass(eq=False)
class _Group:
    """One function: its declarations and its definitions."""
    declared: List[_Function]

    @property
    def first(self) -> _Function:
        return self.declared[0]

    @property
    def facts(self) -> Dict[str, Any]:
        return self.declared[0].facts

    @property
    def defined(self) -> List[_Function]:
        return [f for f in self.declared if f.facts["definition"]]

    def takes(self, count: int) -> bool:
        most = len(self.facts["params"])
        optional = max(f.facts["optional"] for f in self.declared)
        return most - optional <= count and (count <= most or any(f.facts["varargs"] for f in self.declared))


@lru_cache(maxsize=16384)
def _parse_type(text: str) -> Tuple[str, Tuple[str, ...], int]:
    """`const std::map<K, V*> *&` -> ("std::map", ("K", "V*"), 1)"""
    text = text.strip()
    if "<function>" in text or re.search(r"\(\s*[*&^]?\s*\)|\)\s*\(", text):
        return "<function>", (), 0
    args: List[str] = []
    start = text.find("<")
    if start > 0:
        depth, current, end = 0, "", len(text)
        for index in range(start + 1, len(text)):
            char = text[index]
            if char == ">" and depth == 0:
                end = index
                break
            if char == "," and depth == 0:
                args.append(current.strip())
                current = ""
                continue
            depth += (char in "<(") - (char in ">)")
            current += char
        if current.strip():
            args.append(current.strip())
        rest = text[end + 1:]
        if rest.lstrip().startswith("::"):  # `A<T>::B`
            name, inner, pointers = _parse_type(_strip_arguments(text))
            return name, inner, pointers
        text = text[:start] + " " + rest
    pointers = text.count("*") + text.count("[")
    text = re.sub(r"[*&]|\[[^\]]*\]|\.\.\.", " ", text)
    name = " ".join(_QUALIFIERS.sub(" ", text).split())
    words = name.split()
    if words and all(word in _NUMBERS for word in words):
        name = _number(words)
    elif len(words) > 1:
        name = words[-1]  # a macro in front of the type
    return name.replace(" ", ""), tuple(args), pointers


def _strip_arguments(text: str) -> str:
    """`A<T>::B<U>` -> `A::B`"""
    result, depth = [], 0
    for char in text:
        depth -= char == ">" and depth > 0
        if depth == 0 and char not in "<>":
            result.append(char)
        depth += char == "<"
    return "".join(result)


def _number(words: Sequence[str]) -> str:
    kept = [w for w in words if w not in {"signed", "int"}]
    if "char" in words and "signed" in words:
        kept.insert(0, "signed")
    return " ".join(sorted(kept, key=lambda w: w != "unsigned")) or "int"


def _normal(text: str) -> str:
    """A parameter type in the form that two declarations of one function share."""
    name, args, pointers = _parse_type(text)
    return f"{name.rpartition('::')[2]}<{','.join(map(_normal, args))}>{'*' * pointers}"


def _access(function: "_Function") -> Tuple[str, ...]:
    """What a function may do with each argument: `&`, `&&`, and `const` if it is not copied."""
    return tuple(
        reference + "const" if (reference or "*" in text) and re.search(r"\bconst\b", text.partition("*")[0]) else reference
        for text, reference in zip(function.facts["params"], function.facts["references"]))


class _Arguments(List[Optional[CType]]):
    """The types of a call's arguments, and which of them are values that nothing else holds (None: cannot be told)."""

    def __init__(self, types: Iterable[Optional[CType]], temporary: Iterable[Optional[bool]]):
        super().__init__(types)
        self.temporary = list(temporary)


class CTargets:
    """Call targets for one link run, built from the run's parsed files."""

    def __init__(self, all_file_data: Iterable[Dict[str, Any]]):
        self._files: Dict[str, _File] = {}
        self._types: List[_Type] = []
        self._types_named: Dict[str, List[_Type]] = defaultdict(list)
        self._functions_named: Dict[str, List[_Function]] = defaultdict(list)
        self._by_base_name: Dict[str, List[str]] = defaultdict(list)
        self._macro_files: Dict[str, List[str]] = defaultdict(list)
        self._namespace_macros: Dict[Tuple[Optional[str], str], Dict[str, Any]] = {}
        self._renamed: Dict[Tuple[Optional[str], str], str] = {}  # `#define NAMESPACE widgets`
        parsed = [data for data in all_file_data if data.get("c_scopes")]
        for data in parsed:
            for macro in data["c_scopes"]["macros"]:
                named = (data.get("repo_path"), macro["name"])
                if macro["opens"] or macro["closes"]:
                    self._namespace_macros.setdefault(named, macro)
                elif Path(data["path"]).suffix.lower() not in _SOURCES and _renames(macro):
                    self._renamed.setdefault(named, macro["calls"][0]["name"])
        for data in parsed:
            self._add(data)
        self._reached: Dict[str, FrozenSet[str]] = {}
        self._includes: Dict[str, List[str]] = {}
        self._calls: Dict[Tuple[str, int], Tuple[List[_Group], Optional[CType]]] = {}
        self._made: Dict[Tuple[str, int], _Type] = {}
        self._bases_cache: Dict[Tuple[int, Tuple[Optional[CType], ...]], List[CType]] = {}
        self._type_cache: Dict[Any, Optional[CType]] = {}
        self._groups_cache: Dict[Any, List[_Group]] = {}
        self._globals: Optional[Dict[str, List[Tuple[_File, Dict[str, Any]]]]] = None
        self._global_aliases: Dict[str, List[Tuple[_File, Dict[str, Any]]]] = defaultdict(list)
        self._subtypes: Optional[Dict[int, List[_Type]]] = None
        for file in self._files.values():
            for name, found in file.aliases.items():
                self._global_aliases[name].extend((file, alias) for alias in found if alias["function"] is None)
        for outside in (False, True):  # the classes need their members to know the methods written outside them
            for file in self._files.values():
                self._attach(file, outside)

    # -- index ---------------------------------------------------------------------------

    def _add(self, data: Dict[str, Any]) -> None:
        scopes = data["c_scopes"]
        renamed = {macro["name"]: macro["calls"][0]["name"] for macro in scopes["macros"] if _renames(macro)}
        for facts in (*scopes["types"], *scopes["functions"], *scopes["aliases"], *scopes["bindings"],
                      *scopes["calls"].values()):
            if facts["scope"]:
                facts["scope"] = self._without_macros(facts["scope"], data.get("repo_path"), renamed)
        file = _File(data["path"], data.get("repo_path"), data["lang"], scopes,
                     [item["name"] for item in data.get("imports", []) if item.get("name")])
        for facts in scopes["types"]:
            declared = _Type(file, facts, len(self._types))
            self._types.append(declared)
            file.types.append(declared)
            self._types_named[facts["name"]].append(declared)
        for binding in scopes["bindings"]:
            if binding["owner"] is not None:
                file.types[binding["owner"]].fields.setdefault(binding["name"], binding)
            else:
                file.bindings[binding["name"]].append(binding)
        for alias in scopes["aliases"]:
            if alias["kind"] == "namespace":
                file.namespaces.append(alias)
            else:
                file.aliases[alias["name"]].append(alias)
        for macro in scopes["macros"]:
            file.macros[macro["name"]].append(macro)
        for name in file.macros:
            self._macro_files[name].append(file.path)
        self._files[file.path] = file
        self._by_base_name[posixpath.basename(Path(file.path).as_posix())].append(file.path)

    def _without_macros(self, scope: Sequence[str], repo: Optional[str], renamed: Dict[str, str]) -> Tuple[str, ...]:
        """*scope* with the namespaces that macros such as `BEGIN_NAMESPACE` open, close or name."""
        result: List[str] = []
        for name in scope:
            if not name.startswith("@"):
                result.append(name)
                continue
            macro = self._namespace_macros.get((repo, name[1:]))
            if macro is not None:
                result.extend(macro["opens"])
                del result[max(0, len(result) - macro["closes"]):]
        return tuple(part for name in result if name
                     for part in (renamed.get(name) or self._renamed.get((repo, name), name)).split("::"))

    def _attach(self, file: _File, outside: bool) -> None:
        """Give each function of *file* to the class it belongs to, or to its namespace."""
        if not outside:
            file.functions = [_Function(file, facts, tuple(facts["scope"])) for facts in file.scopes["functions"]]
        for function in file.functions:
            facts = function.facts
            if outside != (facts["owner"] is None and bool(facts["qualifier"])):
                continue
            if facts["owner"] is not None:
                function.owner = file.types[facts["owner"]]
            elif facts["qualifier"]:
                function.owner = self._declared(facts["qualifier"], file, function.scope) or self._with_member(function)
                function.scope += tuple(filter(None, facts["qualifier"].split("::")))
                if function.owner is not None and not facts["scope"]:
                    function.scope = function.owner.path
            if function.owner is not None:
                function.owner.members[facts["name"]].append(function)
            else:
                self._functions_named[facts["name"]].append(function)

    def _with_member(self, function: _Function) -> Optional[_Type]:
        """The class of `A::f() {}` in a file that other files include from inside a namespace."""
        owners = [t for t in self._types_named.get(function.facts["qualifier"].rpartition("::")[2], ())
                  if t.file.repo == function.file.repo and function.facts["name"] in t.members]
        return owners[0] if len(owners) == 1 else None

    def _included(self, file: _File) -> List[str]:
        """The files of this run that *file* includes."""
        if file.path not in self._includes:
            found = []
            folder = posixpath.dirname(Path(file.path).as_posix())
            for name in file.includes:
                wanted = posixpath.normpath(name.replace("\\", "/"))
                direct = posixpath.normpath(posixpath.join(folder, wanted))
                if direct in self._files:
                    found.append(direct)
                    continue
                tail = "/" + wanted.lstrip("./")
                options = [p for p in self._by_base_name.get(posixpath.basename(wanted), ())
                           if Path(p).as_posix().endswith(tail) and self._files[p].repo == file.repo]
                if options:
                    found.append(max(options, key=lambda p: _shared(p, file.path)))
            self._includes[file.path] = found
        return self._includes[file.path]

    def _reach(self, file: _File) -> FrozenSet[str]:
        """*file* and all it includes, directly or not."""
        if file.path not in self._reached:
            seen, stack = {file.path}, [file.path]
            while stack:
                for path in self._included(self._files[stack.pop()]):
                    if path not in seen:
                        seen.add(path)
                        stack.append(path)
            self._reached[file.path] = frozenset(seen)
        return self._reached[file.path]

    def _closest(self, options: List[Any], file: _File) -> List[Any]:
        """Of declarations with a ``file``, those that *file* means: its own, then the included, then the nearest."""
        options = [o for o in options if o.file.repo == file.repo]
        if len(options) < 2:
            return options
        reached = self._reach(file)
        for closer in (lambda o: o.file is file, lambda o: o.file.path in reached):
            options = [o for o in options if closer(o)] or options
        nearest = max((_shared(o.file.path, file.path) for o in options), default=0)
        return [o for o in options if _shared(o.file.path, file.path) == nearest]

    # -- names ---------------------------------------------------------------------------

    def _opened(self, file: _File, scope: Tuple[str, ...]) -> List[Tuple[str, ...]]:
        """The namespaces `using namespace` opens in *file* or in what it includes."""
        return [
            tuple(filter(None, alias["target"].split("::"))) for path in self._reach(file)
            for alias in self._files[path].namespaces if path == file.path or alias["function"] is None]

    def _visible(self, options: List[Any], qualifier: Tuple[str, ...], file: _File, scope: Tuple[str, ...],
                 where: Any) -> List[Any]:
        """The declarations *qualifier* ``::name`` stands for in *scope*: those in the innermost scope that has one."""
        if not options:
            return []
        for depth in range(len(scope), -1, -1):
            wanted = tuple(scope[:depth]) + qualifier
            found = [o for o in options if where(o) == wanted]
            if found:
                return found
        for opened in self._opened(file, scope):
            for wanted in (opened + qualifier, *(tuple(scope[:d]) + opened + qualifier for d in range(1, len(scope) + 1))):
                found = [o for o in options if where(o) == wanted]
                if found:
                    return found
        if qualifier:
            # An inline namespace, or one a macro opens, is missing on one of the two sides.
            return [o for o in options if where(o)[-len(qualifier):] == qualifier
                    or where(o) and qualifier[-len(where(o)):] == where(o)
                    or self._is_subsequence(qualifier, where(o))]
        return []

    @staticmethod
    def _is_subsequence(short: Tuple[str, ...], long: Tuple[str, ...]) -> bool:
        rest = iter(long)
        return bool(short) and all(part in rest for part in short)

    def _namespace_alias(self, qualifier: Tuple[str, ...], file: _File) -> Tuple[str, ...]:
        if not qualifier:
            return qualifier
        for path in (file.path, *self._reach(file)):
            for alias in self._files[path].aliases.get(qualifier[0], ()):
                if alias["kind"] == "namespace_alias":
                    return tuple(alias["target"].split("::")) + qualifier[1:]
        return qualifier

    def _declared(self, name: str, file: _File, scope: Tuple[str, ...]) -> Optional[_Type]:
        """The class *name* stands for when written in *scope* of *file*."""
        parts = tuple(filter(None, _strip_arguments(name).split("::")))
        if not parts or parts[0] == "std":
            return None
        options = self._types_named.get(parts[-1], [])
        qualifier = self._namespace_alias(parts[:-1], file)
        found = self._visible(options, qualifier, file, scope, lambda t: tuple(t.facts["scope"]))
        found = self._closest(found, file)
        if not found and not qualifier and len(options) == 1 and options[0].file.path in self._reach(file):
            found = options  # a namespace that a macro opens
        primary = [t for t in found if not t.facts["specialized"]]
        return (primary or found or [None])[0]

    # -- types ---------------------------------------------------------------------------

    def _type(self, text: str, file: _File, scope: Tuple[str, ...], variables: Variables, depth: int = 0,
              offset: Optional[int] = None) -> Optional[CType]:
        if not text or depth > 20:
            return None
        key = (text, file.path, scope, offset, tuple(variables.items())) if len(variables) < 6 else None
        if key is not None and key in self._type_cache:
            return self._type_cache[key]
        found = self._find_type(text, file, scope, variables, depth, offset)
        if found is not None and re.match(r"\s*(?:[\w:]+(?:<.*>)?\s+)?const\b", text):
            found = found.as_const()
        if key is not None:
            self._type_cache[key] = found
        return found

    def _find_type(self, text: str, file: _File, scope: Tuple[str, ...], variables: Variables, depth: int,
                   offset: Optional[int]) -> Optional[CType]:
        name, args, pointers = _parse_type(text)
        if name in {"<function>", "<null>"}:
            return CType(name)
        if name in variables:
            known = variables[name]
            return known.moved(pointers) if known else None
        if not name or name == "auto" or name.startswith("decltype"):
            return None
        if name in _NUMBERS or " " in name or name == "void":
            return CType(name, (), pointers)
        resolved = tuple(self._type(a, file, scope, variables, depth + 1) for a in args)
        if name.startswith("<unnamed@"):
            inner = next((t for t in file.types if t.facts["start"] == int(name[9:-1])), None)
            return CType(name, (), pointers, inner.key) if inner else None
        bare = name.rpartition("::")[2]
        alias = self._alias(name, file, scope, offset)
        declared = self._declared(name, file, scope)
        if declared is None and not name.startswith("std::"):
            for holder in self._holders(file, scope):
                inner = next((t for b in self._bases(holder) if b.key is not None
                              for t in self._types_named.get(bare, ()) if t.facts["scope"] == self._types[b.key].path), None)
                if inner is not None:
                    declared = inner
                    break
        if alias is not None and (declared is None or declared.name not in _parse_type(alias[1]["target"])[0]):
            origin, facts = alias
            target = facts["target"]
            if _parse_type(target)[0] != name or origin is not file or facts["kind"] == "name":
                inner = dict(zip(facts["template"], resolved))
                if facts["kind"] != "name" or target != name:
                    found = self._type(target, origin, tuple(facts["scope"]), {**variables, **inner}, depth + 1)
                    if found is not None:
                        return found.moved(pointers)
        if declared is not None:
            specialized = [t for t in self._types_named[declared.name]
                           if t.facts["specialized"] and t.facts["scope"] == declared.facts["scope"]]
            written = re.sub(r"\s+", "", _strip_qualifiers(text))
            exact = next((t for t in specialized
                          if re.sub(r"\s+", "", _strip_qualifiers(t.facts["specialized"])) == written), None)
            return CType(declared.name, resolved, pointers, (exact or declared).key)
        written_as = next((m["type"] for m in reversed(self._macros_named(name, file)) if m["type"]), None)
        if written_as is not None and depth < 20:
            found = self._type(written_as, file, scope, variables, depth + 1)
            return found.moved(pointers) if found is not None else None
        if "::" in name:
            owner_text = name.rpartition("::")[0]
            if bare in {"iterator", "const_iterator", "reverse_iterator", "const_reverse_iterator"}:
                holder = self._type(text[:text.rfind("::")], file, scope, variables, depth + 1)
                element = self._element(holder) if holder else None
                return CType("iterator", (element,), pointers) if element else None
            if bare in {"value_type", "reference", "const_reference", "element_type"}:
                holder = self._type(text[:text.rfind("::")], file, scope, variables, depth + 1)
                return self._element(holder) if holder else None
            if owner_text.partition("::")[0] in variables:
                return None
        return CType(bare if name.startswith("std::") else name, resolved, pointers)

    def _alias(self, name: str, file: _File, scope: Tuple[str, ...], offset: Optional[int]
               ) -> Optional[Tuple[_File, Dict[str, Any]]]:
        parts = tuple(filter(None, _strip_arguments(name).split("::")))
        if not parts or parts[0] == "std":
            return None
        if offset is not None and len(parts) == 1:
            local = [a for a in file.aliases.get(name, ())
                     if a["function"] is not None and a["start"] <= offset <= a["end"]]
            if local:
                return file, local[-1]
        options = [_Alias(f, a) for f, a in self._global_aliases.get(parts[-1], ()) if a["kind"] != "namespace_alias"]
        qualifier = self._namespace_alias(parts[:-1], file)
        found = self._closest(
            self._visible(options, qualifier, file, scope, lambda a: tuple(a.facts["scope"])), file)
        if not found:
            for holder in self._holders(file, scope):
                for base in self._bases(holder)[1:]:
                    if base.key is not None:
                        path = self._types[base.key].path + qualifier
                        found = [a for a in options if tuple(a.facts["scope"]) == path]
                        if found:
                            return found[0].file, found[0].facts
        return (found[0].file, found[0].facts) if found else None

    def _holders(self, file: _File, scope: Tuple[str, ...]) -> List[CType]:
        """The classes that *scope* is inside of, innermost first."""
        result = []
        for depth in range(len(scope), 0, -1):
            named = [t for t in self._types_named.get(scope[depth - 1], ()) if tuple(t.facts["scope"]) == tuple(scope[:depth - 1])]
            closest = self._closest(named, file)
            if closest:
                result.append(CType(closest[0].name, (), 0, closest[0].key))
        return result

    def _variables(self, of: CType) -> Variables:
        """The template parameters of a class as *of* fixes them."""
        if of.key is None:
            return {}
        params = self._types[of.key].facts["template"]
        given = list(of.args[:len(params)]) + [None] * (len(params) - len(of.args))
        return dict(zip(params, given))

    def _bases(self, of: CType) -> List[CType]:
        """*of* and every class it derives from, nearest first."""
        if of.key is None:
            return [of]
        key = (of.key, of.args)
        if key not in self._bases_cache:
            self._bases_cache[key] = [CType(of.name, of.args, 0, of.key)]
            found: Dict[Any, CType] = {}
            queue = [CType(of.name, of.args, 0, of.key)]
            while queue:
                current = queue.pop(0)
                identity = current.key if current.key is not None else current.name
                if identity in found:
                    continue
                found[identity] = current
                if current.key is not None:
                    declared = self._types[current.key]
                    variables = self._variables(current)
                    for base in declared.facts["bases"]:
                        resolved = self._type(base, declared.file, tuple(declared.facts["scope"]), variables)
                        if resolved is not None:
                            queue.append(resolved.moved(-resolved.pointers))
            self._bases_cache[key] = list(found.values())
        return self._bases_cache[key]

    def _element(self, of: Optional[CType]) -> Optional[CType]:
        """What iterating over *of* gives."""
        if of is None:
            return None
        if of.pointers:
            return of.moved(-1)
        for current in self._bases(of):
            if current.key is not None:
                for member in ("begin", "operator[]"):
                    found = self._members(current, member)
                    if found:
                        given = self._returned(found[0], current, [])
                        if member == "begin" and given is not None:
                            return self._pointee(given)
                        return given
                continue
            if current.name in _STRINGS:
                return CType("char")
            if current.name in _CONTAINERS or current.name in _POINTER_LIKE:
                return current.args[0] if current.args else None
            if current.name in _MAPS and len(current.args) > 1:
                return CType("pair", current.args[:2])
        return None

    def _pointee(self, of: Optional[CType]) -> Optional[CType]:
        """What `*of` gives."""
        if of is None:
            return None
        if of.pointers:
            return of.moved(-1)
        if of.key is not None:
            for operator in ("operator*", "operator->"):
                found = self._members(of, operator)
                if found:
                    given = self._returned(found[0], of, [])
                    return given.moved(-given.pointers) if given else None
            return None
        return of.args[0] if of.name in _POINTER_LIKE and of.args else None

    # -- functions -----------------------------------------------------------------------

    def _group(self, functions: List[_Function], file: _File) -> List[_Group]:
        """Declarations and definitions of the same function put together."""
        key = tuple(map(id, functions))
        if key not in self._groups_cache:
            groups: Dict[Any, List[_Function]] = {}
            for function in functions:
                in_c = function.file.language == "c" and function.owner is None
                signature = () if in_c and not function.facts["internal"] else (function.file.path,) if in_c else (
                    tuple(map(_normal, function.facts["params"])), _access(function), bool(function.facts["varargs"]), bool(function.facts["template"]),
                    function.facts["const"],
                    function.file.path if function.facts["internal"] else None)
                groups.setdefault(signature, []).append(function)
            if () in groups and len(groups) > 1:  # prototypes in headers of a C program
                outside = [k for k in groups if k != () and k[-1] is None]
                for other in outside:
                    groups[()].extend(groups.pop(other))
            self._groups_cache[key] = [_Group(found) for found in groups.values()]
        return self._groups_cache[key]

    def _members(self, of: CType, name: str) -> List[_Group]:
        """The functions called *name* of the nearest class that has one."""
        for current in self._bases(of):
            if current.key is not None:
                found = self._types[current.key].members.get(name)
                if found:
                    return self._group(found, self._types[current.key].file)
        return []

    def _free(self, name: str, qualifier: Tuple[str, ...], file: _File, scope: Tuple[str, ...],
              args: List[Optional[CType]]) -> List[_Group]:
        """The functions outside classes that *name* may stand for."""
        reached = self._reach(file)
        options = [
            f for f in self._functions_named.get(name, ())
            if f.file.repo == file.repo and (not f.facts["internal"] or f.file is file or f.file.path in reached)]
        if not options:
            return []
        own = [f for f in options if f.facts["internal"]]
        if own and file.language == "c":
            return self._group(own, file)
        qualifier = self._namespace_alias(qualifier, file)
        found = self._visible(options, qualifier, file, scope, lambda f: f.scope)
        if not qualifier:
            for alias in file.aliases.get(name, ()):  # `using ns::name;`
                if alias["kind"] == "name":
                    found = found + [f for f in self._visible(
                        options, tuple(alias["target"].split("::")[:-1]), file, scope, lambda f: f.scope) if f not in found]
            for argument in args:  # a function in the namespace of an argument's class
                if argument is not None and argument.key is not None:
                    home = tuple(self._types[argument.key].facts["scope"])
                    found = found + [f for f in options if f.scope == home and f not in found]
        if not found and not qualifier and len({f.scope for f in options}) == 1:
            near = [f for f in options if f.file.path in reached]
            found = near and options  # a namespace that a macro opens
        groups = self._group(found, file) if found else []
        return [g for g in groups if any(f.file.path in reached for f in g.declared)] or groups

    @staticmethod
    def _with_arguments(groups: List[_Group], given: Sequence[str]) -> List[_Group]:
        """Those of *groups* that can be called as `name<given>(…)`."""
        def takes(group: _Group) -> bool:
            kinds = group.facts["kinds"]
            if not kinds or len(given) > len(kinds) and "p" not in kinds:
                return False
            return all(
                kind == "p" or kind == ("v" if text[:1].isdigit() or text in {"true", "false"} else "t" if text in _NUMBERS else kind)
                for text, kind in zip(given, kinds))

        return [group for group in groups if takes(group)] or groups if given else groups

    def _choose(self, groups: List[_Group], args: List[Optional[CType]], file: _File,
                receiver: Optional[CType] = None) -> List[_Group]:
        """The overload taken for *args*; several when what is known leaves it open."""
        if len(groups) < 2:
            return groups
        groups = [g for g in groups if not g.facts["specialized"]] or groups  # `template<> f<int>()`
        fitting = [g for g in groups if g.takes(len(args))] or groups
        if len(fitting) == 1:
            return fitting
        ranked = []
        binding: Dict[int, int] = {}
        for group in fitting:
            params = self._parameters(group, receiver)
            fits = [self._fit(a, params[i], group, self._changes(group, i))
                    if i < len(params) else _GENERIC if "p" in group.facts["kinds"] else _UNKNOWN for i, a in enumerate(args)]
            bound = self._bind(group, args)
            if _NO not in fits and bound is not None and self._deducible(group, args):
                ranked.append((fits, group))
                binding[id(group)] = bound
        if not ranked:
            return []
        best = [
            (fits, group) for fits, group in ranked
            if all(all(a <= b for a, b in zip(fits, other)) for other, _ in ranked)]
        if not best:
            least = min(sum(fits) for fits, _ in ranked)
            best = [(fits, group) for fits, group in ranked if sum(fits) == least]
        if len(best) > 1:
            least = min(binding[id(g)] for _, g in best)
            best = [(fits, g) for fits, g in best if binding[id(g)] == least]
        if len(best) > 1:
            exact = [(fits, g) for fits, g in best if not g.facts["varargs"] and len(g.facts["params"]) == len(args)]
            best = exact or best
        if len(best) > 1:
            plain = [(fits, g) for fits, g in best if not g.facts["template"]]
            best = plain or best
        if len(best) > 1 and receiver is not None:  # `T& get();` and `const T& get() const;`
            best = [(fits, g) for fits, g in best if g.facts["const"] == receiver.const] or best
        return [group for _, group in best]

    @staticmethod
    def _changes(group: _Group, index: int) -> bool:
        """Whether a parameter is a `T &`, which takes variables only."""
        return group.facts["references"][index] == "&" and "const" not in _QUALIFIERS.findall(group.facts["params"][index])

    def _bind(self, group: _Group, args: List[Optional[CType]]) -> Optional[int]:
        """How far the `&` and `&&` of the parameters are from what the arguments are; None when one cannot be passed."""
        distance = 0
        for index, temporary in enumerate(getattr(args, "temporary", ())[:len(group.facts["references"])]):
            reference, actual = group.facts["references"][index], args[index]
            if temporary is None or not reference:
                continue
            changes = self._changes(group, index)
            if temporary:
                if changes:
                    return None
                distance += reference == "&"
            elif reference == "&&":
                if _parse_type(group.facts["params"][index])[0] not in group.facts["template"]:
                    return None
                distance += 1
            elif actual is not None and changes == actual.const:
                distance += 1 if changes else 2
        return distance

    def _parameters(self, group: _Group, receiver: Optional[CType]) -> List[Optional[CType]]:
        function = group.first
        variables: Variables = dict.fromkeys(function.facts["template"], _DEPENDENT)
        if function.owner is not None:
            holder = self._as(receiver, function.owner) or CType(function.owner.name, (), 0, function.owner.key)
            variables = {**variables, **{k: v or _DEPENDENT for k, v in self._variables(holder).items()}}
        return [self._type(text, function.file, function.scope, variables) for text in function.facts["params"]]

    @staticmethod
    def _deducible(group: _Group, args: List[Optional[CType]]) -> bool:
        """`template<class T> f(T, T)` cannot take an int and a bool."""
        found: Dict[str, CType] = {}
        for text, actual in zip(group.facts["params"], args) if group.facts["template"] else ():
            name, _, pointers = _parse_type(text)
            if name in group.facts["template"] and not pointers and actual is not None and actual.name != _DEPENDENT.name:
                if found.setdefault(name, actual) != actual:
                    return False
        return True

    def _as(self, of: Optional[CType], owner: _Type) -> Optional[CType]:
        """*of* seen as its base class *owner*, with template arguments."""
        return next((b for b in self._bases(of) if b.key == owner.key), None) if of is not None else None

    def _fit(self, actual: Optional[CType], formal: Optional[CType], group: _Group, changes: bool = False) -> int:
        """How well an argument fits a parameter. *changes* is set for a `T &` parameter."""
        if formal == _DEPENDENT or formal is not None and formal.name == _DEPENDENT.name:
            if actual is not None and formal.pointers and not actual.pointers and actual != _NULL:
                return _NO
            return _GENERIC
        if actual is None or formal is None or actual.name == _DEPENDENT.name:
            return _UNKNOWN
        if actual == _FUNCTION or formal == _FUNCTION:
            if actual == formal:
                return _EXACT
            other = formal if actual == _FUNCTION else actual
            return _NO if other.name in _NUMBERS and not other.pointers else _UNKNOWN
        if actual == _NULL:
            return _CLOSE if formal.pointers else _NO if formal.name in _NUMBERS else _CONVERTS
        same = actual.key == formal.key if actual.key is not None or formal.key is not None else (
            actual.name.rpartition("::")[2] == formal.name.rpartition("::")[2])
        if same and actual.pointers == formal.pointers:
            if actual.const == formal.const:
                return _EXACT
            return _NO if actual.const and (actual.pointers or changes) else _CLOSE
        if formal.pointers and not actual.pointers and actual.name in _NUMBERS:
            return _NO
        if actual.pointers != formal.pointers:
            if actual.name == "char" and actual.pointers == 1 and formal.name in _STRINGS:
                return _CLOSE
            if formal.name == "void" and formal.pointers and actual.pointers:
                return _CONVERTS
            if formal.key is not None and not formal.pointers:
                return self._converts(formal, actual)
            if formal.name == "bool" and not formal.pointers:
                return _CONVERTS
            return _UNKNOWN if formal.key is None and formal.name not in _NUMBERS and not formal.pointers else _NO
        if formal.pointers and formal.name == "void":
            return _CONVERTS
        number = actual.name in _NUMBERS or " " in actual.name
        if formal.name.endswith("va_list"):
            return _NO
        if (formal.name in _NUMBERS or " " in formal.name) and not formal.pointers:
            return _CONVERTS if number else _NO if actual.key is None and actual.name in _STRINGS | _CONTAINERS else _UNKNOWN
        if actual.key is not None and any(
            b.key == formal.key if formal.key is not None else b.name == formal.name for b in self._bases(actual)[1:]
        ):
            return _CLOSE
        if formal.pointers:
            return _NO if actual.key is not None and formal.key is not None or number else _UNKNOWN
        if formal.key is not None:
            return self._converts(formal, actual)
        return _UNKNOWN

    def _converts(self, formal: CType, actual: CType) -> int:
        """Whether a class can be made from one argument of type *actual*."""
        declared = self._types[formal.key]
        constructors = declared.members.get(declared.name, ())
        if not any(len(c.facts["params"]) - c.facts["optional"] <= 1 <= max(1, len(c.facts["params"])) and (
                c.facts["params"] or c.facts["varargs"]) for c in constructors):
            return _NO
        return _CONVERTS

    def _returned(self, group: _Group, receiver: Optional[CType], args: List[Optional[CType]],
                  given: Sequence[Optional[CType]] = (), depth: int = 0) -> Optional[CType]:
        """The type a call of *group* gives."""
        function = next((f for f in group.declared if f.facts["returns"] and f.facts["value"] is None), group.first)
        facts = function.facts
        variables: Variables = {}
        if function.owner is not None:
            holder = self._as(receiver, function.owner) or CType(function.owner.name, (), 0, function.owner.key)
            if facts["name"] == function.owner.name:
                return holder
            variables.update(self._variables(holder))
        inferred = dict(zip(facts["template"], given))
        for formal, actual in zip(facts["params"], args):
            self._match(formal, actual, facts["template"], inferred)
        for name in facts["template"]:
            if name not in variables or name in inferred:
                variables[name] = inferred.get(name)
        if facts["value"] is not None and depth < 8:
            index = file_index(function)
            return self._value(function.file, {
                "offset": facts["end"] - 1, "scope": function.scope, "owner": facts["owner"], "function": index,
                "template": facts["template"], "holder": function.owner,
            }, facts["value"], depth + 8)
        return self._type(facts["returns"], function.file, function.scope, variables)

    def _match(self, formal: str, actual: Optional[CType], params: Sequence[str], inferred: Variables) -> None:
        name, args, pointers = _parse_type(formal)
        if actual is None or actual.pointers < pointers:
            return
        if name in params:
            inferred.setdefault(name, actual.moved(-pointers))
        elif len(args) == len(actual.args):
            for inner, given in zip(args, actual.args):
                self._match(inner, given, params, inferred)

    # -- expressions ---------------------------------------------------------------------

    def _call(self, file: _File, key: int, depth: int) -> Tuple[List[_Group], Optional[CType]]:
        """The functions a call reaches and the type of its value."""
        cache_key = (file.path, key)
        if cache_key not in self._calls:
            facts = file.scopes["calls"].get(key)
            if facts is None or depth > MAX_DEPTH:
                return [], None
            self._calls[cache_key] = ([], None)  # a value that depends on itself
            self._calls[cache_key] = self._evaluate(file, facts, key, depth)
        return self._calls[cache_key]

    def _template(self, facts: Dict[str, Any]) -> Variables:
        return dict.fromkeys(facts.get("template") or ())

    def _written(self, text: str, file: _File, facts: Dict[str, Any]) -> Optional[CType]:
        return self._type(text, file, tuple(facts["scope"]), self._template(facts), offset=facts["offset"])

    def _constructed(self, made: Optional[CType], args: List[Optional[CType]], file: _File, key: int) -> List[_Group]:
        """The constructor a call reaches. A class without one in the code is the target itself."""
        if made is not None and made.key is not None and not made.pointers:
            self._made[(file.path, key)] = self._types[made.key]
        return self._constructors(made, args, file)

    def _constructors(self, made: Optional[CType], args: List[Optional[CType]], file: _File) -> List[_Group]:
        if made is None or made.key is None or made.pointers:
            return []
        declared = self._types[made.key]
        groups = [g for g in self._group(declared.members.get(declared.name, []), declared.file) if g.takes(len(args))]
        return [g for g in self._choose(groups, args, file, made) if g.defined]

    def _evaluate(self, file: _File, facts: Dict[str, Any], key: int, depth: int) -> Tuple[List[_Group], Optional[CType]]:
        expression = facts["expression"]
        kind = expression["kind"]
        if kind == "cast":
            return [], self._written(expression["type"], file, facts)
        written = expression.get("args", ())
        args = _Arguments((self._value(file, facts, argument, depth + 1) for argument in written),
                          (self._is_temporary(file, argument) for argument in written))
        if kind in {"new", "construct", "initialize"}:
            made = self._written(expression["type"], file, facts)
            if kind == "initialize" and (made is None or made.key is None):  # `: field(1)`
                holders = self._enclosing(file, facts)
                made = self._field(holders[0], expression["type"]) if holders else None
            groups = self._constructed(made, args, file, key)
            return groups, made.moved(1) if made is not None and kind == "new" else made
        if kind == "apply":
            of = self._value(file, facts, expression["of"], depth + 1)
            groups = self._choose(self._members(of, "operator()"), args, file, of) if of and not of.pointers else []
            return [], self._common([self._returned(g, of, args) for g in groups])
        if kind != "invoke":
            return [], None
        name, qualifier = expression["name"], expression["qualifier"]
        given = [self._written(text, file, facts) for text in expression["template"]]
        if expression["receiver"] is not None:
            receiver = self._value(file, facts, expression["receiver"], depth + 1)
            if receiver is not None and expression["arrow"]:
                receiver = self._pointee(receiver)
            if receiver is None:
                return self._by_name(name, args, file), None
            if receiver.pointers:
                return [], None
            holder = receiver
            if qualifier:
                holder = self._written(qualifier, file, facts) or receiver
            groups = self._choose(self._with_arguments(self._members(holder, name), expression["template"]), args, file, holder)
            if groups:
                return groups, self._common([self._returned(g, holder, args, given, depth) for g in groups])
            return [], self._library_result(receiver, name, args)
        groups, holder = self._named(file, facts, expression, args)
        if groups:
            return groups, self._common([self._returned(g, holder, args, given, depth) for g in groups])
        if qualifier in {"", "std"} and name in {"move", "forward", "ref", "cref", "as_const"} and args:
            return [], args[0]
        if name in {"make_unique", "make_shared"} and given:
            return [], CType("shared_ptr" if name == "make_shared" else "unique_ptr", (given[0],))
        if name == "operator()" or not name:
            return [], None
        # `Widget(1)` makes one; `callback(1)` calls a variable.
        if not expression["rooted"] and not qualifier and self._binding(file, facts, name) is not None:
            called = self._name(file, facts, name, depth + 1)
            if called is not None and called.key is not None and not called.pointers:
                groups = self._choose(self._members(called, "operator()"), args, file, called)
                return [], self._common([self._returned(g, called, args) for g in groups])
            return [], None
        made = self._written(expression["written"], file, facts)
        return self._constructed(made, args, file, key), made

    def _named(self, file: _File, facts: Dict[str, Any], expression: Dict[str, Any], args: List[Optional[CType]],
               ) -> Tuple[List[_Group], Optional[CType]]:
        """What a call without a receiver, `f(…)` or `A::f(…)`, reaches."""
        name, qualifier = expression["name"], expression["qualifier"]
        parts = tuple(filter(None, qualifier.split("::")))
        scope, explicit = tuple(facts["scope"]), expression.get("template", ())
        if qualifier:
            written = expression["written"][:expression["written"].rfind("::")]
            holder = self._written(written, file, facts) if parts[0] != "std" else None
            if holder is not None and holder.key is not None:
                groups = self._choose(self._with_arguments(self._members(holder, name), explicit), args, file, holder)
                if groups or self._types[holder.key].name == name:
                    return groups, holder
        else:
            if self._is_local(file, facts, name):
                return [], None
            for holder in self._enclosing(file, facts):
                found = self._members(holder, name)
                if found:
                    return self._choose(self._with_arguments(found, explicit), args, file, holder), holder
        if parts[:1] == ("std",):
            return [], None
        found = self._free(name, parts, file, () if expression["rooted"] else scope, args)
        return self._choose(self._with_arguments(found, explicit), args, file), None

    def _enclosing(self, file: _File, facts: Dict[str, Any]) -> List[CType]:
        """The classes whose members need no receiver here, innermost first."""
        result: List[CType] = []
        index = facts["owner"]
        constant = False
        if index is None and facts.get("function") is not None:
            owner = file.functions[facts["function"]].owner
            constant = file.functions[facts["function"]].facts["const"]
            if owner is not None:
                result.append(self._itself(owner))
                index = owner.facts["outer"]
                file = owner.file
        elif index is not None and facts.get("function") is not None:
            constant = file.functions[facts["function"]].facts["const"]
        while index is not None:
            result.append(self._itself(file.types[index]))
            index = file.types[index].facts["outer"]
        if result and constant:
            result[0] = result[0].as_const()
        if not result and facts.get("function") is not None:
            result.extend(self._fixtures(file, file.functions[facts["function"]]))
        if facts.get("holder") is not None:
            result.insert(0, self._itself(facts["holder"]))
        return result

    def _fixtures(self, file: _File, function: _Function) -> List[CType]:
        """`TEST_F(Fixture, name) { … }` is the body of a method, in a class that a macro derives from Fixture."""
        facts = function.facts
        if file.language == "c" or facts["returns"] or facts["qualifier"] or not facts["definition"]:
            return []
        named = [self._type(text, file, function.scope, {}) for text in facts["params"] if text.isidentifier()]
        return [found for found in named if found is not None and found.key is not None]

    @staticmethod
    def _itself(declared: _Type) -> CType:
        return CType(declared.name, tuple(_DEPENDENT for _ in declared.facts["template"]), 0, declared.key)

    def _by_name(self, name: str, args: List[Optional[CType]], file: _File) -> List[_Group]:
        return []

    def _library_result(self, receiver: CType, name: str, args: List[Optional[CType]]) -> Optional[CType]:
        """What a standard library method returns, for the few that calls are commonly chained on."""
        if receiver.key is not None:
            base = next((b for b in self._bases(receiver) if b.key is None), None)
            if base is None:
                return None
            receiver = base
        if receiver.name in _POINTER_LIKE:
            inner = receiver.args[0] if receiver.args else None
            if name in {"get", "release"} and inner:
                return inner if receiver.name == "reference_wrapper" else inner.moved(1)
            return inner if name in {"value", "value_or"} else None
        if receiver.name == "weak_ptr" and name == "lock":
            return CType("shared_ptr", receiver.args)
        if name in {"size", "length", "count"}:
            return CType("size_t")
        if name in {"empty", "contains"}:
            return CType("bool")
        if receiver.name in _STRINGS:
            if name in {"c_str", "data"}:
                return CType("char", (), 1)
            if name == "substr":
                return receiver
        if name == "str":
            return CType("string")
        if receiver.name in _MAPS and len(receiver.args) > 1:
            if name in {"at", "operator[]"}:
                return receiver.args[1]
            if name in _GIVES_ITERATOR:
                return CType("iterator", (CType("pair", receiver.args[:2]),))
        if receiver.name in _CONTAINERS and receiver.args:
            if name in _GIVES_ELEMENT:
                return receiver.args[0]
            if name in _GIVES_ITERATOR:
                return CType("iterator", receiver.args[:1])
            if name == "data":
                return receiver.args[0].moved(1) if receiver.args[0] else None
        return None

    def _value(self, file: _File, facts: Dict[str, Any], expression: Optional[Dict[str, Any]],
               depth: int) -> Optional[CType]:
        """The type of an expression written where the call *facts* describes is."""
        if not expression or depth > MAX_DEPTH:
            return None
        kind = expression["kind"]
        if kind == "typed":
            return self._written(expression["type"], file, facts)
        if kind == "call":
            meant = self._stands_for(file.scopes["calls"][expression["key"]]["expression"], file)
            if meant is not None:
                return self._value(file, facts, meant, depth + 1)
            return self._call(file, expression["key"], depth + 1)[1]
        if kind == "name":
            return self._name(file, facts, expression["name"], depth)
        if kind == "scoped":
            return self._scoped(file, facts, expression["name"])
        if kind == "function":
            return _FUNCTION
        if kind == "either":
            return self._common([self._value(file, facts, option, depth + 1) for option in expression["options"]])
        if kind == "arithmetic":
            return self._arithmetic([self._value(file, facts, side, depth + 1) for side in expression["operands"]])
        if "of" not in expression:
            return None
        of = self._value(file, facts, expression["of"], depth + 1)
        if of is None:
            return None
        if kind == "field":
            return self._field(self._pointee(of) if expression["arrow"] else of, expression["name"])
        if kind == "address":
            return of if of == _FUNCTION else of.moved(1)
        if kind == "dereference":
            return self._pointee(of)
        if kind == "element":
            return self._element(of)
        if kind == "subscript":
            if not of.pointers and of.key is None and of.name in _MAPS:
                return of.args[1] if len(of.args) > 1 else None
            if not of.pointers and of.key is not None:
                found = self._members(of, "operator[]")
                return self._common([self._returned(g, of, []) for g in found]) if found else None
            return self._element(of)
        return None

    def _is_temporary(self, file: _File, expression: Dict[str, Any]) -> Optional[bool]:
        kind = expression["kind"]
        if kind in {"name", "field", "dereference", "subscript", "element"}:
            return False
        if kind in {"address", "function"}:
            return True
        if kind == "typed":  # a cast or a literal; the text of a string is a variable
            return None if expression["type"].endswith(("&", "char*")) else True
        if kind == "call":
            groups = self._call(file, expression["key"], 0)[0]
            returns = {g.facts["returns_reference"] for g in groups}
            return returns == {""} if len(returns) == 1 and returns != {"&&"} else None
        return None

    def _field(self, of: Optional[CType], name: str) -> Optional[CType]:
        if of is None or of.pointers:
            return None
        for current in self._bases(of):
            if current.key is None:
                if current.name == "pair" and name in {"first", "second"} and len(current.args) == 2:
                    return current.args[name == "second"]
                continue
            declared = self._types[current.key]
            if name in declared.fields:
                found = declared.fields[name]
                if not found["type"]:
                    return None
                kept = self._type(found["type"], declared.file, declared.path, self._variables(current), offset=found["start"])
                return kept.as_const(of.const) if kept is not None and not kept.pointers else kept
            for inner in declared.file.types:  # a member of an unnamed struct or union inside
                if inner.facts["outer"] is not None and declared.file.types[inner.facts["outer"]] is declared and (
                    not inner.name and name in inner.fields
                ):
                    return self._type(inner.fields[name]["type"], declared.file, declared.path, self._variables(current))
        return None

    def _binding(self, file: _File, facts: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
        offset = facts["offset"]
        visible = [b for b in file.bindings.get(name, ()) if b["start"] <= offset <= b["end"]]
        return min(visible, key=lambda b: (b["end"] - b["start"], -b["start"])) if visible else None

    def _is_local(self, file: _File, facts: Dict[str, Any], name: str) -> bool:
        """Whether *name* is a variable of the function the call is in, which hides a function."""
        binding = self._binding(file, facts, name)
        index = facts.get("function")
        return binding is not None and index is not None and binding["start"] >= file.functions[index].facts["start"]

    def _name(self, file: _File, facts: Dict[str, Any], name: str, depth: int) -> Optional[CType]:
        if name == "this":
            holders = self._enclosing(file, facts)
            return holders[0].moved(1) if holders else None
        if name == "true" or name == "false":
            return CType("bool")
        if name == "NULL":
            return _NULL
        binding = self._binding(file, facts, name)
        index = facts.get("function")
        local = binding is not None and (index is None or binding["start"] >= file.functions[index].facts["start"])
        if not local:
            for holder in self._enclosing(file, facts):
                found = self._field(holder, name)
                if found is not None:
                    return found
        if binding is not None:
            return self._bound(file, facts, binding, depth)
        found = self._global(name, file)
        if found is not None:
            return found
        if name in self._functions_named:
            return _FUNCTION
        return self._declared_by_macro(file, facts, name)

    def _global(self, name: str, file: _File) -> Optional[CType]:
        """The type of a variable outside all functions, of *file* or of what it includes."""
        if self._globals is None:
            self._globals = defaultdict(list)
            for other in self._files.values():
                for known, bindings in other.bindings.items():
                    self._globals[known].extend(
                        (other, b) for b in bindings
                        if not any(f["start"] <= b["start"] < f["end"] for f in other.scopes["functions"]))
        reached = self._reach(file)
        for other, found in self._globals.get(name, ()):
            if other.path in reached:
                return self._type(found["type"], other, tuple(found["scope"]), {})
        return None

    def _declared_by_macro(self, file: _File, facts: Dict[str, Any], name: str) -> Optional[CType]:
        """The type of a variable that the macro in front of this block declares: `FIXTURE(test) { widget.draw(); }`"""
        if facts.get("function") is not None:
            pending = [file.functions[facts["function"]].facts["name"]]
        else:
            pending = [b["macro"] for b in file.scopes["blocks"] if b["start"] <= facts["offset"] < b["end"]]
        seen = set(pending)
        while pending:
            for macro in self._macros_named(pending.pop(), file):
                if name in macro["declares"]:
                    return self._type(macro["declares"][name], file, tuple(facts["scope"]), {})
                further = {call["name"] for call in macro["calls"]} - seen
                seen |= further
                pending.extend(further)
        return None

    def _bound(self, file: _File, facts: Dict[str, Any], binding: Dict[str, Any], depth: int) -> Optional[CType]:
        if binding["type"]:
            return self._type(
                binding["type"], file, tuple(facts["scope"]), self._template(facts), offset=binding["start"])
        return self._value(file, {**facts, "offset": binding["start"] - 1}, binding["value"], depth + 1)

    def _scoped(self, file: _File, facts: Dict[str, Any], name: str) -> Optional[CType]:
        """`A::member` or `ns::variable`"""
        owner, _, member = _strip_arguments(name).rpartition("::")
        holder = self._written(owner, file, facts) if owner else None
        if holder is not None and holder.key is not None:
            return self._field(holder, member)
        return self._global(member, file)

    @staticmethod
    def _common(types: List[Optional[CType]]) -> Optional[CType]:
        known = {t for t in types if t != _NULL}
        return known.pop() if len(known) == 1 else None

    @staticmethod
    def _arithmetic(operands: List[Optional[CType]]) -> Optional[CType]:
        for operand in operands:
            if operand is not None and (operand.pointers or operand.name in _STRINGS or operand.key is not None):
                return operand if operand.key is None or operand.pointers else None
        if any(o is None for o in operands):
            return None
        return next((o for name in ("double", "float", "unsigned long", "long", "size_t") for o in operands if o.name == name),
                    operands[0])

    # -- results -------------------------------------------------------------------------

    def edges(self, path: str, call: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The CALLS rows of one call the parser recorded in the file at *path*."""
        file = self._files[path]
        facts = file.scopes["calls"].get(call["c_call"])
        if facts is None:
            return []
        source = {"type": "file", "caller_name": Path(path).name, "caller_file_path": path, "caller_line_number": 0}
        if facts["function"] is not None:
            caller = file.functions[facts["function"]].facts
            source.update(type="function", caller_label="Function", caller_name=caller["name"],
                          caller_line_number=caller["line"])
        return [{
            **source,
            "called_name": target.name, "called_file_path": target.path, "called_line_number": target.line,
            "target_label": target.label, "called_label": target.label,
            "line_number": call["line_number"], "args": call.get("args", []),
            "full_call_name": call.get("full_name", target.name),
            "confidence": 0.95 if target.exact else 0.72,
            "confidence_label": "EXTRACTED" if target.exact else "INFERRED",
            "resolution_tier": 3 if target.exact else 4,
            "may_run_instead": not target.exact,
        } for target in self.targets(path, call["c_call"])]

    def called_value(self, path: str, call: Dict[str, Any]) -> Optional[str]:
        """"parameter" or "lambda" when *call* runs what such a variable of its function holds."""
        file = self._files[path]
        facts = file.scopes["calls"].get(call["c_call"])
        if facts is None or facts["function"] is None or facts["expression"]["kind"] != "invoke":
            return None
        expression = facts["expression"]
        if expression["qualifier"] or expression["receiver"] is not None or not self._is_local(
                file, facts, expression["name"]):
            return None
        binding = self._binding(file, facts, expression["name"])
        if (binding["value"] or {}).get("kind") == "function":
            return "lambda"
        return "parameter" if binding["start"] == file.functions[facts["function"]].facts["start"] else None

    def targets(self, path: str, key: int) -> List[Target]:
        file = self._files[path]
        facts = file.scopes["calls"][key]
        expression = facts["expression"]
        macros = self._macros(expression, file)
        if macros:
            found: Dict[Tuple[str, int], Target] = {}
            for group in self._expanded(file, facts, macros, expression["args"], frozenset({expression["name"]})):
                for function in self._definitions(group, file)[:MAX_VARIANTS]:
                    found.setdefault((function.file.path, function.facts["line"]), self._target(function))
            if found:
                return list(found.values())
        groups, _ = self._call(file, key, 0)
        made = self._made.get((path, key))
        if not groups:
            return [Target(made.file.path, made.name, made.facts["line"], made.facts["label"])] if made is not None else []
        result: List[Target] = []
        for group in groups:
            defined = self._definitions(group, file)
            result.extend(self._target(f, exact=len(groups) == 1 and len(defined) == 1) for f in defined)
        if len(result) > MAX_VARIANTS:
            return []
        if len(groups) == 1 and made is None and groups[0].first.owner is not None and not expression["qualifier"]:
            known = {(t.path, t.line) for t in result}
            result.extend(t for t in self._overrides(groups[0]) if (t.path, t.line) not in known)
        return result

    def _macros(self, expression: Dict[str, Any], file: _File) -> List[Dict[str, Any]]:
        """The macro a call names, in all the variants the nearest file has of it."""
        if expression["kind"] != "invoke" or expression["receiver"] is not None or expression["qualifier"]:
            return []
        return self._macros_named(expression["name"], file)

    def _stands_for(self, expression: Dict[str, Any], file: _File) -> Optional[Dict[str, Any]]:
        """The argument that a macro such as `#define TEXT(t) t` passes on."""
        macros, args = self._macros(expression, file), expression.get("args")
        for _ in range(MAX_DEPTH):
            macro = next((m for m in reversed(macros) if m["params"] and m["stands_for"]), None)
            if macro is None:
                return None
            name, listed = macro["stands_for"]
            if listed is None:
                return self._passed(name, macro, args) if name in macro["params"] else None
            macros, args = self._macros_named(name, file), [self._passed(a, macro, args) for a in listed]
        return None

    def _macros_named(self, name: str, file: _File) -> List[Dict[str, Any]]:
        if name in file.macros:
            return file.macros[name]
        paths = [path for path in self._macro_files.get(name, ()) if path in self._reach(file)]
        return self._files[max(paths, key=lambda path: _shared(path, file.path))].macros[name] if paths else []

    def _expanded(self, file: _File, facts: Dict[str, Any], macros: List[Dict[str, Any]],
                  args: Optional[List[Dict[str, Any]]], within: FrozenSet[str]) -> List[_Group]:
        """The functions that a macro's body calls, through other macros too."""
        result: List[_Group] = []
        for macro in macros:
            for name in macro["mentions"]:
                picked = [] if name in within or name in (macro["params"] or ()) else self._macros_named(name, file)
                result.extend(self._expanded(file, facts, [m for m in picked if m["params"]], None, within | {name}))
            value: Optional[CType] = None  # of the call before, for `make(x).run()`
            for call in macro["calls"]:
                name, count = call["name"], call["count"]
                if call["member"]:  # `#define CHECK(x) result->add(x)`
                    given = self._passed(call["receiver"], macro, args) if call["receiver"] else None
                    of = self._value(file, facts, given, 0) if call["receiver"] else value
                    of = self._pointee(of) if call["member"] == "->" else of
                    value = None
                    if of is not None and not of.pointers:
                        found = self._choose(self._members(of, name), [None] * (count or 0), file, of)
                        value = self._common([self._returned(g, of, []) for g in found])
                        result.extend(found)
                    continue
                if name in (macro["params"] or ()):  # `#define RUN(test) test()`
                    given = self._passed(name, macro, args)
                    if given is None or given["kind"] != "name":
                        continue
                    name = given["name"]
                nested = [] if call["qualifier"] or name in within else self._macros_named(name, file)
                inner = self._expanded(file, facts, nested, args if count is None else None, within | {name})
                if inner or any(macro["params"] is not None for macro in nested):
                    result.extend(inner)
                    continue
                unknown = [None] * (count if count is not None else len(args) if args is not None else 0)
                expression = {"name": name, "qualifier": call["qualifier"], "rooted": False,
                              "written": f"{call['qualifier']}::{name}" if call["qualifier"] else name}
                found, holder = self._named(file, facts, expression, unknown)
                value = self._common([self._returned(g, holder, []) for g in found])
                if not found:
                    value = self._written(expression["written"], file, facts)
                    found = self._constructors(value, unknown, file)
                result.extend(found)
        return result

    @staticmethod
    def _passed(name: str, macro: Dict[str, Any], args: Optional[List[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
        """What *name* in a macro's body is where the macro is used."""
        if name not in (macro["params"] or ()):
            return {"kind": "name", "name": name}
        index = macro["params"].index(name)
        return args[index] if args is not None and index < len(args) else None

    def _definitions(self, group: _Group, file: _File) -> List[_Function]:
        defined = group.defined
        if len(defined) < 2:
            return defined
        for closer in (lambda f: f.file is file, lambda f: f.file.path in self._reach(file)):
            near = [f for f in defined if closer(f)]
            if near:
                return near
        nearest = max(_shared(f.file.path, file.path) for f in defined)
        return [f for f in defined if _shared(f.file.path, file.path) == nearest]

    @staticmethod
    def _target(function: _Function, exact: bool = True) -> Target:
        return Target(function.file.path, function.facts["name"], function.facts["line"], "Function", exact)

    def _overrides(self, group: _Group) -> List[Target]:
        """The functions of derived classes that may run instead."""
        owner = group.first.owner
        if owner is None or not any(f.facts["virtual"] for f in group.declared):
            return []
        if self._subtypes is None:
            self._subtypes = defaultdict(list)
            for declared in self._types:
                for base in self._bases(self._itself(declared))[1:]:
                    if base.key is not None:
                        self._subtypes[base.key].append(declared)
        count = len(group.facts["params"])
        result = []
        for declared in self._subtypes.get(owner.key, ()):
            for other in self._group(declared.members.get(group.facts["name"], []), declared.file):
                if len(other.facts["params"]) == count:
                    result.extend(self._target(f, exact=False) for f in other.defined)
        return result if len(result) <= MAX_OVERRIDES else []


@dataclass(eq=False)
class _Alias:
    file: _File
    facts: Dict[str, Any]


def _renames(macro: Dict[str, Any]) -> bool:
    """`#define NAMESPACE widgets`"""
    return macro["params"] is None and bool(macro["calls"]) and macro["calls"][0]["count"] is None


def file_index(function: _Function) -> Optional[int]:
    return next((i for i, f in enumerate(function.file.functions) if f is function), None)


def _strip_qualifiers(text: str) -> str:
    return re.sub(r"\b\w+::", "", _QUALIFIERS.sub("", text)).strip(" *&")


@lru_cache(maxsize=65536)
def _shared(first: str, second: str) -> int:
    """How many leading folders two paths share."""
    a, b = Path(first).parts[:-1], Path(second).parts[:-1]
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
