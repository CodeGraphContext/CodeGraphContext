"""bound_response_lists: the structural bound applied to every tool response (#1855)."""
import pytest

from codegraphcontext.utils import tool_limits
from codegraphcontext.utils.tool_limits import (
    bound_response_lists,
    bound_tool_response,
    response_list_cap,
)


def test_a_response_within_the_caps_is_returned_as_the_same_object():
    value = {"a": [1, 2], "rows": [{"paths": [1, 2, 3]}], "n": 1, "s": "x" * 1000}
    assert bound_response_lists(value, 5, 3) is value


def test_envelope_and_row_lists_use_the_cap_and_lists_inside_rows_use_the_nested_cap():
    value = {"envelope": list(range(30)), "rows": [{"paths": list(range(30))} for _ in range(30)]}
    out = bound_response_lists(value, 10, 4)
    assert out["envelope"] == list(range(10)) and out["envelope_total"] == 30
    assert len(out["rows"]) == 10 and out["rows_total"] == 30
    assert out["rows"][0]["paths"] == [0, 1, 2, 3] and out["rows"][0]["paths_total"] == 30
    assert "rows_total" in out and "paths_total" not in out


def test_nested_lists_are_never_larger_than_the_cap():
    out = bound_response_lists({"rows": [{"paths": list(range(30))}]}, 3, 20)
    assert out["rows"][0]["paths"] == [0, 1, 2]


def test_the_input_is_not_mutated():
    value = {"rows": [{"paths": list(range(30))}], "extra": list(range(30))}
    bound_response_lists(value, 5, 5)
    assert len(value["extra"]) == 30 and len(value["rows"][0]["paths"]) == 30 and "extra_total" not in value


def test_an_existing_total_key_is_kept():
    out = bound_response_lists({"rows": list(range(30)), "rows_total": 999}, 5)
    assert out["rows_total"] == 999 and len(out["rows"]) == 5


def test_scalars_strings_and_deep_nesting_pass_through():
    assert bound_response_lists("x" * 10_000, 3) == "x" * 10_000
    assert bound_response_lists(None, 3) is None
    deep = {"a": {"b": {"c": [{"d": list(range(9))}]}}}
    assert bound_response_lists(deep, 5, 4)["a"]["b"]["c"][0]["d"] == [0, 1, 2, 3]


@pytest.fixture
def limits(monkeypatch):
    table = {"response_list": 100, "nested_list": 20, "find_callers": 20, "find_callers_max": 500}
    monkeypatch.setattr(tool_limits, "get_tool_result_limit", lambda name, default=None: table.get(name, default))
    return table


def test_the_cap_is_the_response_list_ceiling_without_a_per_call_limit(limits):
    assert response_list_cap("find_code", {}, {}) == 100


def test_the_cap_follows_an_explicit_tool_or_query_type_limit(limits):
    limits.update(find_code=250, find_all_callers=40)
    assert response_list_cap("find_code", {}, {}) == 250
    assert response_list_cap("analyze_code_relationships", {"query_type": "find_all_callers"}, {}) == 100


def test_the_cap_follows_the_limit_the_handler_reports(limits):
    assert response_list_cap("analyze_code_relationships", {}, {"result_limit": 300}) == 300
    assert response_list_cap("analyze_code_relationships", {}, {"result_limit": "300"}) == 100
    assert response_list_cap("analyze_code_relationships", {}, {"result_limit": True}) == 100


def test_the_cap_resolves_the_per_call_limit_like_the_handler_does(limits):
    args = {"query_type": "find_callers", "result_limit": 300}
    assert response_list_cap("analyze_code_relationships", args, {}) == 300
    args["result_limit"] = 10_000  # clamped to find_callers_max, never trusted as asked
    assert response_list_cap("analyze_code_relationships", args, {}) == 500


@pytest.mark.parametrize("bad", [0, -1, 1.5, "7", True])
def test_an_invalid_per_call_limit_does_not_change_the_cap(limits, bad):
    args = {"query_type": "find_callers", "result_limit": bad}
    assert response_list_cap("analyze_code_relationships", args, {"error": "x"}) == 100


def test_a_per_call_limit_for_an_unsupported_query_type_does_not_change_the_cap(limits):
    args = {"query_type": "class_hierarchy", "result_limit": 300}
    assert response_list_cap("analyze_code_relationships", args, {}) == 100


def test_bound_tool_response_reports_a_cut_and_leaves_a_small_response_alone(limits):
    small = {"success": True, "results": [1, 2, 3]}
    assert bound_tool_response("find_code", {}, small) is small
    big = {"success": True, "results": list(range(150))}
    out = bound_tool_response("find_code", {}, big)
    assert len(out["results"]) == 100 and out["results_total"] == 150 and out["truncated"] is True
    assert "truncated" not in big and len(big["results"]) == 150


def test_bound_tool_response_does_not_rewrite_cypher_rows_or_non_dicts(limits):
    rows = {"success": True, "results": [{"names": list(range(500))}] * 300}
    assert bound_tool_response("execute_cypher_query", {}, rows) is rows
    assert bound_tool_response("find_code", {}, ["not", "a", "dict"]) == ["not", "a", "dict"]


def test_unrelated_tool_cannot_use_relationship_arguments_to_raise_its_cap(limits):
    args = {"query_type": "find_callers", "result_limit": 300}
    assert response_list_cap("find_code", args, {}) == 100


def test_directly_nested_lists_use_the_nested_cap(limits):
    payload = {"results": [list(range(30))]}
    result = bound_tool_response("find_code", {}, payload)
    assert result["results"] == [list(range(20))]
    assert result["truncated"] is True
