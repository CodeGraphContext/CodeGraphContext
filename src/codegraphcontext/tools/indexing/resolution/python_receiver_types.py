# src/codegraphcontext/tools/indexing/resolution/python_receiver_types.py
"""Which method a Python call ``receiver.method()`` reaches, from what the code assigns.

The parser records what every name is bound to (``languages/python_scopes.py``). Here a
receiver is evaluated from those facts, across files::

    engine = Engine();  engine.start()      the class the name was assigned
    def f(e: Engine):   e.start()           the declared type
    self.engine.start()                     what the class's methods assign to self.engine
    robot.part().start()                    what part() is declared to return, or returns
    for e in self.engines: e.start()        the items of the list, dict, tuple or iterator
    if isinstance(e, Engine): e.start()     the class that was tested for
    super().start()                         the next class that defines it

The method is then looked up along the class's MRO, so an inherited one is found in the
base that defines it.

Nothing is guessed. A name bound more than once needs every binding to reach the same
method (``None`` and types from outside the repository aside, and a declared type wins);
a name, attribute or return value that cannot be evaluated makes the receiver unknown,
and the call is left to the general resolution.

A *value* is one of::

    ("instance", class)   ("class", class)   ("function", path, scope, self value or None)
    ("module", importer, module, imported name, parts)   ("awaitable", value)   NOTHING
    ("list", item)   ("dict", key, item)   ("tuple", items)   ("method", container, name)
    ("super", class, receiver)   ("any", values): one of several   OUTSIDE   LIBRARY

with ``class`` a ``(path, scope)`` key, or None when unknown.
"""

from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ...languages.python_scopes import MODULE
from .python_import_targets import External, Found, Module, PythonImportTargets, _resolved_posix

ClassKey = Tuple[str, int]
Value = Optional[Tuple]

#: ``None``, or a name whose bindings are still being evaluated: agrees with any value.
NOTHING = ("nothing",)

#: A value of a type the repository does not define: a string, a number, a library's class.
OUTSIDE = ("outside",)
#: Something imported from a library. What calling it gives is unknown.
LIBRARY = ("library",)
_ELSEWHERE = frozenset({OUTSIDE, LIBRARY})

#: Nested lookups followed for one receiver.
MAX_DEPTH = 40

_PROPERTIES = frozenset({"property", "cached_property"})
#: Decorators that leave what a function returns unchanged. A return value is not
#: inferred through any other one; a declared return type is.
_TRANSPARENT = _PROPERTIES | {
    "staticmethod", "classmethod", "abstractmethod", "override", "final", "cache", "lru_cache",
}
_CLASS_RECEIVERS = frozenset({"__new__", "__init_subclass__", "__class_getitem__"})
#: ``Wrapper[T, ...]`` annotations that mean T.
_LISTS = frozenset({
    "list", "List", "set", "Set", "frozenset", "FrozenSet", "AbstractSet", "MutableSet", "Sequence", "MutableSequence",
    "Collection", "Container", "Iterable", "Iterator", "Generator", "Reversible", "deque", "Deque", "KeysView",
    "ValuesView", "AsyncIterable", "AsyncIterator", "AsyncGenerator",
})
_DICTS = frozenset({
    "dict", "Dict", "Mapping", "MutableMapping", "DefaultDict", "defaultdict", "OrderedDict", "ChainMap",
    "WeakValueDictionary",
})
_AWAITABLES = frozenset({"Awaitable", "Coroutine", "Future", "Task"})
#: Annotations that say nothing about the members of a value.
_OPAQUE = frozenset({
    "Any", "object", "Callable", "TypeVar", "Protocol", "Literal", "TypeAlias", "Type", "type", "Hashable",
})
_BUILTIN_TYPES = frozenset(name for name, value in vars(builtins).items() if isinstance(value, type))
_SAME_ITEMS = frozenset({"list", "set", "frozenset", "sorted", "reversed", "iter", "deque"})
_WRAPPERS = frozenset({"Annotated", "ClassVar", "Final", "Required", "NotRequired", "ReadOnly"})


@dataclass(frozen=True)
class Member:
    """The definition a member call reaches. *owner*: the class that defines a method.
    *tier*: how the receiver is known, as a resolution tier of ``calls.py`` (1: ``self``,
    3: an inferred type, 6: an imported module)."""
    path: str
    name: str
    line: int
    owner: Optional[str]
    tier: int


class _NoSuchMember:
    def __repr__(self) -> str:
        return "NO_SUCH_MEMBER"


#: The receiver's class is known, and defines or inherits no such method.
NO_SUCH_MEMBER = _NoSuchMember()


@lru_cache(maxsize=4096)
def _parse_annotation(text: str) -> Optional[ast.expr]:
    try:
        return ast.parse(text.strip(), mode="eval").body
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return None


def _join(values: Iterable[Value]) -> Value:
    """One of *values*: None when one is unknown, the value itself when they agree. Next to
    a value of the repository, one from outside says nothing about its members."""
    found: List[Tuple] = []
    for value in values:
        if value is None:
            return None
        for part in value[1] if value[0] == "any" else (value,):
            if part != NOTHING and part not in found:
                found.append(part)
    known = [part for part in found if part not in _ELSEWHERE] or found[:1]
    return known[0] if len(known) == 1 else ("any", tuple(known)) if known else NOTHING


class PythonReceiverTypes:
    """Receiver types for one link run, built from the run's parsed files."""

    def __init__(self, all_file_data: List[Dict[str, Any]], targets: PythonImportTargets):
        self._targets = targets
        self._files = {
            _resolved_posix(fd["path"]): fd for fd in all_file_data if fd.get("path") and fd.get("py_scopes")
        }
        self._definitions: Dict[str, Dict[int, int]] = {}
        self._cache: Dict[Tuple, Value] = {}
        self._mros: Dict[ClassKey, List[ClassKey]] = {}
        # State of the member_target() call being answered (see _memo).
        self._active: Dict[Tuple, int] = {}
        self._partial: Dict[Tuple, Value] = {}
        self._reached = MAX_DEPTH

    def member_target(self, file_data: Dict[str, Any], call: Dict[str, Any]) -> Any:
        """The ``Member`` that *call* reaches, NO_SUCH_MEMBER, or None when the receiver's
        type is unknown."""
        receiver, name_scope = call.get("receiver"), call.get("name_scope")
        path = _resolved_posix(file_data.get("path") or "")
        if not receiver and name_scope is None or path not in self._files:
            return None
        self._active, self._partial, self._reached = {}, {}, MAX_DEPTH
        try:
            return self._member(*receiver, call["name"], path) if receiver \
                else self._function(call["name"], path, name_scope)
        except RecursionError:  # generated code nested past the interpreter's limit
            return None

    def _function(self, name: str, path: str, scope: int) -> Any:
        """The function a bare ``name()`` calls. Classes are left to the general resolution."""
        found = self._name(name, path, scope, None)
        if found is None or found[0] != "function":
            return None
        return self._definition(found, 2 if found[1] == path else 3)

    def _member(self, expr: Tuple, scope: int, name: str, path: str) -> Any:
        value = self._evaluate(expr, path, scope, None)
        if value is None or value == NOTHING:
            return None
        on_self = expr[0] == "name" and self._is_self(path, scope, expr[1])
        member = self._attribute(value, name)
        if member is not None and member[0] in ("function", "class"):
            return self._definition(member, 1 if on_self or value[0] == "super" else 6 if value[0] == "module" else 3)
        # `self` may be an instance of a subclass, which can define the method.
        known = value[0] in ("instance", "class", "outside", "library", "list", "dict", "tuple")
        return NO_SUCH_MEMBER if known and not on_self else None

    def _definition(self, value: Tuple, tier: int) -> Member:
        path, key = value[1:3] if value[0] == "function" else value[1]
        definition = self._scope(path, key)
        parent = self._scope(path, definition["parent"])
        owner = parent["name"] if value[0] == "function" and parent["kind"] == "class" else None
        return Member(path, definition["name"], definition["line"], owner, tier)

    # ── scopes ──
    def _scope(self, path: str, key: int) -> Dict[str, Any]:
        return self._files[path]["py_scopes"][key]

    def _find(self, path: str, scope: int, name: str) -> Optional[Tuple[int, bool]]:
        """The scope whose *name* is visible from *scope*, and whether a class body lies
        between them. A class body's names are visible in that body only."""
        at: Optional[int] = scope
        crossed, inside = False, True
        while at is not None:
            facts = self._scope(path, at)
            is_class = facts["kind"] == "class"
            if name in facts["names"] and (inside or not is_class):
                return at, crossed
            crossed = crossed or is_class
            inside = inside and facts["kind"] == "narrowed"
            at = facts["parent"]
        return None

    def _is_self(self, path: str, scope: int, name: str) -> bool:
        found = self._find(path, scope, name)
        return found is not None and any(
            binding[0] == "self" for binding in self._scope(path, found[0])["names"][name])

    def _definition_at(self, path: str, line: Optional[int]) -> Optional[int]:
        """The scope of the class or function defined at *line* of the file."""
        by_line = self._definitions.get(path)
        if by_line is None:
            by_line = self._definitions[path] = {
                facts["line"]: key for key, facts in self._files[path]["py_scopes"].items() if "line" in facts
            }
        return by_line.get(line)

    # ── evaluation ──
    def _memo(self, key: Tuple, compute: Callable[[], Value]) -> Value:
        """*compute()* once per *key*. A value that depends on itself (``e = e or X()``)
        reads as NOTHING while it is computed. What was computed inside such a cycle, or
        cut off at MAX_DEPTH, depends on where evaluation started: it is kept for the
        current call only, so results never depend on the order calls are resolved in."""
        if key in self._cache:
            return self._cache[key]
        if key in self._active:
            self._reached = min(self._reached, self._active[key])
            return NOTHING
        if key in self._partial:
            self._reached = -1
            return self._partial[key]
        depth = len(self._active)
        if depth >= MAX_DEPTH:
            self._reached = -1
            return None
        outer, self._reached = self._reached, MAX_DEPTH
        self._active[key] = depth
        try:
            value = compute()
        finally:
            del self._active[key]
        if self._reached >= depth:
            self._cache[key] = value
            self._reached = outer
        else:
            self._partial[key] = value
            self._reached = min(outer, self._reached)
        return value

    def _evaluate(self, expr: Optional[Tuple], path: str, scope: int, me: Value) -> Value:
        """The value of *expr* in *scope*. *me*: what ``self`` is there, when the method
        was reached through a receiver (a subclass instance keeps its own type)."""
        if expr is None:
            return None
        kind = expr[0]
        if kind == "none":
            return NOTHING
        if kind == "name":
            return self._name(expr[1], path, scope, me)
        if kind == "any":
            return _join(self._evaluate(part, path, scope, me) for part in expr[1:])
        if kind == "plain":
            return OUTSIDE
        if kind == "list":
            return ("list", _join(self._evaluate(part, path, scope, me) for part in expr[1]))
        if kind == "tuple":
            return ("tuple", tuple(self._evaluate(part, path, scope, me) for part in expr[1]))
        if kind == "dict":
            return ("dict", self._evaluate(expr[1], path, scope, me), self._evaluate(expr[2], path, scope, me))
        if kind == "comprehension":
            return ("list", self._evaluate(expr[1], path, expr[2], me))
        if kind == "union":  # a type, not a value
            return None
        if kind == "attr":
            narrowed = self._narrowed(expr, path, scope, me)
            if narrowed is not None:
                return narrowed
        if kind == "call" and expr[1][0] == "name" and self._find(path, scope, expr[1][1]) is None:
            value = self._builtin_call(expr[1][1], expr[2], path, scope, me)
            if value is not None:
                return value
        value = self._evaluate(expr[1], path, scope, me)
        if kind == "attr":
            return self._attribute(value, expr[2])
        if kind == "call":
            return self._call(value)
        if kind == "item":
            return self._item(value, expr[3])
        if kind == "each":
            return self._each(value)
        if kind == "part":
            return self._part(value, expr[2])
        return value[1] if value is not None and value[0] == "awaitable" else None

    def _narrowed(self, expr: Tuple, path: str, scope: Optional[int], me: Value) -> Value:
        """What ``isinstance(self.x, T)`` around *scope* says ``self.x`` is."""
        names: List[str] = []
        while expr[0] == "attr":
            names.append(expr[2])
            expr = expr[1]
        if expr[0] != "name":
            return None
        dotted = ".".join([expr[1], *reversed(names)])
        while scope is not None and self._scope(path, scope)["kind"] in ("narrowed", "comprehension"):
            facts = self._scope(path, scope)
            if facts["kind"] == "narrowed" and dotted in facts["names"]:
                return self._bindings(facts["names"][dotted], path, me)
            scope = facts["parent"]
        return None

    def _name(self, name: str, path: str, scope: int, me: Value) -> Value:
        found = self._find(path, scope, name)
        if found is None:
            return self._target(self._targets.resolve_unbound(self._files[path], name))
        owner, crossed = found
        facts = self._scope(path, owner)
        if crossed or facts["kind"] == "module":
            me = None
        return self._memo(("name", path, owner, name, me),
                          lambda: self._bindings(facts["names"][name], path, me))

    def _bindings(self, bindings: List[Tuple], path: str, me: Value) -> Value:
        """What the bindings of one name agree on: its declared type, or its values when
        it declares none (or one from outside the repository: ``x: Mapping = Cache()``)."""
        declared = [binding for binding in bindings if binding[0] == "declared"]
        value = _join(self._binding(binding, path, me) for binding in declared)
        if value is not None and value != NOTHING:
            return value
        return _join(self._binding(binding, path, me) for binding in bindings if binding[0] != "declared")

    def _binding(self, binding: Tuple, path: str, me: Value) -> Value:
        kind = binding[0]
        if kind == "value":
            return self._evaluate(binding[1], path, binding[2], me)
        if kind == "declared":
            return self._annotation(_parse_annotation(binding[1]), path, binding[2], me)
        if kind == "import":
            return self._module(path, binding[1], binding[2], ())
        if kind == "class":
            return ("class", (path, binding[1]))
        if kind == "def":
            return ("function", path, binding[1], None)
        return me or ("instance", (path, binding[1]))

    # ── imports ──
    def _module(self, importer: str, module: str, imported: Optional[str], parts: Tuple[str, ...]) -> Value:
        got = self._targets.resolve_binding(importer, module, imported, parts)
        if isinstance(got, Module):
            return ("module", importer, module, imported, parts)
        return LIBRARY if isinstance(got, External) else self._target(got)

    def _target(self, target: Any) -> Value:
        if not isinstance(target, Found) or target.path not in self._files:
            return None
        if target.label == "Variable":
            if target.name not in self._scope(target.path, MODULE)["names"]:
                return None
            return self._name(target.name, target.path, MODULE, None)
        key = self._definition_at(target.path, target.line)
        if key is None:
            return None
        if target.label == "Class":
            return ("class", (target.path, key))
        return ("function", target.path, key, None)

    # ── members ──
    def _attribute(self, value: Value, name: str) -> Value:
        if value is None or value == NOTHING or value in _ELSEWHERE:
            return value
        if value[0] == "module":
            return self._module(value[1], value[2], value[3], value[4] + (name,))
        if value[0] == "any":
            # A part that has no such member is not the one the code reads it from.
            having = [part for part in value[1] if part[0] not in ("list", "dict", "tuple") and not self._lacks(part, name)]
            return _join(self._attribute(part, name) for part in having or value[1])
        if value[0] in ("list", "dict", "tuple"):
            return ("method", value, name)
        if value[0] not in ("instance", "class", "super"):
            return None
        past = False
        receiver = value[2] if value[0] == "super" else value
        for path, key in self._mro(receiver[1]):
            facts = self._scope(path, key)
            if value[0] == "super" and not past:
                past = (path, key) == value[1]
                continue
            bindings = facts["names"].get(name, []) + facts["attributes"].get(name, [])
            if bindings:
                found = self._memo(("attribute", path, key, name, receiver),
                                   lambda: self._bindings(bindings, path, receiver))
                if receiver[0] == "instance" and found is not None and found[0] == "instance" \
                        and not self._lacks(found, "__get__"):
                    return self._memo(("descriptor", path, key, name, receiver),
                                      lambda: self._described(found, bindings, path, receiver))
                return self._bind_method(found, (path, key), receiver)
        return None

    def _described(self, descriptor: Tuple, bindings: List[Tuple], path: str, me: Value) -> Value:
        """What a descriptor held by a class gives when read through an instance. The type
        variable its ``__get__`` returns is what its annotation fills in: ``x: Late[Engine]``."""
        owner, facts = next((cls[0], self._scope(*cls)) for cls in self._mro(descriptor[1])
                            if "__get__" in self._scope(*cls)["names"])
        getters = [self._scope(owner, binding[1]) for binding in facts["names"]["__get__"] if binding[0] == "def"]
        if any(self._gives_type_variable(getter["returns"], owner, getter["parent"]) for getter in getters):
            for binding in bindings:
                declared = _parse_annotation(binding[1]) if binding[0] == "declared" else None
                if isinstance(declared, ast.Subscript) and not isinstance(declared.slice, ast.Tuple):
                    return self._annotation(declared.slice, path, binding[2], me)
            return None
        return _join(self._call(("function", owner, binding[1], descriptor))
                     for binding in facts["names"]["__get__"] if binding[0] == "def")

    def _gives_type_variable(self, annotation: Optional[str], path: str, scope: int) -> bool:
        """Whether *annotation* is a type variable, or a union with one (``T | None``)."""
        pending = [_parse_annotation(annotation)] if annotation else []
        while pending:
            node = pending.pop()
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                pending.append(_parse_annotation(node.value))
            elif isinstance(node, ast.BinOp):
                pending += [node.left, node.right]
            elif isinstance(node, ast.Subscript) and getattr(node.value, "id", None) in ("Optional", "Union"):
                pending += node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            elif isinstance(node, ast.Name):
                found = self._find(path, scope, node.id)
                bindings = self._scope(path, found[0])["names"][node.id] if found else ()
                if any(binding[0] == "value" and binding[1] and binding[1][0] == "call"
                       and binding[1][1][-1] == "TypeVar" for binding in bindings):
                    return True
        return False

    def _lacks(self, value: Tuple, name: str) -> bool:
        """Whether the class of *value* is known to have no member *name*."""
        return value[0] in ("instance", "class") and not any(
            name in facts["names"] or name in facts["attributes"]
            for facts in (self._scope(*cls) for cls in self._mro(value[1])))

    def _bind_method(self, found: Value, owner: ClassKey, receiver: Tuple) -> Value:
        """A function read through its class: a property gives its value, a method keeps
        the receiver it is called on."""
        if found is None or found[0] != "function" or found[1] != owner[0]:
            return found
        function = self._scope(found[1], found[2])
        if function["parent"] != owner[1]:
            return found
        decorators = function["decorators"]
        if "staticmethod" in decorators:
            return found
        if "classmethod" in decorators or function["name"] in _CLASS_RECEIVERS:
            return found[:3] + (("class", receiver[1]),)
        if receiver[0] == "class":
            return None if _PROPERTIES.intersection(decorators) else found
        bound = found[:3] + (receiver,)
        return self._call(bound) if _PROPERTIES.intersection(decorators) else bound

    def _call(self, value: Value) -> Value:
        """What calling *value* gives."""
        if value is None or value == NOTHING or value == OUTSIDE:
            return value
        if value[0] == "any":
            return _join(self._call(part) for part in value[1])
        if value[0] == "method":
            return self._container_call(value[1], value[2])
        if value[0] == "class":
            return ("instance", value[1])
        if value[0] == "instance":
            method = self._attribute(value, "__call__")
            return self._call(method) if method is not None and method[0] == "function" else None
        if value[0] != "function":
            return None
        return self._memo(("return",) + value[1:], lambda: self._returned(*value[1:]))

    def _returned(self, path: str, key: int, me: Value) -> Value:
        function = self._scope(path, key)
        if function["returns"] and function["returns"] == function["self_type"]:
            # def __enter__(self: T) -> T: the receiver itself
            value = me or ("instance", (path, function["parent"]))
        elif function["returns"]:
            value = self._annotation(_parse_annotation(function["returns"]), path, function["parent"], me)
        elif function["yields"] or not _TRANSPARENT.issuperset(function["decorators"]):
            return None
        else:
            value = _join(self._evaluate(expr, path, key, me) for expr in function["values"])
        return ("awaitable", value) if function["is_async"] and value is not None else value

    # ── containers ──
    def _each(self, value: Value) -> Value:
        """An element of what iterating over *value* gives."""
        if value is None or value == NOTHING or value == OUTSIDE:
            return value
        if value[0] == "any":
            return _join(self._each(part) for part in value[1])
        if value[0] in ("list", "dict"):
            return value[1]
        if value[0] == "tuple":
            return _join(value[1])
        if value[0] == "instance":
            for method in ("__iter__", "__aiter__"):
                iterator = self._call(self._attribute(value, method))
                if iterator is not None and iterator[0] in ("list", "tuple"):
                    return self._each(iterator)
        return None

    def _item(self, value: Value, position: Optional[int]) -> Value:
        """What ``value[…]`` gives."""
        if value is not None and value[0] == "any":
            return _join(self._item(part, position) for part in value[1])
        if value is not None and value[0] == "dict":
            return value[2]
        if value is not None and value[0] == "tuple" and position is not None:
            return self._part(value, position)
        if value is not None and value[0] == "class":  # Repo[User]
            return value
        if value is not None and value[0] == "instance":
            return self._call(self._attribute(value, "__getitem__"))
        return self._each(value)

    def _part(self, value: Value, position: int) -> Value:
        """What the name at *position* gets when *value* is unpacked."""
        if value is not None and value[0] == "any":
            return _join(self._part(part, position) for part in value[1])
        if value is not None and value[0] == "tuple":
            return value[1][position] if position < len(value[1]) else None
        if value is not None and value[0] == "instance":
            facts = self._scope(*value[1])
            if any(base[-1] == "NamedTuple" for base in facts["bases"]):
                fields = [name for name, bound in facts["names"].items() if bound[0][0] == "declared"]
                return self._attribute(value, fields[position]) if position < len(fields) else None
        return self._each(value)

    def _container_call(self, container: Tuple, method: str) -> Value:
        """What a method of a built-in container gives."""
        if container[0] == "dict":
            if method in ("get", "pop", "setdefault"):
                return container[2]
            if method == "items":
                return ("list", ("tuple", container[1:]))
            if method in ("keys", "values"):
                return ("list", container[1 if method == "keys" else 2])
            return container if method == "copy" else None
        if method in ("pop", "popleft"):
            return self._each(container)
        return container if method in ("copy", "union", "difference", "intersection") else None

    def _builtin_call(self, name: str, arguments: Tuple, path: str, scope: int, me: Value) -> Value:
        """What a built-in function gives, when that follows from its arguments."""
        if name == "super":
            return self._super(path, scope, me)
        values = [self._evaluate(argument, path, scope, me) for argument in arguments]
        if name in ("str", "int", "float", "bool", "len", "repr", "bytes", "open", "range", "format", "sum", "ord"):
            return OUTSIDE
        if not values:
            return None
        if name in _SAME_ITEMS:
            return ("list", self._each(values[0]))
        if name == "tuple":
            return values[0] if values[0] is not None and values[0][0] == "tuple" else ("list", self._each(values[0]))
        if name == "next":
            return self._each(values[0])
        if name == "enumerate":
            return ("list", ("tuple", (OUTSIDE, self._each(values[0]))))
        if name == "zip":
            return ("list", ("tuple", tuple(map(self._each, values))))
        if name == "filter" and len(values) == 2:
            return ("list", self._each(values[1]))
        if name in ("min", "max"):
            return self._each(values[0]) if len(values) == 1 else _join(values)
        return None

    def _super(self, path: str, scope: Optional[int], me: Value) -> Value:
        """``super()`` in a method: the receiver, with members looked up past the method's own class."""
        while scope is not None:
            facts = self._scope(path, scope)
            parent = facts["parent"]
            if facts["kind"] == "function" and self._scope(path, parent)["kind"] == "class":
                on_class = "classmethod" in facts["decorators"] or facts["name"] in _CLASS_RECEIVERS
                receiver = me if me is not None and me[0] in ("instance", "class") else \
                    ("class" if on_class else "instance", (path, parent))
                return ("super", (path, parent), receiver)
            scope = parent
        return None

    def _mro(self, cls: ClassKey) -> List[ClassKey]:
        """The class and its in-repository bases in method resolution order (C3)."""
        if cls in self._mros:
            return self._mros[cls]
        self._mros[cls] = [cls]  # an inheritance cycle ends here
        path, key = cls
        facts = self._scope(path, key)
        # Evaluated on their own: an MRO never depends on the lookup that needs it.
        state = self._active, self._partial, self._reached
        self._active, self._partial, self._reached = {}, {}, MAX_DEPTH
        try:
            bases = [self._evaluate(base, path, facts["parent"], None) for base in facts["bases"]]
        finally:
            self._active, self._partial, self._reached = state
        parents = list(dict.fromkeys(base[1] for base in bases if base is not None and base[0] == "class"))
        pending = [list(self._mro(parent)) for parent in parents] + [parents]
        order = [cls]
        while any(pending):
            pending = [sequence for sequence in pending if sequence]
            head = next((s[0] for s in pending if not any(s[0] in other[1:] for other in pending)), pending[0][0])
            if head not in order:
                order.append(head)
            pending = [[c for c in sequence if c != head] for sequence in pending]
        self._mros[cls] = order
        return order

    # ── annotations ──
    def _annotation(self, node: Optional[ast.expr], path: str, scope: int, me: Value) -> Value:
        """The value a name annotated *node* holds."""
        if isinstance(node, ast.Constant):
            if node.value is None:
                return NOTHING
            return self._annotation(_parse_annotation(node.value), path, scope, me) \
                if isinstance(node.value, str) else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return _join(self._annotation(part, path, scope, me) for part in (node.left, node.right))
        if isinstance(node, ast.Subscript):
            head = node.value.attr if isinstance(node.value, ast.Attribute) else getattr(node.value, "id", None)
            arguments = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            if head in ("Optional", "Union"):
                return _join(self._annotation(part, path, scope, me) for part in arguments)
            if head in _WRAPPERS:
                return self._annotation(arguments[0], path, scope, me)
            if head in ("Type", "type"):
                value = self._annotation(arguments[0], path, scope, me)
                return ("class", value[1]) if value is not None and value[0] == "instance" else None
            if head in _LISTS:
                return ("list", self._annotation(arguments[0], path, scope, me))
            if head in _DICTS and len(arguments) == 2:
                return ("dict", *(self._annotation(part, path, scope, me) for part in arguments))
            if head in ("tuple", "Tuple"):
                if len(arguments) == 2 and isinstance(arguments[1], ast.Constant) and arguments[1].value is Ellipsis:
                    return ("list", self._annotation(arguments[0], path, scope, me))
                return ("tuple", tuple(self._annotation(part, path, scope, me) for part in arguments))
            if head in _AWAITABLES:
                return ("awaitable", self._annotation(arguments[-1], path, scope, me))
            return self._annotation(node.value, path, scope, me)  # Repo[User]
        names: List[str] = []
        while isinstance(node, ast.Attribute):
            names.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        last = names[0] if names else node.id
        if last == "Self":
            return ("instance", me[1]) if me is not None and me[0] in ("instance", "class") else None
        if not names:
            found = self._find(path, scope, node.id)
            if found is None and node.id in _BUILTIN_TYPES - _OPAQUE:
                return ("list", None) if node.id in _LISTS else ("dict", None, None) if node.id in _DICTS else OUTSIDE
            if found is not None:
                alias = self._alias(path, found[0], node.id)
                if alias is not None:
                    return self._memo(("alias", *alias), lambda: self._annotation(
                        _parse_annotation(alias[1]), alias[0], MODULE, None))
        value = self._name(node.id, path, scope, None)
        for name in reversed(names):
            value = self._attribute(value, name)
        if value == LIBRARY:
            return None if last in _OPAQUE else ("list", None) if last in _LISTS else \
                ("dict", None, None) if last in _DICTS else LIBRARY
        return ("instance", value[1]) if value is not None and value[0] == "class" else None

    def _alias(self, path: str, scope: int, name: str) -> Optional[Tuple[str, str]]:
        """Where ``Name = Union[A, B]`` is written, and as what, when *name* is such an alias."""
        bindings = self._scope(path, scope)["names"].get(name, ())
        if len(bindings) == 1 and bindings[0][0] == "import" and bindings[0][2]:
            target = self._targets.resolve_binding(path, bindings[0][1], bindings[0][2], ())
            if not isinstance(target, Found) or target.label != "Variable" or target.path not in self._files:
                return None
            path, scope = target.path, MODULE
            bindings = self._scope(path, MODULE)["names"].get(target.name, ())
        values = [binding[1] for binding in bindings if binding[0] == "value"]
        if scope != MODULE or len(values) != 1 or not values[0] or values[0][0] not in ("item", "union"):
            return None
        return path, values[0][2] if values[0][0] == "item" else values[0][1]
