"""The callback pre-pass of build_function_call_groups, resolved in memory (no database).

The pre-pass looked callees and callbacks up by name across every language: a
Python ``reg(handler)`` produced edges into JavaScript (and into CSS selector
"functions"). Both the callee and the callback candidates must now be
language-compatible with the call site.
"""

from __future__ import annotations

import tracemalloc
from pathlib import Path
from typing import Dict, List, Tuple

from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

EXT = {".c": "c", ".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "tsx", ".css": "css"}


class _Builder:
    def __init__(self):
        self.parsers: Dict[str, TreeSitterParser] = {}

    def get_parser(self, ext):
        lang = EXT.get(ext)
        if lang and lang not in self.parsers:
            self.parsers[lang] = TreeSitterParser(lang)
        return self.parsers.get(lang)


def _resolve(tmp_path: Path, tree: Dict[str, str]) -> List[Tuple[str, str, str, str, int]]:
    """(caller file, call text, callee name, callee file, tier) of every resolved call."""
    root = tmp_path / "repo"
    for rel, text in tree.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    files = sorted((root / rel for rel in tree), key=lambda p: p.as_posix())
    b = _Builder()
    imports_map = pre_scan_for_imports(files, EXT.keys(), b.get_parser)
    data = []
    for f in files:
        d = b.get_parser(f.suffix).parse(f, False)
        d["repo_path"] = str(root)
        data.append(d)
    base = root.resolve().as_posix() + "/"
    out = []
    for group in build_function_call_groups(data, imports_map, None):
        for r in group:
            out.append((r["caller_file_path"].replace(base, ""), r.get("full_call_name"), r["called_name"],
                        r["called_file_path"].replace(base, ""), r["resolution_tier"]))
    return sorted(out)


def test_callbacks_stay_in_the_call_sites_language(tmp_path):
    rows = _resolve(tmp_path, {
        "py/app.py": "def handler():\n    pass\n\ndef reg(fn):\n    fn()\n\ndef go():\n    reg(handler)\n",
        "js/app.js": "function handler() {}\nfunction reg(fn) { fn(); }\nfunction go() { reg(handler); }\n",
        "js/only.js": "function jsOnly(fn) { fn(); }\nfunction onlyCb() {}\n",
        "py/caller.py": "def use():\n    jsOnly(onlyCb)\n",
        "css/site.css": ".handler { color: red; }\n",
    })
    callback_edges = {(c, name, path) for c, call, name, path, tier in rows if tier == 3}
    assert ("py/app.py", "handler", "py/app.py") in callback_edges          # same language: kept
    assert ("js/app.js", "handler", "js/app.js") in callback_edges
    for caller, _, target in callback_edges:
        assert Path(caller).suffix == Path(target).suffix, callback_edges
    # a Python call cannot pass a JavaScript function to a JavaScript function
    assert not any(c == "js/only.js" for c, _, _ in callback_edges), callback_edges


def test_callback_candidates_are_filtered_by_the_call_sites_language(tmp_path):
    """The callee is in the call site's language; the callback name exists only in
    another language: no edge (the callback filter, apart from the callee filter)."""
    rows = _resolve(tmp_path, {
        "py/app.py": "def reg(fn):\n    fn()\n\ndef go():\n    reg(onlyJsCb)\n",
        "js/cb.js": "function onlyJsCb() {}\n",
    })
    assert not [r for r in rows if r[2] == "onlyJsCb"], rows


def test_a_callback_passed_at_many_call_sites_makes_one_edge(tmp_path):
    """Every call site that passes the same callback names the same target."""
    sites = "".join(f"def go{i}():\n    reg(handler)\n\n" for i in range(20))
    rows = _resolve(tmp_path, {
        "app.py": "def handler():\n    pass\n\ndef other():\n    pass\n\ndef reg(fn):\n    fn()\n\n"
        + sites + "def last():\n    reg(other)\n",
    })
    assert [r[2] for r in rows if r[4] == 3] == ["handler", "other"], rows


def test_parameters_that_are_never_called_take_no_memory(tmp_path):
    """`f(a, b)` with functions named `f`, `a` and `b` all over the repository: the names
    pair up into callbacks nobody calls, which took gigabytes on a large one."""
    tree = {f"callers/m{i}.py": "def f(a, b):\n    pass\n\ndef go():\n    f(a, b)\n" for i in range(50)}
    tree.update({f"names/n{i}.py": "def a():\n    pass\n\ndef b():\n    pass\n" for i in range(50)})
    tracemalloc.start()
    try:
        rows = _resolve(tmp_path, tree)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert not [r for r in rows if r[4] == 3], rows
    assert peak < 8 * 1024 * 1024


def test_a_c_function_of_the_file_is_not_the_one_of_another(tmp_path):
    walk = "static void walk(int n, void (*f)(int)) {{ f(n); }}\nstatic void {0}(int n) {{}}\nvoid run_{0}(void) {{ walk(1, {0}); }}\n"
    edges = _resolve(tmp_path, {"a.c": walk.format("one"), "b.c": walk.format("two")})
    assert {(caller, called, target) for caller, _, called, target, tier in edges if called in ("one", "two")} == {
        ("a.c", "one", "a.c"),
        ("b.c", "two", "b.c"),
    }


def test_constructor_parameter_receives_the_local_class(tmp_path):
    rows = _resolve(tmp_path, {
        "models.ts": "export class Load {}\n"
                     "export function convertValues(Ctor: any) { return new Ctor(); }\n"
                     "export function build() { return convertValues(Load); }\n",
        "api/Service.js": "export function Load(arg) { return window.go.api.Service.Load(arg); }\n",
    })
    assert [row for row in rows if row[1] == "new Ctor()"] == [
        ("models.ts", "new Ctor()", "Load", "models.ts", 3),
    ]


def test_callback_argument_is_a_binding_in_the_callers_module(tmp_path):
    rows = _resolve(tmp_path, {
        "unrelated.js": "export function handler() {}\nexport function unknown() {}\n",
        "actions.ts": "export function save() {}\n",
        "app.ts": "import { save as handler } from './actions';\n"
                  "function invoke(fn: any) { fn(); }\n"
                  "function run(unknown: any) { invoke(handler); invoke(unknown); }\n",
    })
    assert [row for row in rows if row[1] == "fn()"] == [
        ("app.ts", "fn()", "save", "actions.ts", 3),
    ]


def test_imported_constructor_helper_does_not_bind_another_module(tmp_path):
    helper = "export function convertValues(Ctor: any) { return new Ctor(); }\n"
    rows = _resolve(tmp_path, {
        "chosen.ts": helper,
        "unrelated.ts": helper,
        "caller.ts": "import { convertValues as convert } from './chosen';\n"
                     "export class Load {}\n"
                     "export function build() { return convert(Load); }\n",
    })
    assert [r for r in rows if r[1] == "new Ctor()" and r[2] == "Load"] == [
        ("chosen.ts", "new Ctor()", "Load", "caller.ts", 3),
    ]


def test_shadowed_constructor_argument_does_not_pick_the_module_class(tmp_path):
    rows = _resolve(tmp_path, {
        "app.ts": "export class Load {}\n"
                  "export function convertValues(Ctor: any) { return new Ctor(); }\n"
                  "export function build(Load: any) { return convertValues(Load); }\n"
                  "export function buildOther() { const Load = foreign(); return convertValues(Load); }\n",
    })
    assert all(r[2] != "Load" for r in rows if r[1] == "new Ctor()"), rows


def test_required_constructor_helper_keeps_its_module_binding(tmp_path):
    helper = "module.exports.convertValues = function convertValues(Ctor) { return new Ctor(); };\n"
    rows = _resolve(tmp_path, {
        "chosen.js": helper,
        "unrelated.js": helper,
        "caller.js": "const {convertValues: convert} = require('./chosen');\n"
                     "class Load {}\n"
                     "function build() { return convert(Load); }\n",
    })
    assert [r for r in rows if r[1] == "new Ctor()" and r[2] == "Load"] == [
        ("chosen.js", "new Ctor()", "Load", "caller.js", 3),
    ]
