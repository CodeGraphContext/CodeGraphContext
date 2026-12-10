"""Lexical bindings that can shadow an ES import at a call site."""

from .python_import_targets import Found, Unresolved

FUNCTIONS = {
    "function_declaration",
    "generator_function_declaration",
    "function_expression",
    "generator_function",
    "arrow_function",
    "method_definition",
}


def names(pattern):
    if pattern is None:
        return []
    if pattern.type in {"identifier", "shorthand_property_identifier_pattern"}:
        return [pattern.text.decode("utf8")]
    if pattern.type in {"pair_pattern", "object_assignment_pattern", "assignment_pattern"}:
        return names(pattern.child_by_field_name("value") or pattern.child_by_field_name("left"))
    if pattern.type in {"required_parameter", "optional_parameter"}:
        return names(pattern.child_by_field_name("pattern"))
    if pattern.type in {"object_pattern", "array_pattern", "rest_pattern", "formal_parameters"}:
        return [name for child in pattern.named_children for name in names(child)]
    return []


def collect_bindings(path, root):
    """Return (name, scope_start, scope_end, target) rows; imports excluded."""
    bindings = []

    def scope(node, function_only=False):
        while node is not None:
            if (
                node.type == "program"
                or node.type in FUNCTIONS
                or (
                    not function_only
                    and node.type
                    in {"statement_block", "catch_clause", "for_statement", "for_in_statement", "switch_body"}
                )
            ):
                return node
            node = node.parent
        return root

    def add(pattern, owner, declaration=None):
        for name in names(pattern):
            target = Unresolved(name)
            if declaration is not None and declaration.type in FUNCTIONS:
                target_name = name
                parent = declaration.parent
                if parent is not None and parent.type == "variable_declarator":
                    binding = parent.child_by_field_name("name")
                    if binding is not None and binding.type == "identifier":
                        target_name = binding.text.decode("utf8")
                target = Found(path, target_name, "Function", declaration.start_point[0] + 1)
            bindings.append((name, owner.start_byte, owner.end_byte, target))

    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type == "variable_declarator":
            parent = node.parent
            owner = scope(parent, function_only=parent.type == "variable_declaration")
            add(node.child_by_field_name("name"), owner, node.child_by_field_name("value"))
        elif node.type in {"function_declaration", "generator_function_declaration"}:
            add(node.child_by_field_name("name"), scope(node.parent), node)
        elif node.type in {"function_expression", "generator_function"}:
            add(node.child_by_field_name("name"), node, node)
        elif node.type in {"class_declaration", "abstract_class_declaration"}:
            add(node.child_by_field_name("name"), scope(node.parent))
        elif node.type == "catch_clause":
            add(node.child_by_field_name("parameter"), node)
        if node.type in FUNCTIONS:
            add(node.child_by_field_name("parameters") or node.child_by_field_name("parameter"), node)
    return bindings
