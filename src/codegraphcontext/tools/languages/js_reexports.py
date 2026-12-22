"""Static ES module dependencies which do not introduce a local binding."""


def binding_imports(file_data):
    """Yield the import records eligible for local name resolution."""
    return (imp for imp in file_data.get("imports", []) if imp.get("kind") not in ("reexport", "dynamic", "type"))


def _export_text(node):
    text = node.text.decode("utf-8")
    return text[1:-1] if node.type == "string" else text


def extract_reexports(node, language):
    """Read a source-bearing export captured by the JS or TS imports query."""
    source_node = node.child_by_field_name("source")
    if source_node.has_error or source_node.is_missing:
        return
    source = _export_text(source_node)

    def record(name, alias=None):
        return {
            "kind": "reexport",
            "source": source,
            "name": name,
            "alias": alias,
            "line_number": node.start_point[0] + 1,
            "lang": language,
        }

    for child in node.children:
        if child.type == "export_clause":
            specifiers = [s for s in child.named_children if s.type == "export_specifier"]
            if not specifiers and not child.has_error:
                # An empty export clause still loads the module for side effects.
                yield record(source)
            for specifier in specifiers:
                name = specifier.child_by_field_name("name")
                alias = specifier.child_by_field_name("alias")
                if name and not specifier.has_error:
                    yield record(_export_text(name), _export_text(alias) if alias else None)
        elif child.type == "namespace_export":
            alias = next((n for n in child.named_children if n.type in ("identifier", "string")), None)
            if alias and not child.has_error:
                yield record("*", _export_text(alias))
        elif child.type == "*":
            yield record("*")
