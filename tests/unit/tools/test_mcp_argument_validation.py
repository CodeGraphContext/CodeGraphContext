import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from jsonschema import Draft202012Validator

from codegraphcontext.server import MCPServer, _apply_response_token_limit
from codegraphcontext.tool_definitions import TOOLS


def server():
    value = MCPServer.__new__(MCPServer)
    value.disabled_tools = set()
    value._context_note_pending = False
    value.find_code_tool = MagicMock(return_value={"success": True, "results": []})
    return value


@pytest.mark.parametrize("tool,args", [
    ("find_code", {}), ("find_code", {"query": None}),
    ("find_code", {"query": 12}), ("find_code", []),
    ("calculate_cyclomatic_complexity", {}),
    ("simulate_architectural_change", {}),
    ("simulate_architectural_change", {"changes": [{"type": "nonsense"}]}),
    ("simulate_architectural_change", {"changes": [{"type": "add_dependency"}]}),
    ("simulate_architectural_change", {"changes": [{"type": "remove_node"}]}),
    ("simulate_architectural_change", {"changes": [{"type": "decompose"}]}),
])
def test_invalid_inputs_are_rejected_before_handler(tool, args):
    value = server()
    result = asyncio.run(value.handle_tool_call(tool, args))
    assert result["error_type"] == "invalid_arguments"
    value.find_code_tool.assert_not_called()


def test_valid_input_and_compatible_extra_fields_still_dispatch():
    value = server()
    assert asyncio.run(value.handle_tool_call("find_code", {"query": "hello", "client_hint": "test"}))["success"]
    value.find_code_tool.assert_called_once()


def test_registered_schemas_are_valid():
    for definition in TOOLS.values():
        Draft202012Validator.check_schema(definition["inputSchema"])


def test_nested_relationship_error_is_not_success():
    value = server()
    value.analyze_code_relationships_tool = MagicMock(return_value={"success": True, "results": {"error": "query failed"}})
    result = asyncio.run(value.handle_tool_call("analyze_code_relationships", {"query_type": "find_callers", "target": "x"}))
    assert result["success"] is False
    assert result["error"] == "query failed"


def test_stdio_relationship_result_limit(monkeypatch, capsys):
    from codegraphcontext.tools.code_finder import CodeFinder

    config = {
        "TOOL_RESULT_LIMITS": '{"who_modifies": 2, "who_modifies_max": 3}',
        "MAX_PROMPT_CHARS": "10000",
        "MAX_PROMPT_TOKENS": "0",
    }
    monkeypatch.setattr("codegraphcontext.cli.config_manager.get_config_value", config.get)
    value = server()
    finder = CodeFinder(MagicMock())
    rows = [{"container_name": f"handler_{i}", "variable_value": "x" * 64} for i in range(4)]
    finder.who_modifies_variable = MagicMock(
        side_effect=lambda *args, limit, **kwargs: rows[:limit]
    )
    finder.find_class_hierarchy = MagicMock(
        return_value={"parent_classes": [], "child_classes": [], "methods": []}
    )
    value.code_finder = finder
    requests = [
        {"query_type": "who_modifies", "target": "x"},
        {"query_type": "mutations", "target": "x", "result_limit": 1},
        {"query_type": "changes", "target": "x", "result_limit": 40},
        {"query_type": "variable_usage", "target": "x", "result_limit": 4},
        {"query_type": "who_modifies", "target": "x", "result_limit": True},
        {"query_type": "who_modifies", "target": "x", "result_limit": 1.0},
        {"query_type": "who_modifies", "target": "x", "result_limit": 0},
        {"query_type": "who_modifies", "target": "x", "result_limit": "2"},
        {"query_type": "who_modifies", "target": "x", "result_limit": None},
        {"query_type": "class_hierarchy", "target": "x", "result_limit": 1},
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO("".join(
        json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {
            "name": "analyze_code_relationships", "arguments": args,
        }}) + "\n" for i, args in enumerate(requests, 1)
    )))

    async def run():
        await value._run_loop(asyncio.get_running_loop())

    asyncio.run(run())
    replies = [json.loads(line)["result"] for line in capsys.readouterr().out.splitlines()]
    assert len(replies) == len(requests)
    assert [reply["isError"] for reply in replies] == [False] * 4 + [True] * 6
    default, small, clamped, also_clamped = [
        json.loads(reply["content"][0]["text"]) for reply in replies[:4]
    ]
    assert default["result_limit"] == 2 and default["truncated"] is True
    assert small["result_limit"] == 1 and small["truncated"] is True
    assert clamped["result_limit"] == 3 and clamped["truncated"] is True
    assert clamped["result_limit_requested"] == 40
    assert also_clamped["result_limit"] == 3 and also_clamped["result_limit_requested"] == 4
    assert small["results"]["results"] == default["results"]["results"][:1]
    assert default["results"]["results"] == clamped["results"]["results"][:2]
    assert [call.kwargs["limit"] for call in finder.who_modifies_variable.call_args_list] == [3, 2, 4, 4]
    finder.find_class_hierarchy.assert_not_called()


def test_stdio_find_dead_code_result_limit(monkeypatch, capsys):
    from codegraphcontext.tools.code_finder import CodeFinder

    config = {
        "TOOL_RESULT_LIMITS": '{"find_dead_code": 2, "find_dead_code_max": 3}',
        "MAX_PROMPT_CHARS": "10000",
        "MAX_PROMPT_TOKENS": "0",
    }
    monkeypatch.setattr("codegraphcontext.cli.config_manager.get_config_value", config.get)
    value = server()
    finder = CodeFinder(MagicMock())
    rows = [
        {"function_name": f"unused_{i}", "path": "app.py", "line_number": i + 1, "confidence": "high"}
        for i in range(4)
    ]
    finder.find_dead_code = MagicMock(return_value={
        "potentially_unused_functions": rows,
        "total_count": len(rows),
        "confidence_counts": {"high": len(rows), "medium": 0, "low": 0},
        "note": "potentially unused",
    })
    value.code_finder = finder
    requests = [
        {},
        {"result_limit": 1},
        {"result_limit": 3},
        {"result_limit": 40},
        {"result_limit": True},
        {"result_limit": 1.0},
        {"result_limit": 0},
        {"result_limit": -1},
        {"result_limit": "2"},
        {"result_limit": None},
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO("".join(
        json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {
            "name": "find_dead_code", "arguments": args,
        }}) + "\n" for i, args in enumerate(requests, 1)
    )))

    async def run():
        await value._run_loop(asyncio.get_running_loop())

    asyncio.run(run())
    replies = [json.loads(line)["result"] for line in capsys.readouterr().out.splitlines()]
    assert len(replies) == len(requests)
    assert [reply["isError"] for reply in replies] == [False] * 4 + [True] * 6
    default, small, raised, clamped = [
        json.loads(reply["content"][0]["text"]) for reply in replies[:4]
    ]
    assert default["result_limit"] == 2 and default["truncated"] is True
    assert len(default["results"]["potentially_unused_functions"]) == 2
    assert default["results"]["total_count"] == 4
    assert small["result_limit"] == 1 and small["truncated"] is True
    assert raised["result_limit"] == 3 and raised["truncated"] is True
    assert "result_limit_requested" not in raised
    assert clamped["result_limit"] == 3 and clamped["truncated"] is True
    assert clamped["result_limit_requested"] == 40
    assert "execute_cypher_query" in clamped["result_limit_notice"]
    assert small["results"]["potentially_unused_functions"] == default["results"]["potentially_unused_functions"][:1]
    assert default["results"]["potentially_unused_functions"] == raised["results"]["potentially_unused_functions"][:2]
    assert finder.find_dead_code.call_count == 4
    invalid_payloads = [json.loads(reply["content"][0]["text"]) for reply in replies[4:]]
    assert all("error" in payload for payload in invalid_payloads)
    assert invalid_payloads[1]["error"] == "Invalid 'result_limit' value. Must be a positive integer."
    for idx in (0, 2, 3, 4, 5):
        assert invalid_payloads[idx]["error_type"] == "invalid_arguments"


def test_stdio_invalid_shapes_and_tool_errors(monkeypatch, capsys):
    value = server()
    requests = ['{', '[]', 'null', '"text"', '{"jsonrpc":"2.0","id":4}',
        json.dumps({"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"find_code","arguments":{"query":1}}}),
        json.dumps({"jsonrpc":"2.0","method":"notifications/initialized"}),
        json.dumps({"jsonrpc":"2.0","id":6,"method":"unknown"})]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(requests)+"\n"))
    async def run():
        await value._run_loop(asyncio.get_running_loop())
    asyncio.run(run())
    responses = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r.get("error", {}).get("code") for r in responses[:5]] == [-32700, -32600, -32600, -32600, -32600]
    assert responses[4]["id"] == 4
    assert responses[5]["result"]["isError"] is True
    assert responses[6]["id"] == 6 and responses[6]["error"]["code"] == -32601


def test_http_uses_same_error_result(monkeypatch):
    from codegraphcontext.api import mcp_sse
    monkeypatch.setattr(mcp_sse, "get_server", AsyncMock(return_value=server()))
    result = asyncio.run(mcp_sse.handle_call_tool(None, SimpleNamespace(name="find_code", arguments={"query":1})))
    assert result.is_error is True
    assert json.loads(result.content[0].text)["error_type"] == "invalid_arguments"


@pytest.mark.parametrize("budget", [1, 2, 4, 17, 18, 50, 200, 512])
def test_serialized_limit_includes_escaping_and_wrapper(monkeypatch, budget):
    monkeypatch.setattr("codegraphcontext.cli.config_manager.get_config_value", lambda key: str(budget) if key == "MAX_PROMPT_CHARS" else "0")
    result = _apply_response_token_limit("find_code", json.dumps({"source": '\\"\n漢字' * 1000}))
    assert len(result) <= budget
    json.loads(result)
