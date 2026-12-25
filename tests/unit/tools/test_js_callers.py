"""An edge from JS/TS code starts at a function that the graph has a node for, or at the file."""

import pytest

from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

LANGUAGES = {".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".vue": "vue"}
LIBRARY = "export function load() {}\nexport function mark(): any {}\nexport function keep(f: any) { return f }\n"


def _callers(root, source, name="app.ts"):
    """{(caller or None for the file, called function)}"""
    data, imports = [], {}
    for rel, text in {"lib.ts": LIBRARY, name: source}.items():
        path = root / rel
        path.write_text(text, encoding="utf-8")
        parsed = TreeSitterParser(LANGUAGES[path.suffix]).parse(path.resolve(), False, index_source=False)
        parsed["repo_path"] = str(root.resolve())
        data.append(parsed)
        for function in parsed["functions"]:
            imports.setdefault(function["name"], []).append(parsed["path"])
    nodes = {(parsed["path"], f["name"], f["line_number"]) for parsed in data for f in parsed["functions"]}
    found = set()
    for group in build_function_call_groups(data, imports, None):
        for edge in group:
            caller = edge.get("caller_name")
            if edge["type"] == "function":
                assert (edge["caller_file_path"], caller, edge["caller_line_number"]) in nodes
            else:
                assert caller is None
            found.add((caller, edge["called_name"]))
    return found


@pytest.mark.parametrize(
    "code, caller",
    [
        ("export function run() {\n  return { render: () => load() }\n}", "run"),
        ("export const run = () => ({\n  a: { render: function () { load() } },\n})", "run"),
        ("export const all = { render: () => load(), open() { return 1 } }", None),  # `open` is beside, not around
        ("export const all = {\n  open() { return 1 }, render: () => load(),\n}", None),
        ("export const options = {\n  render: () => load(),\n}", None),
        ("keep({\n  render() { load() },\n})", "render"),
        ("keep(() => {\n  load()\n})", None),
        ("export function run() {\n  keep(() => { load() })\n}", "run"),
        ("class Store {\n  items = load()\n}", None),
        ("export function run() {\n  return class {\n    items = load()\n  }\n}", "run"),
        ("class Store {\n  open() {\n    return { done: () => load() }\n  }\n}", "open"),
    ],
)
@pytest.mark.parametrize("name", ["app.ts", "app.tsx", "app.js"])
def test_the_function_around_a_call_that_has_a_node(tmp_path, name, code, caller):
    source = f"import {{ load, keep }} from './lib'\n{code}\n"
    assert (caller, "load") in _callers(tmp_path, source, name)


def test_a_component(tmp_path):
    source = (
        "<script>\nimport { load } from './lib'\n\nexport default {\n  watch: { id: () => load() },\n"
        "  methods: { open() { load() } },\n}\n</script>\n"
    )
    assert {(None, "load"), ("open", "load")} <= _callers(tmp_path, source, "app.vue")


def test_decorators(tmp_path):
    source = (
        "import { mark } from './lib'\n\n@mark()\nexport class Users {\n  @mark() name: string\n\n"
        "  constructor(@mark() private store: any) {}\n\n  @mark()\n  find(@mark() id: string) {}\n}\n"
    )
    assert {caller for caller, called in _callers(tmp_path, source) if called == "mark"} <= {None, "constructor", "find"}
    assert (None, "mark") in _callers(tmp_path, source)



def test_a_dynamic_import_in_a_function_without_a_node(tmp_path):
    source = "export function routes() {\n  return [\n    { component: () => import('./lib.ts') },\n  ]\n}\n"
    outside = "export const routes = [\n  { component: () => import('./lib.ts') },\n]\n"
    assert _callers(tmp_path, source) == {("routes", "lib.ts")}
    assert _callers(tmp_path, outside) == set()


@pytest.mark.parametrize(
    "value",
    [
        "((...args) => { load() }) as Run",
        "(async (a, b) => { load() }) satisfies Run",
        "(function (a) { load() }) as unknown as Run",
        "(a => { load() }) as Run",
    ],
)
def test_a_function_with_a_cast(tmp_path, value):
    source = f"import {{ load }} from './lib'\ntype Run = any\nexport const run = {value}\nrun(1)\n"
    assert _callers(tmp_path, source) == {("run", "load"), (None, "run")}
