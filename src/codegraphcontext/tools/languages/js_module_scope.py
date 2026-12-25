"""Names a JavaScript or TypeScript file binds at module scope.

The resolver uses this to tell a call to a runtime global (``new Promise``,
``setTimeout``, ``parseInt``) from a call to the file's own definition of that
name: only an import or a declaration at the top level of the file binds the
name for the whole file. A function or class declared inside another function,
an IIFE or a block is not visible to code outside it, so it is not listed;
``nested_function_scopes`` tells which lines see such a function, and
``rebound_import_scopes`` where an imported name means something else, and ``Declarations`` what a name in the
syntax tree is declared with.
"""

import re

_FUNCTION_NAME = re.compile(rb"\b(?:function\s*\*?|const|let|var)\s*([\w$]+)")
_FUNCTION_VALUES = frozenset({"arrow_function", "function_expression", "function", "generator_function"})

_AROUND_VALUE = frozenset(
    {"await_expression", "parenthesized_expression", "as_expression", "satisfies_expression", "non_null_expression"}
)
_LOADS = re.compile(r"import|require|\w+\.(?:importActual|requireActual)")  # the last two of vitest and jest

_NEAR = 500  # bytes of one line that are searched: a minified file is a line of its own

_PATTERNS = frozenset({"object_pattern", "array_pattern", "rest_pattern"})
_NAMES = frozenset({"identifier", "type_identifier", "shorthand_property_identifier_pattern"})
_BLOCKS = frozenset({"statement_block", "switch_body", "class_static_block"})
_FUNCTIONS = _FUNCTION_VALUES | {
    "function_declaration", "generator_function_declaration", "method_definition", "class_static_block",
}
_SCOPES = _BLOCKS | _FUNCTIONS | {"program", "catch_clause", "for_in_statement", "for_statement", "class"}

_DECLARATIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "class_declaration",
        "abstract_class_declaration",
        "lexical_declaration",
        "variable_declaration",
        "enum_declaration",
        "internal_module",
        "module",
        "import_alias",
    }
)


def _text(node):
    return node.text.decode("utf-8", errors="ignore") if node is not None and node.text else None


def _pattern_names(node, out):
    """Identifiers a binding pattern introduces (``a``, ``{ a, b: c }``, ``[a, ...b]``)."""
    if node is None:
        return
    if node.type in ("identifier", "shorthand_property_identifier_pattern"):
        out.append(_text(node))
        return
    if node.type == "pair_pattern":
        _pattern_names(node.child_by_field_name("value"), out)
        return
    if node.type in ("assignment_pattern", "object_assignment_pattern"):  # `a = 1`, `{ a = 1 }`
        _pattern_names(node.child_by_field_name("left"), out)
        return
    for child in node.named_children:
        if child.type not in ("comment", "type_annotation"):
            _pattern_names(child, out)


def _declaration_names(node, out):
    if node is None:
        return
    if node.type == "export_statement":
        _declaration_names(node.child_by_field_name("declaration"), out)
        # `export default function name() {}` / `export default class Name {}`
        value = node.child_by_field_name("value")
        if value is not None and value.type in ("function_expression", "function", "class"):
            out.append(_text(value.child_by_field_name("name")))
        return
    if node.type == "ambient_declaration":  # `declare const x`, `declare function f()`
        for child in node.named_children:
            _declaration_names(child, out)
        return
    if node.type == "import_statement":
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for part in clause.named_children:
                if part.type == "identifier":  # default import
                    out.append(_text(part))
                elif part.type == "namespace_import":  # * as ns
                    out.extend(_text(c) for c in part.named_children if c.type == "identifier")
                elif part.type == "named_imports":
                    for spec in part.named_children:
                        if spec.type != "import_specifier":
                            continue
                        alias = spec.child_by_field_name("alias")
                        out.append(_text(alias or spec.child_by_field_name("name")))
        return
    if node.type not in _DECLARATIONS:
        return
    if node.type in ("lexical_declaration", "variable_declaration"):
        for declarator in node.named_children:
            if declarator.type == "variable_declarator":
                _pattern_names(declarator.child_by_field_name("name"), out)
        return
    out.append(_text(node.child_by_field_name("name")))


def declared_names(declaration):
    """Names a declaration introduces, the one after ``export`` included."""
    if declaration.type in ("expression_statement", "ambient_declaration"):  # `export namespace N {}`, `export declare …`
        declaration = declaration.named_children[0]
    out = [_text(declaration.child_by_field_name("name"))] if declaration.type == "function_signature" else []
    _declaration_names(declaration, out)
    return {name for name in out if name}


def module_scope_names(root_node):
    """Sorted names bound by the top-level statements of a parsed file."""
    out = []
    for statement in root_node.named_children:
        _declaration_names(statement, out)
    return sorted({name for name in out if name})


def nested_function_scopes(root_node):
    """[(name, first line, last line)] of the functions bound below the top level, with the lines that see them."""
    found = []
    for match in _FUNCTION_NAME.finditer(root_node.text or b""):
        start, end = (root_node.start_byte + offset for offset in match.span(1))
        name = root_node.descendant_for_byte_range(start, end)
        node = name.parent if name is not None and name.type == "identifier" else None
        if node is None or node.child_by_field_name("name") != name:
            continue
        if node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            if value is None or value.type not in _FUNCTION_VALUES:
                continue
        elif node.type not in ("function_declaration", "generator_function_declaration"):
            continue
        scope = _enclosing(node, _BLOCKS)
        if scope is not None:
            found.append((_text(name), scope.start_point[0] + 1, scope.end_point[0] + 1))
    return found


def rebound_import_scopes(root_node, others=()):
    """[(name, first line, last line, bound to)] where a parameter, a variable or a declaration hides an imported
    *name* or one of *others*, constants of this file. It is bound to (module, name there) by
    `const { name } = await import("module")` or `require`, else to None."""
    imported = list(others)
    for statement in root_node.named_children:
        if statement.type == "import_statement":
            _declaration_names(statement, imported)
    if not imported:
        return []
    names = b"|".join(re.escape(name.encode()) for name in sorted(set(filter(None, imported))))
    found = set()
    # a name that is called, or whose member is taken, is not declared there
    pattern = rb"\b(?:function\b\s*\*?|class\b)\s*(" + names + rb")(?![\w$])"
    pattern += rb"|(?<![\w$])(?<![^.]\.)(" + names + rb")(?![\w$(.<])"
    text = root_node.text or b""
    for match in re.finditer(pattern, text):
        start, end = (root_node.start_byte + offset for offset in match.span(match.lastindex))
        name = root_node.descendant_for_byte_range(start, end)
        if name is not None and name.type in _NAMES:
            scope = _scope_of_binding(name)
            lines = _lines_that_hide(name, scope, text, root_node.start_byte) if scope is not None else None
            if lines:
                found.add((_text(name), *lines, _dynamic_import_of(name)))
    return sorted(found, key=lambda entry: (entry[:3], entry[3] or ()))


def _lines_that_hide(name, scope, text, offset):
    """(first, last) line of *scope*, without the ones where *name* is also called outside of it, as in
    `f(c, async (f) => {`: calls are known by their line, so nothing tells the two apart. None if no line is left."""
    start, end = scope.start_byte - offset, scope.end_byte - offset
    called = re.compile(rb"(?<![\w$.])" + re.escape(name.text) + rb"(?:\s*\??\.\s*[\w$]+)*\s*(?:<[^()]*>\s*)?\(")
    before = called.search(text[max(start - _NEAR, 0) : start].rpartition(b"\n")[2])
    after = called.search(text[end : end + _NEAR].partition(b"\n")[0])
    first, last = scope.start_point[0] + 1, scope.end_point[0] + 1
    if first == last:
        return None if before or after else (first, last)
    first, last = first + bool(before), last - bool(after)
    return (first, last) if first <= last else None


def _dynamic_import_of(name):
    """(module, name there) of an identifier that `const { name } = await import("module")` binds, or one like it."""
    pattern, original = name.parent, _text(name)
    if pattern.type == "variable_declarator":  # `const name = (await import("module")).original`
        value = inner_expression(pattern.child_by_field_name("value"))
        if value is None or value.type != "member_expression" or pattern.child_by_field_name("name") != name:
            return None
        original, value = _text(value.child_by_field_name("property")), value.child_by_field_name("object")
    else:
        if pattern.type == "object_assignment_pattern":  # `{ name = other }`
            pattern = pattern.parent
        if pattern.type == "pair_pattern":  # `{ original: name }`
            original, pattern = _text(pattern.child_by_field_name("key")), pattern.parent
        declarator = pattern.parent if pattern.type == "object_pattern" else None
        if declarator is None or declarator.type != "variable_declarator":
            return None
        value = declarator.child_by_field_name("value")
    call = inner_expression(value)
    if call is None or call.type != "call_expression":
        return None
    # `await f<T>(x)` is parsed as `(await f)<T>(x)`
    if not _LOADS.fullmatch(_text(inner_expression(call.child_by_field_name("function"))) or ""):
        return None
    arguments = [node for node in call.child_by_field_name("arguments").named_children if node.type != "comment"]
    if not arguments or arguments[0].type not in ("string", "template_string"):
        return None
    return _text(arguments[0])[1:-1], original


def inner_expression(node):
    """The expression that `(await value) as Type` and the like are about."""
    while node is not None and node.type in _AROUND_VALUE:
        node = node.named_children[0] if node.named_children else None
    return node


class Declarations:
    """What the names in the syntax trees of a file are declared with: a `variable_declarator`, the declaration of a
    function, a class or an enum, or whatever binds a parameter, the variable of a loop or a caught error."""

    def __init__(self, roots):
        self._roots = roots
        self._scopes = {}

    def of(self, identifier):
        """The declaration that an identifier means where it stands, None if the file has none but maybe an import."""
        name, scope = _text(identifier), identifier.parent
        while scope is not None:
            if name in (names := self._names(scope)):
                return names[name]
            scope = scope.parent
        return None

    def at_top(self, name):
        """The declaration of *name* at the top level."""
        return self._names(self._roots[0]).get(name) if self._roots else None

    def _names(self, scope):
        if scope.type not in _SCOPES:
            return {}
        key = scope.type, scope.start_point, scope.end_point  # the bytes are not those of the file in a component
        if scope.type == "program":
            key = "program"
        if key not in self._scopes:
            names = self._scopes[key] = {}
            for statement in (s for root in (self._roots if key == "program" else (scope,)) for s in root.named_children):
                if statement.type == "export_statement":
                    statement = statement.child_by_field_name("declaration") or statement
                if statement.type in ("lexical_declaration", "variable_declaration"):
                    for declarator in statement.named_children:
                        self._add(names, declarator.child_by_field_name("name"), declarator)
                elif statement.type in _DECLARATIONS:
                    self._add(names, statement.child_by_field_name("name"), statement)
            for field in ("parameters", "parameter"):
                self._add(names, scope.child_by_field_name(field), scope)
            if scope.type == "for_in_statement" and scope.child_by_field_name("kind"):
                self._add(names, scope.child_by_field_name("left"), scope)
            if scope.type in ("function_expression", "class"):
                self._add(names, scope.child_by_field_name("name"), scope)
        return self._scopes[key]

    @staticmethod
    def _add(names, pattern, declaration):
        found = [_text(pattern)] if pattern is not None and pattern.type == "type_identifier" else []
        _pattern_names(pattern, found)
        for name in found:
            names.setdefault(name, declaration)


def _enclosing(node, types):
    node = node.parent
    while node is not None and node.type not in types:
        node = node.parent
    return node


def _scope_of_binding(name):
    """The node in which the identifier *name* declares something, None where it does not or for the whole file."""
    node, parent = name, name.parent
    while parent is not None:
        if parent.type in ("assignment_pattern", "object_assignment_pattern"):
            if parent.child_by_field_name("left") != node:
                return None  # a default value
        elif parent.type == "pair_pattern":
            if parent.child_by_field_name("value") != node:
                return None
        elif parent.type not in _PATTERNS:
            break
        node, parent = parent, parent.parent
    if parent is None:
        return None
    if parent.type in ("required_parameter", "optional_parameter"):
        if parent.child_by_field_name("pattern") != node:
            return None
        node, parent = parent, parent.parent
    if parent.type == "formal_parameters":
        return parent.parent
    if parent.type == "arrow_function":
        return parent if parent.child_by_field_name("parameter") == node else None
    if parent.type == "catch_clause":
        return parent if parent.child_by_field_name("parameter") == node else None
    if parent.type == "for_in_statement":  # `for (const x of xs)`, but not `for (x of xs)`
        return parent if parent.child_by_field_name("left") == node and parent.child_by_field_name("kind") else None
    if parent.child_by_field_name("name") != node:
        return None
    if parent.type in ("function_expression", "function", "generator_function", "class"):
        return parent
    if parent.type == "variable_declarator":
        if parent.parent.type == "variable_declaration":  # `var` is bound in the whole function
            return _enclosing(parent, _FUNCTIONS)
        return _enclosing(parent, _BLOCKS | {"for_statement"})
    return _enclosing(parent, _BLOCKS) if parent.type in _DECLARATIONS else None
