# src/codegraphcontext/tools/languages/csharp_scopes.py
"""What a C# file declares, and where, for resolving its calls by type.

``collect_scopes`` records plain, picklable facts and resolves nothing:

* ``usings``: the namespaces, static classes and aliases the file imports
* ``types``: every class, interface, struct, record, enum and delegate; each part of a partial one
* ``functions``: every method, constructor and local function, with its signature
* ``bindings``: every variable, field, property and indexer, with the span it is visible in and its
  type or value
* ``calls``: every call, with its caller, receiver and arguments as expressions

A type is named with its namespace and the number of its type parameters, as in ``Shop.Cart`1``.
Offsets are bytes into the source. ``resolution/csharp_targets.py`` evaluates the facts.
"""
import re
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .conditionals import blank_conditionals

TYPES = {
    "class_declaration": "Class", "interface_declaration": "Interface", "struct_declaration": "Struct",
    "record_declaration": "Record", "enum_declaration": "Enum", "delegate_declaration": "Delegate",
}
FUNCTIONS = frozenset({"method_declaration", "constructor_declaration", "local_function_statement"})
_OPERATORS = frozenset({"operator_declaration", "conversion_operator_declaration"})
CALLS = frozenset({
    "invocation_expression", "object_creation_expression", "implicit_object_creation_expression",
    "constructor_initializer", "primary_constructor_base_type",  # `: base(…)`, `: this(…)`, `record R(int A) : Base(A)`
})
_PROPERTIES = frozenset({"property_declaration", "indexer_declaration"})
_NAMESPACES = frozenset({"namespace_declaration", "file_scoped_namespace_declaration"})
_BLOCKS = frozenset({
    "block", "switch_section", "switch_expression_arm", "for_statement", "foreach_statement", "using_statement",
    "fixed_statement", "catch_clause", "lambda_expression", "anonymous_method_expression", "query_expression",
    "accessor_declaration", "arrow_expression_clause", *FUNCTIONS, *TYPES,
})
#: A variable of one `case` can be used in the next; one that the `case` itself declares cannot.
_VARIABLE_BLOCKS = _BLOCKS - {"switch_section"} | {"switch_body"}
_LAMBDAS = frozenset({"lambda_expression", "anonymous_method_expression"})
_UNKNOWN = {"kind": "unknown"}
#: Nesting of one expression that is followed.
_MAX_DEPTH = 40
_BOOLEAN_OPERATORS = frozenset({"==", "!=", "<", ">", "<=", ">=", "&&", "||"})

_TOKENS = re.compile(
    rb"//[^\n]*|/\*.*?\*/|\$*(?P<raw>\"{3,}).*?(?P=raw)|(?:\$@|@\$?)\"(?:[^\"]|\"\")*\"|\"(?:\\.|[^\"\\\n])*\""
    rb"|'(?:\\.|[^'\\\n])+'|^[ \t]*#[ \t]*(?P<directive>\w*)[^\n]*|[{}()\[\]]", re.DOTALL | re.MULTILINE)
#: `async` is a name here, which the grammar does not know: `if (async)`, `async ? a : b`, `Run(sql, async)`.
_ASYNC_NAME = re.compile(rb"\basync(?=\s*(?:[;,)?=.&|}]|!=))|(?<=\bbool )async\b")


def parseable(source: bytes) -> bytes:
    """*source* as the grammar can read it, with every offset unchanged."""
    return _ASYNC_NAME.sub(b"a_ync", blank_conditionals(source, _TOKENS))


def text_of(node: Any) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def callee_name(node: Any) -> Optional[Any]:
    """The node naming what a call calls: `B` in `a?.B<int>()`, `T` in `new N.T()`; None for `new()`."""
    current = node.child_by_field_name("function") or node.child_by_field_name("type")
    while current is not None:
        if current.type == "identifier":
            return current
        if current.type in {"member_access_expression", "member_binding_expression", "qualified_name",
                            "alias_qualified_name"}:
            current = current.child_by_field_name("name")
        elif current.type == "conditional_access_expression":
            current = current.named_children[-1]
        elif current.type == "generic_name":
            current = current.named_children[0]
        else:
            return None
    return None


def call_id(node: Any) -> int:
    """Identify a call. `a.B().C()` starts where `a.B()` does, so its own name is the key."""
    name = callee_name(node)
    return (name if name is not None else node).start_byte


def _modifiers(node: Any) -> List[str]:
    return [text_of(child) for child in node.children if child.type == "modifier"]


def _child(node: Any, *kinds: str) -> Optional[Any]:
    return next((child for child in node.children if child.type in kinds), None)


def _ancestor(node: Any, kinds: Any) -> Optional[Any]:
    current = node.parent
    while current is not None and current.type not in kinds:
        current = current.parent
    return current


def _type_parameters(node: Any) -> Dict[str, List[str]]:
    """`<T, U> where T : struct, Base, new()` -> {"T": ["struct", "Base"], "U": []}"""
    listed = node.child_by_field_name("type_parameters") or _child(node, "type_parameter_list")
    result: Dict[str, List[str]] = {
        text_of(child.child_by_field_name("name")): []
        for child in (listed.named_children if listed is not None else ()) if child.type == "type_parameter"}
    for clause in node.children:
        if clause.type == "type_parameter_constraints_clause" and clause.named_children:
            bounds = result.get(text_of(clause.named_children[0]))
            if bounds is not None:
                bounds.extend(
                    text_of(constraint.child_by_field_name("type") or constraint)
                    for constraint in clause.named_children[1:]
                    if constraint.child_by_field_name("type") is not None and text_of(constraint) not in {"notnull", "unmanaged"}
                    or text_of(constraint) == "struct")
    return result


def _parameters(node: Any) -> List[Dict[str, Any]]:
    """The parameters of a declaration; `params T[] rest` stands beside the others in the tree."""
    listed = node.child_by_field_name("parameters") or _child(node, "parameter_list", "bracketed_parameter_list")
    result: List[Dict[str, Any]] = []
    if listed is None:
        return result
    for index, child in enumerate(listed.children):
        if child.type == "parameter":
            modifiers = _modifiers(child)
            name = child.child_by_field_name("name")
            result.append({
                "name": text_of(name), "type": text_of(child.child_by_field_name("type")),
                "optional": any(c.type == "=" for c in child.children), "params": "params" in modifiers,
                "this": "this" in modifiers, "node": child,
            })
        elif listed.field_name_for_child(index) == "type":
            result.append({
                "name": text_of(listed.child_by_field_name("name")), "type": text_of(child),
                "optional": False, "params": True, "this": False, "node": child,
            })
    return result


def _operator(node: Any) -> str:
    """`operator +`, or `operator implicit` for a conversion."""
    if node.type == "conversion_operator_declaration":
        return "operator implicit"
    words = [child.type for child in node.children]
    return "operator " + words[words.index("operator") + 1]


def _signature(node: Any) -> List[Dict[str, Any]]:
    return [{key: value for key, value in parameter.items() if key != "node"} for parameter in _parameters(node)]


def collect_scopes(root: Any) -> Dict[str, Any]:
    collector = _Collector()
    stack = [root]
    while stack:
        node = stack.pop()
        collector.visit(node)
        stack.extend(reversed(node.named_children))
    return collector.facts


class _Collector:
    def __init__(self) -> None:
        self.facts: Dict[str, Any] = {"usings": [], "types": [], "functions": [], "bindings": [], "calls": {}}
        self._names: Dict[int, str] = {}
        self._namespaces: Dict[Optional[int], str] = {None: ""}
        self._file_namespace = ""

    # -- where a node is -------------------------------------------------------------------

    def _namespace(self, node: Any) -> str:
        """The namespace *node* is written in."""
        around = _ancestor(node, _NAMESPACES)
        if around is None:
            return self._file_namespace
        if around.id not in self._namespaces:
            outer = self._namespace(around)
            name = re.sub(r"\s", "", text_of(around.child_by_field_name("name")))
            self._namespaces[around.id] = f"{outer}.{name}" if outer else name
        return self._namespaces[around.id]

    def _own(self, node: Any) -> str:
        """The full name of the type that *node* declares."""
        if node.id not in self._names:
            outer = self._owner(node) or self._namespace(node)
            count = len(_type_parameters(node))
            name = text_of(node.child_by_field_name("name")) + (f"`{count}" if count else "")
            self._names[node.id] = f"{outer}.{name}" if outer else name
        return self._names[node.id]

    def _owner(self, node: Any) -> Optional[str]:
        around = _ancestor(node, TYPES)
        return self._own(around) if around is not None else None

    # -- facts -----------------------------------------------------------------------------

    def visit(self, node: Any) -> None:
        kind = node.type
        if kind == "using_directive":
            self._using(node)
        elif kind == "file_scoped_namespace_declaration":
            self._file_namespace = re.sub(r"\s", "", text_of(node.child_by_field_name("name")))
        elif kind in TYPES:
            self._type(node)
        elif kind in FUNCTIONS or kind in _OPERATORS:
            self._function(node)
        elif kind in CALLS:
            self._call(node)
        self._bindings(node)

    def _using(self, node: Any) -> None:
        words = {child.type for child in node.children}
        alias = node.child_by_field_name("name")
        named = [child for child in node.named_children if alias is None or child.id != alias.id]
        if named:
            self.facts["usings"].append({
                "name": re.sub(r"\s", "", text_of(named[-1])), "alias": text_of(alias) or None,
                "static": "static" in words, "global": "global" in words,
            })

    def _type(self, node: Any) -> None:
        bases = []
        listed = _child(node, "base_list")
        for child in listed.named_children if listed is not None else ():
            if child.type == "primary_constructor_base_type":
                bases.append(text_of(child.child_by_field_name("type")))
            elif child.type != "argument_list":
                bases.append(text_of(child))
        modifiers = _modifiers(node)
        name = node.child_by_field_name("name")
        label = TYPES[node.type]
        self.facts["types"].append({
            "fqn": self._own(node), "name": text_of(name), "outer": self._owner(node),
            "namespace": self._namespace(node), "bases": bases if label != "Enum" else [], "label": label,
            "line": node.start_point[0] + 1, "name_line": (name or node).start_point[0] + 1,
            "type_params": _type_parameters(node), "partial": "partial" in modifiers, "static": "static" in modifiers,
            "params": _signature(node) if label == "Delegate" else None,
            "returns": text_of(node.child_by_field_name("type")) if label == "Delegate" else None,
        })

    def _function(self, node: Any) -> None:
        modifiers = _modifiers(node)
        around = _ancestor(node, TYPES)
        in_interface = around is not None and around.type == "interface_declaration"
        scope = _ancestor(node, _BLOCKS) if node.type == "local_function_statement" else None
        name = node.child_by_field_name("name")
        explicit = _child(node, "explicit_interface_specifier")
        returns = node.child_by_field_name("returns") or node.child_by_field_name("type")
        constructor = node.type == "constructor_declaration"
        self.facts["functions"].append({
            "owner": self._owner(node), "name": text_of(name) if name is not None else _operator(node),
            "line": (name or node).start_point[0] + 1,
            "constructor": constructor, "static": "static" in modifiers,
            "explicit": text_of(explicit).rstrip(".") if explicit is not None else None,
            "abstract": not constructor and _child(node, "block", "arrow_expression_clause") is None,
            "overridable": in_interface and "static" not in modifiers and "private" not in modifiers
            or bool({"virtual", "abstract", "override"}.intersection(modifiers)) and "sealed" not in modifiers,
            "override": "override" in modifiers, "partial": "partial" in modifiers,
            "type_params": _type_parameters(node), "params": _signature(node),
            "returns": text_of(returns) if returns is not None else None,
            "start": scope.start_byte if scope is not None else None, "end": scope.end_byte if scope is not None else None,
        })

    def _call(self, node: Any) -> None:
        caller = None
        type_params: Dict[str, List[str]] = {}
        current = node.parent
        while current is not None:
            if current.type in FUNCTIONS:
                caller = caller or current
                for name, bounds in _type_parameters(current).items():
                    type_params.setdefault(name, bounds)
            elif current.type in TYPES:
                break
            current = current.parent
        name = caller.child_by_field_name("name") if caller is not None else None
        self.facts["calls"][call_id(node)] = {
            "expression": self._call_expression(node), "offset": node.start_byte, "owner": self._owner(node),
            "namespace": self._namespace(node), "type_params": type_params,
            "caller": {"name": text_of(name), "line": name.start_point[0] + 1} if name is not None else None,
        }

    def _bind(self, name: str, scope: Any, declared: str = "", value: Any = None, start: Optional[int] = None,
              field_of: Optional[str] = None) -> None:
        if name and scope is not None:
            self.facts["bindings"].append({
                "name": name, "type": "" if declared in {"var", "dynamic"} else declared, "value": value,
                "start": scope.start_byte if start is None else start, "end": scope.end_byte, "field_of": field_of,
            })

    def _bindings(self, node: Any) -> None:
        kind = node.type
        if kind == "variable_declaration":
            declared = text_of(node.child_by_field_name("type"))
            is_field = node.parent.type in {"field_declaration", "event_field_declaration"}
            for declarator in node.named_children:
                if declarator.type != "variable_declarator":
                    continue
                pattern = _child(declarator, "tuple_pattern")
                value = next(iter(_following(declarator, "=")), None)
                if pattern is not None:  # `var (a, b) = …`
                    self._deconstruct(pattern, value, _ancestor(node, _VARIABLE_BLOCKS))
                    continue
                self._bind(
                    text_of(declarator.child_by_field_name("name")),
                    _ancestor(node, TYPES) if is_field else _ancestor(node, _VARIABLE_BLOCKS), declared,
                    expression(value) if value is not None else None, None if is_field else declarator.start_byte,
                    self._owner(node) if is_field else None)
        elif kind in _PROPERTIES:
            name = text_of(node.child_by_field_name("name")) if kind == "property_declaration" else "this[]"
            self._bind(name, _ancestor(node, TYPES), text_of(node.child_by_field_name("type")), field_of=self._owner(node))
            if kind == "indexer_declaration":
                self._bind_parameters(node, node)
        elif kind == "enum_member_declaration":
            owner = self._owner(node)
            self._bind(text_of(node.child_by_field_name("name")), _ancestor(node, TYPES), owner or "", field_of=owner)
        elif kind in FUNCTIONS or kind in _OPERATORS:
            self._bind_parameters(node, node)
        elif kind in TYPES and kind != "delegate_declaration":
            for parameter in _parameters(node):  # of a primary constructor
                self._bind(parameter["name"], node, parameter["type"])
                if kind == "record_declaration":
                    self._bind(parameter["name"], node, parameter["type"], field_of=self._own(node))
        elif kind in _LAMBDAS:
            self._bind_lambda(node)
        elif kind == "accessor_declaration":
            prop = _ancestor(node, _PROPERTIES)
            if prop is not None and node.children and text_of(node.child_by_field_name("name")) in {"set", "init"}:
                self._bind("value", node, text_of(prop.child_by_field_name("type")))
        elif kind == "foreach_statement":
            target = node.child_by_field_name("left")
            items = {"kind": "item", "of": expression(node.child_by_field_name("right"))}
            if target is not None and target.type == "identifier":
                self._bind(text_of(target), node, text_of(node.child_by_field_name("type")), items)
            elif target is not None:
                self._deconstruct(target, None, node, items)
        elif kind == "catch_declaration":
            self._bind(text_of(node.child_by_field_name("name")), node.parent, text_of(node.child_by_field_name("type")))
        elif kind in {"declaration_pattern", "recursive_pattern", "var_pattern"}:
            self._bind_pattern(node)
        elif kind == "declaration_expression":
            self._bind_declaration(node)
        elif kind == "from_clause":
            name = node.child_by_field_name("name")
            parts = [child for child in node.named_children if name is None or child.id != name.id]
            if name is not None and parts:
                declared = node.child_by_field_name("type")
                self._bind(text_of(name), _ancestor(node, {"query_expression"}), text_of(declared),
                           {"kind": "item", "of": expression(parts[-1])})
        elif kind == "let_clause" and len(node.named_children) > 1:
            self._bind(text_of(node.named_children[0]), _ancestor(node, {"query_expression"}), "",
                       expression(node.named_children[-1]), node.start_byte)

    def _bind_parameters(self, node: Any, scope: Any) -> None:
        for parameter in _parameters(node):
            self._bind(parameter["name"], scope, parameter["type"])

    def _bind_lambda(self, node: Any) -> None:
        listed = node.child_by_field_name("parameters")
        if listed is None:
            return
        if listed.type == "parameter_list":
            names = [(p["name"], p["type"]) for p in _parameters(node)]
        else:  # `x => …`
            names = [(text_of(listed), "")]
        for index, (name, declared) in enumerate(names):
            self._bind(name, node, declared, None if declared else {
                "kind": "lambda_parameter", "index": index, "lambda": node.start_byte, "of": self._expected(node)})

    def _bind_pattern(self, node: Any) -> None:
        name = node.child_by_field_name("name")
        if name is None:
            return
        declared = text_of(node.child_by_field_name("type"))
        value = None
        if declared in {"", "var"} and node.parent.type == "is_pattern_expression":
            value = expression(node.parent.child_by_field_name("expression"))
        # A pattern in the condition of `if (!(x is T t)) return;` is visible after the statement too.
        self._bind(text_of(name), _ancestor(node, _BLOCKS), declared, value, node.start_byte)

    def _bind_declaration(self, node: Any) -> None:
        """`out var x`, `out Type x` and the parts of `(int a, var b) = …`"""
        declared = text_of(node.child_by_field_name("type"))
        name = text_of(node.child_by_field_name("name"))
        argument = node.parent
        value = None
        if declared == "var" and argument is not None and argument.type == "argument":
            value = self._expected(node)
            if argument.parent.type == "tuple_expression":
                around = argument.parent.parent
                index = [c.id for c in argument.parent.named_children].index(argument.id)
                right = around.child_by_field_name("right") if around.type == "assignment_expression" else None
                value = {"kind": "part", "index": index, "of": expression(right)}
        self._bind(name, _ancestor(node, _BLOCKS), declared, value, node.start_byte)

    def _deconstruct(self, pattern: Any, value: Any, scope: Any, of: Optional[Dict[str, Any]] = None) -> None:
        source = of or expression(value)
        names = [c for c in pattern.named_children if c.type in {"identifier", "argument", "declaration_expression"}]
        for index, name in enumerate(names):
            if name.type == "identifier":
                self._bind(text_of(name), scope, "", {"kind": "part", "index": index, "of": source}, pattern.start_byte)

    def _expected(self, node: Any) -> Dict[str, Any]:
        """Where the type that an expression must have is written, such as the parameter it is passed for."""
        parent = node.parent
        while parent is not None and parent.type in {"parenthesized_expression", "conditional_expression"}:
            node, parent = parent, parent.parent
        if parent is None:
            return dict(_UNKNOWN)
        if parent.type == "argument" and parent.parent.type == "argument_list":
            call = parent.parent.parent
            if call.type in CALLS:
                name = parent.child_by_field_name("name")
                arguments = [c.id for c in parent.parent.named_children if c.type == "argument"]
                return {"kind": "parameter", "call": call_id(call), "index": arguments.index(parent.id),
                        "name": text_of(name) or None}
        if parent.type == "variable_declarator":
            declared = text_of(parent.parent.child_by_field_name("type"))
            return {"kind": "typed", "type": declared} if declared != "var" else dict(_UNKNOWN)
        if parent.type == "assignment_expression":
            left = parent.child_by_field_name("left")
            initializer = parent.parent
            if initializer.type == "initializer_expression" and left.type == "identifier":  # `new T { Name = … }`
                created = initializer.parent
                if created.type == "object_creation_expression":
                    return {"kind": "field", "of": expression(created), "name": text_of(left)}
            return expression(left)
        if parent.type == "initializer_expression" and parent.parent.type in CALLS:  # `new List<T> { … }`
            return {"kind": "added", "of": expression(parent.parent), "index": 0, "count": 1}
        if parent.type == "initializer_expression" and parent.parent.type == "initializer_expression" and (
            parent.parent.parent.type in CALLS  # `new Dictionary<K, V> { { key, value } }`
        ):
            items = [child.id for child in parent.named_children if child.type != "comment"]
            return {"kind": "added", "of": expression(parent.parent.parent), "index": items.index(node.id), "count": len(items)}
        if parent.type in _PROPERTIES:
            return {"kind": "typed", "type": text_of(parent.child_by_field_name("type"))}
        if parent.type in {"return_statement", "arrow_expression_clause"}:
            around = _ancestor(node, FUNCTIONS | _PROPERTIES | _LAMBDAS)
            if around is None or around.type in _LAMBDAS:
                return dict(_UNKNOWN)
            returns = text_of(around.child_by_field_name("returns") or around.child_by_field_name("type"))
            return {"kind": "typed", "type": returns, "awaited": "async" in _modifiers(around)}
        return dict(_UNKNOWN)

    def _call_expression(self, node: Any) -> Dict[str, Any]:
        kind = node.type
        listed = node.child_by_field_name("arguments") or _child(node, "argument_list")
        args = []
        for argument in listed.named_children if listed is not None else ():
            if argument.type == "argument":
                name = argument.child_by_field_name("name")
                parts = [c for c in argument.named_children if name is None or c.id != name.id]
                value = expression(parts[-1]) if parts else dict(_UNKNOWN)
                args.append({**value, "named": text_of(name)} if name is not None else value)
        if kind == "object_creation_expression":
            return {"kind": "new", "type": text_of(node.child_by_field_name("type")), "args": args}
        if kind == "implicit_object_creation_expression":
            return {"kind": "new", "type": None, "expected": self._expected(node), "args": args}
        if kind == "primary_constructor_base_type":
            return {"kind": "construct", "of": "base", "args": args}
        if kind == "constructor_initializer":
            return {"kind": "construct", "of": "base" if _child(node, "base") is not None else "this", "args": args}
        function = node.child_by_field_name("function")
        receiver, name = _split_callee(function)
        template: List[str] = []
        if name is not None and name.type == "generic_name":
            listed = _child(name, "type_argument_list")
            template = [text_of(c) for c in listed.named_children] if listed is not None else []
        called = callee_name(node)
        if called is None:  # `handlers[0](x)`, `(f ?? g)(x)`
            return {"kind": "run", "of": expression(function), "args": args}
        return {
            "kind": "invoke", "name": text_of(called), "args": args, "template": template,
            "base": receiver == "base", "receiver": None if receiver in {None, "base"} else expression(receiver),
        }


def _split_callee(function: Any) -> Tuple[Any, Any]:
    """(receiver, name) of `receiver.Name<T>` and `receiver?.Name`; the receiver of `base.Name` is "base"."""
    if function.type == "member_access_expression":
        receiver = function.child_by_field_name("expression")
        return ("base" if receiver is None or receiver.type in {"base", "base_expression"} else receiver,
                function.child_by_field_name("name"))
    if function.type == "conditional_access_expression":
        last = function.named_children[-1]
        if last.type == "member_binding_expression":
            return function.child_by_field_name("condition"), last.child_by_field_name("name")
        if last.type == "member_access_expression":  # `a?.b.C()`
            return function, last.child_by_field_name("name")
    return None, function


def _following(node: Any, token: str) -> Iterator[Any]:
    """The named children after *token*."""
    found = False
    for child in node.children:
        if found and child.is_named:
            yield child
        found = found or child.type == token


def expression(node: Any, depth: int = 0) -> Dict[str, Any]:
    """An expression as nested dicts. A call only refers to its own entry in ``calls``."""
    if node is None or depth > _MAX_DEPTH:
        return dict(_UNKNOWN)
    kind = node.type

    def child(name: str) -> Dict[str, Any]:
        return expression(node.child_by_field_name(name), depth + 1)

    if kind in CALLS:
        return {"kind": "call", "key": call_id(node)}
    if kind in {"identifier", "this", "this_expression"}:
        return {"kind": "name", "name": text_of(node)}
    if kind in {"generic_name", "qualified_name", "alias_qualified_name", "nullable_type", "array_type"}:
        return {"kind": "type_name", "type": text_of(node)}
    if kind == "predefined_type":
        return {"kind": "type_name", "type": text_of(node)}
    if kind == "parenthesized_expression" or kind == "checked_expression":
        return expression(node.named_children[-1], depth + 1) if node.named_children else dict(_UNKNOWN)
    if kind in {"member_access_expression", "conditional_access_expression"}:
        receiver, name = _split_callee(node)
        if name is None or name.type == "conditional_access_expression":
            last = node.named_children[-1]
            if last.type == "element_binding_expression":
                return {"kind": "element", "of": expression(node.named_children[0], depth + 1)}
            return dict(_UNKNOWN)
        of = {"kind": "name", "name": "base"} if receiver == "base" else (
            expression(receiver, depth + 1) if receiver is not None and receiver.id != node.id else dict(_UNKNOWN))
        plain = name.named_children[0] if name.type == "generic_name" else name
        return {"kind": "field", "of": of, "name": text_of(plain), "written": text_of(node)}
    if kind == "element_access_expression":
        subscript = node.child_by_field_name("subscript")
        if subscript is not None and any(
                c.type == "range_expression" for argument in subscript.named_children for c in argument.named_children):
            return child("expression")  # `text[2..5]` is a text
        return {"kind": "element", "of": child("expression")}
    if kind in {"cast_expression", "default_expression"} and node.child_by_field_name("type") is not None:
        return {"kind": "typed", "type": text_of(node.child_by_field_name("type"))}
    if kind == "as_expression":
        return {"kind": "typed", "type": text_of(node.child_by_field_name("right"))}
    if kind == "array_creation_expression":
        return {"kind": "typed", "type": re.sub(r"\[[^\[\],]+\]", "[]", text_of(node.child_by_field_name("type")))}
    if kind == "implicit_array_creation_expression":
        initializer = _child(node, "initializer_expression")
        items = initializer.named_children if initializer is not None else []
        return {"kind": "array", "of": expression(items[0], depth + 1) if items else dict(_UNKNOWN)}
    if kind == "await_expression":
        return {"kind": "await", "of": expression(node.named_children[-1], depth + 1)}
    if kind == "conditional_expression":
        return {"kind": "either", "options": [child("consequence"), child("alternative")]}
    if kind == "switch_expression":
        arms = [c for c in node.named_children if c.type == "switch_expression_arm"] or [
            a for c in node.named_children for a in c.named_children if a.type == "switch_expression_arm"]
        return expression(arms[0].named_children[-1], depth + 1) if arms else dict(_UNKNOWN)
    if kind == "assignment_expression":
        return child("left")
    if kind in {"is_expression", "is_pattern_expression"}:
        return {"kind": "typed", "type": "bool"}
    if kind == "binary_expression":
        operator = text_of(node.child_by_field_name("operator")) or next(
            (c.type for c in node.children if not c.is_named), "")
        if operator in _BOOLEAN_OPERATORS:
            return {"kind": "typed", "type": "bool"}
        if operator == "??":
            return {"kind": "coalesce", "options": [child("left"), child("right")]}
        if operator == "as":
            return {"kind": "typed", "type": text_of(node.child_by_field_name("right"))}
        return {"kind": "arithmetic", "operator": operator, "operands": [child("left"), child("right")]}
    if kind in {"prefix_unary_expression", "postfix_unary_expression"}:
        if text_of(node).startswith("!"):
            return {"kind": "typed", "type": "bool"}
        return expression(node.named_children[0], depth + 1) if node.named_children else dict(_UNKNOWN)
    if kind in _LAMBDAS:
        return _lambda(node, depth)
    if kind == "typeof_expression":
        return {"kind": "typed", "type": "Type"}
    if kind == "tuple_expression":
        parts = [c.named_children[-1] for c in node.named_children if c.type == "argument" and c.named_children]
        return {"kind": "tuple", "parts": [expression(part, depth + 1) for part in parts]}
    if kind == "declaration_expression":
        declared = text_of(node.child_by_field_name("type"))
        return {"kind": "typed", "type": declared} if declared != "var" else dict(_UNKNOWN)
    if kind == "query_expression":
        return {"kind": "typed", "type": "IEnumerable<?>"}
    literal = _literal_type(kind, text_of(node) if kind in {"integer_literal", "real_literal"} else "")
    return {"kind": "typed", "type": literal} if literal else dict(_UNKNOWN)


def _lambda(node: Any, depth: int) -> Dict[str, Any]:
    """A function value: how many parameters it has, and what it gives back if that can be told."""
    listed = node.child_by_field_name("parameters")
    count = None if listed is None else len(_parameters(node)) if listed.type == "parameter_list" else 1
    body = node.child_by_field_name("body") or (node.named_children[-1] if node.named_children else None)
    returned, statement = body, False
    if body is not None and body.type == "block":
        returned = _returned(body)
    elif body is not None:
        # `() => x.Run()` may also stand for a function without a result; `() => x.Size` may not.
        statement = body.type in {
            "invocation_expression", "assignment_expression", "await_expression", "object_creation_expression",
            "postfix_unary_expression", "conditional_access_expression", "prefix_unary_expression", "throw_expression"}
    return {
        "kind": "lambda", "start": node.start_byte, "count": count, "returns": returned is not None, "statement": statement,
        "throws": body is not None and (body.type == "throw_expression" or body.type == "block" and returned is None and any(
            c.type == "throw_statement" for c in body.named_children[-1:])),
        "async": "async" in _modifiers(node) or text_of(node).startswith("async"),
        "body": expression(returned, depth + 1) if returned is not None else None,
        "at": returned.start_byte if returned is not None else node.start_byte,
    }


def _returned(block: Any) -> Optional[Any]:
    """The value of the first `return` of a lambda's own body."""
    stack = list(reversed(block.named_children))
    while stack:
        node = stack.pop()
        if node.type == "return_statement" and node.named_children:
            return node.named_children[0]
        if node.type not in _LAMBDAS and node.type != "local_function_statement":
            stack.extend(reversed(node.named_children))
    return None


def _literal_type(kind: str, text: str) -> Optional[str]:
    if kind == "integer_literal":
        suffix = re.search(r"[uUlL]*$", text)[0].lower()
        return {"": "int", "u": "uint", "l": "long"}.get(suffix, "ulong")
    if kind == "real_literal":
        return {"f": "float", "m": "decimal"}.get(text[-1:].lower(), "double")
    return {
        "boolean_literal": "bool", "character_literal": "char", "null_literal": "null", "collection_expression": "[]",
        "string_literal": "string", "verbatim_string_literal": "string", "raw_string_literal": "string",
        "interpolated_string_expression": "string",
    }.get(kind)
