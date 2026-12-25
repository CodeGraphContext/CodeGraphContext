"""A bare JS/TS call follows the ES import that binds its name to the module that defines it."""

import re
import time

import pytest

from codegraphcontext.tools.indexing.resolution.calls import _js_import_call_target, build_function_call_groups
from codegraphcontext.tools.indexing.resolution.javascript_import_targets import JavascriptImportTargets
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

LANGS = {".js": "javascript", ".ts": "typescript", ".vue": "vue"}
# A namesake under the same trailing path, listed first: it must never receive the call.
DECOY = {
    "legacy/src/store.ts": "export function save() {}\n",
    "legacy/runtime/runtime.js": "export function save() {}\n",
}


def _parsed(root, files):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    base, data = root.resolve(), []
    for rel in files:
        path = base / rel
        if path.suffix in LANGS:
            parsed = TreeSitterParser(LANGS[path.suffix]).parse(path, False, index_source=False)
            parsed["repo_path"] = str(base)
            data.append(parsed)
    return data


def _targets(root, files, methods=()):
    """called file -> for the calls made in src/app.*; *methods* are the names that src/room.ts has as well"""
    base, data = root.resolve(), _parsed(root, files)
    # where the name is defined; what only imports or calls it is not there
    imports_map = {"save": [str(base / rel) for rel in sorted(files) if re.search(r"\bexport .*\bsave\(\)", files[rel])]}
    imports_map.update({name: [str(base / "src/room.ts")] for name in methods})
    return [
        (e["called_name"], str(e["called_file_path"]).replace(f"{base.as_posix()}/", ""))
        for group in build_function_call_groups(data, imports_map, None)
        for e in group
        if "/src/app." in str(e["caller_file_path"])
    ]


@pytest.mark.parametrize("extension", [".ts", ".js"])
def test_relative_import(tmp_path, extension):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            f"src/store{extension}": "export function save() {}\n",
            "src/app.ts": "import { save } from './store'\nexport function run() { save() }\n",
        },
    ) == [("save", f"src/store{extension}")]


def test_renamed_import_reaches_the_original_name(tmp_path):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "src/store.ts": "export function save() {}\n",
            "src/app.ts": "import { save as persist } from './store'\nexport function run() { persist() }\n",
        },
    ) == [("save", "src/store.ts")]


def test_vue_component_import(tmp_path):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "src/store.ts": "export function save() {}\n",
            "src/app.vue": (
                "<script setup lang=\"ts\">\nimport { save } from './store'\nfunction run() { save() }\n</script>\n"
            ),
        },
    ) == [("save", "src/store.ts")]


def test_tsconfig_paths_with_comments_and_trailing_commas(tmp_path):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "tsconfig.json": (
                '{\n  // aliases\n  "compilerOptions": {\n'
                '    "paths": { "@/*": ["./src/*"], }, /* "https://not.a/comment" */\n  },\n}\n'
            ),
            "src/store.ts": "export function save() {}\n",
            "src/app.ts": "import { save } from '@/store'\nexport function run() { save() }\n",
        },
    ) == [("save", "src/store.ts")]


def test_tsconfig_paths_through_extends_and_references(tmp_path):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "tsconfig.json": '{"files": [], "references": [{"path": "./tsconfig.app.json"}]}\n',
            "tsconfig.app.json": '{"extends": "./config/base.json"}\n',
            "config/base.json": '{"compilerOptions": {"baseUrl": "..", "paths": {"~/*": ["src/*"]}}}\n',
            "src/store.ts": "export function save() {}\n",
            "src/app.ts": "import { save } from '~/store'\nexport function run() { save() }\n",
        },
    ) == [("save", "src/store.ts")]


@pytest.mark.parametrize(
    "manifest, target",
    [('{"main": "actual.js"}', "lib/actual.js"), ('{"main": "dist/built.js"}', "lib/index.js"), ("{}", "lib/index.js")],
)
@pytest.mark.parametrize("importer", ["src/app.js", "src/app.ts"])
def test_the_package_entry_comes_before_the_index_file(tmp_path, manifest, target, importer):
    run = "export function save() {}\n"
    files = {"lib/package.json": manifest, "lib/actual.js": run, "lib/index.js": run}
    files[importer] = "import { save } from '../lib'\nexport function run() { save() }\n"
    assert _targets(tmp_path, files) == [("save", target)]


def test_directory_import_uses_the_package_entry(tmp_path):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "runtime/package.json": '{"name": "runtime", "main": "runtime.js"}\n',
            "runtime/runtime.js": "export function save() {}\n",
            "src/app.ts": "import { save } from '../runtime'\nexport function run() { save() }\n",
        },
    ) == [("save", "runtime/runtime.js")]


@pytest.mark.parametrize(
    "exports, specifier, target",
    [
        ('"main": "src/index.ts"', "@acme/store", "src/index.ts"),
        ('"main": "build/index.js", "exports": "./src/index.ts"', "@acme/store", "src/index.ts"),
        ('"exports": {"import": "./build/index.js", "source": "./src/index.ts"}', "@acme/store", "src/index.ts"),
        ('"exports": {".": {"import": {"types": "./build/a.d.ts"}, "acme": ["./src/index.ts"]}}', "@acme/store", "src/index.ts"),
        ('"exports": {"./deep": "./src/deep.ts", ".": "./src/index.ts"}', "@acme/store/deep", "src/deep.ts"),
        ('"exports": {"./*": "./src/*.ts"}', "@acme/store/deep", "src/deep.ts"),
        ('"main": "src/index.ts"', "@acme/store/src/deep", "src/deep.ts"),
    ],
)
def test_a_package_of_the_repository_by_its_name(tmp_path, exports, specifier, target):
    files = {
        **DECOY,
        "packages/store/package.json": '{"name": "@acme/store", %s}\n' % exports,
        "packages/store/src/index.ts": "export function save() {}\n",
        "packages/store/src/deep.ts": "export function save() {}\n",
        "packages/web/package.json": '{"name": "@acme/web", "devDependencies": {"@acme/store": "workspace:*"}}\n',
        "packages/web/src/app.ts": f"import {{ save }} from '{specifier}'\nexport function run() {{ save() }}\n",
    }
    assert _targets(tmp_path, files) == [("save", f"packages/store/{target}")]


@pytest.mark.parametrize(
    "files",
    [
        {"packages/web/package.json": '{"name": "@acme/web"}\n'},  # not a dependency: another package of that name
        {"packages/copy/package.json": '{"name": "@acme/store"}\n', "packages/copy/index.ts": "export function other() {}\n"},
        {"packages/store/package.json": '{"name": "@acme/store", "exports": {"./other": "./src/index.ts"}}\n'},
        {"packages/store/package.json": '{"name": "@acme/store", "exports": [null, 3, {"import": {}}]}\n'},
        {"packages/store/package.json": '{"name": ["@acme/store"]}\n'},
    ],
)
def test_a_package_that_is_not_the_one_named(tmp_path, files):
    base = {
        "packages/store/package.json": '{"name": "@acme/store", "main": "src/index.ts"}\n',
        "packages/store/src/index.ts": "export function save() {}\nexport function store() {}\n",
        "packages/web/package.json": '{"name": "@acme/web", "dependencies": {"@acme/store": "1.0.0"}}\n',
        "packages/web/src/app.ts": "import { store } from '@acme/store'\nexport function run() { store() }\n",
    }
    targets = JavascriptImportTargets(_parsed(tmp_path, {**base, **files}))
    assert targets.module(str(tmp_path.resolve() / "packages/web/src/app.ts"), "@acme/store") is None


@pytest.mark.parametrize(
    "source",
    [
        "import save from './store'\nsave()\n",  # there is no default export
        "import * as store from './store'\nstore.state.save()\n",  # member of something in a namespace
        "import { save } from 'external-package'\nsave()\n",
        "import { missing } from './store'\nmissing()\n",
        "save()\n",
    ],
)
def test_other_bindings_are_left_to_the_general_resolution(tmp_path, source):
    files = {
        "store.ts": "export function save() {}\n",
        "app.ts": source,
    }
    data = []
    for rel, text in files.items():
        path = (tmp_path / rel).resolve()
        path.write_text(text, encoding="utf-8")
        data.append(TreeSitterParser("typescript").parse(path, False, index_source=False))
    index = {(d["path"], fn["name"]): [fn] for d in data for fn in d["functions"]}
    app = data[-1]
    assert _js_import_call_target(JavascriptImportTargets(data), app, app["function_calls"][0], index) is None


def test_an_import_is_looked_up_once(tmp_path, monkeypatch):
    looked_up = []
    lookup = JavascriptImportTargets._indexed
    monkeypatch.setattr(
        JavascriptImportTargets,
        "_indexed",
        lambda self, stem, *a, **k: looked_up.append(stem) or lookup(self, stem, *a, **k),
    )
    calls = "save(); " * 20
    _targets(
        tmp_path,
        {
            "src/store.ts": "export function save() {}\n",
            "src/app.ts": f"import {{ save }} from './store'\nexport function run() {{ {calls}}}\n",
        },
    )
    assert len(looked_up) == len(set(looked_up)) == 1


@pytest.mark.parametrize("path", ["./web", "web", "web/tsconfig.json", "web/tsconfig"])
def test_a_reference_is_a_path_from_the_config(tmp_path, path):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "tsconfig.json": f'{{"files": [], "references": [{{"path": "{path}"}}]}}\n',
            "web/tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["../src/*"]}}}\n',
            "src/store.ts": "export function save() {}\n",
            "src/app.ts": "import { save } from '@/store'\nexport function run() { save() }\n",
        },
    ) == [("save", "src/store.ts")]


def test_later_extends_override_only_what_they_set(tmp_path):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "tsconfig.json": '\ufeff{"extends": ["./paths.json", "./strict.json"]}\n',
            "paths.json": '{"compilerOptions": {"paths": {"@/*": ["${configDir}/src/*"]}}}\n',
            "strict.json": '{"extends": "./tsconfig.json", "compilerOptions": {"strict": true}}\n',
            "src/store.ts": "export function save() {}\n",
            "src/app.ts": "import { save } from '@/store'\nexport function run() { save() }\n",
        },
    ) == [("save", "src/store.ts")]


@pytest.mark.parametrize(
    "config",
    [
        "[]",
        "null",
        "5",
        '"x"',
        "{",
        "[" * 100_000,
        '{"compilerOptions": []}',
        '{"compilerOptions": {"paths": [], "baseUrl": 5}}',
        '{"compilerOptions": {"paths": {"@/*": "./src/*", "~/*": [5, null, "a\\u0000b"]}, "baseUrl": "a\\u0000b"}}',
        '{"extends": 5, "references": 5}',
        f'{{"extends": "{"a" * 300}", "references": [{{"path": "{"b" * 300}"}}]}}',  # longer than a file name may be
        '{"extends": [5, "./tsconfig.json", "a\\u0000b"], "references": [5, {"path": 5}, {}]}',
    ],
)
def test_malformed_tsconfig_is_ignored(tmp_path, config):
    files = {
        "tsconfig.json": config,
        "src/store.ts": "export function save() {}\n",
        "src/app.ts": (
            "import { save } from './store'\nimport { load } from '@/store'\nimport { drop } from '~/store'\n"
            "export function run() { save(); load(); drop() }\n"
        ),
    }
    assert ("save", "src/store.ts") in _targets(tmp_path, files)


@pytest.mark.parametrize(
    "manifest",
    [
        "[]",
        "null",
        "{",
        '{"main": 5}',
        '{"main": "./"}',
        '{"main": "."}',
        '{"main": "../runtime"}',
        '{"main": "a\\u0000b"}',
        '{"module": "missing.js", "main": "runtime.js"}',
    ],
)
def test_malformed_or_circular_package_manifest(tmp_path, manifest):
    targets = _targets(
        tmp_path,
        {
            "runtime/package.json": manifest,
            "runtime/runtime.js": "export function start() {}\n",
            "src/store.ts": "export function save() {}\n",
            "src/app.ts": (
                "import { start } from '../runtime'\nimport { save } from './store'\n"
                "export function run() { start(); save() }\n"
            ),
        },
    )
    assert ("save", "src/store.ts") in targets
    assert (("start", "runtime/runtime.js") in targets) == ("runtime.js" in manifest)


@pytest.mark.parametrize(
    "exported",
    [
        "export * from './lib/store'",
        "export { save } from './lib/store'",
        "export { write as save } from './lib/store'",
        "import { save } from './lib/store'\nexport { save }",
        "import { save as store } from './lib/store'\nexport { store as save }",
        "export { default as save } from './lib/store'",
        "export * from './lib/barrel'",
        "export * from 'elsewhere'\nexport * from './lib/other'\nexport * from './lib/store'",
    ],
)
def test_through_a_module_that_exports_the_function_of_another(tmp_path, exported):
    name = "write" if "write" in exported else "save"
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "src/lib/store.ts": f"export function {name}() {{}}\nexport default {name}\n",
            "src/lib/barrel.ts": "export * from './store'\nexport * from '../index'\n",
            "src/lib/other.ts": "export function load() {}\n",
            "src/index.ts": exported + "\n",
            "src/app.ts": "import { save } from './index'\nexport function run() { save() }\n",
        },
    ) == [(name, "src/lib/store.ts")]


@pytest.mark.parametrize("source", ["export default function save() {}", "function save() {}\nexport default save"])
def test_default_import_reaches_the_function_whatever_it_is_called(tmp_path, source):
    assert _targets(
        tmp_path,
        {
            **DECOY,
            "src/store.ts": source + "\n",
            "src/app.ts": "import persist from './store'\nexport function run() { persist() }\n",
        },
    ) == [("save", "src/store.ts")]


def test_a_name_two_modules_export_is_not_bound_to_either(tmp_path):
    files = {
        "a.ts": "export function save() {}\n",
        "b.ts": "export function save() {}\n",
        "index.ts": "export * from './a'\nexport * from './b'\n",
        "app.ts": "import { save } from './index'\nexport function run() { save() }\n",
    }
    data, functions = [], {}
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
        data.append(TreeSitterParser("typescript").parse((tmp_path / name).resolve(), False, index_source=False))
        functions.update({(data[-1]["path"], fn["name"]): [fn] for fn in data[-1]["functions"]})
    (call,) = data[-1]["function_calls"]
    assert _js_import_call_target(JavascriptImportTargets(data), data[-1], call, functions) is None


def test_modules_that_all_export_each_other(tmp_path):
    names = [f"m{i}" for i in range(12)]
    files = {
        f"src/{name}.ts": "".join(f"export * from './{other}'\n" for other in names if other != name) for name in names
    }
    files["src/m7.ts"] += "export function save() {}\n"
    files["src/app.ts"] = "import { save, missing } from './m0'\nexport function run() {\n  save()\n  missing()\n}\n"
    began = time.monotonic()
    assert ("save", "src/m7.ts") in _targets(tmp_path, files)
    assert time.monotonic() - began < 60


def test_an_exported_name_is_not_the_function_of_the_module(tmp_path):
    files = {
        "src/store.ts": "function save() {}\nfunction doSave() {}\nexport { doSave as save }\n",
        "src/app.ts": "import { save } from './store'\nexport function run() { save() }\n",
    }
    assert _targets(tmp_path, files) == [("doSave", "src/store.ts")]


@pytest.mark.parametrize(
    "caller",
    [
        "export function run(save: () => void) { save() }",
        "export function run({ save }: Store) { save() }",
        "export function run({ store: { save }, other = 1 }: any) { save() }",
        "export const run = ({ persist: save }) => { save() }",
        "export const run = ([save], ...rest) => save()",
        "export const run = save => save()",
        "export function run(...save) { save() }",
        "export function run() { const save = other; save() }",
        "export function run() { const { save } = other; save() }",
        "export function run() { const save = () => 1; save() }",
        "export function run() { function save() {} save() }",
        "export function run() { class save {} new save() }",
        "export function run() { for (const save of others) save() }",
        "export function run() { try { other } catch (save) { save() } }",
        "export function run() { if (other) { var save = other }\n save() }",
        "export function run() { const { save } = await other(); save() }",
        "export class Runner { run(save) { save() } }",
    ],
)
def test_a_local_name_hides_the_imported_one(tmp_path, caller):
    files = {"src/store.ts": "export function save() {}\n", "src/app.ts": f"import {{ save }} from './store'\n{caller}\n"}
    assert ("save", "src/store.ts") not in _targets(tmp_path, files)


@pytest.mark.parametrize(
    "caller",
    [
        "export function run(options: { save: boolean }) { save() }",
        "export function run(then = save) { save() }",
        "export function run({ save: other }) { save() }",
        "export function run({ other = save }) { save() }",
        "export function other(save) {}\nexport function run() { save() }",
        "export function other() { const save = 1 }\nexport function run() { save() }",
        "export function run() { { const save = 1 }\n save() }",
        "export function run() { const saved = { save }; save() }",
        "export function run() { each((save) => save()); save() }",  # both are on one line
        "export async function run() { const { save } = await import('./store'); save() }",
    ],
)
def test_a_name_that_hides_nothing_there(tmp_path, caller):
    files = {"src/store.ts": "export function save() {}\n", "src/app.ts": f"import {{ save }} from './store'\n{caller}\n"}
    assert ("save", "src/store.ts") in _targets(tmp_path, files)


@pytest.mark.parametrize(
    "declaration, target",
    [
        ("const { save } = await import('./fresh')", "save"),
        ("const { other: save } = await import('./fresh')", "other"),
        ("const { save } = require('./fresh')", "save"),
        ("const { save } = (await import('./fresh')) as any", "save"),
        ("const { save } = await import('./fresh') as typeof import('./fresh')", "save"),
        ("const { save } = await vi.importActual('./fresh')", "save"),
        ("const { save } = await vi.importActual<Fresh>('./fresh')", "save"),
        ("const save = (await import('./fresh')).other", "other"),
        ("const save = require('./fresh').save!", "save"),
        ("const { save } = await import(/* webpackChunkName: 'fresh' */ './fresh')", "save"),
        ("const { save } = await import(`./fresh`)", "save"),
        ("const { save = still } = await import('./fresh')", "save"),
    ],
)
def test_a_name_from_a_dynamic_import_reaches_its_own_module(tmp_path, declaration, target):
    files = {
        "src/store.ts": "export function save() {}\n",
        "src/fresh.ts": "export function save() {}\nexport default function () {}\nexport function other() {}\n",
        "src/app.ts": (
            "import { save } from './store'\n"
            f"export async function run() {{\n  {declaration}\n  save()\n}}\n"
            "export function still() { save() }\n"
        ),
    }
    calls = [call for call in _targets(tmp_path, files) if call[0] in ("save", "other")]
    assert calls == [(target, "src/fresh.ts"), ("save", "src/store.ts")]


def test_a_function_beside_an_interface_of_its_name(tmp_path):
    (tmp_path / "b.ts").write_text(
        "export interface Button { size: number }\nexport const Button = (size: number) => size;\n", encoding="utf-8"
    )
    (tmp_path / "a.ts").write_text("import { Button } from './b'\nexport function page() { Button(1) }\n", encoding="utf-8")
    parser, paths = TreeSitterParser("typescript"), [(tmp_path / name).resolve() for name in ("a.ts", "b.ts")]
    data = [parser.parse(path, False, index_source=False) for path in paths]
    to_function, _, to_interface, *_ = build_function_call_groups(data, {"Button": [str(paths[1])]}, None)
    assert [(edge["called_name"], edge["called_line_number"]) for edge in to_function] == [("Button", 2)]
    assert not to_interface and "exact_target" not in to_function[0]


@pytest.mark.parametrize(
    "language, source",
    [
        ("python", "class Area:\n    def Area(self):\n        pass\n\ndef run():\n    Area()\n"),
        ("java", "class Area {\n  Area() {}\n  void run() { new Area(); }\n}\n"),
        ("typescript", "class Area { Area() {} }\nfunction run() { new Area() }\n"),
    ],
)
def test_a_call_told_by_the_name_alone_reaches_the_class(tmp_path, language, source):
    path = tmp_path / f"area.{language[:2]}"
    path.write_text(source, encoding="utf-8")
    data = [TreeSitterParser(language).parse(path.resolve(), False, index_source=False)]
    to_function, to_class, *_ = build_function_call_groups(data, {"Area": [str(path.resolve())]}, None)
    assert [edge["called_name"] for edge in to_class] == ["Area"]
    assert "Area" not in [edge["called_name"] for edge in to_function]


@pytest.mark.parametrize("name", ["ɵsave", "зберегти", "$save", "_save", "sauvé"])
def test_a_name_with_any_letter(tmp_path, name):
    files = {
        "src/store.ts": "export function save() {}\n",
        "src/index.ts": f"export {{ save as {name} }} from './store'\n",
        "src/app.ts": f"import {{ {name} }} from './index'\nexport function run() {{ {name}() }}\n",
    }
    assert _targets(tmp_path, files) == [("save", "src/store.ts")]


@pytest.mark.parametrize(
    "manifest, specifier, target",
    [
        ('"main": "dist/index.js"', "@acme/store", "src/index.ts"),
        ('"main": "./build/index.cjs", "module": "./build/index.mjs"', "@acme/store", "src/index.ts"),
        ('"exports": {"import": {"types": "./dist/index.d.ts", "default": "./dist/index.js"}}', "@acme/store", "src/index.ts"),
        ('"exports": {".": "./dist/node/index.js"}', "@acme/store", "src/node/index.ts"),
        ('"exports": {"./*": "./dist/*.js"}', "@acme/store/node/index", "src/node/index.ts"),
        ('"exports": {"./*": "./dist/*.js", "./deep/*": "./dist/node/*.js"}', "@acme/store/deep/index", "src/node/index.ts"),
        ('"exports": {"./vite": "./dist/vite.js"}', "@acme/store/vite", "vite.ts"),
        ('"exports": {"./*": "./dist/*.js", "./node/*": null}', "@acme/store/node/index", None),
        ('"main": "lib/index.js"', "@acme/store", "index.ts"),  # `lib` is indexed, so it is not of a build
    ],
)
def test_a_package_that_names_what_its_build_makes(tmp_path, manifest, specifier, target):
    files = {
        "packages/store/package.json": '{"name": "@acme/store", %s}\n' % manifest,
        "packages/store/src/index.ts": "export function save() {}\n",
        "packages/store/src/node/index.ts": "export function save() {}\n",
        "packages/store/index.ts": "export function save() {}\n",
        "packages/store/vite.ts": "export function save() {}\n",
        "packages/store/lib/other.ts": "export function other() {}\n",
        "packages/web/package.json": '{"name": "@acme/web", "dependencies": {"@acme/store": "workspace:*"}}\n',
        "packages/web/src/app.ts": f"import {{ save }} from '{specifier}'\nexport function run() {{ save() }}\n",
    }
    targets = JavascriptImportTargets(_parsed(tmp_path, files))
    (tmp_path / "packages/store/dist").mkdir()  # built here, but not indexed
    base = tmp_path.resolve().as_posix()
    found = targets.module(f"{base}/packages/web/src/app.ts", specifier)
    assert found == (target and f"{base}/packages/store/{target}")


# methods with the names that packages from outside export
NAMESAKES = ("default", "describe", "join", "mount", "request")


@pytest.mark.parametrize(
    "statement, call",
    [
        ("import request from 'supertest'", "request(app.server())"),
        ("import request from 'supertest'", "new request({ on: app.on })"),
        ("import { describe } from 'vitest'", "describe('a room', () => {})"),
        ("import { mount as join } from '@vue/test-utils'", "join(app)"),
        ("import { mount } from '@vue/test-utils/dist/index.js'", "mount(app)"),
        ("import { join } from 'node:path'", "join('a', 'b')"),
        ("import { join } from 'path'", "join('a', 'b')"),
        ("import request from './not-indexed'", "request(app.server())"),
    ],
)
def test_an_import_from_outside_has_no_namesake(tmp_path, statement, call):
    files = {
        "package.json": '{"devDependencies": {"vitest": "3", "supertest": "7"}}\n',
        "src/package.json": '{"name": "app", "dependencies": {"@vue/test-utils": "2"}}\n',
        "src/room.ts": "export class Room {\n%s}\n" % "".join(f"  {name}() {{}}\n" for name in NAMESAKES),
        "src/app.ts": f"{statement}\nexport function run(app) {{ {call} }}\n",
    }
    assert [target for target in _targets(tmp_path, files, NAMESAKES) if target[1] == "src/room.ts"] == []


def test_a_package_nobody_declares_may_be_an_alias(tmp_path):
    files = {
        "package.json": "{}\n",
        "src/store.ts": "export function save() {}\n",
        "src/app.ts": "import { save } from '~store'\nexport function run() {\n  save()\n}\n",
    }
    assert _targets(tmp_path, files) == [("save", "src/store.ts")]
