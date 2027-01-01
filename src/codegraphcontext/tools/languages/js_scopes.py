"""What the names of a JavaScript or TypeScript file hold, scope by scope.

``collect_scopes`` walks the syntax tree once and records what each name is bound to, the
members of every class, interface and object literal, what functions take and return, and
what the file exports. Nothing is resolved here: ``resolution/js_targets.py`` evaluates
these facts at link time, when every file of the repository is known.

Scopes are keyed by the start byte of their node (the file is ``MODULE``). Everything is
plain dicts, lists and tuples, so the facts can cross a process boundary.

An *expression* keeps only what can carry a type, and is None for anything else::

    ("name", n)  ("this",)  ("super",)  ("attr", expr, n)  ("item", expr)  ("await", expr)
    ("call", expr, arguments, type arguments)  ("new", expr, arguments, type arguments)
    ("function" | "class" | "object", scope)  ("list", exprs)  ("any", exprs)
    ("as", type)  ("require", module)  ("import", module)  ("plain",): a string, number, …

So is a *type*::

    ("ref", names, arguments)  ("list", type)  ("any" | "all", types)  ("literal", scope)
    ("returned", function scope): what it is declared to return
    ("signature", scope)  ("typeof", expr)  ("member", type, n)  ("this",)  ("plain",)

A *binding* is one way a name gets its value::

    ("value", expr, scope)  ("type", type, scope)  ("import", module, name)
    ("definition", scope)   a function, class, interface, type alias or namespace
    ("parameter", function scope, position)        one without a declared type

and a *member* of a class, interface or object is ``("method" | "getter", scope)``, or a
binding of the first two kinds.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

MODULE = -1

Expr = Optional[Tuple]
Type = Optional[Tuple]
Scope = Dict[str, Any]

_FUNCTIONS = frozenset({
    "function_declaration", "generator_function_declaration", "function_expression", "generator_function",
    "arrow_function", "method_definition", "function_signature", "method_signature", "abstract_method_signature",
    "function_type", "call_signature", "construct_signature", "constructor_type",
})
_CLASSES = frozenset({"class_declaration", "abstract_class_declaration", "class"})
_TRANSPARENT = frozenset({"parenthesized_expression", "non_null_expression"})
_PLAIN = frozenset({
    "string", "template_string", "number", "regex", "true", "false", "binary_expression", "unary_expression",
    "update_expression",
})
_PLAIN_TYPES = frozenset({
    "predefined_type", "literal_type", "template_literal_type", "index_type_query", "type_predicate_annotation",
    "asserts_annotation", "type_predicate", "asserts",
})
_NOTHING = frozenset({"null", "undefined", "void", "never"})
#: Methods of the built-in types. ``x.push(…)`` on an unknown x says nothing about which push it is.
BUILTIN_METHODS = frozenset("""
    add apply at bind call catch charAt charCodeAt clear codePointAt concat copyWithin delete endsWith entries every
    exec fill filter finally find findIndex findLast findLastIndex flat flatMap forEach get has hasOwnProperty includes
    indexOf isPrototypeOf join keys lastIndexOf localeCompare map match matchAll next normalize padEnd padStart pop push
    reduce reduceRight repeat replace replaceAll return reverse search set shift slice some sort splice split startsWith
    substring test then throw toFixed toISOString toJSON toLocaleString toLowerCase toReversed toSorted toSpliced
    toString toUpperCase trim trimEnd trimStart unshift valueOf values with
""".split())
_JSDOC_TAG = re.compile(r"@(param|returns?|type)\s*\{([^{}]+)\}\s*\[?([\w$]*)(?![\w$.])")
_JSDOC_NAME = re.compile(r"(?:module:)?[\w$./~-]+")
_JSDOC_GENERIC = re.compile(r"(\w+)\.?<([^<>]+)>")
_JSDOC_PLAIN = frozenset({"string", "number", "boolean", "bigint", "symbol", "String", "Number", "Boolean"})
#: What may stand between a declaration and the comment that documents it.
_DOCUMENTED = frozenset({
    "variable_declarator", "lexical_declaration", "variable_declaration", "pair", "assignment_expression",
    "expression_statement", "export_statement", "field_definition",
})
_NAMED_FUNCTIONS = frozenset({
    "function_declaration", "generator_function_declaration", "method_definition", "abstract_method_signature",
    "method_signature",
})
#: What names the function it holds: its (name, value) fields.
_NAMING_FIELDS = {
    "variable_declarator": ("name", "value"), "pair": ("key", "value"), "assignment_expression": ("left", "right"),
    "field_definition": ("property", "value"), "public_field_definition": ("name", "value"),
}
_WRAPPED = frozenset({"parenthesized_expression", "as_expression", "satisfies_expression"})
_FUNCTION_NAMES = frozenset({"identifier", "property_identifier", "private_property_identifier"})
_LOGICAL = frozenset({"||", "??"})


def _text(node: Any) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def _unquoted(node: Any) -> Optional[str]:
    return _text(node)[1:-1] if node is not None and node.type == "string" else None


def _children(node: Any) -> List[Any]:
    return [child for child in node.named_children if child.type != "comment"] if node is not None else []


def _child(node: Any, *types: str) -> Any:
    return next((child for child in node.children if child.type in types), None)


def _property(node: Any) -> Optional[str]:
    """The name of a property, or None for a computed one."""
    if node is None or node.type == "computed_property_name":
        return None
    return _unquoted(node) if node.type == "string" else _text(node)


def call_id(call: Any) -> int:
    """Identify a call. ``a.b().c()`` starts where ``a.b()`` does, so its callee's own name is the key."""
    callee = call.child_by_field_name("function") or call.child_by_field_name("constructor") or call
    return (callee.child_by_field_name("property") or callee).start_byte


def collect_scopes(root: Any, jsdoc: bool = False) -> Dict[str, Any]:
    """``{"scopes": {key: scope}, "calls": {id: (callee, scope)}}`` of a file. With *jsdoc*,
    ``@param {Engine} engine`` and the like declare types, as they do for JavaScript."""
    return _Collector(jsdoc).run(root)


def function_name(node: Any) -> Any:
    """The node naming a function: its own name, or that of the variable, property or class
    field it is the value of (``run = (() => …) as Runner`` included)."""
    if node.type in _NAMED_FUNCTIONS:
        if node.type == "method_signature" and node.parent.type != "interface_body":
            return None
        name = node.child_by_field_name("name")
    else:
        holder = node.parent
        while holder is not None and holder.type in _WRAPPED:
            holder = holder.parent
        if holder is None or holder.type not in _NAMING_FIELDS:
            return None
        name_field, value_field = _NAMING_FIELDS[holder.type]
        value = holder.child_by_field_name(value_field)
        if value is None or not value.start_byte <= node.start_byte < value.end_byte:
            return None
        name = holder.child_by_field_name(name_field)
        if name is not None and holder.type == "assignment_expression":
            name = name.child_by_field_name("property") if name.type == "member_expression" else None
    return name if name is not None and name.type in _FUNCTION_NAMES else None


def jsdoc_type(text: str) -> Type:
    """The type written in a JSDoc tag: ``Engine``, ``?Engine``, ``Engine[]``, ``Array.<Engine>``, ``A|B``."""
    text = text.strip().strip("?!=").strip()
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    if _JSDOC_NAME.fullmatch(text):
        name = text.rsplit("~", 1)[-1].rsplit("/", 1)[-1] if text.startswith("module:") else text
        return ("any", ()) if name in _NOTHING else None if name in ("any", "unknown", "Object", "object") else \
            ("plain",) if name in _JSDOC_PLAIN else ("ref", tuple(name.split(".")), ())
    if "|" in text and not set("<({").intersection(text):
        return ("any", tuple(map(jsdoc_type, text.split("|"))))
    if text.endswith("[]"):
        return ("list", jsdoc_type(text[:-2]))
    generic = _JSDOC_GENERIC.fullmatch(text)
    if generic:
        return ("ref", (generic[1],), tuple(map(jsdoc_type, generic[2].split(","))))
    return None


class _Collector:
    def __init__(self, jsdoc: bool) -> None:
        self._jsdoc = jsdoc
        self.scopes: Dict[int, Scope] = {}
        self.calls: Dict[int, Tuple[Expr, int]] = {}
        self._assigned: List[Tuple[Any, Any, int]] = []  # `a.b = value`, attached once every name is known

    def run(self, root: Any) -> Dict[str, Any]:
        self._open(MODULE, "module", None, exports={}, stars=[], exported=[])
        pending: List[Tuple[Any, int]] = [(root, MODULE)]
        while pending:
            node, scope = pending.pop()
            handler = getattr(self, "_on_" + node.type, None)
            inside = handler(node, scope) if handler else None
            if inside is None:
                inside = scope
            pending.extend((child, inside) for child in reversed(node.named_children))
        for target, value, _ in self._assigned:
            self._own(target, value)
        for target, value, scope in self._assigned:
            self._assign_member(target, value, scope)
        return {"scopes": self.scopes, "calls": self.calls}

    # ── scopes and bindings ──
    def _open(self, key: int, kind: str, parent: Optional[int], **facts: Any) -> Scope:
        scope = self.scopes[key] = {"kind": kind, "parent": parent, "names": {}, **facts}
        return scope

    def _bind(self, scope: int, name: str, binding: Tuple) -> None:
        bindings = self.scopes[scope]["names"].setdefault(name, [])
        if binding not in bindings:
            bindings.append(binding)

    def _find(self, scope: Optional[int], name: str) -> Optional[int]:
        while scope is not None and name not in self.scopes[scope]["names"]:
            scope = self.scopes[scope]["parent"]
        return scope

    def _function_scope(self, scope: int) -> int:
        """Where a ``var`` or a hoisted function belongs."""
        while self.scopes[scope]["kind"] == "block":
            scope = self.scopes[scope]["parent"]
        return scope

    def _bind_pattern(self, pattern: Any, scope: int, binding: Tuple) -> None:
        """Bind a declared name, or each name a destructuring pattern takes out of the value."""
        if pattern is None:
            return
        kind = pattern.type
        if kind in ("identifier", "shorthand_property_identifier_pattern"):
            self._bind(scope, _text(pattern), binding)
        elif kind in ("assignment_pattern", "object_assignment_pattern"):
            self._bind_pattern(pattern.child_by_field_name("left"), scope, binding)
        elif kind == "object_pattern":
            for child in _children(pattern):
                if child.type == "pair_pattern":
                    self._bind_pattern(child.child_by_field_name("value"), scope,
                                       _part(binding, _property(child.child_by_field_name("key"))))
                elif child.type == "rest_pattern":
                    self._bind_pattern((_children(child) or [None])[0], scope, ("value", None, scope))
                else:
                    name = child.child_by_field_name("left") or child
                    self._bind_pattern(name, scope, _part(binding, _text(name)))
        elif kind == "array_pattern":
            for child in _children(pattern):
                if child.type == "rest_pattern":
                    self._bind_pattern((_children(child) or [None])[0], scope, binding)
                else:
                    self._bind_pattern(child, scope, _part(binding, None))

    # ── blocks ──
    def _on_statement_block(self, node: Any, scope: int) -> int:
        if node.parent.type in _FUNCTIONS:
            return scope
        self._open(node.start_byte, "block", scope)
        condition = node.parent.child_by_field_name("condition") if node.parent.type == "if_statement" else None
        if condition is not None and node.parent.child_by_field_name("consequence") == node:
            self._narrow(condition, node.start_byte, scope)
        return node.start_byte

    def _narrow(self, condition: Any, block: int, scope: int) -> None:
        """``if (x instanceof Foo) { … }``: x is a Foo in the block."""
        while condition.type == "parenthesized_expression" and _children(condition):
            condition = _children(condition)[0]
        if condition.type != "binary_expression":
            return
        left, right = condition.child_by_field_name("left"), condition.child_by_field_name("right")
        operator = _text(condition.child_by_field_name("operator"))
        if operator == "&&":
            self._narrow(left, block, scope)
            self._narrow(right, block, scope)
        elif operator == "instanceof" and left.type == "identifier":
            self._bind(block, _text(left), ("value", ("new", self.expression(right), (), ()), scope))

    def _on_for_statement(self, node: Any, scope: int) -> int:
        self._open(node.start_byte, "block", scope)
        return node.start_byte

    def _on_for_in_statement(self, node: Any, scope: int) -> int:
        self._open(node.start_byte, "block", scope)
        if _text(node.child_by_field_name("operator")) == "of" and node.child_by_field_name("kind") is not None:
            item = self.expression(node.child_by_field_name("right"))
            self._bind_pattern(node.child_by_field_name("left"), node.start_byte,
                               ("value", ("item", item) if item else None, scope))
        elif node.child_by_field_name("kind") is not None:
            self._bind_pattern(node.child_by_field_name("left"), node.start_byte, ("value", ("plain",), scope))
        return node.start_byte

    def _on_catch_clause(self, node: Any, scope: int) -> int:
        self._open(node.start_byte, "block", scope)
        self._bind_pattern(node.child_by_field_name("parameter"), node.start_byte, ("value", None, scope))
        return node.start_byte

    def _on_switch_body(self, node: Any, scope: int) -> int:
        self._open(node.start_byte, "block", scope)
        return node.start_byte

    # ── variables ──
    def _on_variable_declarator(self, node: Any, scope: int) -> None:
        at = scope if node.parent.type == "lexical_declaration" else self._function_scope(scope)
        declared = self.type(node.child_by_field_name("type")) or self._documented(node).get("@type")
        name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        written = self.expression(value)
        if declared and not (written and written[0] == "function"):
            self._bind_pattern(name, at, ("type", declared, scope))
        elif value is not None:
            self._bind_pattern(name, at, ("value", written, scope))
        else:
            self._bind_pattern(name, at, ("value", ("any", ()), scope))  # its assignments tell

    def _on_assignment_expression(self, node: Any, scope: int) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        while left.type in _TRANSPARENT and _children(left):
            left = _children(left)[0]
        if left.type in ("identifier", "member_expression"):
            self._assigned.append((left, right, scope))
        elif left.type in ("object_pattern", "array_pattern"):
            for name in _pattern_names(left):
                self._assigned.append((name, None, scope))

    def _on_augmented_assignment_expression(self, node: Any, scope: int) -> None:
        if _text(node.child_by_field_name("operator")) in ("||=", "??="):
            self._on_assignment_expression(node, scope)

    def _own(self, target: Any, value: Any) -> None:
        """Say whose ``this`` the function in ``Foo.prototype.run = function () {…}`` has."""
        function = self.scopes.get(value.start_byte) if value is not None and value.type in _FUNCTIONS else None
        path = _dotted(target.child_by_field_name("object")) if target.type == "member_expression" else None
        if function is None or path is None or function["arrow"]:
            return
        if len(path) == 1 or path[1:] == ("prototype",):
            owner = self._holder(path[0], function["parent"])
            if owner is not None:
                function["owner"] = owner
                function["static"] = len(path) == 1 and self.scopes[owner]["kind"] != "object"

    def _assign_member(self, target: Any, value: Any, scope: int) -> None:
        binding = ("value", self.expression(value), scope)
        if target.type == "identifier":
            owner = self._find(scope, _text(target))
            if owner is not None:
                if _text(target) != "exports":
                    self._bind(owner, _text(target), binding)
            elif _text(target) == "exports":
                self.scopes[MODULE]["exported"].append(binding)
            return
        name = _property(target.child_by_field_name("property"))
        path = _dotted(target.child_by_field_name("object"))
        if name is None or path is None:
            return
        unbound = self._find(scope, path[0]) is None
        if path == ("module",) and name == "exports" and unbound:
            self.scopes[MODULE]["exported"].append(binding)
        elif unbound and path in (("exports",), ("module", "exports")):
            self.scopes[MODULE]["exports"].setdefault(name, []).append(binding)
        elif path[0] == "this" and len(path) == 1:
            owner = self._this(scope)
            if owner is not None:
                self._add_member(*owner, name, binding)
        elif len(path) == 1:
            owner = self._holder(path[0], scope)
            if owner is not None and name == "prototype":
                self.scopes[owner].setdefault("bases", []).append((binding[1], (), scope))
            elif owner is not None:
                self._add_member(owner, self.scopes[owner]["kind"] != "object", name, binding)
        elif len(path) == 2 and path[1] == "prototype":
            owner = self._holder(path[0], scope)
            if owner is not None:
                self._add_member(owner, False, name, binding)

    def _holder(self, name: str, scope: int) -> Optional[int]:
        """The one function, class or object literal *name* stands for, which properties are added to."""
        at = self._find(scope, name)
        found = set()
        for binding in self.scopes[at]["names"][name] if at is not None else ():
            value = binding[1] if binding[0] == "value" else None
            if binding[0] == "definition":
                found.add(binding[1])
            elif value and value[0] in ("function", "class", "object"):
                found.add(value[1])
        return found.pop() if len(found) == 1 else None

    def _this(self, scope: Optional[int]) -> Optional[Tuple[int, bool]]:
        """The class, object or constructor function ``this`` belongs to, and whether it is the class itself."""
        while scope is not None:
            facts = self.scopes[scope]
            if facts["kind"] == "function" and not facts["arrow"]:
                return (facts["owner"], facts["static"]) if facts["owner"] is not None else (scope, False)
            if facts["kind"] == "class":
                return scope, False
            scope = facts["parent"]
        return None

    def _add_member(self, owner: int, static: bool, name: str, member: Tuple) -> None:
        members = self.scopes[owner].setdefault("statics" if static else "members", {}).setdefault(name, [])
        if member not in members:
            members.append(member)

    # ── JSDoc ──
    def _documented(self, node: Any) -> Dict[str, Type]:
        """The types the comment before a declaration gives, by parameter name; "@returns" and "@type"."""
        while self._jsdoc:
            comment = node.prev_sibling
            if comment is not None and comment.type == "comment":
                return {
                    name if tag == "param" else "@type" if tag == "type" else "@returns": jsdoc_type(written)
                    for tag, written, name in _JSDOC_TAG.findall(_text(comment))
                } if _text(comment).startswith("/**") else {}
            if node.parent is None or node.parent.type not in _DOCUMENTED:
                break
            node = node.parent
        return {}

    # ── functions ──
    def _function(self, node: Any, scope: int, **facts: Any) -> int:
        """Open the scope of a function, a method or a signature."""
        key = node.start_byte
        documented = self._documented(node)
        returned = self.type(node.child_by_field_name("return_type")) or documented.get("@returns")
        body = node.child_by_field_name("body")
        function = self._open(
            key, "function", scope, name=_text(node.child_by_field_name("name")), line=node.start_point[0] + 1,
            arrow=node.type == "arrow_function", signature=body is None,
            generator=node.type.startswith("generator") or _child(node, "*") is not None,
            is_async=_child(node, "async") is not None, owner=None, static=False,
            generics=self._generics(node), returns=returned, values=[], parameters=[], used_as=None)
        function.update(facts)
        if body is not None and body.type != "statement_block":
            function["values"].append((self.expression(body), key))
        self._parameters(node, key, documented)
        return key

    def _parameters(self, node: Any, key: int, documented: Dict[str, Type]) -> None:
        function = self.scopes[key]
        alone = node.child_by_field_name("parameter")  # `x => …`
        for parameter in [alone] if alone is not None else _children(node.child_by_field_name("parameters")):
            pattern = parameter.child_by_field_name("pattern") or parameter
            default = parameter.child_by_field_name("value")
            if parameter.type == "assignment_pattern":
                pattern, default = parameter.child_by_field_name("left"), parameter.child_by_field_name("right")
            if _text(pattern) == "this":
                continue
            declared = self.type(parameter.child_by_field_name("type"))
            rest = pattern.type == "rest_pattern"
            if rest:
                pattern = (_children(pattern) or [pattern])[0]
            declared = declared or documented.get(_text(pattern))
            position = len(function["parameters"])
            function["parameters"].append({"type": declared, "rest": rest})
            if declared:
                binding: Tuple = ("type", declared, key)
            elif default is not None and not function["signature"]:
                binding = ("value", self.expression(default), key)
            else:
                binding = ("parameter", key, position)
            self._bind_pattern(pattern, key, binding)
            if _child(parameter, "accessibility_modifier", "readonly", "override_modifier") is not None \
                    and function["owner"] is not None and pattern.type == "identifier":
                # constructor(private readonly service: Service) {}
                self._add_member(function["owner"], False, _text(pattern), binding)

    def _on_function_declaration(self, node: Any, scope: int) -> int:
        key = self._function(node, scope)
        self._bind(self._function_scope(scope) if scope != MODULE else scope, self.scopes[key]["name"],
                   ("definition", key))
        return key

    _on_generator_function_declaration = _on_function_signature = _on_function_declaration

    def _on_arrow_function(self, node: Any, scope: int) -> int:
        key = self._function(node, scope)
        function = self.scopes[key]
        if function["name"] and node.type != "arrow_function":
            self._bind(key, function["name"], ("definition", key))
        function["used_as"] = self._used_as(node, scope)
        if node.parent.type == "pair" and node.type != "arrow_function":
            function["owner"] = scope  # the object literal it is in
        if not function["name"]:
            function["name"] = _assigned_name(node)
        return key

    _on_function_expression = _on_generator_function = _on_arrow_function

    def _used_as(self, node: Any, scope: int) -> Optional[Tuple]:
        """What gives a function or an object literal its type, when it declares none itself: the
        parameter it is passed to, as (callee, position, type arguments, what the call is declared
        to give, scope), or the variable or field it is assigned to, as (type, None, (), None, scope)."""
        parent = node.parent
        if parent.type == "arguments":
            call = parent.parent
            callee = self.expression(call.child_by_field_name("function") or call.child_by_field_name("constructor"))
            position = [child.start_byte for child in _children(parent)].index(node.start_byte)
            return callee, position, self._type_arguments(call), self._declared_for(call), scope
        declared = self._declared_for(node)
        function = self._function_scope(scope)
        if parent.type in ("return_statement", "arrow_function") and self.scopes[function]["kind"] == "function":
            declared = ("returned", function)
        return (declared, None, (), None, scope) if declared is not None else None

    def _declared_for(self, value: Any) -> Type:
        """The type of the variable or field *value* initializes."""
        holder = value.parent
        return self.type(holder.child_by_field_name("type")) if holder.type in (
            "variable_declarator", "public_field_definition") else None

    def _on_method_definition(self, node: Any, scope: int) -> int:
        static = _child(node, "static") is not None
        key = self._function(node, scope, owner=scope, static=static)
        name = _property(node.child_by_field_name("name"))
        if name is not None and _child(node, "set") is None:
            self._add_member(scope, static, name, ("getter" if _child(node, "get") is not None else "method", key))
        return key

    _on_method_signature = _on_abstract_method_signature = _on_method_definition

    def _on_function_type(self, node: Any, scope: int) -> int:
        return self._function(node, scope)

    def _on_call_signature(self, node: Any, scope: int) -> int:
        key = self._function(node, scope)
        if node.parent.type in ("interface_body", "object_type"):
            self._add_member(scope, False, "new()" if node.type == "construct_signature" else "()", ("method", key))
        return key

    _on_construct_signature = _on_constructor_type = _on_call_signature

    def _on_return_statement(self, node: Any, scope: int) -> None:
        function = self._function_scope(scope)
        if self.scopes[function]["kind"] == "function" and _children(node):
            self.scopes[function]["values"].append((self.expression(_children(node)[0]), scope))

    # ── classes, interfaces, objects ──
    def _generics(self, node: Any) -> List[Tuple[str, Type, Type]]:
        """``<T extends Base = Default>`` as (T, Base, Default)."""
        return [
            (_text(child.child_by_field_name("name")), self.type(child.child_by_field_name("constraint")),
             self.type(child.child_by_field_name("value")))
            for child in _children(node.child_by_field_name("type_parameters")) if child.type == "type_parameter"
        ]

    def _on_class_declaration(self, node: Any, scope: int) -> int:
        key = node.start_byte
        bases, implemented = [], []
        heritage = _child(node, "class_heritage")
        for clause in _children(heritage) if heritage is not None else ():
            if clause.type == "extends_clause":
                value = clause.child_by_field_name("value")
                bases.append((self.expression(value), self._type_arguments(clause), key))
            elif clause.type == "implements_clause":
                implemented.extend(self.type(child) for child in _children(clause))
            else:
                bases.append((self.expression(clause), (), key))
        name = _text(node.child_by_field_name("name"))
        self._open(key, "class", scope, name=name, assigned=_assigned_name(node), line=node.start_point[0] + 1, bases=bases,
                   implements=implemented, members={}, statics={}, generics=self._generics(node))
        if name:
            self._bind(key if node.type == "class" else scope, name, ("definition", key))
        return key

    _on_abstract_class_declaration = _on_class = _on_class_declaration

    def _on_public_field_definition(self, node: Any, scope: int) -> None:
        name = _property(node.child_by_field_name("name") or node.child_by_field_name("property"))
        value = node.child_by_field_name("value")
        declared = self.type(node.child_by_field_name("type")) or self._documented(node).get("@type")
        if name is not None and (declared or value is not None):
            written = self.expression(value)
            keeps_type = declared and not (written and written[0] == "function")
            self._add_member(scope, _child(node, "static") is not None, name,
                             ("type", declared, scope) if keeps_type else ("value", written, scope))

    _on_field_definition = _on_public_field_definition

    def _on_property_signature(self, node: Any, scope: int) -> None:
        name = _property(node.child_by_field_name("name"))
        if name is not None:
            self._add_member(scope, False, name, ("type", self.type(node.child_by_field_name("type")), scope))

    def _on_index_signature(self, node: Any, scope: int) -> None:
        self._add_member(scope, False, "[]", ("type", self.type(node.child_by_field_name("type")), scope))

    def _on_interface_declaration(self, node: Any, scope: int) -> int:
        clause = _child(node, "extends_type_clause", "extends_clause")
        return self._declare_type(node, scope, "interface", members={}, statics={}, bases=[],
                                  implements=[self.type(child) for child in _children(clause)])

    def _on_type_alias_declaration(self, node: Any, scope: int) -> int:
        key = self._declare_type(node, scope, "alias")
        self.scopes[key]["value"] = self.type(node.child_by_field_name("value"))
        return key

    def _declare_type(self, node: Any, scope: int, kind: str, **facts: Any) -> int:
        key, name = node.start_byte, _text(node.child_by_field_name("name"))
        self._open(key, kind, scope, name=name, line=node.start_point[0] + 1, generics=self._generics(node), **facts)
        self._bind(scope, name, ("definition", key))
        return key

    def _on_enum_declaration(self, node: Any, scope: int) -> None:
        self._bind(scope, _text(node.child_by_field_name("name")), ("value", ("plain",), scope))

    def _on_internal_module(self, node: Any, scope: int) -> Optional[int]:
        name = node.child_by_field_name("name")
        if name is None or name.type != "identifier":  # declare module "x", namespace a.b
            return None
        key = node.start_byte
        self._open(key, "namespace", scope, name=_text(name), line=node.start_point[0] + 1, exports={}, stars=[],
                   exported=[])
        self._bind(scope, _text(name), ("definition", key))
        return key

    _on_module = _on_internal_module

    def _on_object(self, node: Any, scope: int) -> int:
        key = node.start_byte
        self._open(key, "object", scope, members={}, spreads=[], used_as=self._used_as(node, scope))
        for child in _children(node):
            if child.type == "pair":
                name = _property(child.child_by_field_name("key"))
                if name is not None:
                    self._add_member(key, False, name,
                                     ("value", self.expression(child.child_by_field_name("value")), key))
            elif child.type == "shorthand_property_identifier":
                self._add_member(key, False, _text(child), ("value", ("name", _text(child)), scope))
            elif child.type == "spread_element" and _children(child):
                self.scopes[key]["spreads"].append((self.expression(_children(child)[0]), scope))
        return key

    def _on_object_type(self, node: Any, scope: int) -> int:
        self._open(node.start_byte, "literal", scope, members={}, generics=[])
        return node.start_byte

    # ── modules ──
    def _on_import_statement(self, node: Any, scope: int) -> None:
        clause = _child(node, "import_require_clause")
        if clause is not None:  # import fs = require("fs")
            source = _unquoted(clause.child_by_field_name("source"))
            self._bind_pattern(_child(clause, "identifier"), scope, ("value", ("require", source), scope))
            return
        source, clause = _unquoted(node.child_by_field_name("source")), _child(node, "import_clause")
        for child in _children(clause) if source is not None else ():
            if child.type == "identifier":
                self._bind(scope, _text(child), ("import", source, "default"))
            elif child.type == "namespace_import":
                self._bind(scope, _text(_child(child, "identifier")), ("import", source, "*"))
            else:
                for item in _children(child):
                    name = item.child_by_field_name("name")
                    self._bind(scope, _text(item.child_by_field_name("alias") or name),
                               ("import", source, _unquoted(name) or _text(name)))

    def _on_export_statement(self, node: Any, scope: int) -> None:
        owner = scope
        while self.scopes[owner]["kind"] not in ("module", "namespace"):
            owner = self.scopes[owner]["parent"]
        exports = self.scopes[owner]["exports"]
        source = _unquoted(node.child_by_field_name("source"))
        declaration, value = node.child_by_field_name("declaration"), node.child_by_field_name("value")
        default = _child(node, "default") is not None
        if declaration is not None:
            name = declaration.child_by_field_name("name")
            if default:
                exports["default"] = [("value", ("name", _text(name)) if name is not None else None, scope)]
            elif name is not None:
                exports[_text(name)] = [("value", ("name", _text(name)), scope)]
            else:
                for declarator in _children(declaration):
                    for part in _pattern_names(declarator.child_by_field_name("name")):
                        exports[_text(part)] = [("value", ("name", _text(part)), scope)]
        elif value is not None:
            exports["default"] = [("value", self.expression(value), scope)]
        elif _child(node, "=") is not None and _children(node):
            self.scopes[owner]["exported"].append(("value", self.expression(_children(node)[-1]), scope))
        clause, namespace = _child(node, "export_clause"), _child(node, "namespace_export")
        for item in _children(clause) if clause is not None else ():
            name = item.child_by_field_name("name")
            original = _unquoted(name) or _text(name)
            alias = item.child_by_field_name("alias")
            exports[_unquoted(alias) or _text(alias) or original] = [
                ("import", source, original) if source is not None else ("value", ("name", original), scope)]
        if namespace is not None and source is not None:
            exports[_text(_children(namespace)[0])] = [("import", source, "*")]
        elif source is not None and clause is None:
            self.scopes[owner]["stars"].append(source)

    # ── calls ──
    def _on_call_expression(self, node: Any, scope: int) -> None:
        callee = node.child_by_field_name("function")
        arguments = _children(node.child_by_field_name("arguments"))
        self.calls[call_id(node)] = (self.expression(callee), scope)
        if _text(callee).rsplit(".", 1)[-1] == "inherits" and len(arguments) == 2:
            child = self._holder(_text(arguments[0]), scope)  # util.inherits(Child, Parent)
            if child is not None:
                self.scopes[child].setdefault("bases", []).append((self.expression(arguments[1]), (), scope))

    def _on_new_expression(self, node: Any, scope: int) -> None:
        self.calls[call_id(node)] = (("new", self.expression(node.child_by_field_name("constructor")), (), ()), scope)

    # ── expressions ──
    def expression(self, node: Any) -> Expr:
        """*node* reduced to the part of it that decides its type, or None."""
        while node is not None and node.type in _TRANSPARENT and len(_children(node)) == 1:
            node = _children(node)[0]
        if node is None:
            return None
        kind = node.type
        if kind in ("identifier", "undefined"):
            return ("name", _text(node)) if _text(node) != "undefined" else ("any", ())
        if kind in ("this", "super"):
            return (kind,)
        if kind == "null":
            return ("any", ())
        if kind in _PLAIN:
            operator = _text(node.child_by_field_name("operator")) if kind == "binary_expression" else ""
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            if operator in _LOGICAL:
                return ("any", (self.expression(left), self.expression(right)))
            return self.expression(right) if operator == "&&" else ("plain",)
        if kind == "member_expression":
            base = self.expression(node.child_by_field_name("object"))
            return ("attr", base, _text(node.child_by_field_name("property"))) if base else None
        if kind == "subscript_expression":
            base, index = self.expression(node.child_by_field_name("object")), node.child_by_field_name("index")
            if base is None:
                return None
            return ("attr", base, _unquoted(index)) if index is not None and index.type == "string" else ("item", base)
        if kind in ("call_expression", "new_expression"):
            return self._call(node)
        if kind in _FUNCTIONS:
            return ("function", node.start_byte)
        if kind in _CLASSES:
            return ("class", node.start_byte)
        if kind == "object":
            return ("object", node.start_byte)
        if kind == "array":
            return ("list", tuple(
                ("item", self.expression(_children(child)[0])) if child.type == "spread_element" and _children(child)
                else self.expression(child) for child in _children(node)))
        if kind == "await_expression" and _children(node):
            awaited = self.expression(_children(node)[0])
            return ("await", awaited) if awaited else None
        if kind == "ternary_expression":
            return ("any", (self.expression(node.child_by_field_name("consequence")),
                            self.expression(node.child_by_field_name("alternative"))))
        if kind in ("assignment_expression", "augmented_assignment_expression"):
            return self.expression(node.child_by_field_name("right"))
        if kind == "sequence_expression" and _children(node):
            return self.expression(_children(node)[-1])
        if kind in ("as_expression", "satisfies_expression", "type_assertion") and len(_children(node)) == 2:
            value, declared = _children(node)
            if kind == "type_assertion":
                value, declared = declared, (_children(value) or [None])[0]
            written = self.expression(value)
            if kind == "satisfies_expression" or _text(declared) == "const" \
                    or written and written[0] in ("function", "class"):
                return written
            return ("as", self.type(declared))
        if kind == "as_expression" and _children(node):  # as const
            return self.expression(_children(node)[0])
        return None

    def _call(self, node: Any) -> Expr:
        arguments = _children(node.child_by_field_name("arguments"))
        callee = node.child_by_field_name("function") or node.child_by_field_name("constructor")
        if callee is not None and callee.type in ("identifier", "import") and len(arguments) == 1:
            module = _unquoted(arguments[0])
            if module is not None and _text(callee) in ("require", "import"):
                return (_text(callee), module)
        called = self.expression(callee)
        if called is None:
            return None
        return ("new" if node.type == "new_expression" else "call", called,
                tuple(self.expression(argument) for argument in arguments), self._type_arguments(node))

    # ── types ──
    def _type_arguments(self, node: Any) -> Tuple[Type, ...]:
        listed = node.child_by_field_name("type_arguments") or _child(node, "type_arguments")
        return tuple(self.type(child) for child in _children(listed))

    def type(self, node: Any) -> Type:
        """A type annotation reduced to what names a declaration, or None."""
        while node is not None and node.type in (
            "type_annotation", "parenthesized_type", "readonly_type", "optional_type", "rest_type", "constraint",
            "default_type",
        ):
            node = (_children(node) or [None])[-1]
        if node is None:
            return None
        kind = node.type
        if kind in ("identifier", "type_identifier", "nested_type_identifier", "member_expression"):
            return ("ref", tuple(_text(node).split(".")), ())
        if kind == "generic_type":
            return ("ref", tuple(_text(node.child_by_field_name("name")).split(".")), self._type_arguments(node))
        if kind in _PLAIN_TYPES:
            return ("any", ()) if _text(node) in _NOTHING else None if _text(node) in ("any", "unknown") else ("plain",)
        if kind == "array_type":
            return ("list", self.type(_children(node)[0]))
        if kind == "tuple_type":
            return ("list", ("any", tuple(self.type(child) for child in _children(node))))
        if kind in ("union_type", "intersection_type"):
            return ("any" if kind == "union_type" else "all", tuple(self.type(child) for child in _children(node)))
        if kind == "object_type":
            return ("literal", node.start_byte)
        if kind in ("function_type", "constructor_type"):
            return ("signature", node.start_byte)
        if kind == "type_query" and _children(node):
            return ("typeof", self.expression(_children(node)[0]))
        if kind == "lookup_type" and len(_children(node)) == 2:
            base, index = (_children(node)[0], _children(node)[1])
            name = _unquoted(_children(index)[0]) if index.type == "literal_type" and _children(index) else None
            return ("member", self.type(base), name) if name is not None else None
        return ("this",) if kind in ("this_type", "this") else None


def _part(binding: Tuple, name: Optional[str]) -> Tuple:
    """The binding of a name destructured from what *binding* holds: a property, or an element."""
    kind, value = binding[0], binding[1]
    if kind == "parameter":
        value = binding
    elif kind == "type":
        value = ("as", value)
    if value is None:
        return ("value", None, binding[2])
    return ("value", ("attr", value, name) if name is not None else ("item", value), binding[2])


def _pattern_names(pattern: Any) -> List[Any]:
    """The names a declaration pattern binds."""
    if pattern is None:
        return []
    if pattern.type in ("identifier", "shorthand_property_identifier_pattern"):
        return [pattern]
    if pattern.type == "pair_pattern":
        return _pattern_names(pattern.child_by_field_name("value"))
    if pattern.type in ("assignment_pattern", "object_assignment_pattern"):
        return _pattern_names(pattern.child_by_field_name("left"))
    return [name for child in _children(pattern) for name in _pattern_names(child)]


def _dotted(node: Any) -> Optional[Tuple[str, ...]]:
    """``a.b.c`` as its names."""
    names: List[str] = []
    while node is not None and node.type == "member_expression":
        names.append(_text(node.child_by_field_name("property")))
        node = node.child_by_field_name("object")
    return (_text(node), *reversed(names)) if node is not None and node.type in ("identifier", "this") else None


def _assigned_name(node: Any) -> str:
    """The name of the variable, property or field an unnamed function or class is assigned to."""
    parent = node.parent
    while parent is not None and parent.type == "parenthesized_expression":
        parent = parent.parent
    if parent is None:
        return ""
    if parent.type == "assignment_expression":
        left = parent.child_by_field_name("left")
        return _text(left.child_by_field_name("property") or left)
    name = parent.child_by_field_name("name") or parent.child_by_field_name("key") \
        or parent.child_by_field_name("property")
    return _text(name) if parent.type in (
        "variable_declarator", "pair", "public_field_definition", "field_definition") else ""
