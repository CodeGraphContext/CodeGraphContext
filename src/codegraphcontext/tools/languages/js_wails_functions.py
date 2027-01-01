# src/codegraphcontext/tools/languages/js_wails_functions.py
"""Functions in an object or a class field that call a Go method of a Wails application.

An application may keep its own list of the bound methods instead of the generated files:

    const backend = { login: (name) => Call.ByName(SERVICE + "Login", name) };

The parsers record declared functions, functions in variables, and methods. Of a function that is the value
of a property they record only the calls, which then belong to whatever is around the object. Here the
property is the binding, so without it the way from `backend.login()` to Go would end at the object.

An object inside of a function that has a node, or one that is given to a call, `useMutation({ mutationFn:
() => Call.ByName(...) })`, is no such list: nobody calls `mutationFn`, and the call belongs to what is around.
"""

import re

# `Call` of the runtime of v3 may be imported under another name
_WAILS_CALL = re.compile(
    rb"(?<![\w$])([\w$]+)\s*\??\.\s*ByName\b|\bwindow\b(?:\s+as\s+[^()]*)?\s*\)?\s*!?\s*(?:\??\.\s*go\b|(?:\?\.\s*)?\[\s*['\"]go['\"]\s*\])"
)
_FUNCTIONS = ("arrow_function", "function_expression", "function")
_CASTS = ("as_expression", "satisfies_expression", "parenthesized_expression", "non_null_expression", "type_assertion")
_FIELDS = ("public_field_definition", "field_definition")


def _is_called(node) -> bool:
    """Whether *node* is a part of what a call calls: `Call.ByName` in `Call.ByName(x)`."""
    # `await f<T>(x)` is read as a call of `await f`
    around = ("member_expression", "subscript_expression", "await_expression", *_CASTS)
    while node.parent and node.parent.type in around:
        node = node.parent
    call = node.parent
    return call is not None and call.type == "call_expression" and call.child_by_field_name("function") == node


def _name(node, *fields):
    found = next(filter(None, (node.child_by_field_name(field) for field in fields)), None)
    is_plain = found is not None and found.type in ("identifier", "property_identifier", "string")
    return found.text.decode("utf-8").strip("\"'") if is_plain else None


def _outside(node):
    """What holds *node*, without the casts around it."""
    node = node.parent
    while node is not None and node.type in _CASTS:
        node = node.parent
    return node


def _is_declared(function) -> bool:
    """Whether the parsers give *function* a node of its own."""
    if function.type in ("function_declaration", "method_definition", "generator_function_declaration"):
        return True
    return function.type in _FUNCTIONS and function.parent.type in ("variable_declarator", "assignment_expression")


def _object_of(pair):
    """`backend` of the property in `const backend = { login: ... }`, `backend.auth` of a nested one, "" for an object
    without a name, None for one that is no list of functions."""
    path, node = [], pair
    while node.type == "pair":
        holder = _outside(node.parent)  # of the object
        if holder is None or holder.type == "spread_element":
            return None
        if holder.type == "pair":
            path.append(_name(holder, "key") or "")
        node = holder
    if node.type == "arguments":
        if node.parent.child_by_field_name("function").text != b"Object.freeze":
            return None
        node = _outside(node.parent)
    above = node
    while above is not None:
        if _is_declared(above):
            return None
        above = above.parent
    if node is not None and node.type == "variable_declarator":
        path.append(_name(node, "name") or "")
    elif node is not None and node.type == "export_statement":
        path.append("default")
    else:
        return ""
    return ".".join(reversed(path)) if all(path) else ""


def wails_property_functions(root_node):
    """[(name of the property, function node, the object it is in, "" for a class field or an object without a name)]."""
    found, text, start = {}, root_node.text, root_node.start_byte
    for match in _WAILS_CALL.finditer(text):
        if match[1] and not match[1].endswith(b"Call") and b"wails" not in text:
            continue
        node = root_node.descendant_for_byte_range(start + match.start(), start + match.end())
        if node is None or not _is_called(node):
            continue
        while node and not _is_declared(node):
            holder = _outside(node) if node.type in _FUNCTIONS else None
            name = _name(holder, "key", "name", "property") if holder and holder.type in ("pair", *_FIELDS) else None
            if name:
                within = _object_of(holder) if holder.type == "pair" else ""
                if within is not None:
                    found[node.id] = name, node, within
                    break
            node = node.parent
    return list(found.values())


def names_of_lists(root_node):
    """The constants with such an object: `backend` of `const backend = { login: ... }`."""
    return {within.partition(".")[0] for _, _, within in wails_property_functions(root_node) if within}
