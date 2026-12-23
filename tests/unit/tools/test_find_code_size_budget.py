"""A single large body can exceed the MCP client budget even after row caps (#412)."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from codegraphcontext.cli.config_manager import DEFAULT_CONFIG, validate_config_value
from codegraphcontext.server import MCPServer, _apply_response_token_limit


@pytest.fixture(autouse=True)
def budgets(monkeypatch):
    for key in ("MAX_TOOL_RESPONSE_TOKENS", "MAX_PROMPT_CHARS"):
        monkeypatch.setenv(key, "0")
    monkeypatch.setenv("FIND_CODE_MAX_CHARS", DEFAULT_CONFIG.get("FIND_CODE_MAX_CHARS", "24000"))
    monkeypatch.delenv("CGC_OUTPUT_FORMAT", raising=False)


def large_result():
    row = {"name": "calculate_legacy_signal", "path": "/repo/app.py", "line_number": 7,
           "source": 'return "漢字"\n' * 25000, "docstring": "🧭" * 8000}
    return {"success": True, "results": {
        "ranked_results": [row],
        "functions_by_name": [{"ranked_results_index": 0}],
        "content_matches": [{"name": "another", "source": "def another(): pass"}],
    }}


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_large_search_preserves_locations_and_references(transport, monkeypatch, capsys):
    server = MCPServer.__new__(MCPServer)
    server.disabled_tools, server._context_note_pending = set(), False
    server.find_code_tool = MagicMock(return_value=large_result())
    params = {"name": "find_code", "arguments": {"query": "calculate_legacy_signal", "repo_path": "/repo"}}
    if transport == "stdio":
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request) + "\n"))

        async def run():
            await server._run_loop(asyncio.get_running_loop())

        asyncio.run(run())
        text = json.loads(capsys.readouterr().out)["result"]["content"][0]["text"]
    else:
        from codegraphcontext.api import mcp_sse
        monkeypatch.setattr(mcp_sse, "get_server", AsyncMock(return_value=server))
        response = asyncio.run(mcp_sse.handle_call_tool(None, SimpleNamespace(**params)))
        text = response.content[0].text

    assert len(text) <= 24000
    server.find_code_tool.assert_called_once()
    assert server.find_code_tool.call_args.kwargs["repo_path"] == "/repo"
    data = json.loads(text)
    assert data["truncated"] and "FIND_CODE_MAX_CHARS" in data["notice"]
    results = data["results"]
    row = results["ranked_results"][results["functions_by_name"][0]["ranked_results_index"]]
    assert (row["name"], row["path"], row["line_number"]) == ("calculate_legacy_signal", "/repo/app.py", 7)
    for key in ("source", "docstring"):
        original = large_result()["results"]["ranked_results"][0][key]
        assert row[key] and original.startswith(row[key])
        assert len(row[key]) < row[key + "_total_chars"] == len(original)
    assert results["content_matches"] == large_result()["results"]["content_matches"]


def test_default_is_specific_to_search_and_can_be_disabled(monkeypatch):
    text = json.dumps(large_result())
    assert _apply_response_token_limit("find_dead_code", text) == text
    assert _apply_response_token_limit("find_code", '{"success": true}') == '{"success": true}'
    monkeypatch.setenv("FIND_CODE_MAX_CHARS", "0")
    assert _apply_response_token_limit("find_code", text) == text
    monkeypatch.setenv("MAX_PROMPT_CHARS", "100")
    assert len(_apply_response_token_limit("find_code", text)) <= 100


@pytest.mark.parametrize("limit", [1, 17, 512, 4000])
def test_custom_search_limit_and_oversized_metadata(monkeypatch, limit):
    monkeypatch.setenv("FIND_CODE_MAX_CHARS", str(limit))
    for text in (json.dumps(large_result()), json.dumps({"results": {"other": "x" * 30000}}),
                 "non-JSON output" * 5000):
        result = _apply_response_token_limit("find_code", text)
        assert len(result) <= limit
        json.loads(result)


def test_config_validation_and_invalid_environment(monkeypatch):
    for value in ("-1", "invalid", "0.5"):
        assert not validate_config_value("FIND_CODE_MAX_CHARS", value)[0]
        monkeypatch.setenv("FIND_CODE_MAX_CHARS", value)
        assert len(_apply_response_token_limit("find_code", json.dumps(large_result()))) <= 24000
    for value in ("0", "8192"):
        assert validate_config_value("FIND_CODE_MAX_CHARS", value)[0]


def test_indentation_alone_does_not_mark_rows_truncated(monkeypatch):
    payload = {"results": {"ranked_results": [{"name": "x", "source": "return 42"}]}}
    compact = json.dumps(payload, separators=(",", ":"))
    monkeypatch.setenv("FIND_CODE_MAX_CHARS", str(len(compact)))
    assert _apply_response_token_limit("find_code", json.dumps(payload, indent=2)) == compact
