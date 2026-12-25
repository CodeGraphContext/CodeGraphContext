"""Issue #1940: bare calls to JS/TS runtime globals link to repository namesakes.

``new Promise(...)``, ``setTimeout(...)`` and ``parseInt(...)`` in a file that
neither imports the name nor declares it at module level reach the runtime's
global. They used to resolve by name to a function nested in another file's
IIFE, to a method of an unrelated class, or, in the same file, to a polyfill
nested in an IIFE (a CALLS edge at 0.95). Such calls now make no edge.

A name counts as bound only if the caller's file imports it or declares it at
module level; a declaration nested in a function or IIFE does not bind it for
code outside that function. Only names on a curated list of ECMAScript and Web
API globals are affected. (#1922 covers the INHERITS counterpart, such as
``extends Error``.)
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.js_runtime_globals import (
    JS_RUNTIME_GLOBALS,
    js_module_bound_names,
)
from codegraphcontext.tools.languages.javascript import (
    JavascriptTreeSitterParser,
    pre_scan_javascript,
)
from codegraphcontext.tools.languages.typescript import (
    TypescriptTreeSitterParser,
    pre_scan_typescript,
)
from codegraphcontext.utils.tree_sitter_manager import get_tree_sitter_manager


# The repro from the issue.
ISSUE_FILES = {
    "web/scheduler.js": """\
export function planRestock(items) {
    const waits = items.map((it) => new Promise((resolve) => setTimeout(resolve, it.delay)));
    const qty = parseInt(items[0].qty, 10);
    const index = new Map();
    return [waits, qty, index];
}
""",
    "web/legacy_shim.js": """\
(function (root) {
    function Promise(executor) {
        this.executor = executor;
    }
    function setTimeout(fn, ms) {
        return fn;
    }
    root.Shim = { Promise: Promise, setTimeout: setTimeout };
})(this);
""",
    "web/number_utils.js": """\
export class NumberFormat {
    parseInt(text) {
        return Number(text) | 0;
    }
}
""",
    "web/vendor_bundle.js": """\
(function () {
    function Promise(executor) {
        this.executor = executor;
    }
    window.Promise = window.Promise || Promise;
})();

function loadCatalog(url) {
    return new Promise(function (resolve) { resolve(url); });
}
""",
}

# Names the caller's file does bind keep resolving to the repository definition.
BOUND_FILES = {
    "app/timers.js": """\
export function setTimeout(fn, ms) {
    return fn;
}
""",
    "app/collections.js": """\
export class Map {
    constructor() { this.items = []; }
}
""",
    "app/uses_import.js": """\
import { setTimeout as delay } from "./timers.js";
import { Map } from "./collections.js";

export function schedule(fn) {
    const store = new Map();
    return [delay(fn, 5), store];
}
""",
    "app/own_promise.js": """\
function Promise(executor) {
    this.executor = executor;
}

export function wrap(fn) {
    return new Promise(fn);
}
""",
    "app/own_parse.js": """\
const parseFloat = (text) => Number(text);

export function readPrice(text) {
    return parseFloat(text);
}
""",
    "app/window_call.js": """\
export function later(fn) {
    return window.setTimeout(fn, 10);
}
""",
}

TS_FILES = {
    "src/shim.ts": """\
namespace Legacy {
    export function parseInt(text: string): number {
        return 0;
    }
}

class Registry {
    Map(): void {}
}
""",
    "src/loader.ts": """\
export function load(text: string): Map<string, number> {
    const seen = new Map<string, number>();
    seen.set(text, parseInt(text, 10));
    return seen;
}
""",
}


def _wrapper(language: str):
    manager = get_tree_sitter_manager()
    wrapper = MagicMock()
    wrapper.language_name = language
    wrapper.language = manager.get_language_safe(language)
    wrapper.parser = manager.create_parser(language)
    return wrapper


def _index(tmp_path, files, language="javascript"):
    wrapper = _wrapper(language)
    parser_cls, pre_scan = (
        (JavascriptTreeSitterParser, pre_scan_javascript)
        if language == "javascript"
        else (TypescriptTreeSitterParser, pre_scan_typescript)
    )
    paths = []
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        paths.append(path)
    file_data = []
    for path in paths:
        parsed = parser_cls(wrapper).parse(path)
        assert "error" not in parsed
        # the indexer hands the parser's whole result to the resolver
        file_data.append({**parsed, "path": path.resolve().as_posix(), "repo_path": tmp_path.resolve().as_posix()})
    return file_data, pre_scan(paths, wrapper)


def _resolve(file_data, imports_map):
    diagnostics = []
    groups = build_function_call_groups(file_data, imports_map, diagnostics=diagnostics)
    return [edge for group in groups for edge in group], diagnostics


def _edges(edges, caller, called):
    return [
        (Path(e["called_file_path"]).name, e.get("called_line_number"), e["confidence"])
        for e in edges
        if e.get("caller_name") == caller and e["called_name"] == called
    ]


@pytest.fixture
def issue_index(tmp_path):
    return _resolve(*_index(tmp_path, ISSUE_FILES))


@pytest.mark.parametrize(
    "caller, called, wrong_target",
    [
        # HEURISTIC_CALLS 0.25 to functions nested in another file's IIFE
        ("planRestock", "Promise", ("legacy_shim.js", 2)),
        ("planRestock", "setTimeout", ("legacy_shim.js", 5)),
        # HEURISTIC_CALLS 0.25 to a method of an unrelated class
        ("planRestock", "parseInt", ("number_utils.js", 2)),
        # CALLS 0.95 to a polyfill nested in an IIFE of the same file
        ("loadCatalog", "Promise", ("vendor_bundle.js", 2)),
    ],
)
def test_runtime_global_call_links_to_no_repository_namesake(issue_index, caller, called, wrong_target):
    edges, diagnostics = issue_index

    assert _edges(edges, caller, called) == []
    assert all(
        (Path(e["called_file_path"]).name, e.get("called_line_number")) != wrong_target
        for e in edges
    )
    assert any(
        d["reason"] == "js_runtime_global"
        and d["caller_name"] == caller
        and d["full_call_name"].removeprefix("new ").startswith(called)
        for d in diagnostics
    )


def test_new_map_with_no_repository_map_emits_no_payload(issue_index):
    # It used to reach the writer as an unresolved tier-9 payload that matched no node.
    edges, _ = issue_index
    assert _edges(edges, "planRestock", "Map") == []


def test_names_the_file_binds_keep_resolving(tmp_path):
    edges, diagnostics = _resolve(*_index(tmp_path, BOUND_FILES))

    # imported under an alias, and imported under its own name
    assert [t[:2] for t in _edges(edges, "schedule", "setTimeout")] == [("timers.js", 1)]
    assert [t[:2] for t in _edges(edges, "schedule", "Map")] == [("collections.js", 1)]
    # declared at module level in the caller's own file: a function and a const arrow
    assert _edges(edges, "wrap", "Promise") == [("own_promise.js", 1, 0.95)]
    assert [t[:2] for t in _edges(edges, "readPrice", "parseFloat")] == [("own_parse.js", 1)]
    # none of these is reported as a runtime global
    assert not [d for d in diagnostics if d["reason"] == "js_runtime_global"
                and d["caller_name"] in ("schedule", "wrap", "readPrice")]


def test_member_call_on_a_global_object_is_not_treated_as_bare(tmp_path):
    _, diagnostics = _resolve(*_index(tmp_path, BOUND_FILES))
    assert not [d for d in diagnostics if d["reason"] == "js_runtime_global" and d["caller_name"] == "later"]


def test_typescript_runtime_globals_with_type_arguments(tmp_path):
    edges, diagnostics = _resolve(*_index(tmp_path, TS_FILES, language="typescript"))

    assert _edges(edges, "load", "Map") == []
    assert _edges(edges, "load", "parseInt") == []
    reported = {d["full_call_name"] for d in diagnostics if d["reason"] == "js_runtime_global"}
    assert any(name.startswith("new Map<string, number>") for name in reported)
    assert any(name.startswith("parseInt(") for name in reported)


def test_module_scope_names_lists_only_top_level_bindings(tmp_path):
    path = tmp_path / "scope.js"
    path.write_text("""\
import fallback, { setTimeout as delay, Map } from "./timers.js";
import * as shims from "./shims.js";
export function exported() {}
export default class Widget {}
export const { parseInt, nested: { parseFloat: pf } } = numbers;
var legacy = 1, [first, ...rest] = list;
class Local {
    Promise() {}
}
function outer() {
    function Promise() {}
    const fetch = () => null;
}
(function () {
    function setInterval() {}
})();
if (ready) {
    function blockScoped() {}
}
""")
    parsed = JavascriptTreeSitterParser(_wrapper("javascript")).parse(path)
    assert parsed["module_scope_names"] == sorted([
        "fallback", "delay", "Map", "shims", "exported", "Widget", "parseInt", "pf",
        "legacy", "first", "rest", "Local", "outer",
    ])


@pytest.mark.parametrize("language", ["javascript", "typescript"])
def test_a_function_of_the_surrounding_scope_is_not_the_global(tmp_path, language):
    extension = "js" if language == "javascript" else "ts"
    source = """\
export function useDialog() {
    async function open() {}
    const print = () => null;
    onMounted(() => {
        open();
        print();
    });
}
function follow(url) {
    open(url);
}
"""
    methods = """\
export function useLinks() {
    return {
        open() {
            open("https://example.com");
        },
        print: () => {
            print();
        },
    };
}
"""
    files = {f"dialog.{extension}": source, f"links.{extension}": methods}
    edges, diagnostics = _resolve(*_index(tmp_path, files, language))
    called = {
        (e["caller_name"], e["called_name"], e["called_line_number"])
        for e in edges
        if e["called_name"] in ("open", "print")
    }
    assert called == {("useDialog", "open", 2), ("useDialog", "print", 3)}
    reported = [d["line_number"] for d in diagnostics if d["reason"] == "js_runtime_global"]
    assert reported == [10, 4, 7]


def test_file_data_without_module_scope_names_falls_back_conservatively():
    # Another pipeline or an older cache: everything not placed in a named scope
    # counts as bound, so nothing the file might define is skipped as a global.
    file_data = {
        "functions": [
            {"name": "Promise", "context": None, "class_context": None},
            {"name": "inner", "context": "outer", "class_context": None},
            {"name": "parseInt", "context": "NumberFormat", "class_context": "NumberFormat"},
        ],
        "classes": [{"name": "Map", "context": None}],
        "variables": [{"name": "fetch", "context": None, "class_context": None}],
    }
    assert js_module_bound_names(file_data) == {"Promise", "Map", "fetch"}
    assert js_module_bound_names({**file_data, "module_scope_names": ["Map"]}) == {"Map"}


def test_curated_list_has_the_issue_names_and_no_user_style_names():
    assert {"Promise", "setTimeout", "parseInt", "Map"} <= JS_RUNTIME_GLOBALS
    assert not {"require", "module", "exports", "process", "Buffer", "render", "init"} & JS_RUNTIME_GLOBALS
