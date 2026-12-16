"""Regressions found in public project audits, with explicit semantic targets."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.indexing.discovery import discover_files_to_index
from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups, detect_lang_from_path
from codegraphcontext.tools.indexing.resolution.imports import build_resolved_import_links
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


def parse(root, lang, name, source):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    fd = TreeSitterParser(lang).parse(path)
    assert "error" not in fd
    fd["repo_path"] = str(root)
    return fd


@pytest.mark.parametrize("lang,suffix", [("javascript", "js"), ("typescript", "ts"), ("tsx", "tsx")])
def test_private_methods_generator_ownership_and_call_targets(tmp_path, lang, suffix):
    fd = parse(
        tmp_path,
        lang,
        "case." + suffix,
        "class Queue {\n #compact() { return 1; }\n run() { return this.#compact(); }\n}\n"
        "function* values() { yield helper(); }\nfunction helper() { return 1; }\n"
        "const entries = function*() { yield helper(); };\n",
    )
    functions = {f["name"]: f for f in fd["functions"]}
    assert {"#compact", "run", "values", "helper", "entries"} <= functions.keys()
    assert functions["#compact"]["class_context"] == "Queue"
    groups = build_function_call_groups([fd], {})
    rows = [row for group in groups for row in group]
    assert any(r.get("caller_name") == "run" and r.get("called_name") == "#compact" for r in rows)
    assert {r.get("caller_name") for r in rows if r.get("called_name") == "helper"} >= {"values", "entries"}


@pytest.mark.parametrize("lang,suffix", [("javascript", "js"), ("typescript", "ts"), ("tsx", "tsx")])
def test_member_calls_do_not_become_local_namesakes(tmp_path, lang, suffix):
    fd = parse(
        tmp_path,
        lang,
        "case." + suffix,
        "import Queue from 'external-queue';\nconst queue = new Queue();\n"
        "function enqueue(item) { queue.enqueue(item); }\n"
        "function direct(item) { enqueue(item); }\n"
        "function consume(obj) { obj?.enqueue?.(1); }\n"
        "function argument(x) { return direct({nested: x.value}); }\n",
    )
    groups = build_function_call_groups([fd], {})
    rows = [row for group in groups for row in group]
    assert not any(r.get("caller_name") in {"enqueue", "consume"} and r.get("called_name") == "enqueue" for r in rows)
    assert any(r.get("caller_name") == "direct" and r.get("called_name") == "enqueue" for r in rows)
    assert any(r.get("caller_name") == "argument" and r.get("called_name") == "direct" for r in rows)


def test_typescript_overload_and_ambient_signatures_are_declarations(tmp_path):
    fd = parse(
        tmp_path,
        "typescript",
        "api.ts",
        "export declare function work(x: string): number;\n"
        "class Service {\n work(x: string): number;\n work(x: number): number;\n work(x: any) { return 1; }\n}\n",
    )
    assert [(f["name"], f["line_number"]) for f in fd["functions"]] == [
        ("work", 1),
        ("work", 3),
        ("work", 4),
        ("work", 5),
    ]
    assert all(f["class_context"] == "Service" for f in fd["functions"][1:])


def test_es_imports_preserve_module_and_reexport_definition_targets(tmp_path):
    files = [
        parse(
            tmp_path,
            "typescript",
            "impl.ts",
            "export class Box {}\nexport function helper() {}\nexport const VALUE = 42;\n",
        ),
        parse(tmp_path, "typescript", "barrel.ts", "export {Box, helper as publicHelper, VALUE} from './impl.js';\n"),
        parse(
            tmp_path,
            "typescript",
            "use.ts",
            "import {Box, publicHelper as h, VALUE} from './barrel.js';\n"
            "import * as ns from './impl.js';\nimport {nope} from './impl.js';\n"
            "import {helper} from 'external-package';\n",
        ),
        parse(tmp_path, "typescript", "decoy.ts", "export function nope() {}\n"),
    ]
    links, symbols = build_resolved_import_links(files)
    use = str(tmp_path / "use.ts")
    assert {r["target_path"] for r in links if r["source_path"] == use} == {
        str(tmp_path / "barrel.ts"),
        str(tmp_path / "impl.ts"),
    }
    assert {(r["target_label"], r["target_name"], r["target_path"]) for r in symbols if r["source_path"] == use} == {
        ("Class", "Box", str(tmp_path / "impl.ts")),
        ("Function", "helper", str(tmp_path / "impl.ts")),
        ("Variable", "VALUE", str(tmp_path / "impl.ts")),
    }


def test_ts_emitted_extensions_and_js_runtime_extensions_have_distinct_precedence(tmp_path):
    files = [
        parse(tmp_path, "typescript", "impl.ts", "export class Box {}\n"),
        parse(tmp_path, "javascript", "impl.js", "export class Box {}\n"),
        parse(tmp_path, "typescript", "ts-use.ts", "import {Box} from './impl.js';\n"),
        parse(tmp_path, "javascript", "js-use.js", "import {Box} from './impl.js';\n"),
    ]
    links, _ = build_resolved_import_links(files)
    pairs = {(Path(r["source_path"]).name, Path(r["target_path"]).name) for r in links}
    assert pairs == {("ts-use.ts", "impl.ts"), ("js-use.js", "impl.js")}


@pytest.mark.parametrize(
    "suffix,lang,source,name",
    [
        (".cc", "cpp", "int helper() { return 1; }", "helper"),
        (".cxx", "cpp", "int helper() { return 1; }", "helper"),
        (".C", "cpp", "int helper() { return 1; }", "helper"),
        (".hxx", "cpp", "int helper() { return 1; }", "helper"),
        (".kts", "kotlin", "fun helper() = 1", "helper"),
        (".t", "perl", "sub helper { return 1; }", "helper"),
        (".psgi", "perl", "sub helper { return 1; }", "helper"),
    ],
)
def test_source_aliases_survive_discovery_prescan_and_language_filter(tmp_path, suffix, lang, source, name):
    # Initialize only the parser registry; a unit test should not start a database.
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(GraphBuilder, "create_schema", lambda self: None)
        builder = GraphBuilder(MagicMock(), MagicMock(), MagicMock())
    path = tmp_path / ("control" + suffix)
    path.write_text(source)
    assert builder.parsers[suffix] == lang
    assert detect_lang_from_path(str(path)) == lang
    files, _ = discover_files_to_index(tmp_path, supported_extensions=set(builder.parsers))
    assert path in files
    imports = pre_scan_for_imports(files, builder.parsers, builder.get_parser)
    assert str(path.resolve()) in imports[name]


def test_go_method_receiver_and_parameter_types_are_lexically_scoped(tmp_path):
    fd = parse(
        tmp_path,
        "go",
        "control.go",
        "package control\ntype Alpha struct{}\ntype Beta struct{}\n"
        "func (a *Alpha) ping() {}\nfunc (b *Beta) ping() {}\n"
        "func (a *Alpha) run() { a.ping(); { a := Beta{}; a.ping() }; a.ping() }\n"
        "func other(b *Beta) { b.ping() }\n",
    )
    calls = [c for c in fd["function_calls"] if c["name"] == "ping"]
    assert [c["inferred_obj_type"] for c in calls] == ["Alpha", "Beta", "Alpha", "Beta"]
    groups = build_function_call_groups([fd], {})
    rows = [r for g in groups for r in g if r.get("called_name") == "ping"]
    assert any(r.get("caller_name") == "run" and r.get("called_context") == "Alpha" for r in rows)
    assert any(r.get("caller_name") == "other" and r.get("called_context") == "Beta" for r in rows)


def test_go_interface_method_is_not_a_type_or_other_package_namesake(tmp_path):
    interface = parse(tmp_path, "go", "api.go", "package control\ntype Routes interface { Routes() int }\n")
    caller = parse(tmp_path, "go", "use.go", "package control\nfunc run(r Routes) int { return r.Routes() }\n")
    decoy = parse(tmp_path, "go", "other/other.go", "package other\nfunc Routes() int { return 1 }\n")
    assert any(f["name"] == "Routes" and f["class_context"] == "Routes" for f in interface["functions"])
    groups = build_function_call_groups([interface, caller, decoy], {"Routes": [interface["path"], decoy["path"]]})
    rows = [r for g in groups for r in g if r.get("caller_name") == "run"]
    assert len(rows) == 1, rows
    assert rows[0]["called_file_path"] == interface["path"]
    assert rows[0]["called_line_number"] == 2
    assert rows[0]["target_label"] == "Function"


def test_go_package_alias_uses_module_identity_and_not_basename(tmp_path):
    (tmp_path / "go.mod").write_text("module example.com/project\ngo 1.24\n")
    target = parse(tmp_path, "go", "internal/api.go", "package actual\nfunc Serve() {}\n")
    use = parse(
        tmp_path,
        "go",
        "use.go",
        'package control\nimport api "example.com/project/internal"\nimport other "external/internal"\n'
        "func Serve() {}\nfunc run() { api.Serve(); other.Serve() }\n",
    )
    groups = build_function_call_groups([use, target], {"Serve": [target["path"], use["path"]]})
    rows = [r for g in groups for r in g if r.get("caller_name") == "run" and r.get("called_name") == "Serve"]
    assert len(rows) == 1, rows
    assert rows[0]["called_file_path"] == target["path"]


@pytest.mark.parametrize(
    "lang,files,expected",
    [
        (
            "c",
            {
                "main.c": '#include "api.h"\n#include <system.h>\n',
                "api.h": "int helper(void);\n",
                "system.h": "int external(void);\n",
            },
            "api.h",
        ),
        (
            "cpp",
            {
                "main.cpp": '#include "api.hxx"\n#include <system.hxx>\n',
                "api.hxx": "int helper();\n",
                "system.hxx": "int external();\n",
            },
            "api.hxx",
        ),
        (
            "ruby",
            {
                "main.rb": "require_relative './helper'\nrequire 'decoy'\n",
                "helper.rb": "def helper; 1; end\n",
                "decoy.rb": "def external; 1; end\n",
            },
            "helper.rb",
        ),
        (
            "dart",
            {
                "main.dart": "import './helper.dart';\nimport 'package:decoy/decoy.dart';\n",
                "helper.dart": "int helper() => 1;\n",
                "decoy.dart": "int external() => 1;\n",
            },
            "helper.dart",
        ),
        (
            "solidity",
            {"Main.sol": 'import {Helper} from "./Helper.sol";\n', "Helper.sol": "contract Helper {}\n"},
            "Helper.sol",
        ),
    ],
)
def test_explicit_path_imports_bind_only_indexed_local_sources(tmp_path, lang, files, expected):
    data = [parse(tmp_path, lang, name, source) for name, source in files.items()]
    links, _ = build_resolved_import_links(data)
    source = str(tmp_path / next(iter(files)))
    assert {r["target_path"] for r in links if r["source_path"] == source} == {str(tmp_path / expected)}
    links, _ = build_resolved_import_links([fd for fd in data if fd["path"] != str(tmp_path / expected)])
    assert not any(r["source_path"] == source for r in links)


def test_cpp_inline_struct_methods_retain_their_owner(tmp_path):
    fd = parse(
        tmp_path,
        "cpp",
        "mutex.hxx",
        "struct Mutex { void lock() {} void unlock() {} };\nstruct Other { void lock() {} };\n",
    )
    assert [(f["name"], f.get("class_context")) for f in fd["functions"]] == [
        ("lock", "Mutex"),
        ("unlock", "Mutex"),
        ("lock", "Other"),
    ]


def test_sfc_and_browser_asset_imports_preserve_file_dependencies(tmp_path):
    files = [
        parse(tmp_path, "javascript", "main.js", "import App from './App.svelte';\n"),
        parse(tmp_path, "svelte", "App.svelte", "<script>let x = 1;</script><div>{x}</div>\n"),
        parse(tmp_path, "html", "index.html", '<link rel="stylesheet" href="./theme.css?v=1">\n'),
        parse(tmp_path, "css", "theme.css", '@import "./base.css";\n'),
        parse(tmp_path, "css", "base.css", ".panel { color: red; }\n"),
    ]
    links, symbols = build_resolved_import_links(files)
    assert {(Path(r["source_path"]).name, Path(r["target_path"]).name) for r in links} == {
        ("main.js", "App.svelte"),
        ("index.html", "theme.css"),
        ("theme.css", "base.css"),
    }
    assert not symbols


@pytest.mark.parametrize("lang,suffix", [("javascript", "js"), ("typescript", "ts"), ("tsx", "tsx")])
def test_es_callable_aliases_reexports_and_lexical_shadowing(tmp_path, lang, suffix):
    impl = parse(tmp_path, lang, "impl." + suffix, "export function helper() { return 1; }\n")
    barrel = parse(tmp_path, lang, "barrel." + suffix, "export {helper as work} from './impl.js';\n")
    use = parse(
        tmp_path,
        lang,
        "use." + suffix,
        "import {work as h} from './barrel.js';\nimport * as ns from './barrel.js';\n"
        "function run() { return h() + ns.work(); }\n"
        "function shadow() { const h = () => 2; return h(); }\n"
        "function param(h) { return h(); }\n",
    )
    groups = build_function_call_groups([impl, barrel, use], {"helper": [impl["path"]]})
    rows = [r for g in groups for r in g]
    positives = [r for r in rows if r.get("caller_name") == "run" and r.get("called_name") == "helper"]
    assert len(positives) == 2, rows
    assert all(r["called_file_path"] == impl["path"] for r in positives)
    assert not any(r.get("caller_name") in {"shadow", "param"} and r.get("called_name") == "helper" for r in rows)
    assert any(
        r.get("caller_name") == "shadow" and r.get("called_name") == "h" and r.get("called_file_path") == use["path"]
        for r in rows
    )


@pytest.mark.parametrize("lang,suffix", [("javascript", "js"), ("typescript", "ts"), ("tsx", "tsx")])
def test_named_callbacks_and_assigned_named_expression_callers(tmp_path, lang, suffix):
    fd = parse(
        tmp_path,
        lang,
        "callbacks." + suffix,
        "function helper() {}\nfunction outer() {\n"
        "  consume(function callback() { helper(); });\n"
        "  const bound = function internal() { helper(); };\n"
        "  return bound;\n}\n",
    )
    assert {"helper", "outer", "callback", "bound"} <= {f["name"] for f in fd["functions"]}
    assert "internal" not in {f["name"] for f in fd["functions"]}
    groups = build_function_call_groups([fd], {})
    rows = [r for g in groups for r in g]
    assert {r.get("caller_name") for r in rows if r.get("called_name") == "helper"} == {"callback", "bound"}


@pytest.mark.parametrize("lang,suffix", [("javascript", "js"), ("typescript", "ts"), ("tsx", "tsx")])
def test_object_function_properties_are_declarations_and_callers(tmp_path, lang, suffix):
    fd = parse(
        tmp_path,
        lang,
        "object." + suffix,
        "function helper(x) { return x; }\nconst service = {\n"
        " work: x => helper(x),\n 'other': function internal(x) { return helper(x); }\n};\n",
    )
    functions = {f["name"]: f for f in fd["functions"]}
    assert functions["work"]["args"] == ["x"]
    assert functions["other"]["args"] == ["x"]
    groups = build_function_call_groups([fd], {})
    rows = [r for g in groups for r in g]
    assert {r.get("caller_name") for r in rows if r.get("called_name") == "helper"} == {"work", "other"}


def test_typescript_interface_signatures_keep_their_type_owner(tmp_path):
    fd = parse(tmp_path, "typescript", "api.ts", "export interface Storage { getItem(key: string): string; }\n")
    function = next(f for f in fd["functions"] if f["name"] == "getItem")
    assert function["class_context"] == "Storage"
    assert function["context"] == "Storage"
