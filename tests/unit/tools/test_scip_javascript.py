"""How scip-typescript is run for a JavaScript project, and how its output is completed."""

import json
from pathlib import Path

import pytest

from codegraphcontext.tools.indexing.resolution.scip_calls import attach_call_text, call_site_name, drop_answered_calls
from codegraphcontext.tools.indexing.resolution.scip_definitions import (
    add_parsed_definitions, follow_parsed_definitions,
)
from codegraphcontext.tools.languages.js_scip import scip_function_name
from codegraphcontext.tools.scip_indexer import ScipIndexer


def _command(project: Path, scratch: Path) -> list:
    return ScipIndexer()._build_command(
        "javascript", "scip-typescript", project, scratch / "index.scip", scratch_dir=scratch)


@pytest.fixture
def dirs(tmp_path):
    project, scratch = tmp_path / "project", tmp_path / "scratch"
    project.mkdir()
    scratch.mkdir()
    return project, scratch


@pytest.mark.parametrize("left_behind", [False, True])
def test_a_project_without_settings_gets_a_config_that_takes_javascript(dirs, left_behind):
    project, scratch = dirs
    (project / "index.d.ts").touch()
    if left_behind:  # by scip-typescript --infer-tsconfig, in an earlier run
        (project / "tsconfig.json").write_text("{}\n")
    before = sorted(project.iterdir())
    config = scratch / "tsconfig.json"
    assert _command(project, scratch) == [
        "scip-typescript", "index", str(config), "--output", str(scratch / "index.scip")]
    settings = json.loads(config.read_text())
    assert settings["compilerOptions"]["allowJs"] is True
    assert settings["include"] == [f"{project.resolve().as_posix()}/**/*"]
    assert sorted(project.iterdir()) == before


def test_a_project_with_settings_keeps_them(dirs):
    project, scratch = dirs
    (project / "tsconfig.json").write_text('{"include": ["src"]}')
    assert _command(project, scratch) == ["scip-typescript", "index", "--output", str(scratch / "index.scip")]
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("descriptor, name", [
    ("run().", "run"), ("Box#open().", "open"), ("Box#open(+1).", "open"), ("Box#`<constructor>`().", "constructor"),
    ("Box#`<get>size`().", "size"), ("Box#`<set>size`().", "size"), ("Box#`#grow`().", "#grow"),
    ("Box#`<get>#size`().", "#size"), ("Box#`a``b`().", "a`b"), ("$().", "$"),
    ("arrow.", None), ("Box#", None), ("decl0:", None), ("run().(x)", None),
])
def test_function_names_are_those_in_the_source(descriptor, name):
    assert scip_function_name(f"scip-typescript npm p 1.0.0 src/`a.js`/{descriptor}") == name


@pytest.mark.parametrize("call, name", [
    ({"name": "run", "full_name": "a.b(c).run(d(1), ')')"}, "run"), ({"name": "run", "full_name": "a.run"}, "run"),
    ({"name": "Foo", "full_name": "new p.Foo<Bar<T>>"}, "Foo"), ({"name": "run"}, "run"),
])
def test_the_site_of_a_call_is_named_without_its_arguments(call, name):
    assert call_site_name(call) == name


A, B, D = "/r/a.js", "/r/b.js", "/r/b.d.ts"


def _function(name, line, end=None, **extra):
    return {"name": name, "line_number": line, "end_line": end or line, **extra}


def _call(name, line, context=None):
    return {"name": name, "full_name": f"{name}(1)", "line_number": line, "context": context or (None, None, None)}


def _edge(name, line, path=B, ref=5):
    return {"callee_file": path, "callee_name": name, "callee_line": line, "ref_line": ref, "caller_file": A,
            "caller_symbol": "x", "caller_name": "wrong", "caller_line": 1}


def _files(sites, calls=(), functions=(), others=None, lang="javascript"):
    edges = [t for targets in sites.values() for t in targets if isinstance(t, dict)]
    return {
        A: {"path": A, "call_path_scip": A, "lang": lang, "functions": list(functions), "function_calls": list(calls),
            "call_sites_scip": sites, "function_calls_scip": edges, "module_level_calls_scip": []},
        **{path: {"path": path, "lang": "javascript", "functions": fns} for path, fns in (others or {}).items()},
    }


def test_two_calls_on_one_line_keep_their_own_callers():
    first, second = _edge("run", 1), _edge("run", 1)
    functions = [_function("f", 5), _function("g", 5)]
    files = _files({(5, "run"): [first, second]}, [_call("run", 5, ("f", "arrow_function", 5)),
                                                    _call("run", 5, ("g", "arrow_function", 5))], functions)
    follow_parsed_definitions(files)
    assert [e["caller_name"] for e in files[A]["function_calls_scip"]] == ["f", "g"]


def test_a_call_tree_sitter_did_not_read_starts_at_the_innermost_function():
    inner, outside = _edge("run", 1, ref=5), _edge("run", 1, ref=30)
    files = _files({(5, "run"): [inner], (30, "run"): [outside]}, (), [_function("f", 2, 9), _function("g", 4, 6)])
    follow_parsed_definitions(files)
    assert [(e["caller_name"], e["caller_line"]) for e in files[A]["function_calls_scip"]] == [("g", 4)]
    assert files[A]["module_level_calls_scip"] == [outside] and outside["caller_symbol"] is None


@pytest.mark.parametrize("functions, expected", [
    ([_function("run", 7)], [(B, 7)]),                          # the function it declares
    ([_function("exports", 1)], []),                            # not certain: left to the resolver
    ([_function("run", 7), _function("run", 9)], []),
    (None, [(D, 3)]),                                           # no source here, only the declaration
])
def test_a_call_of_a_declaration_goes_to_the_source_beside_it(functions, expected):
    files = _files({(5, "run"): [_edge("run", 3, D)]}, others={} if functions is None else {B: functions})
    follow_parsed_definitions(files)
    edges = files[A]["function_calls_scip"] + files[A]["module_level_calls_scip"]
    assert [(e["callee_file"], e["callee_line"]) for e in edges] == expected


def test_other_languages_are_left_alone():
    files = _files({(5, "run"): [_edge("run", 3, D)]}, functions=[_function("f", 1, 9)], lang="java")
    follow_parsed_definitions(files)
    assert files[A]["function_calls_scip"][0]["caller_name"] == "wrong"
    add_parsed_definitions(files[A], {"functions": [_function("g", 2)]})
    assert [f["name"] for f in files[A]["functions"]] == ["f"]


def test_parsed_functions_complete_those_of_the_index():
    known = _function("f", 1, docstring="from SCIP", class_context=None)
    file_data = {"lang": "typescript", "functions": [known, _function("only_scip", 3)]}
    add_parsed_definitions(file_data, {
        "functions": [_function("f", 1, 8, docstring=None, class_context="C"), _function("g", 5)],
        "classes": [_function("C", 1, 9)],
    })
    assert [f["name"] for f in file_data["functions"]] == ["f", "only_scip", "g"]
    assert (known["end_line"], known["docstring"], known["class_context"]) == (8, "from SCIP", "C")
    assert [c["name"] for c in file_data["classes"]] == ["C"]


def test_scip_replaces_a_guess_whose_text_has_arguments():
    edge = _edge("run", 1)
    files = _files({(5, "run"): [edge]}, [_call("run", 5)])
    attach_call_text(files)
    assert edge["full_call_name"] == "run(1)"
    guess = {"caller_file_path": A, "line_number": 5, "full_call_name": "run(1)", "called_name": "run",
             "called_file_path": A, "called_line_number": 44}
    assert drop_answered_calls([[guess]], files, {(A, 5, "run"): [(B, "run", 1)]}) == [[]]
