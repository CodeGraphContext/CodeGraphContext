"""Of the binary operators, only `&&`, `||` and `??` add a branch. JS/TS ternaries, cases and for...in/of do too."""

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser

JS = """
function area(w, h) { return w * h + 2 * (w + h); }
function both(a, b) { return a && b; }
function fallback(a) { return a ?? 1; }
function loop(n) {
  for (let i = 0; i < n; i++) {
    if (i > 2 || n < 1) { return i; }
  }
}
"""

C = """
int area(int w, int h) { return w * h + 2 * (w + h); }
int both(int a, int b) { return a && b; }
void loop(int n) {
  for (int i = 0; i < n; i++) {
    if (i > 2 || n < 1) { return; }
  }
}
"""

GO = """package m

func label(n string) string { return "a && b" + n + "c || d" }
func same(a, b, c bool) bool { return (a && b) == c }
func both(a, b bool) bool { return a && b }
"""


@pytest.mark.parametrize(
    ("language", "filename", "code", "expected"),
    [
        ("javascript", "m.js", JS, {"area": 1, "both": 2, "fallback": 2, "loop": 4}),
        ("typescript", "m.ts", JS, {"area": 1, "both": 2, "fallback": 2, "loop": 4}),
        ("tsx", "m.tsx", JS, {"area": 1, "both": 2, "fallback": 2, "loop": 4}),
        ("c", "m.c", C, {"area": 1, "both": 2, "loop": 4}),
        ("go", "m.go", GO, {"label": 1, "same": 2, "both": 2}),
    ],
)
def test_only_logical_operators_add_complexity(tmp_path, language, filename, code, expected):
    path = tmp_path / filename
    path.write_text(code, encoding="utf-8")

    functions = TreeSitterParser(language).parse(path)["functions"]

    assert {f["name"]: f["cyclomatic_complexity"] for f in functions} == expected


BRANCHES = """
function pick(a) { return a ? 1 : 2; }
function kind(n) {
  switch (n) {
    case 1: return "one";
    case 2: return "two";
    default: return "many";
  }
}
function each(items) { for (const item of items) { item(); } }
function keys(obj) { for (const key in obj) { key(); } }
"""


@pytest.mark.parametrize(
    ("language", "filename"), [("javascript", "m.js"), ("typescript", "m.ts"), ("tsx", "m.tsx")]
)
def test_js_ternaries_cases_and_for_in_loops_add_complexity(tmp_path, language, filename):
    path = tmp_path / filename
    path.write_text(BRANCHES, encoding="utf-8")

    functions = TreeSitterParser(language).parse(path)["functions"]

    # A switch counts once and once more per case, as in C.
    assert {f["name"]: f["cyclomatic_complexity"] for f in functions} == {
        "pick": 2, "kind": 4, "each": 2, "keys": 2,
    }
