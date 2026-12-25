"""Names a language predeclares are filtered per language."""

from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

LANGS = {".go": "go", ".js": "javascript", ".ts": "typescript", ".py": "python"}


def _raw_edges(root, files):
    paths = []
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        paths.append(path.resolve())
    sources = [p for p in paths if p.suffix in LANGS]
    data = []
    for path in sources:
        parsed = TreeSitterParser(LANGS[path.suffix]).parse(path, False, index_source=False)
        parsed["repo_path"] = str(root.resolve())
        data.append(parsed)
    imports_map = pre_scan_for_imports(
        sources, LANGS.keys(), lambda ext: TreeSitterParser(LANGS[ext]) if ext in LANGS else None
    )
    return [
        e
        for group in build_function_call_groups(data, imports_map, None)
        for e in group
        if e.get("resolution_tier", 9) < 9
    ]


def _edges(root, files):
    base = f"{root.resolve().as_posix()}/"
    return {
        (e.get("caller_name"), e["called_name"], str(e["called_file_path"]).replace(base, ""))
        for e in _raw_edges(root, files)
    }


def test_bare_javascript_call_may_share_a_python_builtin_name(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "rows.ts": (
                "function list(value: unknown) { return [value] }\n"
                "export function rows(value: unknown) { return list(value) }\n"
            ),
        },
    )
    assert ("rows", "list", "rows.ts") in edges


def test_browser_functions_named_like_python_builtins_have_no_namesake(tmp_path):
    files = {
        "app.ts": "export function run() { open('x'); print() }\n",
        "store.ts": "export function open(key: string) {}\nexport function print() {}\n",
    }
    assert not _edges(tmp_path, files)


def test_member_call_is_not_matched_to_a_python_builtin_namesake(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "settings.ts": "export function set(key: string) { return key }\n",
            "cache.ts": "export function remember(cache: Map<string, number>) { cache.set('a', 1) }\n",
        },
    )
    assert not [e for e in edges if e[0] == "remember"]


def test_python_builtin_call_stays_filtered(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "rows.py": "def list(value):\n    return value\n\n\ndef rows(value):\n    return list(value)\n",
        },
    )
    assert not [e for e in edges if e[0] == "rows"]


GO_FILES = {
    "go.mod": "module example.com/app\n",
    "queue/queue.go": (
        "package queue\n\n"
        "func open() int { return 1 }\n\n"
        "func Start(n int64) []int {\n\treturn append([]int{open()}, int(n))\n}\n"
    ),
    "gate/gate.go": (
        "package gate\n\n"
        "func Wrap(run func()) func(func()) {\n"
        "\treturn func(next func()) {\n\t\trun()\n\t\tnext()\n\t}\n}\n"
    ),
    "tree/tree.go": "package tree\n\nfunc next() {}\n\nfunc append() {}\n\nfunc int() {}\n",
}


def test_a_parameter_named_like_a_python_builtin_is_no_function_of_the_repository(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "graph.js": "export function next() {}\nexport function filter() {}\n",
            "app.js": "app.use((req, res, next) => { next() })\nexport function run(filter) { filter(1) }\n",
        },
    )
    assert not {edge for edge in edges if edge[2] == "graph.js"}
