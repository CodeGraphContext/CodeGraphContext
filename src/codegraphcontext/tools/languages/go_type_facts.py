# src/codegraphcontext/tools/languages/go_type_facts.py
"""What a Go file says about types, for `resolution/go_types.py` to tell which method a call reaches.

One walk over the syntax tree records the declarations of the file, how every variable gets its
type, and the callee of every call with its local names already bound by the scopes of Go. Nothing
is resolved here: another file may declare what a name means.

Everything is made of tuples, the first item is the kind.

Types:
    ("name", qualifier or None, name)     a declared or predeclared type; a type declared in a
                                          function has a name of its own, `T·<offset>`
    ("inst", type, (argument, ...))       an instance of a generic type
    ("tparam", index)                     a type parameter, index into "tparams"
    ("ptr", T) ("slice", T) ("map", K, V)
    ("array", T, length)                  a constant, see below, or None for `[...]T` and what is not known
    ("chan", T, direction)                "<-chan", "chan<-" or "chan"
    ("func", (parameter, ...), (result, ...), is variadic)
    ("struct", ((field name, T, is embedded), ...))
    ("iface", ((method name, func type), ...), ((term, ...), ...))   a term is T or ("tilde", T)
    ("of", type name, position)           what constrains a type parameter of a receiver: the one at Queue

Expressions:
    ("var", index)                        a local variable, index into "vars"
    ("id", name)                          a name of the package, an import or a predeclared name
    ("sel", expression, name)
    ("call", callee, (argument, ...))
    ("index", expression, (index, ...))   an element or an instance of a generic
    ("type", T)                           a type where an expression may stand
    ("conv", T)                           a value of type T: a literal, conversion or assertion
    ("lit", name of the default type)     an untyped constant
    ("addr", e) ("star", e) ("recv", e) ("slicing", e) ("bin", (e, e, ...))

Variables:
    ("type", T)                           declared with a type
    ("expr", e, i, n)                     the i-th of n names assigned from the one expression e
    ("range", e, i)                       key (0) or value (1) of a range clause

Constants, as far as the length of an array may need them:
    a number, ("id", name), ("sel", package, name), ("local", index) into "local_constants", or
    (operator, constant, constant)
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from .packed import pack

_LITERALS = {
    "int_literal": "int",
    "float_literal": "float64",
    "imaginary_literal": "complex128",
    "rune_literal": "rune",
    "interpreted_string_literal": "string",
    "raw_string_literal": "string",
    "iota": "int",
}
_INTEGERS = frozenset("int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr byte rune".split())
_COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">=", "&&", "||"})
_BOOL = ("name", None, "bool")
_WRAPPED = {"pointer_type": "ptr", "slice_type": "slice", "array_type": "array", "implicit_length_array_type": "array"}
_TYPES = frozenset(
    {
        *_WRAPPED, "type_identifier", "qualified_type", "generic_type", "map_type", "channel_type",
        "function_type", "struct_type", "interface_type", "parenthesized_type",
    }
)  # fmt: skip


def calculated(operator: str, left: int, right: int) -> Optional[int]:
    """The value of a constant expression of integers."""
    if operator in ("/", "%"):
        if not right:
            return None
        quotient = abs(left) // abs(right) * (1 if (left < 0) == (right < 0) else -1)  # towards zero
        return quotient if operator == "/" else left - quotient * right
    if operator in ("<<", ">>"):
        # the compiler takes no constant of more than 512 bits, and `1 << 1000000000` would fill the memory
        return (left << right if operator == "<<" else left >> right) if 0 <= right < 512 else None
    known = {"+": left + right, "-": left - right, "*": left * right, "|": left | right, "&": left & right, "^": left ^ right}
    return left & ~right if operator == "&^" else known.get(operator)


def _named(node) -> list:
    return [child for child in node.named_children if child.type != "comment"]


class _Walker:
    def __init__(self, source: bytes):
        self.source = source
        self.types: Dict[str, Tuple[tuple, tuple, bool]] = {}
        self.funcs: Dict[str, Tuple[tuple, tuple, int]] = {}
        self.methods: Dict[str, Dict[str, Tuple[tuple, tuple, int, bool]]] = {}  # the last: of `*T`, not of `T`
        self.values: Dict[str, int] = {}
        self.constants: Dict[str, Any] = {}  # of the package
        self.local_constants: Dict[int, Any] = {}  # by the index of the variable
        self.iota: Optional[int] = None
        self.is_fixed = False  # an assignment here does not end what was assigned before, see `_overwrite`
        self.vars: List[Optional[tuple]] = []
        self.tparams: List[Tuple[str, Optional[tuple]]] = []
        self.calls: Dict[Tuple[int, int], tuple] = {}
        # variables that are parameters: index -> (name, line of the function)
        self.params: Dict[int, Tuple[str, int]] = {}
        self.assigned: set = set()  # those that get another value somewhere
        # what is bound to a variable, and to one of the package by its name: (name, line) for a function
        # literal, (expression, 0) for a name that may be a function
        self.closures: Dict[int, List[Tuple[Any, int]]] = {}
        self.package_closures: Dict[str, List[Tuple[Any, int]]] = {}
        self.scopes: List[Dict[str, tuple]] = []
        self.literal = 0  # where the scopes of the innermost function literal begin
        self.captured: set = set()  # variables a function literal uses that are declared outside of it
        self.has_goto = b"goto " in source
        self._pool: Dict[tuple, tuple] = {}

    def _same(self, item: tuple) -> tuple:
        """One object for equal tuples: a file repeats most of its types and expressions."""
        return self._pool.setdefault(item, item)

    def _text(self, node) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    # --- scopes --------------------------------------------------------------
    def _lookup(self, name: str) -> Optional[tuple]:
        for depth in range(len(self.scopes) - 1, -1, -1):
            bound = self.scopes[depth].get(name)
            if bound:
                if depth < self.literal and bound[0] == "var":
                    self.captured.add(bound[1])
                return bound
        return None

    def _define(self, name: str, how: Optional[tuple]) -> None:
        if name == "_":
            return
        self.vars.append(self._same(how) if how else None)
        index = len(self.vars) - 1
        if self.scopes:
            self.scopes[-1][name] = ("var", index)
        else:
            self.values[name] = index

    # --- types ---------------------------------------------------------------
    def type(self, node) -> Optional[tuple]:
        kind = node.type
        if kind in ("type_identifier", "identifier"):
            name = self._text(node)
            bound = self._lookup(name)
            if bound and bound[0] in ("tparam", "name"):
                return bound
            return self._same(("name", None, name))
        if kind == "qualified_type":
            return self._same(
                ("name", self._text(node.child_by_field_name("package")), self._text(node.child_by_field_name("name")))
            )
        if kind in _WRAPPED:
            self._length(node)
            element = node.child_by_field_name("element") if kind != "pointer_type" else (_named(node) or [None])[0]
            type_ = self.type(element) if element else None
            if _WRAPPED[kind] == "array":
                length = node.child_by_field_name("length")
                return self._same(("array", type_, self._constant(length) if length is not None else None))
            return self._same((_WRAPPED[kind], type_))
        if kind == "generic_type":
            arguments = node.child_by_field_name("type_arguments")
            return self._same(("inst", self.type(node.child_by_field_name("type")), self._type_arguments(arguments)))
        if kind == "map_type":
            key, value = node.child_by_field_name("key"), node.child_by_field_name("value")
            return self._same(("map", self.type(key), self.type(value)))
        if kind == "channel_type":
            direction = "".join(child.type for child in node.children if child.type in ("<-", "chan"))
            return self._same(("chan", self.type(node.child_by_field_name("value")), direction))
        if kind == "function_type":
            return self._signature(node)[0]
        if kind == "struct_type":
            return self._struct(node)
        if kind == "interface_type":
            return self._interface(node)
        if kind in ("parenthesized_type", "type_elem", "type_constraint"):
            terms = self._terms(node)
            return terms[0] if len(terms) == 1 and terms[0] and terms[0][0] != "tilde" else self._same(("iface", (), (terms,)))
        return None

    def _constant(self, node, depth: int = 0) -> Any:
        """The recorded form of an integer constant, None for any other expression."""
        kind = node.type
        if depth > 40:  # a table or a text, `"..." + "..." + ...`, and no length
            return None
        if kind == "rune_literal":
            text = _unquoted(self._text(node)).encode("latin-1")
            return ord(text.decode("utf-8")) if not re.match(r"'\\[0-7x]", self._text(node)) else text[0]
        if kind == "int_literal":
            digits = self._text(node).replace("_", "")
            try:
                return int(digits, 0)
            except ValueError:  # `010`, octal in Go
                return int(digits, 8)
        if kind == "iota":  # a name like any other: `const iota = 4`
            bound = self._lookup("iota")
            return self._same(("local", bound[1])) if bound and bound[0] == "var" else None if bound else self.iota
        if kind == "identifier":
            name = self._text(node)
            bound = self._lookup(name)
            if not bound:
                return self._same(("id", name))
            return self._same(("local", bound[1])) if bound[0] == "var" and bound[1] in self.local_constants else None
        if kind == "selector_expression":
            package = node.child_by_field_name("operand")
            if package.type != "identifier" or self._lookup(self._text(package)):
                return None
            return self._same(("sel", self._text(package), self._text(node.child_by_field_name("field"))))
        if kind == "parenthesized_expression":
            inner = _named(node)
            return self._constant(inner[0], depth + 1) if inner else None
        if kind == "call_expression":  # `uint8(N)`
            function, arguments = node.child_by_field_name("function"), _named(node.child_by_field_name("arguments"))
            is_conversion = self._text(function) in _INTEGERS and not self._lookup(self._text(function))
            return self._constant(arguments[0], depth + 1) if is_conversion and len(arguments) == 1 else None
        if kind == "unary_expression":
            operator, left = node.child_by_field_name("operator").type, 0
            right = self._constant(node.child_by_field_name("operand"), depth + 1)
            if operator not in ("+", "-"):
                return None
        elif kind == "binary_expression":
            operator = node.child_by_field_name("operator").type
            left, right = (self._constant(node.child_by_field_name(side), depth + 1) for side in ("left", "right"))
        else:
            return None
        if left is None or right is None:
            return None
        if isinstance(left, int) and isinstance(right, int):
            return calculated(operator, left, right)
        return self._same((operator, left, right))

    def _length(self, node) -> None:
        length = node.child_by_field_name("length")
        if length is not None:
            self.expression(length)

    def _type_arguments(self, node) -> tuple:
        return tuple(self.type(child) for child in _named(node)) if node is not None else ()

    def _terms(self, node) -> tuple:
        terms = []
        for child in _named(node):
            if child.type == "negated_type":
                inner = _named(child)
                terms.append(self._same(("tilde", self.type(inner[0]))) if inner else None)
            else:
                terms.append(self.type(child))
        return tuple(terms)

    def _struct(self, node) -> tuple:
        """("struct", ((name, type, whether it is embedded), ...), (the tag of each field, "" for none))."""
        fields, tags = [], []
        body = next((child for child in _named(node) if child.type == "field_declaration_list"), None)
        for declaration in _named(body) if body is not None else ():
            if declaration.type != "field_declaration":
                continue
            type_node = declaration.child_by_field_name("type")
            if type_node is None:
                continue
            type_ = self.type(type_node)
            names = declaration.children_by_field_name("name")
            literal = declaration.child_by_field_name("tag")
            tag = _unquoted(self._text(literal)) if literal is not None else ""
            if names:
                fields.extend((self._text(name), type_, False) for name in names)
                tags.extend(tag for _ in names)
                continue
            if any(child.type == "*" for child in declaration.children):
                type_ = self._same(("ptr", type_))
            base = type_node
            while base is not None and base.type in ("generic_type", "pointer_type"):
                base = base.child_by_field_name("type") if base.type == "generic_type" else _named(base)[0]
            if base is not None:
                fields.append((self._text(base).rpartition(".")[2], type_, True))
                tags.append(tag)
        return self._same(("struct", tuple(fields), tuple(tags) if any(tags) else ()))

    def _interface(self, node) -> tuple:
        methods, elements = [], []
        for child in _named(node):
            if child.type in ("method_elem", "method_spec"):
                methods.append((self._text(child.child_by_field_name("name")), self._signature(child)[0]))
            else:
                elements.append(self._terms(child))
        return self._same(("iface", tuple(methods), tuple(elements)))

    def _parameters(self, node) -> Tuple[List[Tuple[Optional[str], Optional[tuple]]], bool]:
        """[(name or None, type)] of a parameter list and whether the last one is variadic."""
        found, variadic = [], False
        for declaration in _named(node) if node is not None else ():
            type_node = declaration.child_by_field_name("type")
            type_ = self.type(type_node) if type_node is not None else None
            if declaration.type == "variadic_parameter_declaration":
                variadic, type_ = True, self._same(("slice", type_))
            names = declaration.children_by_field_name("name")
            if names and self._text(names[-1]) == "chan":  # `string, chan *T` without names, which the grammar takes for them
                found.extend((None, self.type(name)) for name in names[:-1])
                found.append((None, self._same(("chan", type_, "chan"))))
                continue
            found.extend([(self._text(name), type_) for name in names] or [(None, type_)])
        return found, variadic

    def _signature(self, node) -> Tuple[tuple, list, list]:
        """The func type of a declaration, literal or type, and the [(name, type)] of its parameters and results."""
        parameters, variadic = self._parameters(node.child_by_field_name("parameters"))
        result = node.child_by_field_name("result")
        if result is None:
            results = []
        elif result.type == "parameter_list":
            results = self._parameters(result)[0]
        else:
            results = [(None, self.type(result))]
        signature = ("func", tuple(t for _, t in parameters), tuple(t for _, t in results), variadic)
        return self._same(signature), parameters, results

    def _type_parameters(self, node) -> tuple:
        """Declares the type parameters in the current scope; their constraints may name each other."""
        names, constraints = [], []
        for declaration in _named(node) if node is not None else ():
            constraint = declaration.child_by_field_name("type")
            for name in declaration.children_by_field_name("name"):
                names.append(self._type_parameter(self._text(name)))
                constraints.append(constraint)
        for index, constraint in zip(names, constraints):
            self.tparams[index] = (self.tparams[index][0], self.type(constraint) if constraint is not None else None)
        return tuple(names)

    def _type_parameter(self, name: str) -> int:
        self.tparams.append((name, None))
        index = len(self.tparams) - 1
        if name != "_":
            self.scopes[-1][name] = ("tparam", index)
        return index

    # --- declarations --------------------------------------------------------
    def declaration(self, node) -> None:
        kind = node.type
        if kind == "function_declaration":
            self._function(node)
        elif kind == "method_declaration":
            self._method(node)
        elif kind in ("var_declaration", "const_declaration", "type_declaration"):
            self.statement(node)

    def _function(self, node) -> None:
        self.scopes.append({})
        type_parameters = self._type_parameters(node.child_by_field_name("type_parameters"))
        signature, parameters, results = self._signature(node)
        name = self._text(node.child_by_field_name("name"))
        self.funcs.setdefault(name, (type_parameters, signature, node.start_point[0] + 1))
        self._body(node, parameters, results)
        self.scopes.pop()

    def _method(self, node) -> None:
        self.scopes.append({})
        receiver = next(iter(_named(node.child_by_field_name("receiver"))), None)
        base = receiver.child_by_field_name("type") if receiver is not None else None
        while base is not None and base.type in ("pointer_type", "parenthesized_type"):
            base = next(iter(_named(base)), None)
        type_parameters = ()
        if base is not None and base.type == "generic_type":
            arguments = base.child_by_field_name("type_arguments")
            type_parameters = tuple(self._type_parameter(self._text(argument)) for argument in _named(arguments))
            base = base.child_by_field_name("type")
            for position, index in enumerate(type_parameters):  # `func (q *Queue[T])`: what T may be is told at Queue
                self.tparams[index] = (self.tparams[index][0], self._same(("of", self._text(base), position)))
        receivers, _ = self._parameters(node.child_by_field_name("receiver"))
        # of the method itself, which `parse_go` hides from the grammar
        own = self.source[node.child_by_field_name("name").end_byte : node.child_by_field_name("parameters").start_byte]
        type_parameters += tuple(self._type_parameter(name) for name in _names_of_type_parameters(own.decode("utf-8", "replace")))
        signature, parameters, results = self._signature(node)
        if base is not None:
            methods = self.methods.setdefault(self._text(base), {})
            name = self._text(node.child_by_field_name("name"))
            by_pointer = bool(receivers and receivers[0][1] and receivers[0][1][0] == "ptr")
            methods.setdefault(name, (type_parameters, signature, node.start_point[0] + 1, by_pointer))
        self._body(node, parameters, receivers + results)
        self.scopes.pop()

    def _body(self, node, parameters, others) -> None:
        for name, type_ in parameters:
            if name and name != "_":
                self._define(name, ("type", type_))
                self.params[len(self.vars) - 1] = (name, node.start_point[0] + 1)
        for name, type_ in others:
            if name and name != "_":
                self._define(name, ("type", type_))
        body = node.child_by_field_name("body")
        if body is not None:
            # the parameters and the body share one block
            self._statements(body)

    def _specs(self, node, kind: str) -> list:
        specs = []
        for child in _named(node):
            if child.type == kind:
                specs.append(child)
            elif child.type == f"{kind}_list":
                specs.extend(grandchild for grandchild in _named(child) if grandchild.type == kind)
        return specs

    def _type_declaration(self, node) -> None:
        for spec in _named(node):
            if spec.type not in ("type_spec", "type_alias"):
                continue
            name = self._text(spec.child_by_field_name("name"))
            key = name
            if self.scopes:
                key = f"{name}·{spec.start_byte}"
                self.scopes[-1][name] = ("name", None, key)
            self.scopes.append({})
            type_parameters = self._type_parameters(spec.child_by_field_name("type_parameters"))
            type_ = self.type(spec.child_by_field_name("type"))
            self.scopes.pop()
            self.types.setdefault(key, (type_parameters, type_, spec.type == "type_alias"))

    def _value_specs(self, specs: list) -> None:
        type_, values, constants = None, [], []
        for position, spec in enumerate(specs):
            # the commas of `const A, B = 1, 2` are in the field as well
            name_nodes = [name for name in spec.children_by_field_name("name") if name.is_named]
            names = [self._text(name) for name in name_nodes]
            type_node, value_node = spec.child_by_field_name("type"), spec.child_by_field_name("value")
            # `const (A T = iota; B)`: B repeats the type and the value of A
            if type_node is not None or value_node is not None:
                type_ = self.type(type_node) if type_node is not None else None
                values = self._expressions(value_node)
                constants = _named(value_node) if value_node is not None else []
            if spec.type == "const_spec":
                self.iota = position
                told = [self._constant(node) for node in constants]
                self.iota = None
            functions = self._functions_of(name_nodes, value_node) if spec.type != "const_spec" else []
            for name, how in zip(names, self._assigned(len(names), values)):
                self._define(name, ("type", type_) if type_ else how)
            self._bind_functions(functions)
            if spec.type != "const_spec":
                continue
            for name, constant in zip(names, told):
                if constant is not None and name != "_":
                    if self.scopes:
                        self.local_constants[self.scopes[-1][name][1]] = constant
                    else:
                        self.constants[name] = constant

    def _overwrite(self, names: list, values, declares: bool = False) -> None:
        """From `f = run` on, in the block that declares f, a call of f does not run what was bound to it before. The
        variable gets another index from there. In a branch or a loop, and for a function literal that uses f, what
        was bound before stays possible. `f, err := ...`, which *declares*, gives another value only to what the
        block has."""
        nodes = _named(values) if values is not None else []
        for position, name in enumerate(names):
            text = self._text(name) if name.type == "identifier" else ""
            if declares and text not in self.scopes[-1]:
                continue
            if (bound := self._lookup(text)) and bound[0] == "var" and bound[1] in self.params:
                self.assigned.add(bound[1])
            bound = self.scopes[-1].get(text) if self.scopes and not self.has_goto and not self.is_fixed else None
            if not bound or bound[0] != "var" or bound[1] in self.captured:
                continue
            if len(nodes) == len(names) and self._text(nodes[position]) == text:  # `f = f`
                continue
            is_function = len(nodes) == len(names) and nodes[position].type in ("func_literal", "identifier")
            if bound[1] in self.closures or bound[1] in self.params and is_function:
                self._define(text, self.vars[bound[1]])

    def _functions_of(self, names: list, values) -> List[Tuple[str, Any]]:
        """[(name, what is bound to it)] for the `f` of `f := func() {...}`, `var f = func() {...}`, `f = func() {...}`
        and `f = run`, before the names mean what they get."""
        found, nodes = [], _named(values) if values is not None else []
        for name, node in zip(names, nodes) if len(names) == len(nodes) else ():
            text = self._text(name) if name.type == "identifier" else ""
            if text and node.type == "func_literal":
                found.append((text, (text, name.start_point[0] + 1)))
            elif text and (
                node.type == "identifier"
                or node.type == "selector_expression" and node.child_by_field_name("operand").type == "identifier"
            ):
                found.append((text, (self.expression(node), 0)))
        return found

    def _bind_functions(self, functions: List[Tuple[str, Any]]) -> None:
        for text, value in functions:
            bound = self._lookup(text)
            if bound and bound[0] == "var":
                self.closures.setdefault(bound[1], []).append(value)
            elif not bound:
                self.package_closures.setdefault(text, []).append(value)

    @staticmethod
    def _assigned(count: int, values: list) -> list:
        if len(values) == count:
            return [("expr", value, 0, 1) for value in values]
        if len(values) == 1:
            return [("expr", values[0], i, count) for i in range(count)]
        return [None] * count

    # --- statements ----------------------------------------------------------
    def _statements(self, node) -> None:
        for child in node.named_children:
            self.statement(child)

    def _block(self, node) -> None:
        self.scopes.append({})
        self._statements(node)
        self.scopes.pop()

    def statement(self, node) -> None:
        kind = node.type
        if kind == "comment":
            return
        if kind in ("statement_list", "labeled_statement", "expression_statement"):
            self._statements(node)
        elif kind == "for_clause":  # `for f := a; f != nil; f = next(f) {...}`: the last one runs after the body
            for child in node.named_children:
                self.is_fixed = child == node.child_by_field_name("update")
                self.statement(child)
            self.is_fixed = False
        elif kind == "block":
            self._block(node)
        elif kind in ("var_declaration", "const_declaration"):
            self._value_specs(self._specs(node, kind.replace("declaration", "spec")))
        elif kind == "type_declaration":
            self._type_declaration(node)
        elif kind == "short_var_declaration" or (
            kind in ("range_clause", "receive_statement") and any(child.type == ":=" for child in node.children)
        ):
            self._short_declaration(node)
        elif kind == "type_switch_statement":
            self._type_switch(node)
        elif kind in ("if_statement", "for_statement", "expression_switch_statement", "select_statement",
                      "expression_case", "default_case", "communication_case"):  # fmt: skip
            self._block(node)
        else:
            self.expression(node)
            if kind == "assignment_statement":
                names, values = _named(node.child_by_field_name("left")), node.child_by_field_name("right")
                functions = self._functions_of(names, values)
                self._overwrite(names, values)
                self._bind_functions(functions)

    def _short_declaration(self, node) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        values = self._expressions(right)
        names = _named(left) if left is not None else []
        if node.type == "range_clause":
            how = [("range", values[0], i) for i in range(len(names))] if values else [None] * len(names)
        else:
            how = self._assigned(len(names), values)
        functions = self._functions_of(names, right)
        self._overwrite(names, right, declares=True)
        for name, assigned in zip(names, how):
            text = self._text(name)
            # `a, err := f()` assigns to an `err` of the same block, it does not declare another
            if name.type == "identifier" and text not in self.scopes[-1]:
                self._define(text, assigned)
        self._bind_functions(functions)

    def _type_switch(self, node) -> None:
        self.scopes.append({})
        initializer = node.child_by_field_name("initializer")
        if initializer is not None:
            self.statement(initializer)
        value, alias = self.expression(node.child_by_field_name("value")), node.child_by_field_name("alias")
        name = self._text(alias) if alias is not None else "_"
        for case in _named(node):
            if case.type not in ("type_case", "default_case"):
                continue
            self.scopes.append({})
            types = case.children_by_field_name("type")
            single = types[0] if len(types) == 1 and self._text(types[0]) != "nil" else None
            self._define(name, ("type", self.type(single)) if single is not None else ("expr", value, 0, 1))
            for child in case.named_children:
                if child.type == "statement_list":
                    self._statements(child)
            self.scopes.pop()
        self.scopes.pop()

    # --- expressions ---------------------------------------------------------
    def _expressions(self, node) -> list:
        """The expressions of an expression_list, or the one *node* is."""
        if node is None:
            return []
        return [self.expression(child) for child in (_named(node) if node.type == "expression_list" else [node])]

    def expression(self, node) -> Optional[tuple]:
        kind = node.type
        if kind == "identifier":
            name = self._text(node)
            bound = self._lookup(name)
            if bound is None:
                return self._same(("id", name))
            return bound if bound[0] == "var" else self._same(("type", bound))
        if kind in _LITERALS:
            return self._same(("lit", _LITERALS[kind]))
        if kind == "selector_expression":
            operand = self.expression(node.child_by_field_name("operand"))
            return self._same(("sel", operand, self._text(node.child_by_field_name("field"))))
        if kind == "call_expression":
            return self._call(node)
        if kind == "parenthesized_expression":
            inner = _named(node)
            return self.expression(inner[0]) if inner else None
        if kind == "unary_expression":
            return self._unary(node)
        if kind == "binary_expression":
            return self._binary(node)
        if kind == "index_expression":
            operand, index = node.child_by_field_name("operand"), node.child_by_field_name("index")
            indexes = tuple(self.expression(i) for i in (_named(index) if index.type == "expression_list" else [index]))
            return self._same(("index", self.expression(operand), indexes))
        if kind == "slice_expression":
            operand, *bounds = [self.expression(child) for child in _named(node)]
            return self._same(("slicing", operand))
        if kind == "composite_literal":
            self._children(node.child_by_field_name("body"))
            return self._same(("conv", self.type(node.child_by_field_name("type"))))
        if kind == "type_assertion_expression":
            self.expression(node.child_by_field_name("operand"))
            return self._same(("conv", self.type(node.child_by_field_name("type"))))
        if kind == "func_literal":
            return self._literal(node)
        if kind == "type_conversion_expression":
            return self._conversion(node)
        if kind == "type_instantiation_expression":
            generic, *arguments = _named(node)
            return self._instance(generic, tuple(self.type(argument) for argument in arguments))
        if kind in ("true", "false"):
            return self._same(("conv", _BOOL))
        if kind in _TYPES:
            return self._same(("type", self.type(node)))
        self._children(node)
        return None

    def _children(self, node) -> None:
        for child in node.named_children if node is not None else ():
            self.expression(child)

    def _call(self, node) -> tuple:
        callee = self.expression(node.child_by_field_name("function"))
        types = node.child_by_field_name("type_arguments")  # `New[model.User](db, log)`
        if types is not None:
            callee = self._same(("index", callee, tuple(self._same(("type", t)) for t in self._type_arguments(types))))
        arguments = node.child_by_field_name("arguments")
        values = tuple(self.expression(argument) for argument in _named(arguments)) if arguments is not None else ()
        call = self.calls[(node.start_byte, node.end_byte)] = self._same(("call", callee, values))
        return call

    def _conversion(self, node) -> tuple:
        """`[]byte(x)`, and also `F[int](x)`, which may be the call of a generic function."""
        type_node = node.child_by_field_name("type")
        operand = self.expression(node.child_by_field_name("operand"))
        if type_node.type != "generic_type":
            return self._same(("conv", self.type(type_node)))
        callee = self._instance(
            type_node.child_by_field_name("type"), self._type_arguments(type_node.child_by_field_name("type_arguments"))
        )
        call = self.calls[(node.start_byte, node.end_byte)] = self._same(("call", callee, (operand,)))
        return call

    def _instance(self, generic, arguments: tuple) -> tuple:
        if generic.type == "qualified_type":
            package, name = (self._text(generic.child_by_field_name(field)) for field in ("package", "name"))
            bound = self._lookup(package)  # `r.Load[User](id)` looks like `pkg.Load[User](id)`
            base = ("sel", bound if bound and bound[0] == "var" else self._same(("id", package)), name)
        elif generic.type == "type_identifier":
            bound = self._lookup(self._text(generic))
            base = bound if bound and bound[0] == "var" else ("type", bound) if bound else ("id", self._text(generic))
        else:
            base = self.expression(generic)
        return self._same(("index", self._same(base) if base else None, tuple(self._same(("type", a)) for a in arguments)))

    def _unary(self, node) -> Optional[tuple]:
        operator = node.child_by_field_name("operator")
        operand = self.expression(node.child_by_field_name("operand"))
        sign = operator.type if operator is not None else ""
        if sign == "!":
            return self._same(("conv", _BOOL))
        kind = {"&": "addr", "*": "star", "<-": "recv"}.get(sign)
        return self._same((kind, operand)) if kind else operand

    def _binary(self, node) -> Optional[tuple]:
        # a long `a + b + ...` nests on its left side, deeper than Python recurses
        chain = []
        while node.type == "binary_expression":
            chain.append(node)
            node = node.child_by_field_name("left")
        operands = {self.expression(node): None}
        for link in reversed(chain):
            right = self.expression(link.child_by_field_name("right"))
            operator = link.child_by_field_name("operator").type
            if operator in _COMPARISONS:
                operands = {self._same(("conv", _BOOL)): None}
            elif operator not in ("<<", ">>"):
                operands[right] = None
        operands.pop(None, None)
        return self._same(("bin", tuple(operands))) if len(operands) > 1 else next(iter(operands), None)

    def _literal(self, node) -> tuple:
        around, self.literal = self.literal, len(self.scopes)
        self.scopes.append({})
        signature, parameters, results = self._signature(node)
        self._body(node, parameters, results)
        self.scopes.pop()
        self.literal = around
        return self._same(("conv", signature))


_ESCAPE = re.compile(rb"\\(?:([0-7]{3})|x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|(.))", re.DOTALL)
_ESCAPED = dict(zip(b"abfnrtv", b"\a\b\f\n\r\t\v"))


def _unquoted(literal: str) -> str:
    """The bytes a string literal stands for, as text: "json:\\"a\\"" and `json:"a"` are the same tag."""

    def meant(escape) -> bytes:
        octal, byte, short, long, character = escape.groups()
        if character:
            return bytes([_ESCAPED.get(character[0], character[0])])
        if octal or byte:
            return bytes([(int(octal, 8) if octal else int(byte, 16)) & 0xFF])
        return chr(min(int(short or long, 16), 0x10FFFF)).encode("utf-8", "replace")

    text = literal[1:-1].encode("utf-8", "replace")
    return (text.replace(b"\r", b"") if literal.startswith("`") else _ESCAPE.sub(meant, text)).decode("latin-1")


_NESTED = re.compile(r"(?<!^)\[[^\[\]]*\]|\{[^{}]*\}|\([^()]*\)")


def _names_of_type_parameters(text: str) -> List[str]:
    """`T` and `U` of `[T, U interface{ Less(U) bool }]`."""
    text = text.strip()
    while text != (text := _NESTED.sub("", text)):
        pass
    return re.findall(r"[\[,]\s*(\w+)", text)


# the comments a file starts with, before the package clause or the first C code
_HEADER = re.compile(r"(?:\s|//[^\n]*|/\*.*?\*/)*", re.DOTALL)


def build_constraint(text: str) -> Optional[str]:
    """The expression of the `//go:build` line of a file, or of the `// +build` lines older code has instead."""
    header = re.sub(r"/\*.*?\*/", "", _HEADER.match(text)[0], flags=re.DOTALL)
    if line := re.search(r"^//go:build[ \t]+(.*)$", header, re.MULTILINE):
        return line[1]
    # these need a blank line below; all of them have to hold, a space is "or", a comma is "and"
    header = "\n\n".join(re.split(r"\n[ \t\r]*\n", header)[:-1])
    lines = re.findall(r"^//[ \t]*\+build[ \t]+(.*)$", header, re.MULTILINE)
    either = [" || ".join(f"({term.replace(',', ' && ')})" for term in line.split()) for line in lines]
    return " && ".join(f"({terms})" for terms in either) or None


def go_type_facts(root_node, source: bytes) -> Tuple[Dict[str, Any], Dict[Tuple[int, int], int]]:
    """The type facts of a file, and the number each call has in them by its (start, end) offset.

    Packed: `declared` with `types`, `funcs`, `methods`, `values`, `constants`, `local_constants`, `package_closures`, and `body` with
    what matters inside of functions: `vars`, `tparams`, `params`, `assigned`, `closures`, and `calls` with
    ("call", callee, arguments).
    """
    walker = _Walker(source)
    package = next((node.start_byte for node in root_node.named_children if node.type == "package_clause"), 0)
    build = build_constraint(source[:package].decode("utf-8", "replace"))
    for node in root_node.named_children:
        try:
            walker.declaration(node)
        except RecursionError:
            # a generated expression nested beyond any hand-written one: its calls stay without a type
            walker.scopes.clear()
    parts = ("types", "funcs", "methods", "values", "constants", "local_constants", "package_closures")
    declared = {name: getattr(walker, name) for name in parts}
    body = {name: getattr(walker, name) for name in ("vars", "tparams", "params", "assigned")}
    # without the variables no function literal is bound to and nobody calls or gives to others
    called = {callee[1] for _, callee, _ in walker.calls.values() if callee and callee[0] == "var"}
    called |= {value[1] for bound in walker.closures.values() for value, line in bound if not line and value and value[0] == "var"}
    body["closures"] = {
        index: bound for index, bound in walker.closures.items() if index in called or any(line for _, line in bound)
    }
    body["calls"] = list(walker.calls.values())
    facts = {"build": build, "declared": pack(declared), "body": pack(body)}
    return facts, {span: number for number, span in enumerate(walker.calls)}
