"""Serializable Java expression and lexical-binding facts for local resolution.

These facts supplement the public parser records. They retain AST structure so
``this.repo.load()`` and ``repo.load().name()`` never become a bare name search.
"""
import re

TYPES = {"class_declaration", "interface_declaration", "enum_declaration",
         "record_declaration", "annotation_type_declaration"}
FUNCTIONS = {"method_declaration", "constructor_declaration"}


def text(node):
    return node.text.decode("utf-8") if node is not None else ""


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def ancestor(node, kinds):
    current = node.parent
    while current is not None:
        if current.type in kinds:
            return current
        current = current.parent
    return None


def owner(node, package):
    names = []
    current = node if node.type in TYPES else node.parent
    while current is not None:
        if current.type in TYPES:
            names.insert(0, text(current.child_by_field_name("name")))
        current = current.parent
    return ".".join(([package] if package else []) + names)


def bounds(node):
    result = {}
    parameters = node.child_by_field_name("type_parameters")
    if parameters is not None:
        for param in parameters.named_children:
            match = re.match(r"(\w+)(?:\s+extends\s+([^&]+))?", text(param))
            if match:
                result[match[1]] = (match[2] or "java.lang.Object").strip()
    return result


def parameter_type(param):
    node = param.child_by_field_name("type") or next(
        (c for c in param.named_children if c.type in {"type_identifier", "integral_type", "floating_point_type",
                                                      "generic_type", "scoped_type_identifier", "array_type", "boolean_type"}), None)
    return text(node) + ("[]" if param.type == "spread_parameter" else "")


def expression(node, depth=0):
    if node is None or depth > 40:
        return {"kind": "unknown"}
    kind = node.type
    if kind in {"identifier", "type_identifier", "this", "super"}:
        return {"kind": "name", "name": text(node)}
    if kind in {"parenthesized_expression", "expression_statement"}:
        return expression(node.named_children[0], depth + 1) if node.named_children else {"kind": "unknown"}
    if kind == "field_access":
        return dict(kind="field", receiver=expression(node.child_by_field_name("object"), depth+1),
                    name=text(node.child_by_field_name("field")))
    if kind == "method_invocation":
        arguments = node.child_by_field_name("arguments")
        return dict(kind="call", receiver=expression(node.child_by_field_name("object"), depth+1),
                    name=text(node.child_by_field_name("name")),
                    args=[expression(c, depth+1) for c in arguments.named_children] if arguments else [])
    if kind == "object_creation_expression":
        return dict(kind="new", type=text(node.child_by_field_name("type")))
    if kind == "cast_expression":
        return dict(kind="typed", type=text(node.child_by_field_name("type")))
    if kind == "class_literal" and node.named_children:
        return dict(kind="class_literal", type=text(node.named_children[0]))
    if kind in {"decimal_integer_literal", "hex_integer_literal", "octal_integer_literal", "binary_integer_literal"}:
        return dict(kind="typed", type="long" if text(node).lower().endswith("l") else "int")
    if kind in {"decimal_floating_point_literal", "hex_floating_point_literal"}:
        return dict(kind="typed", type="float" if text(node).lower().endswith("f") else "double")
    if kind in {"string_literal", "multiline_string_literal"}:
        return dict(kind="typed", type="java.lang.String")
    if kind == "character_literal":
        return dict(kind="typed", type="char")
    if kind in {"true", "false"}:
        return dict(kind="typed", type="boolean")
    if kind == "null_literal":
        return dict(kind="typed", type="<null>")
    if kind == "array_access":
        return dict(kind="element", value=expression(node.child_by_field_name("array"), depth+1))
    if kind == "unary_expression" and node.named_children:
        return expression(node.named_children[-1], depth+1)
    return dict(kind="unknown")


def enrich(tree, data):
    """Attach scope/receiver/return facts without changing public identities."""
    package = data.get("package_name") or ""
    nodes = list(walk(tree.root_node))
    functions = {f["java_offset"]: f for f in data["functions"]}
    types = {c["java_offset"]: c for key in ("classes", "interfaces", "enums") for c in data[key]}
    for key in ("functions", "classes", "interfaces", "enums", "variables"):
        occurrences = {}
        for item in data[key]:
            identity = (item["name"], item["line_number"])
            item["java_occurrence_index"] = occurrences.get(identity, 0)
            occurrences[identity] = item["java_occurrence_index"] + 1
    bindings = []
    variables = {v["java_offset"]: v for v in data["variables"]}

    def bind(name, typ, scope, visible, node, initial=None, field=False):
        if name and scope is not None:
            bindings.append(dict(name=name, type=typ, start=scope.start_byte, end=scope.end_byte,
                                 visible=visible, value=initial, field=field, owner=owner(node, package)))

    for node in nodes:
        if node.type in TYPES:
            record = types.get(node.start_byte)
            if record is not None:
                if package:
                    record["qualified_name"] = owner(node, package)
                record["java_type_parameters"] = bounds(node)
        elif node.type in FUNCTIONS:
            record = functions.get(node.start_byte)
            if record is not None:
                record["java_owner"] = owner(node, package)
                record["return_type"] = text(node.child_by_field_name("type")) or record["java_owner"]
                parameters = node.child_by_field_name("parameters")
                record["java_parameter_types"] = []
                for param in parameters.named_children if parameters else []:
                    if param.type == "spread_parameter":
                        record["java_varargs"] = True
                    record["java_parameter_types"].append(parameter_type(param))
                record["java_type_parameters"] = bounds(node)
                if package:
                    record["qualified_name"] = record["java_owner"] + "." + record["name"]
        if node.type == "variable_declarator" and node.parent.type in {"field_declaration", "local_variable_declaration"}:
            field = node.parent.type == "field_declaration"
            scope = ancestor(node, TYPES if field else {"block", "switch_block", "for_statement", "lambda_expression"})
            bind(text(node.child_by_field_name("name")), text(node.parent.child_by_field_name("type")),
                 scope, scope.start_byte if field and scope else node.end_byte, node,
                 expression(node.child_by_field_name("value")), field)
            if field and scope is not None:
                name_node = node.child_by_field_name("name")
                record = variables.get(name_node.start_byte)
                if record is not None:
                    record["java_field_owner_line"] = scope.start_point.row+1
                    record["java_field_owner_occurrence"] = types[scope.start_byte]["java_occurrence_index"]
        elif node.type in {"formal_parameter", "spread_parameter"}:
            scope = ancestor(node, FUNCTIONS | {"lambda_expression"})
            name = node.child_by_field_name("name")
            if name is None and node.type == "spread_parameter":
                declaration = next((c for c in node.named_children if c.type == "variable_declarator"), None)
                name = declaration.child_by_field_name("name") if declaration else None
            bind(text(name), parameter_type(node),
                 scope, scope.start_byte if scope else 0, node)
        elif node.type == "enhanced_for_statement":
            bind(text(node.child_by_field_name("name")), text(node.child_by_field_name("type")),
                 node.child_by_field_name("body"), node.start_byte, node,
                 dict(kind="element", value=expression(node.child_by_field_name("value"))))
        elif node.type == "lambda_expression":
            parameters = node.child_by_field_name("parameters")
            invocation = ancestor(node, {"method_invocation"})
            receiver = invocation.child_by_field_name("object") if invocation else None
            if parameters is not None:
                names = [parameters] if parameters.type == "identifier" else parameters.named_children
                for name in names:
                    if name.type == "identifier":
                        bind(text(name), "", node, node.start_byte, node,
                             dict(kind="element", value=expression(receiver)))
    data["java_bindings"] = bindings
    calls = {(c["line_number"], c["name"], c.get("full_name")): [] for c in data["function_calls"]}
    for c in data["function_calls"]:
        calls[(c["line_number"], c["name"], c.get("full_name"))].append(c)
    for node in nodes:
        if node.type not in {"method_invocation", "object_creation_expression"}:
            continue
        name = text(node.child_by_field_name("name") if node.type == "method_invocation" else node.child_by_field_name("type"))
        obj = node.child_by_field_name("object")
        full = text(obj) + "." + name if obj is not None else name
        name_node = node.child_by_field_name("name") if node.type == "method_invocation" else node.child_by_field_name("type")
        records = calls.get((name_node.start_point.row+1, name, full))
        if not records:
            continue
        call = records.pop(0)
        call["java_expression"] = expression(node)
        call["java_offset"] = node.start_byte
        call["java_owner"] = owner(node, package)
        source_function = ancestor(node, FUNCTIONS)
        if source_function is not None:
            call["java_source_occurrence_index"] = functions[source_function.start_byte]["java_occurrence_index"]
        current = node.parent
        type_bounds = {}
        while current is not None:
            for key, value in bounds(current).items():
                type_bounds.setdefault(key, value)
            if current.type == "class_body" and current.parent.type == "object_creation_expression":
                call.setdefault("java_implicit_type", text(current.parent.child_by_field_name("type")))
            if current.type == "variable_declarator" and current.parent.type == "field_declaration":
                call["java_source_variable"] = dict(name=text(current.child_by_field_name("name")),
                                                     line=current.child_by_field_name("name").start_point.row+1,
                                                     occurrence=variables[current.child_by_field_name("name").start_byte]["java_occurrence_index"])
            current = current.parent
        call["java_type_parameters"] = type_bounds
