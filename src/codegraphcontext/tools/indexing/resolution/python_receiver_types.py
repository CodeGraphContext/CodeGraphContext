# src/codegraphcontext/tools/indexing/resolution/python_receiver_types.py
"""Which method a Python call ``receiver.method()`` reaches, from what the code assigns.

The parser records what every name is bound to (``languages/python_scopes.py``). Here a
receiver is evaluated from those facts, across files::

    engine = Engine();  engine.start()      the class the name was assigned
    def f(e: Engine):   e.start()           the declared type
    self.engine.start()                     what the class's methods assign to self.engine
    robot.part().start()                    what part() is declared to return, or returns

The method is then looked up along the class's MRO, so an inherited one is found in the
base that defines it.

Nothing is guessed. A name bound more than once needs every binding to agree (``None``
aside, and a declared type wins); a name, attribute or return value that cannot be
evaluated makes the receiver unknown, and the call is left to the general resolution.

A *value* is one of::

    ("instance", class)   ("class", class)   ("function", path, scope, self value or None)
    ("module", importer, module, imported name, parts)   ("awaitable", value)   NOTHING

with ``class`` a ``(path, scope)`` key, or None when unknown.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ...languages.python_scopes import MODULE
from .python_import_targets import Found, Module, PythonImportTargets, _resolved_posix

ClassKey = Tuple[str, int]
Value = Optional[Tuple]

#: ``None``, or a name whose bindings are still being evaluated: agrees with any value.
NOTHING = ("nothing",)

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
    """The one value all of *values* agree on; None when they differ or one is unknown."""
    result: Value = NOTHING
    for value in values:
        if value is None:
            return None
        if value != NOTHING:
            if result not in (NOTHING, value):
                return None
            result = value
    return result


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
        receiver = call.get("receiver")
        path = _resolved_posix(file_data.get("path") or "")
        if not receiver or path not in self._files:
            return None
        self._active, self._partial, self._reached = {}, {}, MAX_DEPTH
        try:
            return self._member(*receiver, call["name"], path)
        except RecursionError:  # generated code nested past the interpreter's limit
            return None

    def _member(self, expr: Tuple, scope: int, name: str, path: str) -> Any:
        value = self._evaluate(expr, path, scope, None)
        if value is None or value == NOTHING:
            return None
        on_self = expr[0] == "name" and self._is_self(path, scope, expr[1])
        member = self._attribute(value, name)
        if member is not None and member[0] in ("function", "class"):
            path, key = member[1:3] if member[0] == "function" else member[1]
            definition = self._scope(path, key)
            parent = self._scope(path, definition["parent"])
            owner = parent["name"] if member[0] == "function" and parent["kind"] == "class" else None
            tier = 1 if on_self else 6 if value[0] == "module" else 3
            return Member(path, definition["name"], definition["line"], owner, tier)
        # `self` may be an instance of a subclass, which can define the method.
        return None if on_self or value[0] not in ("instance", "class") else NO_SUCH_MEMBER

    # ── scopes ──
    def _scope(self, path: str, key: int) -> Dict[str, Any]:
        return self._files[path]["py_scopes"][key]

    def _find(self, path: str, scope: int, name: str) -> Optional[Tuple[int, bool]]:
        """The scope whose *name* is visible from *scope*, and whether a class body lies
        between them. A class body's names are visible in that body only."""
        at: Optional[int] = scope
        crossed = False
        while at is not None:
            facts = self._scope(path, at)
            is_class = facts["kind"] == "class"
            if name in facts["names"] and (at == scope or not is_class):
                return at, crossed
            crossed = crossed or is_class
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
        value = self._evaluate(expr[1], path, scope, me)
        if kind == "attr":
            return self._attribute(value, expr[2])
        if kind == "call":
            return self._call(value)
        return value[1] if value is not None and value[0] == "awaitable" else None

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
        return self._target(got)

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
        if value is None:
            return None
        if value[0] == "module":
            return self._module(value[1], value[2], value[3], value[4] + (name,))
        if value[0] not in ("instance", "class"):
            return None
        for path, key in self._mro(value[1]):
            facts = self._scope(path, key)
            bindings = facts["names"].get(name, []) + facts["attributes"].get(name, [])
            if bindings:
                found = self._memo(("attribute", path, key, name, value),
                                   lambda: self._bindings(bindings, path, value))
                return self._bind_method(found, (path, key), value)
        return None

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
        if value is None:
            return None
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
            return self._annotation(node.value, path, scope, me)  # Repo[User]
        names: List[str] = []
        while isinstance(node, ast.Attribute):
            names.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        if (names[0] if names else node.id) == "Self":
            return ("instance", me[1]) if me is not None else None
        value = self._name(node.id, path, scope, None)
        for name in reversed(names):
            value = self._attribute(value, name)
        return ("instance", value[1]) if value is not None and value[0] == "class" else None
