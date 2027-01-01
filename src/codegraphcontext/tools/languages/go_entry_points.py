"""Go entry points that are invoked outside the indexed call graph."""

import unicodedata


GO_TEST_ENTRY_POINT = "go_test_entry_point"
_EXPORT_MARKERS = {
    "//export": "go_export_entry_point",
    "//go:wasmexport": "go_wasmexport_entry_point",
}
GO_ENTRY_POINT_REASONS = {
    GO_TEST_ENTRY_POINT: "Go test entry point — invoked by go test",
    _EXPORT_MARKERS["//export"]: "Go //export entry point — called from outside Go",
    _EXPORT_MARKERS["//go:wasmexport"]: "Go //go:wasmexport entry point — called by the WebAssembly host",
}

_RUNNER_KINDS = {"Test": "T", "Benchmark": "B", "Fuzz": "F"}


def is_go_test_entry_point(node, name, testing_bindings, text) -> bool:
    """Identify top-level testing functions from their name and declared signature."""
    if node.type != "function_declaration" or node.parent.type != "source_file":
        return False

    expected = None
    for prefix, member in _RUNNER_KINDS.items():
        if not name.startswith(prefix):
            continue
        first = name[len(prefix):len(prefix) + 1]
        if not first or unicodedata.category(first) != "Ll":
            expected = member
        break
    if expected is None or node.child_by_field_name("type_parameters") is not None:
        return False

    result = node.child_by_field_name("result")
    if result is not None and (
        result.type != "parameter_list" or any(child.type != "comment" for child in result.named_children)
    ):
        return False
    parameters = node.child_by_field_name("parameters")
    declarations = [child for child in parameters.named_children if child.type != "comment"]
    if len(declarations) != 1 or declarations[0].type != "parameter_declaration":
        return False
    parameter = declarations[0]
    pointer = parameter.child_by_field_name("type")
    if parameter.has_error or len(parameter.children_by_field_name("name")) > 1:
        return False
    if pointer is None or pointer.type != "pointer_type":
        return False
    value = next((child for child in pointer.named_children if child.type != "comment"), None)
    if value is None:
        return False
    if value.type == "qualified_type":
        qualifier = text(value.child_by_field_name("package"))
        member = text(value.child_by_field_name("name"))
    elif value.type == "type_identifier":
        qualifier, member = ".", text(value)
    else:
        return False

    # TestMain(*testing.T) is an ordinary test. TestMain(*testing.M) is the
    # package-level test runner hook.
    return qualifier in testing_bindings and (member == expected or (name == "TestMain" and member == "M"))


def go_export_entry_points(comments, text) -> list[str]:
    """Identify external exports in a function's attached comment group."""
    markers = []
    for comment in comments:
        words = text(comment).split()
        if len(words) == 2 and (marker := _EXPORT_MARKERS.get(words[0])):
            markers.append(marker)
    return list(dict.fromkeys(markers))
