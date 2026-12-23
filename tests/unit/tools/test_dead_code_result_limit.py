"""find_dead_code must not silently cap its own result set at 50.

`code_finder.py` ended its query with a hardcoded `LIMIT 50`, applied
*after* the decorator filter. Two things followed, both user-visible:

- The total was unobtainable. The most useful number about dead code --
  how much there is -- could not be retrieved at any call site.
- `exclude_decorated_with` appeared to do nothing. Rows removed by the
  filter were backfilled by the next ones in path order, so the returned
  count was 50 either way. On a real Android codebase the reporter
  measured 7,141 dead functions capped to 50, and a filter that genuinely
  removed 6,086 false positives presenting as a no-op.

The cap also starved the pagination the handler already had:
`analysis_handlers.find_dead_code` reads `TOOL_RESULT_LIMITS` and sets
`truncated`/`result_limit`, but never saw more than 50 rows, so raising
the configured limit above 50 changed nothing.

Drives the real parser -> writer -> query chain, because the defect is in
what the query returns rather than in how any single row is built. See
issue #1606.
"""
from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.utils.tree_sitter_manager import get_tree_sitter_manager

kuzu = pytest.importorskip("kuzu")

from codegraphcontext.core.database_kuzu import KuzuDBManager  # noqa: E402
from codegraphcontext.tools.handlers.analysis_handlers import (  # noqa: E402
    find_dead_code as find_dead_code_handler,
)
from codegraphcontext.tools.languages.kotlin import (  # noqa: E402
    KotlinTreeSitterParser,
)

# Comfortably above the old hardcoded cap, and split so that filtering by
# the annotation leaves a count that is neither 50 nor the unfiltered total
# -- otherwise a still-capped result could coincide with a correct one.
TOTAL_DEAD = 70
ANNOTATED_DEAD = 30


def _source() -> str:
    lines = ["package a", ""]
    for i in range(TOTAL_DEAD):
        if i < ANNOTATED_DEAD:
            lines.append("@Marker")
        lines.append(f"fun deadFunction{i:03d}() {{")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


def _kotlin_parser() -> KotlinTreeSitterParser:
    manager = get_tree_sitter_manager()
    wrapper = MagicMock()
    wrapper.language_name = "kotlin"
    wrapper.language = manager.get_language_safe("kotlin")
    wrapper.parser = manager.create_parser("kotlin")
    return KotlinTreeSitterParser(wrapper)


@pytest.fixture
def finder(tmp_path):
    manager = KuzuDBManager(str(tmp_path / "db"))
    try:
        driver = manager.get_driver()
        writer = GraphWriter(driver)
        repo_path = tmp_path / "repo"
        repo_path.mkdir()
        writer.add_repository_to_graph(repo_path)

        source = repo_path / "Dead.kt"
        source.write_text(_source(), encoding="utf-8")
        file_data = _kotlin_parser().parse(source)
        writer.add_file_to_graph(
            file_data, repo_path.name, {}, repo_path_str=str(repo_path)
        )

        yield CodeFinder(manager)
    finally:
        manager.close_driver()


def test_all_dead_functions_are_returned_not_just_the_first_fifty(finder):
    result = finder.find_dead_code()

    names = {r["function_name"] for r in result["potentially_unused_functions"]}
    assert len(names) == TOTAL_DEAD


def test_total_is_reported(finder):
    """The count is the headline number and was previously unobtainable."""
    result = finder.find_dead_code()

    assert result["total_count"] == TOTAL_DEAD


def test_decorator_filter_actually_reduces_the_result(finder):
    """The symptom that made the cap visible.

    With the cap in place both calls returned 50, so the filter looked
    inert. The filtered count must be the genuine remainder.
    """
    unfiltered = finder.find_dead_code()
    filtered = finder.find_dead_code(exclude_decorated_with=["Marker"])

    assert unfiltered["total_count"] == TOTAL_DEAD
    assert filtered["total_count"] == TOTAL_DEAD - ANNOTATED_DEAD
    filtered_names = {r["function_name"] for r in filtered["potentially_unused_functions"]}
    assert len(filtered_names) == TOTAL_DEAD - ANNOTATED_DEAD


def test_explicit_limit_pages_the_result_but_keeps_the_true_total(finder):
    """A caller-supplied limit bounds the page, not the count."""
    result = finder.find_dead_code(limit=10)

    assert len(result["potentially_unused_functions"]) == 10
    assert result["total_count"] == TOTAL_DEAD


def test_handler_reports_total_and_truncation(finder, monkeypatch):
    """The handler already had TOOL_RESULT_LIMITS plumbing; the cap starved it.

    `total_count` must survive to the tool response unconditionally --
    a count that appears only when truncated is nearly as unusable as no
    count at all.
    """
    monkeypatch.setenv("TOOL_RESULT_LIMITS", "{}")
    response = find_dead_code_handler(finder)

    assert response["success"] is True
    assert response["results"]["total_count"] == TOTAL_DEAD
    # Default configured limit for this tool is 50, so 70 rows truncate.
    assert response["truncated"] is True
    assert response["result_limit"] == 50
    assert len(response["results"]["potentially_unused_functions"]) == 50


def test_handler_honors_per_call_result_limit(finder, monkeypatch):
    """MCP callers can request fewer or more rows per call up to the ceiling (#1924)."""
    monkeypatch.setenv("TOOL_RESULT_LIMITS", "{}")

    default = find_dead_code_handler(finder)
    small = find_dead_code_handler(finder, result_limit=10)
    exact = find_dead_code_handler(finder, result_limit=TOTAL_DEAD)
    above_total = find_dead_code_handler(finder, result_limit=100)
    clamped_default = find_dead_code_handler(finder, result_limit=500)

    assert len(small["results"]["potentially_unused_functions"]) == 10
    assert small["truncated"] is True
    assert small["result_limit"] == 10
    assert small["results"]["total_count"] == TOTAL_DEAD
    assert "result_limit_requested" not in small

    assert len(exact["results"]["potentially_unused_functions"]) == TOTAL_DEAD
    assert exact["truncated"] is False
    assert exact["result_limit"] == TOTAL_DEAD
    assert exact["results"]["total_count"] == TOTAL_DEAD
    assert (
        small["results"]["potentially_unused_functions"]
        == default["results"]["potentially_unused_functions"][:10]
    )
    assert (
        default["results"]["potentially_unused_functions"]
        == exact["results"]["potentially_unused_functions"][:50]
    )

    assert len(above_total["results"]["potentially_unused_functions"]) == TOTAL_DEAD
    assert above_total["truncated"] is False
    assert above_total["result_limit"] == 100
    assert "result_limit_requested" not in above_total

    # Built-in default ceiling for find_dead_code is 200.
    assert len(clamped_default["results"]["potentially_unused_functions"]) == TOTAL_DEAD
    assert clamped_default["truncated"] is False
    assert clamped_default["result_limit"] == 200
    assert clamped_default["result_limit_requested"] == 500
    assert "200" in clamped_default["result_limit_notice"]
    assert "execute_cypher_query" in clamped_default["result_limit_notice"]

    # Configurable ceiling via TOOL_RESULT_LIMITS["find_dead_code_max"].
    monkeypatch.setenv("TOOL_RESULT_LIMITS", '{"find_dead_code": 20, "find_dead_code_max": 35}')
    clamped_custom = find_dead_code_handler(finder, result_limit=60)
    assert len(clamped_custom["results"]["potentially_unused_functions"]) == 35
    assert clamped_custom["truncated"] is True
    assert clamped_custom["result_limit"] == 35
    assert clamped_custom["result_limit_requested"] == 60
    assert clamped_custom["results"]["total_count"] == TOTAL_DEAD
    assert (
        clamped_custom["results"]["potentially_unused_functions"]
        == exact["results"]["potentially_unused_functions"][:35]
    )

    # Configured ceiling is never lower than the configured default.
    monkeypatch.setenv("TOOL_RESULT_LIMITS", '{"find_dead_code": 60, "find_dead_code_max": 10}')
    floor_clamped = find_dead_code_handler(finder, result_limit=80)
    assert len(floor_clamped["results"]["potentially_unused_functions"]) == 60
    assert floor_clamped["truncated"] is True
    assert floor_clamped["result_limit"] == 60
    assert floor_clamped["result_limit_requested"] == 80


@pytest.mark.parametrize("bad_limit", [0, -1, True, False, 1.0, "10", None])
def test_handler_rejects_invalid_result_limit(bad_limit):
    mock_finder = MagicMock()
    response = find_dead_code_handler(mock_finder, result_limit=bad_limit)

    assert "error" in response
    assert "result_limit" in response["error"]
    assert "success" not in response
    mock_finder.find_dead_code.assert_not_called()


def test_same_line_functions_order_deterministically_for_prefix_paging(tmp_path, monkeypatch):
    """Two unused functions on the same line must still produce a stable prefix."""
    monkeypatch.setenv("TOOL_RESULT_LIMITS", "{}")
    manager = KuzuDBManager(str(tmp_path / "db"))
    try:
        driver = manager.get_driver()
        with driver.session() as session:
            for name in ("zebra", "alpha"):
                session.run(
                    "CREATE (:Function {uid: $uid, name: $name, path: '/repo/one_line.py', "
                    "line_number: 1, is_dependency: false})",
                    uid=f"{name}:/repo/one_line.py:1",
                    name=name,
                )
        finder = CodeFinder(manager)
        first = find_dead_code_handler(finder, result_limit=1)
        both = find_dead_code_handler(finder, result_limit=2)

        assert [r["function_name"] for r in both["results"]["potentially_unused_functions"]] == [
            "alpha",
            "zebra",
        ]
        assert first["results"]["potentially_unused_functions"] == both["results"]["potentially_unused_functions"][:1]
        assert first["truncated"] is True
        assert both["truncated"] is False
    finally:
        manager.close_driver()
