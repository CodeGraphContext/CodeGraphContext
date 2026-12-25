"""`ns.fn()` follows a namespace import, or the export that stands for one, to the function of its module."""

import pytest

from codegraphcontext.tools.indexing.resolution import javascript_import_targets
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

LANGS = {".js": "javascript", ".ts": "typescript", ".vue": "vue"}
MODULES = {
    "src/rooms.ts": "export function open() {}\nexport function close() {}\n",
    # each has a function of the same name, which must not get the call
    "src/files.ts": "export function open() {}\n",
    "src/zoom.ts": "export class Zoom { open() {} }\n",
}
INDEX = 'import * as Rooms from "./rooms";\nimport * as Files from "./files";\nexport { Files, Rooms };\n'


def _calls(root, files, caller="src/app.ts"):
    """(file, function) of every call edge from *caller*, and the reasons why others have none"""
    base, data, diagnostics = root.resolve(), [], []
    for rel, text in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for rel in files:
        path = base / rel
        if path.suffix in LANGS:
            data.append(TreeSitterParser(LANGS[path.suffix]).parse(path, False, index_source=False))
            data[-1]["repo_path"] = str(base)
    groups = build_function_call_groups(data, {}, None, diagnostics=diagnostics)
    edges = [e for group in groups for e in group if e["caller_file_path"] == (base / caller).as_posix()]
    found = {(e["called_file_path"].removeprefix(f"{base.as_posix()}/"), e["called_name"]) for e in edges}
    found = {(path, name) for path, name in found if path != caller}  # a call without a target names its own file
    return found, {d["reason"] for d in diagnostics}


@pytest.mark.parametrize(
    "statement, call",
    [
        ('import * as rooms from "./rooms";', "rooms.open()"),
        ('import * as rooms from "./rooms";', "await rooms.open()"),
        ('import * as rooms from "./rooms";', "rooms?.open?.(1)"),
        ('import * as rooms from "./rooms";', "rooms\n    .open<string>(1).then(() => 1)"),
        ('import { Rooms } from "./index";', "Rooms.open()"),
        ('import { Rooms as R } from ".";', "R.open()"),
        ('import * as all from "./index";', "all.Rooms.open()"),
        ('import { Rooms } from "./barrel";', "Rooms.open()"),
        ('import { Named } from "./barrel";', "Named.open()"),
        ('import { Again } from "./barrel";', "Again.open()"),
        ('import { inner } from "./barrel";', "inner.Rooms.open()"),
    ],
)
def test_a_call_through_a_namespace(tmp_path, statement, call):
    files = {
        **MODULES,
        "src/index.ts": INDEX,
        "src/barrel.ts": (
            'export * from "./index";\nexport * as Named from "./rooms";\nexport { Rooms as Again } from "./index";\n'
            'export * as inner from "./index";\n'
        ),
        "src/app.ts": f"{statement}\nexport async function go() {{\n  {call};\n}}\n",
    }
    assert _calls(tmp_path, files)[0] == {("src/rooms.ts", "open")}


def test_a_function_the_module_only_exports_again(tmp_path):
    files = {
        **MODULES,
        "src/api.ts": 'export { open } from "./rooms";\nexport * from "./other";\n',
        "src/other.ts": "export function wave() {}\n",
        "src/app.ts": 'import * as api from "./api";\nexport function go() {\n  api.open();\n  api.wave();\n}\n',
    }
    assert _calls(tmp_path, files)[0] == {("src/rooms.ts", "open"), ("src/other.ts", "wave")}


@pytest.mark.parametrize(
    "caller",
    [
        "export function go(rooms) {\n  rooms.open();\n}\n",
        "export function go() {\n  const rooms = other();\n  rooms.open();\n}\n",
        "export function go() {\n  for (const rooms of all) rooms.open();\n}\n",
    ],
)
def test_a_local_name_hides_the_namespace(tmp_path, caller):
    files = {**MODULES, "src/app.ts": 'import * as rooms from "./rooms";\n' + caller}
    assert ("src/rooms.ts", "open") not in _calls(tmp_path, files)[0]


@pytest.mark.parametrize("call", ["rooms.missing()", "rooms.state.open()", "rooms.open.call(null)", "self.rooms.open()"])
def test_what_is_no_function_of_the_module(tmp_path, call):
    files = {**MODULES, "src/app.ts": f'import * as rooms from "./rooms";\nexport function go() {{\n  {call};\n}}\n'}
    assert ("src/rooms.ts", "open") not in _calls(tmp_path, files)[0]


def test_a_namespace_from_outside_has_no_namesake(tmp_path):
    files = {
        **MODULES,
        "package.json": '{"name": "app", "dependencies": {"desk": "1"}}\n',
        "src/app.ts": (
            'import * as desk from "desk";\nimport * as fs from "node:fs";\n'
            "export function go() {\n  desk.open();\n  fs.open();\n}\n"
        ),
    }
    found, reasons = _calls(tmp_path, files)
    assert not found and "js_external_import" in reasons


def test_modules_that_export_each_other_as_a_namespace(tmp_path):
    files = {
        "src/a.ts": 'export * from "./b";\n',
        "src/b.ts": 'export * from "./a";\nimport { ns } from "./a";\nexport { ns };\n',
        "src/app.ts": 'import { ns } from "./a";\nexport function go() {\n  ns.open();\n}\n',
    }
    assert not _calls(tmp_path, files)[0]


@pytest.mark.parametrize(
    "own",
    [
        "export const Rooms = { open() {} };",
        "export const Rooms = makeRooms();",
        "export let other = 1, Rooms = other;",
        "export function Rooms() {}",
        "export class Rooms {}",
        "export enum Rooms { A }",
        "export namespace Rooms { export const a = 1; }",
        "export const { Rooms } = make();",
        "export const { a: [Rooms = 1] } = make();",
        "export declare function Rooms(): void;",
    ],
)
def test_what_a_module_exports_itself_hides_the_namespace_of_another(tmp_path, own):
    files = {
        **MODULES,
        "src/index.ts": INDEX,
        "src/own.ts": f'export * from "./index";\n{own}\n',
        "src/app.ts": 'import { Rooms } from "./own";\nexport function go() {\n  Rooms.open();\n}\n',
    }
    assert ("src/rooms.ts", "open") not in _calls(tmp_path, files)[0]


@pytest.mark.parametrize(
    "call, edges",
    [
        ("rooms.open(1).open(2)", 1),
        ("rooms.open(')').open(2)", 1),
        ("rooms.open(rooms.open(1))", 2),
        ("rooms.open(f(1).open(2))", 1),
        ("rooms.open(/\\)/)", 1),
        ("rooms.open(1 /* ) */)", 1),
        ("rooms.open(\n    1, // a)\n  )", 1),
        ("rooms.open<() => void>(f)", 1),
        ("rooms.open<(string | number)[]>(f)", 1),
        ("rooms.open(`${f(`)`)}`)", 1),
        ("rooms.open<T>(1).open<Array<U>>(2)", 1),
        ("rooms.open<T>(1).x.open<U>()", 1),
        ("rooms.open?.(1)", 1),
        ("rooms.open()", 1),
        ("await rooms.open<T>(1,)", 1),
    ],
)
def test_a_method_of_the_result_is_not_the_function(tmp_path, call, edges):
    path = tmp_path.resolve() / "src"
    path.mkdir()
    (path / "rooms.ts").write_text(MODULES["src/rooms.ts"], encoding="utf-8")
    (path / "app.ts").write_text(
        f'import * as rooms from "./rooms";\nexport function go() {{\n  {call};\n}}\n', encoding="utf-8"
    )
    data = [TreeSitterParser("typescript").parse(path / name, False, index_source=False) for name in ("rooms.ts", "app.ts")]
    found = [e for group in build_function_call_groups(data, {}, None) for e in group]
    assert sum(e["called_file_path"].endswith("rooms.ts") and e["called_name"] == "open" for e in found) == edges


@pytest.mark.parametrize("own", ["function Rooms() {}", "class Rooms {}"])
def test_a_default_export_hides_no_name(tmp_path, own):
    files = {
        **MODULES,
        "src/index.ts": INDEX,
        "src/own.ts": f'export * from "./index";\nexport default {own}\n',
        "src/app.ts": 'import { Rooms } from "./own";\nexport function go() {\n  Rooms.open();\n}\n',
    }
    assert ("src/rooms.ts", "open") in _calls(tmp_path, files)[0]


def test_a_long_chain_and_a_wide_index_are_walked_once(tmp_path, monkeypatch):
    count = 1200
    files = {f"src/m{i}.ts": f'export * from "./m{i + 1}";\n' for i in range(count)}
    files[f"src/m{count}.ts"] = 'export * as Rooms from "./rooms";\nexport class Log {}\n'
    files["src/rooms.ts"] = MODULES["src/rooms.ts"]
    files["src/app.ts"] = (
        'import { Rooms, Log } from "./m0";\nexport function go() {\n  Rooms.open();\n' + "  Log.info();\n" * 50 + "}\n"
    )
    seen, surface = [], javascript_import_targets.JavascriptImportTargets.surface
    monkeypatch.setattr(
        javascript_import_targets.JavascriptImportTargets, "surface", lambda self, path: seen.append(path) or surface(self, path)
    )
    assert ("src/rooms.ts", "open") in _calls(tmp_path, files)[0]
    assert len(seen) < 5 * count
