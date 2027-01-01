"""Where SCIP resolved a call, its answer replaces the Tree-sitter guess for that call."""

import ast
from pathlib import Path

import pytest

import codegraphcontext.tools as tools
from codegraphcontext.tools.indexing.resolution.scip_calls import attach_call_text, drop_answered_calls, written_name
from codegraphcontext.tools.scip_indexer import CALLS_OUTSIDE, CALLS_UNKNOWN, ScipIndexParser, _language_hook, symbol_package

F = "/r/A.java"


@pytest.mark.parametrize("text, name", [
    ("run", "run"), ("a.b(c).run", "run"), ("this.run", "run"), ("new p.Foo", "Foo"), ("Foo<Bar<T>>", "Foo"),
    ("f::<u8>", "f"), ("Foo::bar", "bar"), ("$this->$go", "$go"), ("((Object[]) o).clone", "clone"), ("", ""), (None, ""),
])
def test_the_name_a_call_text_ends_with(text, name) -> None:
    assert written_name(text) == name


def _edge(name: str, line: int) -> dict:
    return {"callee_file": F, "callee_name": name, "callee_line": line}


def _row(called: str, called_line: int, line: int = 5, text: str = "x.run", path: str = F) -> dict:
    return {"caller_file_path": F, "line_number": line, "full_call_name": text, "called_name": called,
            "called_file_path": path, "called_line_number": called_line}


def _left(targets: list, written: list, *rows: dict) -> list:
    files = {
        F: {"call_path_scip": F, "call_sites_scip": {(5, "run"): targets}},
        "/r/B.java": {"call_path_scip": "/r/B.java"}, "/r/other/C.java": {},  # C: not in the index
    }
    groups = drop_answered_calls([list(rows), []], files, {(F, 5, "run"): written} if written else {})
    assert groups[1] == []
    return [(r["called_name"], r["called_line_number"], r["line_number"]) for r in groups[0]]


def test_every_guess_at_an_answered_call_goes() -> None:
    rows = [_row("run", 1), _row("run", 9), _row("run", 1, path="/r/B.java"), _row("other", 3)]
    assert _left([_edge("run", 1)], [(F, "run", 1)], *rows) == []


def test_other_calls_stay() -> None:
    rows = [_row("run", 9, line=6), _row("go", 2, text="x.go")]
    assert _left([_edge("run", 1)], [(F, "run", 1)], *rows) == [("run", 9, 6), ("go", 2, 5)]


def test_a_call_that_leaves_the_repository_reaches_nothing_in_it() -> None:
    assert _left([CALLS_OUTSIDE], [], _row("run", 1)) == []


def test_an_override_of_the_callee_stays() -> None:
    may_run = {**_row("run", 9), "may_run_instead": True}
    assert _left([_edge("run", 1)], [(F, "run", 1)], _row("run", 1), may_run) == [("run", 9, 5)]
    assert _left([CALLS_OUTSIDE], [], may_run) == [("run", 9, 5)]
    assert _left([_edge("run", 9)], [(F, "run", 9)], may_run) == []


def test_a_call_that_leaves_the_index_may_reach_a_file_it_does_not_cover() -> None:
    rows = [_row("run", 2, path="/r/B.java"), _row("run", 7, path="/r/other/C.java")]
    assert _left([CALLS_OUTSIDE], [], *rows) == [("run", 7, 5)]
    assert _left([_edge("run", 1)], [(F, "run", 1)], *rows) == []


def test_a_call_the_index_cannot_place_keeps_its_guess() -> None:
    assert _left([CALLS_UNKNOWN], [], _row("run", 1)) == [("run", 1, 5)]


def test_beside_an_unknown_call_only_the_repeated_edge_goes() -> None:
    rows = [_row("run", 1), _row("run", 9)]
    assert _left([_edge("run", 1), CALLS_UNKNOWN], [(F, "run", 1)], *rows) == [("run", 9, 5)]


def test_an_edge_that_was_not_written_replaces_nothing() -> None:
    assert _left([_edge("run", 1)], [], _row("run", 1)) == [("run", 1, 5)]


def test_call_text_and_arguments_follow_the_order_on_the_line() -> None:
    first, second = _edge("run", 1), _edge("run", 9)
    calls = [{"line_number": 5, "name": "run", "full_name": f"{o}.run", "args": [o]} for o in "ab"]
    attach_call_text({F: {"function_calls": calls, "call_sites_scip": {(5, "run"): [first, second]}}})
    assert [(e["full_call_name"], e["args"]) for e in (first, second)] == [("a.run", ["a"]), ("b.run", ["b"])]


def test_no_call_text_when_the_two_passes_count_differently() -> None:
    edge = _edge("run", 1)
    calls = [{"line_number": 5, "name": "run", "full_name": f"{o}.run"} for o in "ab"]
    attach_call_text({F: {"function_calls": calls, "call_sites_scip": {(5, "run"): [edge]}}})
    assert "full_call_name" not in edge


@pytest.mark.parametrize("symbol, package", [
    ("scip-java maven . . p/A#run().", "scip-java maven . . "),
    ("scip-java maven jdk 21 java/util/List#", "scip-java maven jdk 21 "),
    ("scip-python python my  pkg 1.0 `a b`/f().", "scip-python python my  pkg 1.0 "),
])
def test_the_package_of_a_symbol(symbol: str, package: str) -> None:
    assert symbol_package(symbol) == package


def test_languages_decide_about_bare_references_in_their_own_module() -> None:
    assert _language_hook("java", "is_call_reference")("::run)") is True
    assert _language_hook("python", "is_call_reference") is None
    assert _language_hook("no_such_language", "is_call_reference") is None
    assert ScipIndexParser._is_call("::run)", True, "java") and not ScipIndexParser._is_call(", xs)", True, "python")


def test_the_shared_call_edge_code_names_no_language() -> None:
    """A rule for one language belongs in languages/<lang>.py."""
    root = Path(tools.__file__).parent
    tree = ast.parse((root / "scip_indexer.py").read_text(encoding="utf-8"))
    is_call = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_is_call")
    shared = [is_call, ast.parse((root / "indexing/resolution/scip_calls.py").read_text(encoding="utf-8"))]
    assert not [n.value for t in shared for n in ast.walk(t) if isinstance(n, ast.Constant) and n.value in ("java", "kotlin")]
