# src/codegraphcontext/tools/languages/java_scopes.py
"""What a Java file declares, and where, for resolving its calls by type.

``collect_scopes`` records plain, picklable facts and resolves nothing:

* ``types``: every class, interface, enum and record, and every anonymous class body
* ``functions``: every method and constructor, with its signature
* ``bindings``: every variable, with the span it is visible in and its type or value
* ``calls``: every call, with its caller, receiver and arguments as expressions

A declaration starts at its annotations; ``name_line`` is the line of its name. Offsets are
bytes into the source. ``resolution/java_targets.py`` evaluates the facts.
"""
import re
from typing import Any, Dict, Iterator, List, Optional

TYPES = frozenset({
    "class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
    "annotation_type_declaration",
})
FUNCTIONS = frozenset({"method_declaration", "constructor_declaration", "compact_constructor_declaration"})
CALLS = frozenset({
    "method_invocation", "object_creation_expression",
    "explicit_constructor_invocation", "enum_constant",  # `this(…)`, `super(…)` and `RED(255)` run a constructor
})
_LABELS = {"interface_declaration": "Interface", "enum_declaration": "Enum"}
_BLOCKS = frozenset({
    "block", "constructor_body", "switch_block_statement_group", "switch_rule", "for_statement", "lambda_expression",
    "try_with_resources_statement", "enhanced_for_statement", "catch_clause",
})
_TYPE_NODES = frozenset({
    "type_identifier", "scoped_type_identifier", "generic_type", "array_type", "integral_type",
    "floating_point_type", "boolean_type", "void_type", "annotated_type",
})
_UNKNOWN = {"kind": "unknown"}


def call_id(node: Any) -> int:
    """Identify a call. `a.b().c()` starts where `a.b()` does, so its own name is the key."""
    name = next(filter(None, map(node.child_by_field_name, ("name", "type", "constructor"))), node)
    return name.start_byte


def collect_scopes(root: Any, package: Optional[str]) -> Dict[str, Any]:
    scopes: Dict[str, Any] = {"types": [], "functions": [], "bindings": [], "calls": {}}
    names = _TypeNames(package)
    for node in _walk(root):
        if node.type in TYPES or _is_anonymous_body(node):
            scopes["types"].append(_type_facts(node, names))
        elif node.type in FUNCTIONS:
            scopes["functions"].append(_function_facts(node, names))
        elif node.type in CALLS:
            scopes["calls"][call_id(node)] = _call_facts(node, names)
        scopes["bindings"].extend(_bindings(node, names))
    return scopes


class _TypeNames:
    """The qualified name of each type node; an anonymous class is named by its position."""

    def __init__(self, package: Optional[str]):
        self._package = package

    def own(self, node: Any) -> str:
        name = f"<anonymous@{node.start_byte}>" if _is_anonymous_body(node) else _text(node.child_by_field_name("name"))
        outer = self.enclosing(node)
        return f"{outer or self._package}.{name}" if outer or self._package else name

    def enclosing(self, node: Any) -> Optional[str]:
        outer = _enclosing_type(node)
        return self.own(outer) if outer is not None else None


def _walk(root: Any) -> Iterator[Any]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


def _text(node: Any) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def _name_line(node: Any) -> int:
    return (node.child_by_field_name("name") or node).start_point[0] + 1


def _is_anonymous_body(node: Any) -> bool:
    return node.type == "class_body" and node.parent is not None and node.parent.type in {
        "object_creation_expression", "enum_constant",
    }


def _ancestor(node: Any, kinds: frozenset) -> Optional[Any]:
    current = node.parent
    while current is not None and current.type not in kinds:
        current = current.parent
    return current


def _enclosing_type(node: Any) -> Optional[Any]:
    current = node.parent
    while current is not None and current.type not in TYPES and not _is_anonymous_body(current):
        current = current.parent
    return current


def _type_parameters(node: Any) -> Dict[str, str]:
    """`<T extends Base, U>` -> {"T": "Base", "U": "java.lang.Object"}"""
    result = {}
    parameters = node.child_by_field_name("type_parameters") or next(
        (child for child in node.named_children if child.type == "type_parameters"), None)
    for parameter in parameters.named_children if parameters is not None else ():
        match = re.match(r"(?:@\w+\s+)*(\w+)(?:\s+extends\s+([^&]+))?", _text(parameter))
        if match:
            result[match[1]] = (match[2] or "java.lang.Object").strip()
    return result


def _bases(node: Any) -> List[str]:
    """The types a declaration extends and implements, the superclass first."""
    result = []
    for clause in node.children:
        if clause.type in {"superclass", "super_interfaces", "extends_interfaces"}:
            listed = [child for child in clause.named_children if child.type in {"type_list", "interface_type_list"}]
            for source in listed or [clause]:
                result.extend(_text(child) for child in source.named_children if child.type in _TYPE_NODES)
    return result


def _type_facts(node: Any, names: _TypeNames) -> Dict[str, Any]:
    anonymous = _is_anonymous_body(node)
    if not anonymous:
        bases = _bases(node)
    elif node.parent.type == "enum_constant":
        bases = [names.enclosing(node)]
    else:
        bases = [_text(node.parent.child_by_field_name("type"))]
    return {
        "fqn": names.own(node), "outer": names.enclosing(node), "bases": bases,
        "name": None if anonymous else _text(node.child_by_field_name("name")),
        "line": node.start_point[0] + 1, "name_line": _name_line(node),
        "label": _LABELS.get(node.type, "Class"),
        "type_params": {} if anonymous else _type_parameters(node),
    }


def _parameter_type(node: Any) -> str:
    kind = node.child_by_field_name("type") or next((c for c in node.named_children if c.type in _TYPE_NODES), None)
    return _text(kind) + _text(node.child_by_field_name("dimensions")) + ("[]" if node.type == "spread_parameter" else "")


def _can_be_overridden(node: Any) -> bool:
    modifiers = next((child for child in node.children if child.type == "modifiers"), None)
    return node.type == "method_declaration" and not any(
        child.type in {"static", "private", "final"} for child in (modifiers.children if modifiers is not None else ()))


def _function_facts(node: Any, names: _TypeNames) -> Dict[str, Any]:
    owner = names.enclosing(node)
    listed = node.child_by_field_name("parameters")
    parameters = [
        child for child in (listed.named_children if listed is not None else ())
        if child.type in {"formal_parameter", "spread_parameter"}
    ]
    returns = node.child_by_field_name("type")
    return {
        "owner": owner, "name": _text(node.child_by_field_name("name")),
        "line": node.start_point[0] + 1, "name_line": _name_line(node),
        "constructor": node.type != "method_declaration",
        "abstract": node.type == "method_declaration" and node.child_by_field_name("body") is None,
        "overridable": _can_be_overridden(node),
        "params": [_parameter_type(child) for child in parameters],
        "varargs": bool(parameters) and parameters[-1].type == "spread_parameter",
        "type_params": _type_parameters(node),
        "returns": _text(returns) + _text(node.child_by_field_name("dimensions")) if returns is not None else owner,
    }


def _call_facts(node: Any, names: _TypeNames) -> Dict[str, Any]:
    caller = variable = None
    type_params: Dict[str, str] = {}
    current = node.parent
    decided = False
    while current is not None:
        if not decided:
            if current.type in FUNCTIONS:
                caller, decided = current, True
            elif current.type == "variable_declarator" and current.parent.type == "field_declaration":
                variable, decided = current, True
            elif current.type in TYPES or _is_anonymous_body(current):
                decided = True
        if current.type in TYPES or current.type in FUNCTIONS:
            for name, bound in _type_parameters(current).items():
                type_params.setdefault(name, bound)
        current = current.parent
    declaration = caller if caller is not None else variable
    return {
        "expression": _expression(node, shallow=False), "offset": node.start_byte,
        "owner": names.enclosing(node), "type_params": type_params,
        "caller": None if declaration is None else {
            "label": "Function" if caller is not None else "Variable",
            "name": _text(declaration.child_by_field_name("name")),
            "line": (declaration if caller is not None else declaration.child_by_field_name("name")).start_point[0] + 1,
            "name_line": _name_line(declaration),
        },
    }


def _bindings(node: Any, names: _TypeNames) -> Iterator[Dict[str, Any]]:
    kind = node.type

    def bind(name: Any, scope: Any, declared: str = "", value: Any = None, start: Optional[int] = None,
             field_of: Optional[str] = None) -> Iterator[Dict[str, Any]]:
        if name is not None and scope is not None:
            yield {
                "name": _text(name), "type": "" if declared == "var" else declared, "value": value,
                "start": scope.start_byte if start is None else start, "end": scope.end_byte, "field_of": field_of,
            }

    if kind == "variable_declarator" and node.parent.type in {
        "field_declaration", "constant_declaration", "local_variable_declaration",
    }:
        is_field = node.parent.type != "local_variable_declaration"
        declared = _text(node.parent.child_by_field_name("type")) + _text(node.child_by_field_name("dimensions"))
        yield from bind(
            node.child_by_field_name("name"), _enclosing_type(node) if is_field else _ancestor(node, _BLOCKS),
            declared, _expression(node.child_by_field_name("value")), None if is_field else node.start_byte,
            names.enclosing(node) if is_field else None,
        )
    elif kind == "enum_constant":
        owner = names.enclosing(node)
        yield from bind(node.child_by_field_name("name"), _enclosing_type(node), owner, field_of=owner)
    elif kind in {"formal_parameter", "spread_parameter"}:
        name = node.child_by_field_name("name")
        if name is None:
            declarator = next((c for c in node.named_children if c.type == "variable_declarator"), None)
            name = declarator.child_by_field_name("name") if declarator is not None else None
        scope = _ancestor(node, FUNCTIONS | TYPES | {"lambda_expression"})
        yield from bind(name, scope, _parameter_type(node))
        if scope is not None and scope.type == "record_declaration":  # a component is a field too
            owner = names.own(scope)
            yield from bind(name, scope, _parameter_type(node), field_of=owner)
    elif kind == "catch_formal_parameter":
        caught = next((c for c in node.named_children if c.type == "catch_type"), None)
        only = _text(caught) if caught is not None and len(caught.named_children) == 1 else ""
        yield from bind(node.child_by_field_name("name"), node.parent, only)
    elif kind == "resource" and node.child_by_field_name("name") is not None:
        yield from bind(
            node.child_by_field_name("name"), _ancestor(node, _BLOCKS), _text(node.child_by_field_name("type")),
            _expression(node.child_by_field_name("value")), node.start_byte,
        )
    elif kind == "enhanced_for_statement":
        yield from bind(
            node.child_by_field_name("name"), node.child_by_field_name("body"), _text(node.child_by_field_name("type")),
            {"kind": "element", "of": _expression(node.child_by_field_name("value"))},
        )
    elif kind == "instanceof_expression" and node.child_by_field_name("name") is not None:
        yield from bind(
            node.child_by_field_name("name"), _ancestor(node, _BLOCKS), _text(node.child_by_field_name("right")),
            start=node.start_byte,
        )
    elif kind == "lambda_expression":
        listed = node.child_by_field_name("parameters")
        untyped = [listed] if listed is not None and listed.type == "identifier" else [
            child for child in (listed.named_children if listed is not None else ()) if child.type == "identifier"]
        call = node.parent.parent if node.parent is not None and node.parent.type == "argument_list" else None
        receiver = call.child_by_field_name("object") if call is not None and call.type == "method_invocation" else None
        declarator = node.parent if node.parent is not None and node.parent.type == "variable_declarator" else None
        for index, name in enumerate(untyped):
            # `values.forEach(v -> …)` hands over the elements; the resolver decides whether it knows the method.
            value = {
                "kind": "lambda_parameter", "of": _expression(receiver), "count": len(untyped),
                "method": _text(call.child_by_field_name("name")),
            } if receiver is not None else {
                "kind": "functional_parameter", "index": index,
                "type": _text(declarator.parent.child_by_field_name("type")),
            } if declarator is not None else dict(_UNKNOWN)
            yield from bind(name, node, value=value)


def _expression(node: Any, depth: int = 0, shallow: bool = True) -> Dict[str, Any]:
    """An expression as nested dicts. A nested call only refers to its own entry in ``calls``."""
    if node is None or depth > 40:
        return dict(_UNKNOWN)
    kind = node.type

    def child(name: str) -> Dict[str, Any]:
        return _expression(node.child_by_field_name(name), depth + 1)

    if kind in CALLS:
        if shallow:
            return {"kind": "call", "key": call_id(node)}
        listed = node.child_by_field_name("arguments")
        args = [
            _expression(argument, depth + 1) for argument in (listed.named_children if listed is not None else ())
            if argument.type not in {"line_comment", "block_comment"}
        ]
        if kind == "object_creation_expression":
            # `outer.new Inner()` starts with the instance the new object belongs to.
            outer = _expression(node.children[0], depth + 1) if node.children[0].type != "new" else None
            return {"kind": "new", "type": _text(node.child_by_field_name("type")), "args": args, "outer": outer}
        if kind != "method_invocation":
            constructor = node.child_by_field_name("constructor")
            return {"kind": "construct", "of": "super" if _text(constructor) == "super" else "this", "args": args}
        receiver = node.child_by_field_name("object")
        return {
            "kind": "invoke", "name": _text(node.child_by_field_name("name")), "args": args,
            "super": any(child.type == "super" for child in node.children),
            "receiver": _expression(receiver, depth + 1) if receiver is not None else None,
        }
    if kind in {"identifier", "type_identifier", "this", "super"}:
        return {"kind": "name", "name": _text(node)}
    if kind == "parenthesized_expression":
        return _expression(node.named_children[0], depth + 1) if node.named_children else dict(_UNKNOWN)
    if kind == "field_access":
        return {"kind": "field", "of": child("object"), "name": _text(node.child_by_field_name("field"))}
    if kind == "array_access":
        return {"kind": "element", "of": child("array")}
    if kind in {"cast_expression", "array_creation_expression"}:
        dimensions = "".join(
            "[]" * _text(c).count("[") for c in node.children if c.type in {"dimensions", "dimensions_expr"})
        return {"kind": "typed", "type": _text(node.child_by_field_name("type")) + dimensions}
    if kind == "class_literal" and node.named_children:
        return {"kind": "class_literal", "type": _text(node.named_children[0])}
    if kind == "ternary_expression":
        return {"kind": "either", "options": [child("consequence"), child("alternative")]}
    if kind == "assignment_expression":
        return child("left")
    if kind == "binary_expression":
        operator = _text(node.child_by_field_name("operator"))
        if operator in {"==", "!=", "<", ">", "<=", ">=", "&&", "||"}:
            return {"kind": "typed", "type": "boolean"}
        return {"kind": "arithmetic", "operator": operator, "operands": [child("left"), child("right")]}
    if kind == "instanceof_expression":
        return {"kind": "typed", "type": "boolean"}
    if kind in {"unary_expression", "update_expression"}:
        if _text(node).startswith("!"):
            return {"kind": "typed", "type": "boolean"}
        return _expression(node.named_children[-1], depth + 1) if node.named_children else dict(_UNKNOWN)
    if kind in {"lambda_expression", "method_reference"}:
        return {"kind": "function"}
    literal = _literal_type(kind, _text(node) if kind.endswith("_literal") else "")
    return {"kind": "typed", "type": literal} if literal else dict(_UNKNOWN)


def _literal_type(kind: str, text: str) -> Optional[str]:
    if kind in {"true", "false"}:
        return "boolean"
    if kind == "null_literal":
        return "<null>"
    if kind == "string_literal":
        return "java.lang.String"
    if kind == "character_literal":
        return "char"
    if kind.endswith("integer_literal"):
        return "long" if text.lower().endswith("l") else "int"
    if kind.endswith("floating_point_literal"):
        return "float" if text.lower().endswith("f") else "double"
    return None
