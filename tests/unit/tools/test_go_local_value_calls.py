"""Bare calls must respect the block where a Go function value is bound (#2061)."""

from pathlib import Path

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.languages.go import pre_scan_go


def _calls(tmp_path, body, library="func run() {}", package="demo"):
    main, lib = tmp_path / "main.go", tmp_path / "lib.go"
    main.write_text("package demo\n" + body)
    lib.write_text(f"package {package}\n" + library)
    parser = TreeSitterParser("go")
    parsed = [{**parser.parse(path), "repo_path": str(tmp_path)} for path in (main, lib)]
    edges = build_function_call_groups(parsed, pre_scan_go([main, lib], parser))[0]
    return sorted(
        (e["line_number"], Path(e["called_file_path"]).name, e["called_line_number"])
        for e in edges if e["called_name"] == "run"
    )


@pytest.mark.parametrize("declaration", ["run := func() {}", "var run = func() {}", "_, run := 1, func() {}"])
def test_literal_in_one_function_is_invisible_to_its_sibling(tmp_path, declaration):
    assert _calls(tmp_path, f"""func byLocal() {{
    {declaration}
    run()
}}
func byPackage() {{ run() }}
""") == [(4, "main.go", 3), (6, "lib.go", 2)]


def test_package_function_in_same_file_and_nested_scopes(tmp_path):
    assert _calls(tmp_path, """func run() {}
func caller() {
    run()
    run := func() {}
    {
        run := func() {}
        run()
    }
    run()
}
""", library="") == [(4, "main.go", 2), (8, "main.go", 7), (10, "main.go", 5)]


@pytest.mark.parametrize("body", [
    "run := fn; run()",
    "var run = fn; run()",
    "if run := fn; true { run() }",
    "for _, run := range []func(){fn} { run() }",
])
def test_opaque_bindings_do_not_fall_through_to_a_package_namesake(tmp_path, body):
    assert _calls(tmp_path, f"""func local(fn func()) {{ {body} }}
func sibling() {{ run() }}
""") == [(3, "lib.go", 2)]


def test_scope_starts_after_initializer_and_ends_at_block_boundary(tmp_path):
    assert _calls(tmp_path, """func caller() {
    if run := run(); true { run() }
    run()
}
""", library="func run() func() { return func() {} }") == [(3, "lib.go", 2), (4, "lib.go", 2)]


@pytest.mark.parametrize(("library", "package"), [("", "demo"), ("func run() {}", "demo_test")])
def test_no_package_target_does_not_make_a_literal_visible(tmp_path, library, package):
    assert _calls(tmp_path, """func first() {
    run := func() {}
    run()
}
func second() { run() }
""", library, package) == [(4, "main.go", 3)]


def test_receiver_call_is_not_a_local_value_call(tmp_path):
    path = tmp_path / "main.go"
    path.write_text("package demo\nfunc f(fn func(), obj T) { run := fn; run(); obj.run() }")
    calls = TreeSitterParser("go").parse(path)["function_calls"]
    assert [c["full_name"] for c in calls if c.get("calls_local_value")] == ["run"]
    assert [c["full_name"] for c in calls if not c.get("calls_local_value")] == ["obj.run"]


def test_assignment_to_an_existing_local_updates_the_visible_literal(tmp_path):
    assert _calls(tmp_path, """func caller(fn func()) {
    var run func()
    run = func() {}
    run()
    run = fn
    run()
}
""") == [(5, "main.go", 4)]


def test_nested_block_may_shadow_a_parameter(tmp_path):
    assert _calls(tmp_path, """func caller(run func()) {
    {
        run := func() {}
        run()
    }
    run()
}
""") == [(5, "main.go", 4)]
