"""The schema is static, independent of a running server or indexed repository."""

import asyncio
import io
import json

import pytest
from typer.testing import CliRunner

from codegraphcontext.cli import main as cli
from codegraphcontext.core import embedded_schema
from codegraphcontext.server import MCPServer
from codegraphcontext.tools.graph_schema import get_graph_schema
from codegraphcontext.tools.indexing import schema_contract


def test_schema_covers_both_contracts_and_preserves_types():
    schema = get_graph_schema()
    assert schema["success"] is True
    assert schema["schema_source"] == "embedded_schema+schema_contract"
    nodes = schema["node_labels"]
    edges = schema["relationship_types"]
    assert [n["label"] for n in nodes] == sorted(schema_contract.NODE_LABELS.union(embedded_schema.NODE_COLUMN_TYPES))
    assert [r["type"] for r in edges] == sorted(schema_contract.RELATIONSHIP_TYPES.union(
        name for name, _, _ in embedded_schema.REL_TABLES
    ))
    functions = next(n for n in nodes if n["label"] == "Function")
    assert functions["primary_key"] == "uid"
    assert functions["properties"]["line_number"] == "INT64"
    assert functions["properties"]["args"] == "STRING[]"
    assert functions["list_properties"] == sorted(k for k, v in functions["properties"].items() if v.endswith("[]"))
    calls = next(r for r in edges if r["type"] == "CALLS")
    assert calls["properties"]["args"] == "STRING[]"
    assert calls["properties"]["confidence"] == "DOUBLE"
    assert "FROM" not in calls["properties"]
    contains = next(r for r in edges if r["type"] == "CONTAINS")
    assert contains["sources"] == ["embedded_schema", "schema_contract"]
    assert contains["properties"] == {}


def test_missing_declarations_are_explicit(monkeypatch):
    monkeypatch.setattr(schema_contract, "NODE_LABELS", frozenset({"SemanticNode"}))
    monkeypatch.setattr(schema_contract, "RELATIONSHIP_TYPES", frozenset({"SEMANTIC_EDGE"}))
    schema = get_graph_schema()
    nodes = {n["label"]: n for n in schema["node_labels"]}
    edges = {r["type"]: r for r in schema["relationship_types"]}
    assert nodes["SemanticNode"] == {
        "label": "SemanticNode", "sources": ["schema_contract"], "properties": {},
        "primary_key": None, "list_properties": [],
    }
    assert edges["SEMANTIC_EDGE"] == {"type": "SEMANTIC_EDGE", "sources": ["schema_contract"], "properties": {}}
    assert nodes["File"]["sources"] == edges["CONTAINS"]["sources"] == ["embedded_schema"]


def test_metadata_does_not_expose_mutable_schema_state():
    first = get_graph_schema()
    first["node_labels"][0]["properties"].clear()
    first["relationship_types"][0]["properties"]["fake"] = "STRING"
    second = get_graph_schema()
    assert second["node_labels"][0]["properties"]
    assert "fake" not in second["relationship_types"][0]["properties"]


@pytest.fixture
def server(tmp_path):
    # A dispatcher with no graph builder, driver, or initialized database.
    value = MCPServer.__new__(MCPServer)
    value.cwd = tmp_path
    value._init_tools()
    value._context_note_pending = True
    return value


def test_cli_json_matches_mcp_over_stdio_without_a_database(server, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("Schema metadata must work without database access")

    monkeypatch.setattr(cli, "_initialize_services", unexpected)
    monkeypatch.setattr("codegraphcontext.core.get_database_manager", unexpected)
    monkeypatch.setattr("codegraphcontext.cli.config_manager.get_config_value", {}.get)
    monkeypatch.setattr("codegraphcontext.utils.gcf_encoder.is_gcf_enabled", lambda: False)
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_graph_schema"}},
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO("".join(json.dumps(msg) + "\n" for msg in messages)))

    async def run():
        await server._run_loop(asyncio.get_running_loop())

    asyncio.run(run())
    listing, response = [json.loads(line)["result"] for line in capsys.readouterr().out.splitlines()]
    assert "get_graph_schema" in {t["name"] for t in listing["tools"]}
    assert response["isError"] is False
    assert server._context_note_pending  # Leave the workspace hint for a graph tool.
    result = CliRunner().invoke(cli.app, ["schema", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == json.loads(response["content"][0]["text"]) == get_graph_schema()


def test_schema_rejects_parameters_and_honors_disabled_tools(server):
    result = asyncio.run(server.handle_tool_call("get_graph_schema", {"graph_name": "live"}))
    assert result["error_type"] == "invalid_arguments"
    server.disabled_tools.add("get_graph_schema")
    assert "disabled" in asyncio.run(server.handle_tool_call("get_graph_schema", {}))["error"]


def test_cli_text_shows_node_keys_and_relationship_properties():
    result = CliRunner().invoke(cli.app, ["schema"])
    assert result.exit_code == 0, result.output
    nodes, edges = result.stdout.split("Relationship types")
    assert "Function (" in nodes and "Primary key  uid" in nodes and "args STRING[]" in nodes
    assert "CALLS (" in edges and "confidence DOUBLE" in edges and "args STRING[]" in edges
    assert "No declared properties" in edges
