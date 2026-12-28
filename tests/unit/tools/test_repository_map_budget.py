"""Token-budget enforcement for the repository map (#1976)."""

from __future__ import annotations

import json
import math
import re

import pytest

from codegraphcontext.tools.repository_map import (
    MIN_BUDGET,
    RepositoryMapError,
    estimate_tokens,
    payload_tokens,
    select_budgeted_records,
    serialize_map,
)


def _base(**overrides):
    payload = {
        "repository": "/repo",
        "budget": overrides.pop("budget", 800),
        "estimated_tokens": 0,
        "truncated": False,
        "focus": None,
        "ranking": {"algorithm": "pagerank+weighted-indegree", "files_considered": 10},
        "files": [],
        "relationships": [],
        "warnings": [],
    }
    payload.update(overrides)
    return payload


def _file(index: int, symbols: int = 2):
    return {
        "path": f"src/file_{index:03d}.py",
        "score": round(1.0 - index / 100, 4),
        "rank": index + 1,
        "reasons": ["central"],
        "symbols": [
            {"name": f"symbol_{index}_{n}", "type": "Function", "line": n + 1, "score": 1.0, "in": 1, "out": 0}
            for n in range(symbols)
        ],
    }


def _relationship(index: int):
    return {
        "from": "src/file_000.py::symbol_0_0",
        "to": f"src/file_{index:03d}.py::symbol_{index}_0",
        "type": "CALLS",
        "count": 1,
        "_source_path": "src/file_000.py",
        "_source_name": "symbol_0_0",
        "_source_line": 1,
        "_target_path": f"src/file_{index:03d}.py",
        "_target_name": f"symbol_{index}_0",
        "_target_line": 1,
    }


def test_estimate_is_monotonic_and_cautious():
    assert estimate_tokens("") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("a" * 400) == 100


def _word_proxy(text: str) -> int:
    """One token per identifier run / punctuation char (audit proxy)."""
    return len(re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\sA-Za-z0-9_]", text))


def _meets_estimate_floor(text: str) -> bool:
    return (
        estimate_tokens(text) >= max(1, math.ceil(len(text) / 4))
        and estimate_tokens(text) >= _word_proxy(text)
    )


@pytest.mark.parametrize("text", [
    "get_repository_map",
    "getRepositoryMap",
    "AbstractFactoryImplementationWithConfigurationProvider",
    "src/codegraphcontext/tools/repository_map.py",
    '{"files":[{"path":"a.py","symbols":[{"name":"auth","in":12,"out":4}]}]}',
    "def authenticate(user, configuration_provider, optional_timeout_seconds):",
    "日本語の関数名",
    "🚀" * 20,
    "café_naïve_résumé",
    "    \n\t   ",
    "x" * 500,
])
def test_estimate_is_never_below_chars_over_four_or_the_word_proxy(text):
    assert _meets_estimate_floor(text)


def test_estimate_distinguishes_unicode_from_ascii():
    assert estimate_tokens("日本語の関数名") >= 7
    assert estimate_tokens("🚀" * 20) >= 20
    assert estimate_tokens("日本語") > estimate_tokens("abc")


def test_declared_estimate_matches_the_final_serialization():
    records = [_file(i, symbols=3) for i in range(30)]
    relationships = [_relationship(i) for i in range(1, 6)]
    for budget in (256, 300, 500, 1000, 4000, 20000):
        payload = select_budgeted_records(
            _base(budget=budget), records, relationships, budget,
            max_files=30, considered_symbols=90, considered_files=500,
        )
        assert payload["estimated_tokens"] == payload_tokens(payload), budget
        assert payload_tokens(payload) <= budget, budget


@pytest.mark.parametrize("budget", [255, 0, -1, True, "4000", 1.5])
def test_helper_rejects_invalid_budgets(budget):
    with pytest.raises(RepositoryMapError) as error:
        select_budgeted_records(_base(), [], [], budget)
    assert error.value.code == "invalid_budget"


def test_helper_accepts_an_integral_float_budget():
    payload = select_budgeted_records(_base(budget=4000), [], [], 4000.0)
    assert payload["budget"] == 4000


def test_serialization_is_compact_and_round_trips():
    payload = {"repository": "/repo", "files": [{"path": "a.py"}]}
    text = serialize_map(payload)
    assert '": ' not in text and ", " not in text
    assert json.loads(text) == payload
    assert payload_tokens(payload) == estimate_tokens(text)


def test_budget_never_exceeds_the_hard_ceiling():
    records = [_file(i) for i in range(30)]
    payload = select_budgeted_records(_base(), records, [], budget=400, max_files=30)
    assert payload_tokens(payload) <= 400
    assert payload["estimated_tokens"] <= 400
    assert payload["truncated"] is True
    assert payload["omitted"]["files"] > 0


def test_whole_records_are_selected_from_the_ranked_order():
    records = [_file(i) for i in range(6)]
    payload = select_budgeted_records(_base(), records, [], budget=2000, max_files=3)
    assert [entry["path"] for entry in payload["files"]] == [record["path"] for record in records[:3]]
    assert [entry["rank"] for entry in payload["files"]] == [1, 2, 3]


def test_relationship_is_dropped_when_its_target_symbol_was_not_selected():
    records = [_file(0)]
    payload = select_budgeted_records(
        _base(), records, [_relationship(1)], budget=1200, max_files=1, max_relationships=5
    )
    assert payload["relationships"] == []


def test_relationship_is_kept_when_both_endpoints_are_selected():
    records = [_file(0), _file(1)]
    payload = select_budgeted_records(
        _base(), records, [_relationship(1)], budget=2000, max_files=2, max_relationships=5
    )
    assert len(payload["relationships"]) == 1
    assert payload["relationships"][0]["type"] == "CALLS"
    assert "_source_path" not in payload["relationships"][0]


def test_relationship_budget_is_respected():
    records = [_file(i) for i in range(6)]
    relationships = [_relationship(i) for i in range(1, 6)]
    payload = select_budgeted_records(
        _base(), records, relationships, budget=1500, max_files=6, max_relationships=2
    )
    assert len(payload["relationships"]) <= 2
    assert payload_tokens(payload) <= 1500


def test_header_larger_than_budget_raises_instead_of_overflowing():
    huge = _base(repository="/repo/" + "x" * 5000)
    with pytest.raises(RepositoryMapError) as error:
        select_budgeted_records(huge, [], [], budget=MIN_BUDGET, max_files=1)
    assert error.value.code == "invalid_budget"
    assert error.value.details["budget"] == MIN_BUDGET


def test_omitted_counts_describe_the_selection():
    records = [_file(i) for i in range(10)]
    payload = select_budgeted_records(
        _base(), records, [], budget=500, max_files=10, considered_symbols=20
    )
    assert payload["omitted"]["files"] == 10 - len(payload["files"])
    assert payload["omitted"]["symbols"] == 20 - sum(len(entry["symbols"]) for entry in payload["files"])


def test_selection_stops_probing_after_repeated_rejections(monkeypatch):
    import codegraphcontext.tools.repository_map as module

    calls = {"count": 0}
    original = module.payload_tokens

    def counted(payload):
        calls["count"] += 1
        return original(payload)

    monkeypatch.setattr(module, "payload_tokens", counted)
    records = [_file(i) for i in range(500)]
    payload = select_budgeted_records(_base(), records, [], 400, max_files=20)
    assert payload["files"]
    assert calls["count"] < len(records), "selection must not serialize once per remaining file"


def test_selection_is_deterministic():
    records = [_file(i) for i in range(8)]
    first = select_budgeted_records(_base(), records, [], budget=600, max_files=8)
    second = select_budgeted_records(_base(), records, [], budget=600, max_files=8)
    assert serialize_map(first) == serialize_map(second)
