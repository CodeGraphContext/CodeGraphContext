# src/codegraphcontext/tools/languages/python_scopes.py
"""What every name of a Python file is bound to, scope by scope.

``collect_scopes`` walks the syntax tree once and records, for each module, class,
function, lambda and comprehension, the values assigned to its names, the annotations
they carry, the ``self.x`` attributes a class's methods assign and the values a function
returns. Nothing is resolved here: ``resolution/python_receiver_types.py`` evaluates
these facts at link time, when every file of the repository is known.

Scopes are keyed by the start byte of their node (the module is ``MODULE``). Everything
is plain dicts, lists and tuples, so the facts can cross a process boundary.

An *expression* keeps only what can carry a type::

    ("name", n)  ("attr", expr, n)  ("call", expr, arguments)  ("await", expr)  ("any", a, b)  ("none",)
    ("list", exprs)  ("tuple", exprs)  ("dict", key, value)  ("comprehension", expr, scope)
    ("item", expr, text)      ``a[0]``; *text* as written, which may be a type: ``Union[A, B]``
    ("each", expr)            an element of what is iterated
    ("part", expr, position)  one of the values unpacked from expr
    ("union", text)           ``A | B``
    ("plain",)                a string, a number, a comparison, …

and is None for anything else. A *binding* is one way a name gets its value::

    ("value", expr or None, scope)   an assignment (None: a value of unknown type)
    ("declared", annotation, scope)  ``x: T``, a parameter ``x: T`` (next to its value)
    ("import", module, name or None) ``from module import name`` / ``import module``
    ("class", scope) / ("def", scope)
    ("self", class scope)            a method's first parameter

The body of ``if isinstance(x, T):`` is a scope of its own in which x (or ``self.x``) is a T, and
so is what follows ``if not isinstance(x, T): return`` or ``assert isinstance(x, T)``. Everything
else such a scope binds belongs to the one around it.
"""

from __future__ import annotations

import io
from typing import Any, Dict, List, Optional, Tuple

MODULE = -1

Expr = Optional[Tuple]
Scope = Dict[str, Any]

_COMPREHENSIONS = frozenset({
    "list_comprehension", "set_comprehension", "dictionary_comprehension", "generator_expression",
})
#: Methods of the built-in types. ``x.items()`` on an unknown x says nothing about which items it is.
BUILTIN_METHODS = frozenset(
    name for kind in (str, bytes, list, dict, set, tuple, int, float, io.TextIOWrapper) for name in dir(kind))
_LEAVES = frozenset({"raise_statement", "return_statement", "continue_statement", "break_statement"})
_BODY_SCOPES = frozenset({"function_definition", "class_definition", "lambda"})
_PATTERNS = frozenset({
    "pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern", "as_pattern_target",
    "parenthesized_expression", "tuple", "list",
})
_UNKNOWN = ("value", None, MODULE)
_PLAIN = frozenset({
    "string", "concatenated_string", "integer", "float", "true", "false", "comparison_operator", "not_operator",
})
#: Scopes that evaluate names but do not own the ones a statement inside them binds.
_BORROWED = frozenset({"comprehension", "narrowed"})

#: A later ``def`` of the same name that adds to a definition instead of replacing it.
_COMPANION_DECORATORS = frozenset({"overload", "setter", "deleter"})
#: Methods whose first parameter is the class without a ``@classmethod``.
_IMPLICIT_CLASSMETHODS = frozenset({"__new__", "__init_subclass__", "__class_getitem__"})


def _text(node: Any) -> str:
    return node.text.decode("utf-8") if node is not None and node.text is not None else ""


def type_expression(node: Any) -> Expr:
    """*node* reduced to the part of it that decides its type, or None."""
    if node is None:
        return None
    kind = node.type
    if kind == "identifier":
        return ("name", _text(node))
    if kind == "attribute":
        base = type_expression(node.child_by_field_name("object"))
        return ("attr", base, _text(node.child_by_field_name("attribute"))) if base else None
    if kind == "call":
        callee = type_expression(node.child_by_field_name("function"))
        arguments = node.child_by_field_name("arguments")
        return ("call", callee, tuple(
            type_expression(child) for child in arguments.named_children if child.type not in ("comment", "keyword_argument")
        ) if arguments is not None and arguments.type == "argument_list" else ()) if callee else None
    if kind == "none":
        return ("none",)
    if kind == "assignment":  # a = b = value
        return type_expression(node.child_by_field_name("right"))
    if kind == "named_expression":
        return type_expression(node.child_by_field_name("value"))
    children = [child for child in node.named_children if child.type != "comment"]
    if kind == "parenthesized_expression" and len(children) == 1:
        return type_expression(children[0])
    if kind == "await" and len(children) == 1:
        awaited = type_expression(children[0])
        return ("await", awaited) if awaited else None
    if kind == "conditional_expression" and len(children) == 3:
        return _either(children[0], children[2])
    if kind == "boolean_operator" and node.child_by_field_name("operator").type == "or":
        return _either(node.child_by_field_name("left"), node.child_by_field_name("right"))
    if kind in _PLAIN:
        return ("plain",)
    if kind == "subscript":
        base = type_expression(node.child_by_field_name("value"))
        index = node.child_by_field_name("subscript")
        if base is None or index is None:
            return None
        if index.type == "slice":
            return base
        position = int(_text(index)) if index.type == "integer" and _text(index).isdecimal() else None
        return ("item", base, _text(node), position)
    if kind == "binary_operator" and node.child_by_field_name("operator").type == "|":
        return ("union", _text(node))
    if kind in ("list", "set", "tuple", "expression_list"):
        return ("tuple" if kind in ("tuple", "expression_list") else "list", tuple(map(type_expression, children)))
    if kind == "dictionary":
        pairs = [child for child in children if child.type == "pair"]
        if len(pairs) != len(children):
            return ("dict", None, None)
        return ("dict", ("any", *(type_expression(pair.child_by_field_name("key")) for pair in pairs)),
                ("any", *(type_expression(pair.child_by_field_name("value")) for pair in pairs)))
    if kind in ("list_comprehension", "set_comprehension", "generator_expression"):
        return ("comprehension", type_expression(node.child_by_field_name("body")), node.start_byte)
    return None


def _either(left: Any, right: Any) -> Expr:
    first, second = type_expression(left), type_expression(right)
    return ("any", first, second) if first and second else None


def _narrowed(condition: Any) -> List[Tuple[str, str]]:
    """The (name or ``self.attribute``, type) pairs that hold where *condition* does."""
    found, pending = [], [condition]
    while pending:
        condition = pending.pop()
        if condition is None:
            continue
        if condition.type == "parenthesized_expression" or (
            condition.type == "boolean_operator" and condition.child_by_field_name("operator").type == "and"
        ):
            pending.extend(condition.named_children)
        elif condition.type == "call" and _text(condition.child_by_field_name("function")) == "isinstance":
            arguments = condition.child_by_field_name("arguments").named_children
            if len(arguments) == 2 and arguments[0].type in ("identifier", "attribute"):
                types = arguments[1].named_children if arguments[1].type == "tuple" else [arguments[1]]
                found.append((_text(arguments[0]), " | ".join(map(_text, types))))
    return found


def _guarded(statement: Any) -> List[Tuple[str, str]]:
    """What holds after *statement*: ``assert isinstance(x, T)``, or
    ``if not isinstance(x, T):`` with a body that leaves."""
    if statement.type == "assert_statement" and statement.named_children:
        return _narrowed(statement.named_children[0])
    if statement.type != "if_statement" or statement.child_by_field_name("alternative") is not None:
        return []
    condition = statement.child_by_field_name("condition")
    body = [child for child in statement.child_by_field_name("consequence").named_children if child.type != "comment"]
    if condition.type != "not_operator" or not body or body[-1].type not in _LEAVES:
        return []
    return _narrowed(condition.child_by_field_name("argument"))


def call_key(call: Any) -> Tuple[int, int]:
    return call.start_byte, call.end_byte


def collect_scopes(root: Any) -> Tuple[Dict[int, Scope], Dict[Tuple[int, int], int]]:
    """Every scope of the file, by key (see the module docstring), and the scope each call
    (``call_key``) is evaluated in. Decorators, defaults, annotations and base classes
    belong to the scope around the definition they sit on."""
    collector = _Collector()
    return collector.run(root), collector.calls


class _Collector:
    def __init__(self) -> None:
        self.scopes: Dict[int, Scope] = {}
        self.calls: Dict[Tuple[int, int], int] = {}

    def run(self, root: Any) -> Dict[int, Scope]:
        self._open(MODULE, "module", None)
        # Source order: a ``global`` statement precedes the assignments it redirects,
        # and a method's parameters are bound before its body is read.
        pending: List[Tuple[Any, int]] = [(root, MODULE)]
        while pending:
            node, scope = pending.pop()
            handler = getattr(self, "_on_" + node.type, None)
            children = handler(node, scope) if handler else None
            if children is None:
                children = [(child, scope) for child in node.named_children]
            pending.extend(reversed(children))
        for scope in self.scopes.values():
            scope.pop("redirects")
        return self.scopes

    # ── scopes and bindings ──
    def _open(self, key: int, kind: str, parent: Optional[int], **facts: Any) -> Scope:
        scope = self.scopes[key] = {"kind": kind, "parent": parent, "names": {}, "redirects": {}, **facts}
        return scope

    def _owner(self, scope: int) -> int:
        """The scope that owns what a statement in *scope* binds."""
        while self.scopes[scope]["kind"] == "narrowed":
            scope = self.scopes[scope]["parent"]
        return scope

    def _bind(self, scope: int, name: str, binding: Tuple) -> None:
        scope = self._owner(scope)
        owner = self.scopes[scope]["redirects"].get(name, scope)
        bindings = self.scopes[owner]["names"].setdefault(name, [])
        if binding not in bindings:
            bindings.append(binding)

    def _bind_target(self, target: Any, scope: int, binding: Tuple) -> None:
        """Bind an assignment target, or each part of an unpacked one."""
        if target is None:
            return
        if target.type == "identifier":
            self._bind(scope, _text(target), binding)
        elif target.type == "attribute":
            self._bind_attribute(target, scope, binding)
        elif target.type in _PATTERNS:
            value = binding[1] if binding[0] == "value" else None
            wrapped = target.type in ("parenthesized_expression", "as_pattern_target")
            starred = False
            for position, child in enumerate(target.named_children):
                starred = starred or child.type == "list_splat_pattern"
                part = value if wrapped else ("part", value, position) if value and not starred else None
                self._bind_target(child, scope, ("value", part, binding[2]) if part else _UNKNOWN)

    def _bind_attribute(self, target: Any, scope: int, binding: Tuple) -> None:
        """``self.x = value``: an attribute of the class *self* is an instance of."""
        receiver = target.child_by_field_name("object")
        if receiver is None or receiver.type != "identifier":
            return
        name, at = _text(receiver), scope
        while at is not None and name not in self.scopes[at]["names"]:
            at = self.scopes[at]["parent"]
        if at is None:
            return
        owner = next((b[1] for b in self.scopes[at]["names"][name] if b[0] == "self"), None)
        if owner is not None:
            attributes = self.scopes[owner]["attributes"]
            attributes.setdefault(_text(target.child_by_field_name("attribute")), []).append(binding)

    def _function_scope(self, scope: int) -> int:
        while self.scopes[scope]["kind"] in _BORROWED:
            scope = self.scopes[scope]["parent"]
        return scope

    # ── definitions ──
    def _on_class_definition(self, node: Any, scope: int) -> List[Tuple[Any, int]]:
        key, name = node.start_byte, node.child_by_field_name("name")
        bases = node.child_by_field_name("superclasses")
        exprs = []
        for base in bases.named_children if bases is not None else ():
            if base.type == "subscript":  # class Repo(Base[User])
                base = base.child_by_field_name("value")
            exprs.append(type_expression(base))
        self._open(key, "class", scope, name=_text(name), line=name.start_point[0] + 1,
                   bases=[expr for expr in exprs if expr], attributes={})
        self._bind(scope, _text(name), ("class", key))
        return self._children(node, scope, key)

    def _on_function_definition(self, node: Any, scope: int) -> List[Tuple[Any, int]]:
        key, name_node = node.start_byte, node.child_by_field_name("name")
        name = _text(name_node)
        decorators = []
        if node.parent is not None and node.parent.type == "decorated_definition":
            for child in node.parent.named_children:
                if child.type == "decorator" and child.named_children:
                    decorators.append(_text(child.named_children[0]).split("(")[0].rsplit(".", 1)[-1].strip())
        annotation = node.child_by_field_name("return_type")
        self._open(key, "function", scope, name=name, line=name_node.start_point[0] + 1,
                   decorators=decorators, returns=_text(annotation) or None, self_type=None,
                   values=[], yields=False,
                   is_async=any(child.type == "async" for child in node.children))
        if not _COMPANION_DECORATORS.intersection(decorators):
            self._bind(scope, name, ("def", key))

        parameters = node.child_by_field_name("parameters")
        for position, parameter in enumerate(parameters.named_children if parameters is not None else ()):
            takes_self = (position == 0 and parameter.type in ("identifier", "typed_parameter")
                          and self.scopes[scope]["kind"] == "class" and "staticmethod" not in decorators)
            if takes_self:
                receiver = parameter if parameter.type == "identifier" else parameter.named_children[0]
                self._bind(key, _text(receiver), ("self", scope))
                self.scopes[key]["self_type"] = _text(parameter.child_by_field_name("type")) or None
            else:
                self._bind_parameter(parameter, key, scope)
        return self._children(node, scope, key)

    def _on_lambda(self, node: Any, scope: int) -> List[Tuple[Any, int]]:
        key = node.start_byte
        self._open(key, "lambda", scope)
        parameters = node.child_by_field_name("parameters")
        for parameter in parameters.named_children if parameters is not None else ():
            self._bind_parameter(parameter, key, scope)
        return self._children(node, scope, key)

    def _bind_parameter(self, parameter: Any, key: int, outer: int) -> None:
        name = parameter.child_by_field_name("name")
        if name is None and parameter.type != "identifier":  # typed_parameter, *args, **kwargs
            name = parameter.named_children[0] if parameter.named_children else None
        elif name is None:
            name = parameter
        annotation = parameter.child_by_field_name("type")
        if name is None:
            return
        if name.type == "identifier" and annotation is not None:
            self._bind(key, _text(name), ("declared", _text(annotation), outer))
        if name.type in ("list_splat_pattern", "dictionary_splat_pattern"):
            wrapper = "tuple[%s, ...]" if name.type == "list_splat_pattern" else "dict[str, %s]"
            name = name.named_children[0] if name.named_children else None
            if name is not None and annotation is not None:
                self._bind(key, _text(name), ("declared", wrapper % _text(annotation), outer))
        if name is not None and name.type == "identifier":
            self._bind(key, _text(name), _UNKNOWN)

    @staticmethod
    def _children(node: Any, outer: int, inner: int) -> List[Tuple[Any, int]]:
        body = node.child_by_field_name("body")
        return [(child, inner if child == body else outer) for child in node.named_children]

    def _comprehension(self, node: Any, scope: int) -> List[Tuple[Any, int]]:
        self._open(node.start_byte, "comprehension", scope)
        return [(child, node.start_byte) for child in node.named_children]

    _on_list_comprehension = _on_set_comprehension = _comprehension
    _on_dictionary_comprehension = _on_generator_expression = _comprehension

    # ── statements that bind names ──
    def _on_assignment(self, node: Any, scope: int) -> None:
        target, value = node.child_by_field_name("left"), node.child_by_field_name("right")
        annotation = node.child_by_field_name("type")
        if annotation is not None:
            self._bind_target(target, scope, ("declared", _text(annotation), scope))
        if value is not None:
            self._bind_target(target, scope, ("value", type_expression(value), scope))

    def _on_named_expression(self, node: Any, scope: int) -> None:
        value = type_expression(node.child_by_field_name("value"))
        self._bind_target(node.child_by_field_name("name"), self._function_scope(scope), ("value", value, scope))

    def _on_augmented_assignment(self, node: Any, scope: int) -> None:
        self._bind_target(node.child_by_field_name("left"), scope, _UNKNOWN)

    def _on_for_statement(self, node: Any, scope: int) -> None:
        iterated = type_expression(node.child_by_field_name("right"))
        self._bind_target(node.child_by_field_name("left"), scope,
                          ("value", ("each", iterated), scope) if iterated else _UNKNOWN)

    _on_for_in_clause = _on_for_statement

    def _on_if_statement(self, node: Any, scope: int) -> Optional[List[Tuple[Any, int]]]:
        inside = self._narrow(node.start_byte, _narrowed(node.child_by_field_name("condition")), scope)
        body = node.child_by_field_name("consequence")
        return [(child, inside if child == body else scope) for child in node.named_children]

    _on_elif_clause = _on_if_statement

    def _narrow(self, key: int, types: List[Tuple[str, str]], scope: int) -> int:
        """A scope in which *types* hold, or *scope* when there are none."""
        if not types:
            return scope
        self._open(key, "narrowed", scope)
        for name, annotation in types:
            self.scopes[key]["names"][name] = [("declared", annotation, scope)]
        return key

    def _on_block(self, node: Any, scope: int) -> List[Tuple[Any, int]]:
        children = []
        for child in node.named_children:
            children.append((child, scope))
            if child.type in ("if_statement", "assert_statement"):
                scope = self._narrow(child.start_byte, _guarded(child), scope)
        return children

    def _on_call(self, node: Any, scope: int) -> None:
        self.calls[call_key(node)] = scope

    def _on_as_pattern(self, node: Any, scope: int) -> None:
        """``with value as name`` holds what ``__enter__`` returns; ``except`` and
        ``case`` targets are unknown."""
        alias = node.child_by_field_name("alias")
        if alias is None or not alias.named_children:
            return
        binding = _UNKNOWN
        if node.parent is not None and node.parent.type == "with_item":
            manager = type_expression(node.named_children[0])
            statement = node.parent.parent.parent
            if manager and statement is not None:
                if any(child.type == "async" for child in statement.children):
                    entered = ("await", ("call", ("attr", manager, "__aenter__"), ()))
                else:
                    entered = ("call", ("attr", manager, "__enter__"), ())
                binding = ("value", entered, scope)
        self._bind_target(alias.named_children[0], scope, binding)

    def _on_case_pattern(self, node: Any, scope: int) -> List:
        """A capture pattern (``case name``) binds a part of the matched value; the
        class of ``case Engine(...)`` and a dotted constant bind nothing."""
        pending = [node]
        while pending:
            current = pending.pop()
            if current.type == "dotted_name":
                if len(current.named_children) == 1 and current.parent.type != "class_pattern":
                    self._bind(scope, _text(current), _UNKNOWN)
                continue
            pending.extend(current.named_children)
        return []

    def _on_import_statement(self, node: Any, scope: int) -> List:
        for item in node.children_by_field_name("name"):
            if item.type == "aliased_import":
                self._bind(scope, _text(item.child_by_field_name("alias")),
                           ("import", _text(item.child_by_field_name("name")), None))
            else:
                root = _text(item).split(".", 1)[0]
                self._bind(scope, root, ("import", root, None))
        return []

    def _on_import_from_statement(self, node: Any, scope: int) -> List:
        module = _text(node.child_by_field_name("module_name"))
        for item in node.children_by_field_name("name"):
            alias = item.child_by_field_name("alias") if item.type == "aliased_import" else None
            name = _text(item.child_by_field_name("name") if alias is not None else item)
            self._bind(scope, _text(alias) or name, ("import", module, name))
        return []

    def _on_global_statement(self, node: Any, scope: int) -> List:
        for name in node.named_children:
            self.scopes[self._owner(scope)]["redirects"][_text(name)] = MODULE
        return []

    def _on_nonlocal_statement(self, node: Any, scope: int) -> List:
        for name in node.named_children:
            outer = self.scopes[self._owner(scope)]["parent"]
            while outer is not None and (self.scopes[outer]["kind"] in ("class", "narrowed")
                                         or _text(name) not in self.scopes[outer]["names"]):
                outer = self.scopes[outer]["parent"]
            if outer is not None:
                self.scopes[self._owner(scope)]["redirects"][_text(name)] = outer
        return []

    # ── what a function returns ──
    def _on_return_statement(self, node: Any, scope: int) -> None:
        function = self.scopes[self._function_scope(scope)]
        if function["kind"] == "function":
            value = type_expression(node.named_children[0]) if node.named_children else ("none",)
            if value not in function["values"]:
                function["values"].append(value)

    def _on_yield(self, node: Any, scope: int) -> None:
        function = self.scopes[self._function_scope(scope)]
        if function["kind"] == "function":
            function["yields"] = True
