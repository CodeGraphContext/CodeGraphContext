"""What a call through an import runs in JS/TS, with the scan of names that a real index makes: another file has the same names."""

import pytest

from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

LANGS = {".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".vue": "vue", ".svelte": "svelte"}
# `aaa` comes first in every list of files with a name
NAMESAKES = "export function load() {}\nexport function openDialog() {}\nexport function describe() {}\n"


def _calls(root, files, tier=8):
    """{"caller > file:line name"} of the edges that are certain; without a caller for a call of the file."""
    base, data = root.resolve(), []
    for rel, text in files.items():
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_text(text, encoding="utf-8")
    paths = [base / rel for rel in files if (base / rel).suffix in LANGS]
    for path in paths:
        data.append({**TreeSitterParser(LANGS[path.suffix]).parse(path, False, index_source=False), "repo_path": str(base)})
    names = pre_scan_for_imports(paths, LANGS.keys(), lambda suffix: TreeSitterParser(LANGS[suffix]))
    return {
        f"{edge.get('caller_name', '-')} > {edge['called_file_path'].removeprefix(f'{base.as_posix()}/')}:"
        f"{edge['called_line_number']} {edge['called_name']}"
        for group in build_function_call_groups(data, names, None)
        for edge in group
        if edge["called_line_number"] and edge["resolution_tier"] < tier
    }


@pytest.mark.parametrize(
    "code, target",
    [
        ("import { openDialog } from './Dialog.vue'\nfunction run() { openDialog() }", "Dialog.vue:3 openDialog"),
        ("import { openDialog } from './Toast.svelte'\nfunction run() { openDialog() }", "Toast.svelte:2 openDialog"),
        ("import { load } from '#db/user'\nfunction run() { load() }", "db/user.ts:1 load"),
        ("import { steps } from './steps'\nfunction run() { steps() }", "steps.ts:1 steps"),
        ("import { load } from '#db/user'\nfunction run() { (load as Any)('') }", "db/user.ts:1 load"),
    ],
)
def test_the_definition_that_the_import_names(tmp_path, code, target):
    files = {
        "package.json": '{"name": "app", "imports": {"#db/*": "./src/db/*.ts"}}\n',
        "src/aaa/zz.ts": NAMESAKES + "export function steps() {}\n",
        "src/Dialog.vue": "<template><p /></template>\n<script>\nexport function openDialog() {}\n</script>\n",
        "src/Toast.svelte": "<script module>\n  export function openDialog() {}\n</script>\n",
        "src/db/user.ts": "export function load() {}\n",
        "src/steps.ts": "export function* steps() { yield 1 }\n",
        "src/app.ts": code + "\n",
    }
    assert {call for call in _calls(tmp_path, files) if call.startswith("run")} == {f"run > src/{target}"}


@pytest.mark.parametrize(
    "source",
    ["bun:test", "astro:content", "jsr:@std/testing", "https://esm.sh/x", "$app/navigation"],
)
def test_an_import_that_leads_out_of_the_graph(tmp_path, source):
    files = {
        "src/aaa/zz.ts": NAMESAKES,
        "src/app.ts": f"import {{ load }} from '{source}'\nfunction run() {{ load() }}\n",
    }
    assert not _calls(tmp_path, files, tier=10)


@pytest.mark.parametrize("source", ["~lib/api", "./generated/api"])
def test_an_import_that_is_not_understood_gives_a_guess(tmp_path, source):
    files = {"src/aaa/zz.ts": NAMESAKES, "src/app.ts": f"import {{ load }} from '{source}'\nfunction run() {{ load() }}\n"}
    assert not _calls(tmp_path, files) and _calls(tmp_path, files, tier=9) == {"run > src/aaa/zz.ts:1 load"}


@pytest.mark.parametrize(
    "code",
    [
        "return stream(c, async (stream) => {\n    await stream.write('x'); });",
        "stream().then((stream) => {\n    use(stream); });",
        "each((stream) => {\n    use(stream);\n  }); stream(c);",
        "return api.stream(async (api) => {\n    await api.x(); });",
    ],
)
def test_a_parameter_with_the_name_of_what_is_called(tmp_path, code):
    files = {
        "src/stream.ts": "export function stream(c, f) {}\n",
        "src/app.ts": f"import {{ stream }} from './stream'\nimport * as api from './stream'\nexport function run(c) {{\n  {code}\n}}\n",
    }
    assert _calls(tmp_path, files) == {"run > src/stream.ts:1 stream"}


def test_a_parameter_hides_the_import_on_the_lines_inside(tmp_path):
    source = "import { load } from './api'\nexport function run() {\n  each((load) => {\n    load()\n  })\n}\n"
    assert not _calls(tmp_path, {"src/api.ts": "export function load() {}\n", "src/app.ts": source})


def test_a_component_with_jsx_exports_its_default(tmp_path):
    files = {
        "src/menu.tsx": "const menu = () => <b onClick={() => 1}>x</b>\nexport default function useMenu() { return <i>{menu()}</i> }\n",
        "src/App.tsx": "import useMenu from './menu'\nexport function App() { return <p>{useMenu()}</p> }\n",
    }
    assert "App > src/menu.tsx:2 useMenu" in _calls(tmp_path, files)


@pytest.mark.parametrize(
    "source, path",
    [
        ("./share", "src/share.native.ts"),  # React Native
        ("./Button", "src/Button.ios.tsx"),
        ("./m?v=2", "src/m.ts"),  # Vite
        ("./api", "gen/api.ts"),  # `rootDirs`
        ("../dist", "src/index.ts"),
        ("../dist/m.js", "src/m.ts"),
    ],
)
def test_a_relative_import_that_a_tool_leads_elsewhere(tmp_path, source, path):
    files = {
        "package.json": '{"name": "app", "main": "dist/index.js"}\n',
        "tsconfig.json": '{"compilerOptions": {"rootDirs": ["src", "gen"]}}\n',
        "aaa/zz.ts": NAMESAKES,
        path: "export function load() {}\n",
        "src/app.ts": f"import {{ load }} from '{source}'\nfunction run() {{ load() }}\n",
    }
    assert _calls(tmp_path, files) == {f"run > {path}:1 load"}


@pytest.mark.parametrize("source, path", [("$lib/server/api", "src/lib/server/api.ts"), ("$lib/api.svelte.js", "src/lib/api.svelte.ts")])
def test_an_alias_that_no_configuration_tells(tmp_path, source, path):
    files = {
        "src/aaa/zz.ts": NAMESAKES,
        path: "export function fetchAll() {}\n",
        "src/app.ts": f"import {{ fetchAll }} from '{source}'\nfunction run() {{ fetchAll() }}\n",
    }
    assert _calls(tmp_path, files) == {f"run > {path}:1 fetchAll"}


def test_an_index_file_with_many_modules(tmp_path):
    files = {f"src/m{i}.ts": f"export function f{i}() {{}}\n" for i in range(230)}
    files["src/index.ts"] = "".join(f"export * from './m{i}'\n" for i in range(230))
    files["src/aaa.ts"] = "export function f229() {}\n"
    files["src/app.ts"] = "import { f229 } from '.'\nfunction run() { f229() }\n"
    assert _calls(tmp_path, files) == {"run > src/m229.ts:1 f229"}


def test_modules_that_export_each_other_take_no_time(tmp_path):
    files = {f"src/m{i}.ts": "".join(f"export * from './m{j}'\n" for j in range(24) if j != i) for i in range(24)}
    files["src/app.ts"] = "import { gone } from './m0'\nfunction run() { gone(); new gone() }\n"
    assert not _calls(tmp_path, files)
