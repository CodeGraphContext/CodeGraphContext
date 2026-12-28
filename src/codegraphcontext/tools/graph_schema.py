"""Static graph metadata shared by the CLI and MCP. No driver or live queries."""

from codegraphcontext.core import embedded_schema
from codegraphcontext.tools.indexing import schema_contract


def _definitions(names, columns, name_key):
    """Keep names from either contract and distinguish missing DDL from empty DDL."""
    for name in sorted(names.union(columns)):
        sources = []
        if name in columns:
            sources.append("embedded_schema")
        if name in names:
            sources.append("schema_contract")
        yield {
            name_key: name,
            "sources": sources,
            "properties": dict(sorted(columns.get(name, {}).items())),
        }


def get_graph_schema() -> dict:
    """Return fresh JSON-compatible data from the two shipped schema definitions."""
    nodes = list(_definitions(schema_contract.NODE_LABELS, embedded_schema.NODE_COLUMN_TYPES, "label"))
    for node in nodes:
        label = node["label"]
        node["primary_key"] = embedded_schema.NODE_PRIMARY_KEYS.get(label)
        node["list_properties"] = sorted(embedded_schema.NODE_LIST_PROPERTIES.get(label, ()))

    return {
        "success": True,
        "schema_source": "embedded_schema+schema_contract",
        "node_labels": nodes,
        "relationship_types": list(_definitions(
            schema_contract.RELATIONSHIP_TYPES, embedded_schema.REL_COLUMN_TYPES, "type"
        )),
    }
