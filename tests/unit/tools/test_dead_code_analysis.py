"""Dead-code analysis defects (#600, #1559).

The two implementations — `CodeFinder.find_dead_code` and the report
generator's `_section_dead_code` — each got something the other got wrong,
so the same repository produced different answers depending on which
surface you asked.
"""

from __future__ import annotations

import inspect

from codegraphcontext.tools import report_generator
from codegraphcontext.tools.code_finder import _ENTRY_POINT_NAMES, CodeFinder


def _query_src() -> str:
    return inspect.getsource(CodeFinder.find_dead_code)


# --------------------------------------------------------------- #600
def test_caller_pattern_is_not_restricted_to_function_nodes():
    """A JS module-level call is persisted as a File-sourced edge.

    `writer.py` has an explicit `caller_label == "File"` branch producing
    `(:File)-[:CALLS]->(:Function)`. Restricting the caller to
    `(caller:Function)` ignored those edges, so any JS function called only at
    module level was reported dead — the report generator's query already got
    this right with an anonymous caller.
    """
    src = _query_src()
    assert "OPTIONAL MATCH (caller)-[:CALLS|HEURISTIC_CALLS]->(func)" in src
    assert "(caller:Function)-[:CALLS" not in src, "still ignores File-sourced callers"


def test_caller_filter_tolerates_nodes_without_is_dependency():
    """File nodes reached as callers may not carry `is_dependency`; a bare
    equality test would drop them again through the back door."""
    src = _query_src()
    assert "caller.is_dependency IS NULL OR caller.is_dependency = false" in src


# --------------------------------------------------------------- #1559 (1)
def test_entry_point_names_match_whole_names_not_substrings():
    """`name CONTAINS 'main'` also excluded `domain_check`, `remainder` and
    `maintain_index`, hiding genuinely unused code with no way to tell."""
    src = _query_src()
    # The query is an f-string, so the source carries the placeholder rather
    # than the rendered list.
    assert "toLower(func.name) IN {_ENTRY_POINT_NAMES_CYPHER}" in src, "must match whole names"
    for bad in (
        "func.name CONTAINS 'main'",
        "toLower(func.name) CONTAINS 'application'",
        "toLower(func.name) CONTAINS 'entry'",
    ):
        assert bad not in src, f"substring filter still present: {bad}"


def test_names_that_merely_contain_an_entry_point_word_are_not_excluded():
    """The exclusion list is exact, so these are still analyzed."""
    lowered = {n.lower() for n in _ENTRY_POINT_NAMES}
    for name in ("domain_check", "remainder", "maintain_index", "entry_count", "runner"):
        assert name not in lowered, f"{name} must not be treated as an entry point"


# --------------------------------------------------------------- #1559 (4)
def test_report_generator_applies_the_same_exclusions():
    """The report had no name exclusions at all, so every dunder and `test_*`
    appeared as dead code in CGC_REPORT.md while the CLI filtered them out."""
    src = inspect.getsource(report_generator._section_dead_code)
    assert "_ENTRY_POINT_NAMES_CYPHER" in src, "must share the CLI's exclusion list"
    for guard in ("STARTS WITH 'test_'", "STARTS WITH '__'", "<module>"):
        assert guard in src, f"report query missing guard: {guard}"


def test_both_implementations_use_an_anonymous_caller():
    """Having agreed on exclusions, they must also agree on the caller shape."""
    report_src = inspect.getsource(report_generator._section_dead_code)
    assert "NOT ()-[:CALLS|HEURISTIC_CALLS]->(fn)" in report_src
    assert "(caller)-[:CALLS|HEURISTIC_CALLS]->(func)" in _query_src()


# --------------------------------------------------------------- #1857
def test_markup_selectors_excluded_from_dead_code():
    """CSS selectors are stored as Function nodes (tools/languages/css.py) but
    are never called, so every one of them was reported as dead code.

    The CSS parser does NOT set a per-item ``lang`` field — the nodes have
    ``lang = None``.  A lang-based IN-list check would silently exclude every
    null-lang node because Cypher evaluates ``NOT (null IN ['css', 'html'])``
    as null, which is falsy.  The fix uses path extension, which is always set.
    The dead-code query must call ``_markup_filter`` for both the main query
    and the low-confidence (--show-all) query.
    """
    src = _query_src()
    assert "_markup_filter" in src, "must call _markup_filter to exclude markup nodes"
    # Both the main query and the low-confidence (--show-all) query exclude them.
    assert src.count("_markup_filter") >= 2, "both queries must exclude markup nodes"


def test_report_generator_also_excludes_markup_selectors():
    """The report is the other dead-code surface and must agree, or CGC_REPORT.md
    would still list every CSS selector as unused."""
    src = inspect.getsource(report_generator._section_dead_code)
    assert "_markup_filter" in src, "report query must also call _markup_filter"



# --------------------------------------------------------------- #1559 (3)
def test_cli_forwards_the_path_argument_as_repo_scope():
    """`analyze dead-code .` used to drop the path, so results spanned every
    repository in the database."""
    from codegraphcontext.cli import main as cli_main

    src = inspect.getsource(cli_main.analyze_dead_code)
    assert "repo_path=repo_path" in src, "path must be forwarded as repo scope"
    assert "not yet implemented" not in src


# --------------------------------------------------------------- #1559 (2)
def test_cli_help_does_not_claim_classes_are_analyzed():
    """The query matches `(func:Function)` only; the help said 'and classes'."""
    from codegraphcontext.cli import main as cli_main

    doc = inspect.getdoc(cli_main.analyze_dead_code) or ""
    assert "classes" not in doc.lower(), "help still claims classes are analyzed"


def test_find_dead_code_parameterizes_exclude_decorated_with():
    """Decorator exclusions must be passed as Cypher parameters, not interpolated."""
    from unittest.mock import MagicMock

    mock_session = MagicMock()
    mock_result = MagicMock()
    mock_result.data.return_value = []
    mock_session.run.return_value = mock_result

    mock_driver = MagicMock()
    mock_driver.session.return_value.__enter__.return_value = mock_session
    mock_driver.session.return_value.__exit__.return_value = False

    mock_db_manager = MagicMock()
    mock_db_manager.get_driver.return_value = mock_driver
    mock_db_manager.get_backend_type.return_value = "neo4j"

    finder = CodeFinder(mock_db_manager)
    patterns = ["route", "app.get('x')", "foo\\bar'baz"]
    finder.find_dead_code(exclude_decorated_with=patterns, include_low_confidence=True)

    assert mock_session.run.call_count == 2
    for call in mock_session.run.call_args_list:
        cypher = call.args[0]
        kwargs = call.kwargs
        assert "app.get" not in cypher
        assert "foo\\bar" not in cypher
        for idx, pattern in enumerate(patterns):
            param_name = f"exclude_decorator_{idx}"
            assert f"${param_name}" in cypher
            assert kwargs[param_name] == pattern
