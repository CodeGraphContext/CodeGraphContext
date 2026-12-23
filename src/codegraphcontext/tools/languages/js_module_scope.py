"""Names a JavaScript or TypeScript file binds at module scope.

The resolver uses this to tell a call to a runtime global (``new Promise``,
``setTimeout``, ``parseInt``) from a call to the file's own definition of that
name: only an import or a declaration at the top level of the file binds the
name for the whole file. A function or class declared inside another function,
an IIFE or a block is not visible to code outside it, so it is not listed.
"""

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


def module_scope_names(root_node):
    """Sorted names bound by the top-level statements of a parsed file."""
    out = []
    for statement in root_node.named_children:
        _declaration_names(statement, out)
    return sorted({name for name in out if name})
