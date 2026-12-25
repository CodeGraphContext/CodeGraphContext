# src/codegraphcontext/tools/languages/cpp_type_facts.py
"""What a C++ file declares and what its calls are made on, for `resolution/cpp_types.py`.

Types:
    ("name", ("core", "Engine"), arguments)   a class, an alias or a type parameter, as written
    ("ptr", type)                             a pointer or an array; references are left out
    ("prim", "int")                           a number, bool, void, an enumeration
    None                                      not to be told
Expressions:
    ("var", index)                            a local variable, see `vars`
    ("id", names, arguments)                  a name from outside the function
    ("field", operand, name, is_arrow, ...)   operand.name, operand->name, and with the names before it operand.Base::name
    ("call", callee, arguments)
    ("type", type)                            a value of a type: a cast, `new`, a declared variable
    ("deref", x) ("addr", x) ("index", x)     *x, &x, x[...]
    ("element", x) ("part", x, number)        what a range-based for and a structured binding take
    ("either", x, y)                          c ? x : y
    ("this",) ("lambda",)
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from .packed import pack

_CASTS = frozenset({"static_cast", "dynamic_cast", "reinterpret_cast", "const_cast"})
_CLASSES = frozenset({"class_specifier", "struct_specifier", "union_specifier"})
_BLOCKS = frozenset(
    "compound_statement if_statement while_statement for_statement switch_statement catch_clause do_statement".split()
)
_PARAMETERS = frozenset(
    {"parameter_declaration", "optional_parameter_declaration", "variadic_parameter_declaration"}
)
_EXPRESSIONS = frozenset(
    """identifier qualified_identifier template_function field_expression call_expression new_expression
    cast_expression this parenthesized_expression pointer_expression subscript_expression conditional_expression
    assignment_expression update_expression unary_expression binary_expression lambda_expression
    compound_literal_expression comma_expression number_literal char_literal true false null
    string_literal raw_string_literal concatenated_string""".split()
)
_STRINGS = frozenset({"string_literal", "raw_string_literal", "concatenated_string"})

_SIZED = {
    "int8_t": "signed char", "uint8_t": "unsigned char", "int16_t": "short", "uint16_t": "unsigned short",
    "int32_t": "int", "uint32_t": "unsigned int", "int64_t": "long", "uint64_t": "unsigned long",
    "ssize_t": "long", "size_t": "unsigned long", "ptrdiff_t": "long", "intptr_t": "long", "uintptr_t": "unsigned long",
}  # fmt: skip
_WIDE = {"u8": "char", "u": "char16_t", "U": "char32_t", "L": "wchar_t", None: "char"}
PRIMITIVES = frozenset({*_SIZED, *_WIDE.values()})  # that may be written as names, `std::int32_t`
_PREFIX = re.compile(r"(u8|u|U|L)?R?[\"\']")
_INTEGER = re.compile(r"(?:0x(?P<x>[0-9a-f]+)|0b(?P<b>[01]+)|(?P<o>0[0-7]*)|(?P<d>[0-9]+))(?P<suffix>[ulz]*)")


def primitive(text: str) -> Tuple[str, str]:
    """The one type of `unsigned`, `unsigned int` and `uint32_t`, as on 64-bit Linux."""
    words = _SIZED.get(text, text).split()
    if set(words) <= {"signed", "unsigned", "short", "long", "int"}:
        size = "short" if "short" in words else " ".join(["long"] * words.count("long")) or "int"
        words = ["unsigned", size] if "unsigned" in words else [size]
    return "prim", " ".join(words)


def _type_of_number(text: str) -> Optional[tuple]:
    text = text.lower().replace("'", "")
    if not {".", "p"}.isdisjoint(text) or "e" in text and not text.startswith("0x"):
        return "prim", {"f": "float", "l": "long double"}.get(text[-1], "double")
    found = _INTEGER.fullmatch(text)
    if found is None:
        return None  # `5_km`
    digits, base = next((found[name], base) for name, base in (("x", 16), ("b", 2), ("o", 8), ("d", 10)) if found[name])
    value, is_unsigned, size = int(digits, base), "u" in found["suffix"], found["suffix"].count("l")
    if not size and value >= 2 ** (31 if base == 10 and not is_unsigned else 32) or "z" in found["suffix"]:
        size = 1
    elif not size and value >= 2**31:
        is_unsigned = True
    return primitive(" ".join(["unsigned"] * is_unsigned + ["long"] * size) or "int")


class _Walker:
    def __init__(self, source: bytes):
        self.source = source
        # (names, type parameters, bases, {field: type}, is a specialization `V<int>`)
        self.classes: List[tuple] = []
        # (names, type parameters, result, parameter types, how many are required, line, is defined, linkage, `...`)
        self.functions: List[tuple] = []
        self.aliases: List[tuple] = []  # (names, type parameters, type)
        self.values: List[tuple] = []  # (names, expression) of variables outside of functions
        self.namespaces: List[Tuple[str, ...]] = []
        # (names around, names, is `using namespace n` and not `using n::g`) outside of functions, and those in the blocks
        # around in a function
        self.usings: List[tuple] = []
        self._used: Tuple[tuple, ...] = ()
        self.vars: List[Any] = []
        self.calls: Dict[Tuple[int, int], tuple] = {}
        self.scopes: List[Dict[str, int]] = []
        # the namespaces and classes around, and in the body of `TEST_F(Fixture, name)` the tuple of its arguments
        self.where: Tuple[Any, ...] = ()
        self.linkage = ""  # "C" in `extern "C"`, "anonymous" in a namespace without a name; "static" of a function
        self.tparams: Tuple[str, ...] = ()
        self._in_class = False
        self._hidden: set = set()  # the classes in namespaces without a name
        self._spaces: Dict[str, Tuple[str, ...]] = {}  # `namespace fs = std::filesystem;`
        self._shared: Dict[Any, Any] = {}

    def _same(self, value):
        return self._shared.setdefault(value, value)

    def _text(self, node) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    # --- types ---------------------------------------------------------------

    def _names(self, node) -> Tuple[Tuple[str, ...], tuple]:
        """(the parts of a possibly qualified name, the template arguments of the last one)."""
        kind = node.type
        if kind == "qualified_identifier":
            scope, name = node.child_by_field_name("scope"), node.child_by_field_name("name")
            before = self._names(scope)[0] if scope is not None else ("",)
            if before[0] in self._spaces and node.parent.type != "qualified_identifier":
                before = self._spaces[before[0]] + before[1:]
            unread = [self._text(child) for child in node.children if child.type == "ERROR"]
            if unread and unread[-1].isidentifier():  # `API void Engine::start()` reads as `API (void Engine)::start()`
                before = (unread[-1],)
            names, arguments = self._names(name) if name is not None else ((), ())
            return before + names, arguments
        if kind in ("template_type", "template_function", "template_method"):
            arguments = node.child_by_field_name("arguments")
            types = [
                self.type(child) if child.type == "type_descriptor" else None
                for child in (arguments.named_children if arguments is not None else ())
            ]
            return self._names(node.child_by_field_name("name"))[0], tuple(types)
        if kind == "dependent_type" and node.named_children:
            return self._names(node.named_children[0])
        if kind == "nested_namespace_specifier":
            return tuple(part for child in node.named_children for part in self._names(child)[0]), ()
        return (self._text(node),), ()

    def type(self, node) -> Optional[tuple]:
        if node is None:
            return None
        kind = node.type
        if kind == "type_descriptor":
            found = self.type(node.child_by_field_name("type"))
            abstract = node.child_by_field_name("declarator")
            while abstract is not None:
                if abstract.type in ("abstract_pointer_declarator", "abstract_array_declarator"):
                    found = self._same(("ptr", found))
                elif abstract.type == "abstract_function_declarator":
                    return None
                abstract = abstract.child_by_field_name("declarator")
            return found
        if kind in _CLASSES:
            return self._class(node)
        if kind in ("primitive_type", "sized_type_specifier"):
            return self._same(primitive(" ".join(self._text(node).split())))
        if kind == "enum_specifier":
            name = node.child_by_field_name("name")
            type_ = self._same(("prim", self._text(name) if name is not None else "enum"))
            if node.child_by_field_name("body") is not None:
                self._enumerators(node, name, type_)
            return type_
        if kind in ("type_identifier", "qualified_identifier", "template_type", "dependent_type"):
            names, arguments = self._names(node)
            return self._same(("name", names, arguments))
        return ("auto",) if kind == "placeholder_type_specifier" else None

    def _enumerators(self, node, name, type_: tuple) -> None:
        listed = [e.child_by_field_name("name") for e in node.child_by_field_name("body").named_children]
        names = [self._text(enumerator) for enumerator in listed if enumerator is not None]
        if name is not None:
            self.values.extend((self.where + (self._text(name), enumerator), ("type", type_)) for enumerator in names)
        if not any(child.type in ("class", "struct") for child in node.children):
            for enumerator in names:
                self._define(enumerator, ("type", type_))

    def _class(self, node) -> Optional[tuple]:
        name, body = node.child_by_field_name("name"), node.child_by_field_name("body")
        names, arguments = self._names(name) if name is not None else ((f"<{node.start_byte}>",), ())
        if body is None:
            return ("name", names, arguments)
        bases = []
        for clause in node.named_children:
            if clause.type == "base_class_clause":
                bases = [self.type(b) for b in clause.named_children if b.type != "access_specifier"]
        fields: Dict[str, Any] = {}
        outer, own, in_class = self.where, self.tparams, self._in_class
        self.where, self.tparams, self._in_class = outer + names, (), True
        self.classes.append((self.where, own, tuple(bases), fields, bool(arguments)))
        if self.linkage == "anonymous":
            self._hidden.add(self.where)
        for member in body.named_children:
            self._member(member, fields)
        self.where, self.tparams, self._in_class = outer, own, in_class
        return ("name", names, arguments)

    def _member(self, node, fields: Dict[str, Any]) -> None:
        if node.type.startswith("preproc_"):
            for child in node.named_children:
                self._member(child, fields)
        elif node.type != "field_declaration":
            self.declaration(node)
        else:
            base = self.type(node.child_by_field_name("type"))
            for declarator in node.children_by_field_name("declarator"):
                name, found, function = self._declarator(declarator, base)
                if function is not None:
                    self._function(node, name, found, function, None)
                elif name is not None:
                    fields[self._text(name)] = found
            for value in node.children_by_field_name("default_value"):
                self.visit(value)

    # --- declarations --------------------------------------------------------

    def _declarator(self, node, type_) -> Tuple[Any, Optional[tuple], Any]:
        """(node of the name, its type or the result of the function, the function_declarator if it is one)."""
        while node is not None:
            kind = node.type
            inner = node.child_by_field_name("declarator")
            if kind in ("pointer_declarator", "array_declarator"):
                type_ = self._same(("ptr", type_))
            elif kind == "function_declarator":
                if inner is not None and inner.type == "parenthesized_declarator":
                    return self._declarator(inner, None)[0], None, None  # a pointer to a function
                for child in node.named_children:
                    if child.type == "trailing_return_type" and child.named_children:
                        type_ = self.type(child.named_children[0])
                return inner, type_, node
            elif kind in ("reference_declarator", "parenthesized_declarator", "attributed_declarator"):
                inner = node.named_children[0] if node.named_children else None
            elif kind == "operator_cast":
                return None, type_, None
            elif inner is None:
                return node, type_, None
            node = inner
        return None, type_, None

    def _parameters(self, function) -> Tuple[List[Tuple[Any, Any]], int, bool]:
        """([(name node, type)], how many have no default, whether there may be more)."""
        found, required, more = [], 0, False
        listed = function.child_by_field_name("parameters")
        for child in listed.children if listed is not None else ():
            if child.type == "..." or child.type == "variadic_parameter_declaration":
                more = True
            if child.type not in _PARAMETERS:
                continue
            type_ = self.type(child.child_by_field_name("type"))
            declarator = child.child_by_field_name("declarator")
            if declarator is None and self._text(child) == "void":
                continue
            name, type_, _ = self._declarator(declarator, type_) if declarator is not None else (None, type_, None)
            if name is not None and name.type.startswith("abstract_"):
                name, type_ = None, ("ptr", type_) if "pointer" in declarator.type else type_
            found.append((name, type_))
            required += child.type == "parameter_declaration"
        return found, required, more

    def _function(self, node, name, result, function, body) -> None:
        if name is None:
            return
        given = None  # to a macro that stands for the head of the function
        if name.type == "function_declarator":  # `BENCHMARK_F(Fixture, name)(State& state) {...}`
            given = self._parameters(name)[0]
            name = name.child_by_field_name("declarator") or name
        names, _ = self._names(name)
        parameters, required, more = self._parameters(function)
        types = tuple(type_ for _, type_ in parameters)
        is_static = any(c.type == "storage_class_specifier" and self._text(c) == "static" for c in node.children)
        where = self.where + names
        linkage = "static" if is_static else self.linkage
        if self._in_class or len(names) > 1:
            linkage = "anonymous" if linkage == "anonymous" or where[:-1] in self._hidden else ""
        line = name.start_point[0] + 1
        entry = (where, self.tparams, result, types, required, line, body is not None, linkage, more)
        self.functions.append(self._same(entry))
        if body is None:
            return
        outer = self.where, self.scopes, self.tparams, self._spaces, self._used
        self.where, self.scopes, self.tparams = where[:-1], [{}], ()
        if given is None and name.type == "identifier" and self.where[-1:] != names:
            # `TEST_F(Fixture, name) {...}`, not a constructor, or `void METHOD(Class, name) {...}`
            is_unnamed = bool(parameters) and all(parameter is None for parameter, _ in parameters)
            if node.child_by_field_name("type") is None or is_unnamed and names[0].isupper():
                given = parameters
        if given is not None:
            # the body may be one of a method of a class the macro is given; TEST(suite, name) is given none
            types = [type_ for _, type_ in given if names != ("TEST",)]
            self.where += (tuple(type_[1][-1] for type_ in types if type_ and type_[0] == "name"),)
        for parameter, type_ in parameters:
            if parameter is not None:
                self._define(self._text(parameter), ("type", type_))
        for child in node.named_children:
            if child.type == "field_initializer_list":
                self.visit(child)
        self.visit(body)
        self.where, self.scopes, self.tparams, self._spaces, self._used = outer

    def _define(self, name: str, value) -> None:
        if self.scopes:
            self.scopes[-1][name] = len(self.vars)
            self.vars.append(self._same(value) if value else value)
        else:
            self.values.append((self.where + (name,), value))

    def declaration(self, node) -> None:
        kind = node.type
        if kind == "namespace_definition":
            name, outer = node.child_by_field_name("name"), (self.where, self.linkage, self._spaces)
            if name is None:
                self.linkage = "anonymous"
            else:
                for part in self._names(name)[0]:
                    self.where += (part,)
                    self.namespaces.append(self.where)
                if any(child.type == "inline" for child in node.children):
                    self.usings.append((outer[0], ("", *self.where), True))
            self._declarations(node.child_by_field_name("body"))
            self.where, self.linkage, self._spaces = outer
        elif kind == "using_declaration":
            names = self._names(node.named_children[-1])[0] if node.named_children else ()
            if len(names) == 1:
                names = self._spaces.get(names[0], names)
            used = self.where, names, any(child.type == "namespace" for child in node.children)
            if names and self.scopes:
                self._used += (used,)
            elif names:
                self.usings.append(used)
        elif kind == "namespace_alias_definition":
            names = self._names(node.named_children[-1])[0]
            alias = self._text(node.child_by_field_name("name"))
            self._spaces = {**self._spaces, alias: self._spaces.get(names[0], names[:1]) + names[1:]}
        elif kind == "template_declaration":
            outer, listed = self.tparams, node.child_by_field_name("parameters")
            names = []
            for parameter in listed.named_children if listed is not None else ():
                inner = parameter.child_by_field_name("name") or next(
                    (c for c in parameter.named_children if c.type == "type_identifier"), None
                )
                names.append(self._text(inner) if inner is not None else "")
            self.tparams = tuple(names)
            for child in node.named_children:
                if child != listed:
                    self.declaration(child)
            self.tparams = outer
        elif kind == "function_definition":
            type_ = self.type(node.child_by_field_name("type"))
            name, result, function = self._declarator(node.child_by_field_name("declarator"), type_)
            if function is not None:
                self._function(node, name, result, function, node.child_by_field_name("body"))
        elif kind in ("declaration", "for_range_loop"):
            self._variables(node)
        elif kind == "alias_declaration":
            name = self._text(node.child_by_field_name("name"))
            self.aliases.append((self.where + (name,), self.tparams, self.type(node.child_by_field_name("type"))))
        elif kind == "type_definition":
            base = self.type(node.child_by_field_name("type"))
            for declarator in node.children_by_field_name("declarator"):
                name, type_, function = self._declarator(declarator, base)
                if name is not None and function is None:
                    self.aliases.append((self.where + (self._text(name),), (), type_))
        elif kind in _CLASSES or kind == "enum_specifier":
            self.type(node)
        elif kind == "linkage_specification":
            outer, self.linkage = self.linkage, "C"
            self._declarations(node.child_by_field_name("body"))
            self.linkage = outer
        elif kind.startswith("preproc_") or kind == "declaration_list":
            self._declarations(node)

    def _declarations(self, node) -> None:
        if node is None:
            return
        if node.type in ("declaration", "function_definition"):
            self.declaration(node)
            return
        for child in node.named_children:
            self.declaration(child)

    def _variables(self, node) -> None:
        base = self.type(node.child_by_field_name("type"))
        for declarator in node.children_by_field_name("declarator"):
            value = declarator.child_by_field_name("value") if declarator.type == "init_declarator" else None
            assigned = None
            if value is not None and value.type in _EXPRESSIONS:
                assigned = self.expression(value)
            elif value is not None:
                self.visit(value)
            name, type_, function = self._declarator(declarator, base)
            if function is not None and not (self.scopes and value is None and self._is_constructed(function)):
                self._function(node, name, type_, function, None)
            elif name is not None:
                if name.type == "structured_binding_declarator":
                    for number, part in enumerate(name.named_children):
                        self._define(self._text(part), ("part", assigned, number))
                elif type_ in (("auto",), ("ptr", ("auto",))):
                    self._define(self._text(name), assigned)
                else:
                    self._define(self._text(name), ("type", type_))

    def _is_constructed(self, function) -> bool:
        """`Engine engine(size);` in a function body, which reads as the declaration of a function."""
        listed = function.child_by_field_name("parameters")
        types = [child.child_by_field_name("type") for child in listed.named_children] if listed is not None else []
        return bool(types) and all(t is not None and self._local(self._text(t)) is not None for t in types)

    # --- statements ----------------------------------------------------------

    def _local(self, name: str) -> Optional[int]:
        return next((scope[name] for scope in reversed(self.scopes) if name in scope), None)

    def visit(self, node) -> None:
        kind = node.type
        if kind in _EXPRESSIONS:
            self.expression(node)
        elif kind in _BLOCKS:
            self.scopes.append({})
            used = self._used
            for child in node.named_children:
                self.visit(child)
            self._used = used
            self.scopes.pop()
        elif kind == "for_range_loop":
            self.scopes.append({})
            iterated = node.child_by_field_name("right")
            element = ("element", self.expression(iterated) if iterated is not None else None)
            base = self.type(node.child_by_field_name("type"))
            name, type_, _ = self._declarator(node.child_by_field_name("declarator"), base)
            if name is not None and name.type == "structured_binding_declarator":
                for number, part in enumerate(name.named_children):
                    self._define(self._text(part), ("part", element, number))
            elif name is not None:
                is_auto = type_ in (("auto",), ("ptr", ("auto",)))
                self._define(self._text(name), element if is_auto else ("type", type_))
            self.visit(node.child_by_field_name("body"))
            self.scopes.pop()
        elif kind in _PARAMETERS:
            name, type_, _ = self._declarator(
                node.child_by_field_name("declarator"), self.type(node.child_by_field_name("type"))
            )
            if name is not None:
                self._define(self._text(name), ("type", type_))
        elif kind in ("declaration", "alias_declaration", "namespace_alias_definition", "using_declaration", "type_definition",
                      "enum_specifier", *_CLASSES):  # fmt: skip
            self.declaration(node)
        else:
            for child in node.named_children:
                self.visit(child)

    # --- expressions ---------------------------------------------------------

    def expression(self, node) -> Optional[tuple]:
        found = self._expression(node)
        return self._same(found) if found else None

    def _expression(self, node) -> Optional[tuple]:
        kind = node.type
        if kind == "identifier":
            name = self._text(node)
            index = self._local(name)
            return ("id", (name,), ()) if index is None else ("var", index)
        if kind in ("qualified_identifier", "template_function"):
            return ("id", *self._names(node))
        if kind == "field_expression":
            return self._field(node)
        if kind == "call_expression":
            return self._call(node)
        if kind == "new_expression":
            type_ = self.type(node.child_by_field_name("type"))
            values = self._arguments(node.child_by_field_name("arguments"))
            if self.source[node.end_byte : node.end_byte + 8].lstrip().startswith(b"*"):
                type_ = ("ptr", type_)  # `new A*[3]`, which the grammar does not read to the end
            if type_ and type_[0] == "name":
                self.calls[(node.start_byte, node.end_byte)] = (("new", type_, values), self.where, self._used, len(self.usings))
            return ("type", ("ptr", type_))
        if kind in ("cast_expression", "compound_literal_expression"):
            value = node.child_by_field_name("value")
            if value is not None:
                self.visit(value)
            return ("type", self.type(node.child_by_field_name("type")))
        if kind == "this":
            return ("this",)
        if kind == "lambda_expression":
            self._lambda(node)
            return ("lambda",)
        if kind == "number_literal":
            return ("type", _type_of_number(self._text(node)))
        if kind in ("true", "false"):
            return ("type", ("prim", "bool"))
        if kind == "null" and self._text(node) == "nullptr":  # `NULL` is a number for some compilers
            return ("type", ("ptr", ("prim", "nullptr")))
        if kind == "char_literal" or kind in _STRINGS:
            prefix = _PREFIX.match(self._text(node))
            type_ = ("prim", _WIDE[prefix[1] if prefix else None])
            return ("type", type_ if kind == "char_literal" else ("ptr", type_))
        children = [child for child in node.named_children if child.type != "comment"]
        values = [self.expression(c) if c.type in _EXPRESSIONS else self.visit(c) for c in children]
        if not values:
            return None
        if kind == "pointer_expression":
            return ("addr" if self._text(node).startswith("&") else "deref", values[0])
        if kind == "subscript_expression":
            return ("index", values[0])
        if kind == "conditional_expression":
            return ("either", values[-2], values[-1]) if len(values) == 3 else None
        if kind in ("parenthesized_expression", "comma_expression"):
            return values[-1]
        if kind in ("assignment_expression", "update_expression"):
            return values[0]
        return None

    def _field(self, node) -> Optional[tuple]:
        operand, field = node.child_by_field_name("argument"), node.child_by_field_name("field")
        value = self.expression(operand) if operand is not None and operand.type in _EXPRESSIONS else None
        if field is None:
            return None
        operator = node.child_by_field_name("operator")
        names, arguments = self._names(field)
        is_arrow = operator is not None and self._text(operator) == "->"
        return ("field", value, names[-1], is_arrow, arguments, names[:-1])

    def _arguments(self, node) -> tuple:
        children = [child for child in node.named_children if child.type != "comment"] if node is not None else ()
        return tuple(self.expression(c) if c.type in _EXPRESSIONS else self.visit(c) for c in children)

    def _call(self, node) -> Optional[tuple]:
        function, arguments = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        if function is None:
            return None
        if function.type == "template_function":
            name = self._text(function.child_by_field_name("name"))
            if name in _CASTS:
                self._arguments(arguments)
                types = self._names(function)[1]
                return ("type", types[0] if types else None)
        callee = self.expression(function) if function.type in _EXPRESSIONS else None
        values = self._arguments(arguments)
        if function.type == "primitive_type":
            return ("type", primitive(self._text(function)))
        call = self._same(("call", callee, values))
        self.calls[(node.start_byte, node.end_byte)] = (call, self.where, self._used, len(self.usings))
        return call

    def _lambda(self, node) -> None:
        self.scopes.append({})
        for child in node.named_children:
            if child.type == "abstract_function_declarator":
                for name, type_ in self._parameters(child)[0]:
                    if name is not None:
                        self._define(self._text(name), None if type_ == ("auto",) else ("type", type_))
            else:
                self.visit(child)
        self.scopes.pop()


def cpp_type_facts(root_node, source: bytes) -> Tuple[Dict[str, Any], Dict[Tuple[int, int], int]]:
    """The type facts of a file, and the number each call has in them by its (start, end) offset.

    Packed: `declared` with `classes`, `functions`, `aliases`, `values`, `namespaces`, `usings`, and `body` with the
    local variables, `vars`, and `calls` with (expression, enclosing names, usings in the blocks around, number of those of the
    file above). `is_partial` tells that the parser could not read some of the file: a macro may hide a declaration from it.
    """
    walker = _Walker(source)
    for node in root_node.named_children:
        try:
            walker.declaration(node)
        except RecursionError:
            # a generated expression nested beyond any hand-written one
            walker.where, walker.scopes, walker.tparams = (), [], ()
    declared = {name: getattr(walker, name) for name in ("classes", "functions", "aliases", "values")}
    declared.update({name: list(dict.fromkeys(getattr(walker, name))) for name in ("namespaces", "usings")})
    body = {"vars": walker.vars, "calls": list(walker.calls.values())}
    facts = {"declared": pack(declared), "body": pack(body), "is_partial": root_node.has_error}
    return facts, {span: number for number, span in enumerate(walker.calls)}
