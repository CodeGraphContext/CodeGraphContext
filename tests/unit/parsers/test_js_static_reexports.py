import pytest

from codegraphcontext.tools.indexing.persistence.writer import build_import_rows
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.inheritance import build_inheritance_and_csharp_files
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


@pytest.mark.parametrize("language,suffix", [("javascript", "js"), ("typescript", "ts"), ("tsx", "tsx")])
def test_static_reexports_reach_import_edges(tmp_path, language, suffix):
    path = tmp_path / f"index.{suffix}"
    path.write_text(
        "import { local } from './ordinary';\n"
        "export { local };\n"
        "export { helper as h, default as d, value } from './lib';\n"
        "export * from './all';\n"
        "export * as ns from './namespace';\n"
        "export {} from './side-effect';\n"
        "export { 'x-y' as 'public-name' } from './quoted';\n",
        encoding="utf-8",
    )
    parsed = TreeSitterParser(language).parse(path)
    rows = build_import_rows(parsed["imports"], parsed["lang"])
    edges = sorted((r["line_number"], r["name"], r["imported_name"], r["alias"]) for r in rows)
    assert edges == [
        (1, "./ordinary", "local", ""),
        (3, "./lib", "default", "d"),
        (3, "./lib", "helper", "h"),
        (3, "./lib", "value", ""),
        (4, "./all", "*", ""),
        (5, "./namespace", "*", "ns"),
        (6, "./side-effect", "./side-effect", ""),
        (7, "./quoted", "x-y", "public-name"),
    ]


def test_reexport_alias_does_not_bind_local_calls_or_bases(tmp_path, monkeypatch):
    monkeypatch.setattr("codegraphcontext.tools.indexing.resolution.calls.get_config_value", lambda key: None)
    parser = TreeSitterParser("javascript")
    lib = tmp_path / "lib.js"
    lib.write_text("export function helper() {}\nexport class Base {}\n", encoding="utf-8")
    barrel = tmp_path / "index.js"
    barrel.write_text(
        "import { helper as bound } from './lib';\n"
        "export { helper as h, Base as PublicBase } from './lib';\n"
        "export function caller() {\n  bound();\n  h();\n}\n"
        "class Child extends PublicBase {}\n",
        encoding="utf-8",
    )
    files = [parser.parse(p) for p in (lib, barrel)]
    imports_map = {"helper": [lib.as_posix()], "Base": [lib.as_posix()]}
    edges, *_ = build_function_call_groups(files, imports_map)
    calls_to_lib = [
        (e["line_number"], e["called_name"]) for e in edges
        if e["caller_name"] == "caller" and e["called_file_path"] == lib.as_posix()
    ]
    assert calls_to_lib == [(4, "helper")]
    bases, _ = build_inheritance_and_csharp_files(files, imports_map)
    assert [(b["parent_name"], b["resolved_parent_file_path"]) for b in bases] == [
        ("PublicBase", "__external__")
    ]


@pytest.mark.parametrize("language,suffix", [("typescript", "ts"), ("tsx", "tsx")])
def test_type_reexports_are_module_dependencies(tmp_path, language, suffix):
    path = tmp_path / f"types.{suffix}"
    path.write_text("export type { T as Public } from './model';\n", encoding="utf-8")
    parsed = TreeSitterParser(language).parse(path)
    rows = build_import_rows(parsed["imports"], parsed["lang"])
    assert [(r["name"], r["imported_name"], r["alias"]) for r in rows] == [("./model", "T", "Public")]


@pytest.mark.parametrize("reverse", [False, True])
def test_same_line_reexport_preserves_existing_import_alias(tmp_path, reverse):
    path = tmp_path / "compact.js"
    statements = ["import { f as local } from './lib';", "export { f as publicName } from './lib';"]
    path.write_text(" ".join(reversed(statements) if reverse else statements), encoding="utf-8")
    parsed = TreeSitterParser("javascript").parse(path)
    rows = build_import_rows(parsed["imports"], parsed["lang"])
    assert [(r["name"], r["imported_name"], r["alias"]) for r in rows] == [("./lib", "f", "local")]
