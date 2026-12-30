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


def _limits(**values):
    return lambda name, default=None: values.get(name)


def test_every_list_in_a_tool_response_is_bounded_and_the_response_stays_json(monkeypatch):
    # #1855: sibling lists and lists inside rows were unbounded; the text cap then cut the JSON mid-string.
    monkeypatch.setattr("codegraphcontext.utils.tool_limits.get_tool_result_limit", _limits(response_list=3))
    value = server()
    value.find_code_tool.return_value = {
        "success": True,
        "results": {"extra": list(range(10)), "rows": [{"definition_paths": list(range(611))}] * 5},
    }
    result = asyncio.run(value.handle_tool_call("find_code", {"query": "x"}))
    assert result["results"]["extra"] == [0, 1, 2] and result["results"]["extra_total"] == 10
    assert len(result["results"]["rows"]) == 3 and result["results"]["rows_total"] == 5
    assert result["truncated"] is True  # the cut is reported, not only the sibling total
    assert result["results"]["rows"][0]["definition_paths_total"] == 611
    assert len(json.dumps(result)) < 1000


def test_lists_inside_rows_use_the_smaller_nested_cap(monkeypatch):
    monkeypatch.setattr("codegraphcontext.utils.tool_limits.get_tool_result_limit", _limits(response_list=100, nested_list=20))
    value = server()
    value.find_code_tool.return_value = {
        "success": True,
        "results": [{"definition_paths": list(range(611))}] * 50,
    }
    result = asyncio.run(value.handle_tool_call("find_code", {"query": "x"}))
    assert len(result["results"]) == 50 and "results_total" not in result
    assert len(result["results"][0]["definition_paths"]) == 20
    assert result["results"][0]["definition_paths_total"] == 611


def test_response_cap_never_undercuts_an_explicit_tool_limit(monkeypatch):
    monkeypatch.setattr("codegraphcontext.utils.tool_limits.get_tool_result_limit", _limits(response_list=3, find_code=5))
    value = server()
    value.find_code_tool.return_value = {"success": True, "results": list(range(10))}
    result = asyncio.run(value.handle_tool_call("find_code", {"query": "x"}))
    assert result["results"] == [0, 1, 2, 3, 4] and result["results_total"] == 10


def test_a_query_type_limit_raises_the_cap_for_analyze_code_relationships(monkeypatch):
    monkeypatch.setattr("codegraphcontext.utils.tool_limits.get_tool_result_limit",
                        _limits(response_list=3, find_all_callers=8))
    value = server()
    value.analyze_code_relationships_tool = MagicMock(return_value={"success": True, "results": list(range(10))})
    result = asyncio.run(value.handle_tool_call(
        "analyze_code_relationships", {"query_type": "find_all_callers", "target": "f"}))
    assert result["results"] == list(range(8)) and result["results_total"] == 10


def _callers_response(monkeypatch, requested, config='{"find_callers": 20, "find_callers_max": 500}', total=300):
    """find_callers through the real handler, with `total` rows available behind it."""
    from codegraphcontext.tools.code_finder import CodeFinder

    monkeypatch.setattr("codegraphcontext.cli.config_manager.get_config_value",
                        {"TOOL_RESULT_LIMITS": config}.get)
    value = server()
    finder = CodeFinder(MagicMock())
    rows = [{"caller_function": f"f{i}", "target_file_path": "a.py"} for i in range(total)]
    finder.who_calls_function = MagicMock(side_effect=lambda *a, limit, **k: [dict(r) for r in rows[:limit]])
    finder._run_count_query = MagicMock(return_value=len(rows))
    value.code_finder = finder
    args = {"query_type": "find_callers", "target": "t", "result_limit": requested}
    return asyncio.run(value.handle_tool_call("analyze_code_relationships", args))


def test_a_per_call_result_limit_above_the_response_cap_is_not_cut_again(monkeypatch):
    # #2005 lets a client raise result_limit past response_list. The dispatcher must not re-cut those rows
    # while the envelope still says result_limit=300, truncated=false.
    result = _callers_response(monkeypatch, requested=300)
    assert len(result["results"]["results"]) == 300
    assert result["result_limit"] == 300 and result["truncated"] is False
    assert "results_total" not in result["results"]


def test_a_per_call_result_limit_above_the_ceiling_is_still_bounded_by_the_ceiling(monkeypatch):
    result = _callers_response(monkeypatch, requested=10_000, config='{"find_callers_max": 150}', total=400)
    assert len(result["results"]["results"]) == 150
    assert result["result_limit"] == 150 and result["result_limit_requested"] == 10_000
    assert result["truncated"] is True
    # The ceiling limits the page, while the companion count covers every matching caller.
    assert result["results_total"] == result["results"]["results_total"] == 400
    assert "results_total_is_lower_bound" not in result["results"]


def test_cypher_rows_keep_the_shape_the_query_returned(monkeypatch):
    monkeypatch.setattr("codegraphcontext.utils.tool_limits.get_tool_result_limit", _limits(response_list=3, nested_list=2))
    value = server()
    payload = {"success": True, "results": [{"names": list(range(50))}] * 10}
    value.execute_cypher_query_tool = MagicMock(return_value=payload)
    result = asyncio.run(value.handle_tool_call("execute_cypher_query", {"cypher_query": "RETURN 1"}))
    assert result is payload


def test_small_responses_are_returned_untouched():
    value = server()
    payload = {"success": True, "results": [1, 2, 3]}
    value.find_code_tool.return_value = payload
    assert asyncio.run(value.handle_tool_call("find_code", {"query": "x"})) is payload


def _minimal_valid_args(schema):
    """Smallest arguments that satisfy a tool's input schema."""
    samples = {"string": "x", "integer": 1, "number": 1, "boolean": False, "array": [], "object": {}}
    args = {}
    for name in schema.get("required", []):
        prop = schema["properties"][name]
        args[name] = prop["enum"][0] if "enum" in prop else samples[prop.get("type", "string")]
    return args


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_every_registered_tool_response_is_bounded_by_the_dispatcher(tool, monkeypatch):
    # #1855: a tool cannot skip the bound, because it is applied in handle_tool_call itself.
    monkeypatch.setattr("codegraphcontext.utils.tool_limits.get_tool_result_limit", _limits(response_list=5, nested_list=4))
    value = server()
    handler = MagicMock(return_value={
        "success": True,
        "envelope": list(range(1000)),
        "results": [{"definition_paths": list(range(611))}] * 1000,
    })
    setattr(value, f"{tool}_tool", handler)
    result = asyncio.run(value.handle_tool_call(tool, _minimal_valid_args(TOOLS[tool]["inputSchema"])))
    handler.assert_called_once()
    if tool == "execute_cypher_query":  # rows are shaped by the caller's query, see the dedicated test
        assert len(result["envelope"]) == 1000
        return
    assert len(result["envelope"]) == 5 and result["envelope_total"] == 1000
    assert len(result["results"]) == 5 and result["results_total"] == 1000
    assert len(result["results"][0]["definition_paths"]) == 4
    assert len(json.dumps(result)) < 1000


@pytest.mark.parametrize("extra", [
    {"query_type": ["x"]}, {"query_type": {"a": 1}}, {"query_type": 7},
])
def test_unexpected_extra_fields_cannot_break_the_response_bound(extra):
    # Unknown fields must not affect the response budget.
    value = server()
    value.find_code_tool.return_value = {"success": True, "results": list(range(150))}
    result = asyncio.run(value.handle_tool_call("find_code", {"query": "x", **extra}))
    assert len(result["results"]) == 100 and result["results_total"] == 150 and result["truncated"] is True


def test_dead_code_page_survives_dispatch_and_preserves_repo_warning(monkeypatch):
    from codegraphcontext.tools.code_finder import CodeFinder

    monkeypatch.setattr("codegraphcontext.cli.config_manager.get_config_value",
                        {"TOOL_RESULT_LIMITS": '{"response_list": 100, "find_dead_code_max": 125}'}.get)
    value = server()
    finder = CodeFinder(MagicMock())
    finder.find_dead_code = MagicMock(return_value={
        "potentially_unused_functions": [{"function_name": f"dead{i}"} for i in range(130)],
        "total_count": 130,
    })
    value.code_finder = finder
    page = asyncio.run(value.handle_tool_call("find_dead_code", {"result_limit": 150}))
    assert len(page["results"]["potentially_unused_functions"]) == page["result_limit"] == 125
    assert page["truncated"] is True and page["result_limit_requested"] == 150

    finder.find_dead_code.return_value = {"potentially_unused_functions": [], "total_count": 0}
    finder.list_indexed_repositories = MagicMock(return_value=[])
    scoped = asyncio.run(value.handle_tool_call("find_dead_code", {"repo_path": "missing", "result_limit": 150}))
    assert scoped["result_limit"] == 125 and scoped["truncated"] is False
    assert "missing" in scoped["repo_path_warning"]
