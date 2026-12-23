"""MCP search limits must reach the graph queries, including the content fallback."""

import asyncio
import json
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.server import MCPServer
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.handlers.analysis_handlers import find_code
from codegraphcontext.utils.gcf_encoder import encode_response


def _server(finder):
    server = MCPServer.__new__(MCPServer)
    server.disabled_tools = set()
    server._context_note_pending = False
    server.code_finder = finder
    return server


@pytest.mark.parametrize("limit", [False, True, 0, -1, 1.5, None, "5", ["x"], {"a": 1}])
def test_invalid_limits_do_not_reach_the_graph(limit):
    finder = MagicMock()
    args = {"query": "needle", "result_limit": limit}
    response = asyncio.run(_server(finder).handle_tool_call("find_code", args))
    assert response["error_type"] == "invalid_arguments"
    assert "result_limit" in find_code(finder, **args)["error"]
    finder.find_related_code.assert_not_called()


def test_larger_search_page_reaches_content_beyond_twenty(tmp_path, monkeypatch):
    pytest.importorskip("kuzu")
    monkeypatch.setenv("TOOL_RESULT_LIMITS", '{"find_code_max": 32}')
    manager = KuzuDBManager(str(tmp_path / "graph"))
    try:
        with manager.get_driver().session() as session:
            for i in reversed(range(32)):
                session.run(
                    "CREATE (:Function {uid: $uid, name: 'worker', path: $path, line_number: 1, "
                    "source: $source, is_dependency: false})",
                    uid=f"worker:{i}:1", path=f"/app/{i:02d}.py", source=f"needle {i}",
                )
        server = _server(CodeFinder(manager))

        def search(**kwargs):
            response = asyncio.run(server.handle_tool_call("find_code", {"query": "needle", **kwargs}))
            return json.loads(encode_response(response))

        default = search()
        assert len(default["results"]["ranked_results"]) == 15
        assert len(default["results"]["content_matches"]) == 20
        assert default["truncated"] is True
        small = search(result_limit=3)
        big = search(result_limit=27)
        full = search(result_limit=200)
        assert len(big["results"]["ranked_results"]) == len(big["results"]["content_matches"]) == 27
        assert big["results"]["total_matches_is_lower_bound"] is True
        assert big["truncated"] is True and big["result_limit"] == 27
        assert full["truncated"] is False and full["result_limit"] == 32
        assert full["result_limit_requested"] == 200 and "32" in full["result_limit_notice"]
        ranked = full["results"]["ranked_results"]
        assert [row["path"] for row in ranked] == [f"/app/{i:02d}.py" for i in range(32)]
        assert small["results"]["ranked_results"] == ranked[:3]
        assert big["results"]["ranked_results"] == ranked[:27]
        assert all(row == {"ranked_results_index": i} for i, row in enumerate(big["results"]["content_matches"]))
        assert "total_matches_is_lower_bound" not in full["results"]
        exact = find_code(server.code_finder, query="worker", result_limit=27)
        assert len(exact["results"]["functions_by_name"]) == 27
        assert all(row["search_type"] == "function_name" for row in exact["results"]["ranked_results"])
        fuzzy = find_code(server.code_finder, query="worke", fuzzy_search=True, result_limit=27)
        assert len(fuzzy["results"]["functions_by_name"]) == 27
    finally:
        manager.close_driver()


def test_native_search_requests_one_extra_row_per_source(monkeypatch):
    monkeypatch.setenv("TOOL_RESULT_LIMITS", '{"find_code": 34, "find_code_max": 10}')
    manager = MagicMock()
    manager.get_backend_type.return_value = "neo4j"
    session = manager.get_driver.return_value.session.return_value.__enter__.return_value
    session.run.return_value.data.return_value = []
    result = find_code(CodeFinder(manager), query="needle", fuzzy_search=True, result_limit=99)
    assert result["result_limit"] == 34 and result["truncated"] is False
    assert result["result_limit_requested"] == 99
    assert session.run.call_count == 4
    for call in session.run.call_args_list:
        assert call.kwargs["limit"] == 35 and "LIMIT $limit" in call.args[0]
        assert "ORDER BY" in call.args[0] and "line_number" in call.args[0].split("ORDER BY")[1]
