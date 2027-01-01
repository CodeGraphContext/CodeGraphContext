"""Names a language predeclares are filtered per language, and unqualified Go calls stay in their package."""

import pytest

from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.go_packages import GoPackages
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


def test_unqualified_go_call_reaches_its_own_package(tmp_path):
    assert ("Start", "open", "queue/queue.go") in _edges(tmp_path, GO_FILES)


def test_unqualified_go_call_never_reaches_another_package(tmp_path):
    # `next` is a parameter of a function literal, `append` and `int` are predeclared.
    edges = _edges(tmp_path, GO_FILES)
    assert not [e for e in edges if e[2] == "tree/tree.go"]


def test_go_dot_import_keeps_its_unqualified_calls(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": "module example.com/app\n",
            "helpers/helpers.go": "package helpers\n\nfunc Normalize() {}\n",
            "app/app.go": 'package app\n\nimport . "example.com/app/helpers"\n\nfunc Run() { Normalize() }\n',
        },
    )
    assert ("Run", "Normalize", "helpers/helpers.go") in edges


@pytest.mark.parametrize(
    "source, files, target",
    [
        # the imported package, not a namesake that comes first
        ("example.com/app/helpers", {"go.mod": "module example.com/app\n"}, "helpers/helpers.go"),
        ("example.com/lib/helpers", {"go.mod": "module example.com/app\n\nreplace example.com/lib => .\n"},
         "helpers/helpers.go"),
        ("example.com/lib/helpers", {"go.mod": "module example.com/app\n",
                                     "vendor/example.com/lib/helpers/h.go": "package helpers\n\nfunc Normalize() {}\n"},
         "vendor/example.com/lib/helpers/h.go"),
        # the standard library in its own repository
        ("helpers", {"go.mod": "module std\n"}, "helpers/helpers.go"),
        # the vendored copy closest to the importer, a GOPATH and a relative import
        ("example.com/lib/helpers", {"vendor/example.com/lib/helpers/h.go": "package helpers\n\nfunc Normalize() {}\n",
                                     "app/vendor/example.com/lib/helpers/h.go": "package helpers\n\nfunc Normalize() {}\n"},
         "app/vendor/example.com/lib/helpers/h.go"),
        ("lib/helpers", {"src/lib/helpers/h.go": "package helpers\n\nfunc Normalize() {}\n"}, "src/lib/helpers/h.go"),
        ("../helpers", {}, "helpers/helpers.go"),
        # `strings` is the standard library, not the package of that name in this module
        ("strings", {"go.mod": "module example.com/app\n",
                     "src/strings/s.go": "package strings\n\nfunc Normalize() {}\n"}, None),
        # a package that is not indexed, and one replaced by a directory that is not
        ("github.com/other/matchers", {"go.mod": "module example.com/app\n"}, None),
        ("example.com/lib/helpers", {"go.mod": "module example.com/app\n\nreplace example.com/lib => ../lib\n"}, None),
    ],
)  # fmt: skip
def test_a_dot_import_names_the_package_of_a_call(tmp_path, source, files, target):
    files = {
        "a/a.go": "package a\n\nfunc Normalize() {}\n",
        "helpers/helpers.go": "package helpers\n\nfunc Normalize() {}\n",
        "app/app.go": f'package app\n\nimport . "{source}"\n\nfunc own() {{}}\n\nfunc Run() {{\n\tNormalize()\n\town()\n}}\n',
        **files,
    }
    edges = [e for e in _edges(tmp_path, files) if e[0] == "Run"]
    assert sorted(edges) == sorted(
        [("Run", "own", "app/app.go"), *([("Run", "Normalize", target)] if target else [])]
    )


def test_a_dot_import_shows_the_exported_functions_of_the_package(tmp_path):
    files = {
        "go.mod": "module example.com/app\n",
        "x/x.go": "package x\n\nfunc Open() {}\n\nfunc min(a, b int) int { return a }\n",
        "x/gen.go": "//go:build ignore\n\npackage main\n\nfunc Generate() {}\n",
        "x/export_test.go": "package x\n\nfunc Exported() {}\n",
        "x/x_test.go": 'package x_test\n\nimport . "example.com/app/x"\n\n'
        "func run() {\n\tOpen()\n\tExported()\n\tGenerate()\n\tmin(1, 2)\n}\n",
        "y/y_test.go": 'package y\n\nimport . "example.com/app/x"\n\nfunc use() {\n\tOpen()\n\tExported()\n}\n',
    }
    edges = _edges(tmp_path, files)
    # `min` is predeclared, and the tests of a package are its own
    assert sorted(e for e in edges if e[0] == "run") == [("run", "Exported", "x/export_test.go"), ("run", "Open", "x/x.go")]
    assert [e for e in edges if e[0] == "use"] == [("use", "Open", "x/x.go")]


def test_the_tests_of_a_command_import_it_with_a_dot(tmp_path):
    files = {
        "go.mod": "module example.com/app\n",
        "cmd/main.go": "package main\n\nfunc Parse() {}\n",
        "cmd/main_test.go": 'package main_test\n\nimport . "example.com/app/cmd"\n\nfunc run() { Parse() }\n',
    }
    assert _edges(tmp_path, files) == {("run", "Parse", "cmd/main.go")}


@pytest.mark.parametrize("files", [{"go.mod": "module example.com/app\n"}, {}])
def test_dot_imports_that_are_not_indexed_read_each_directory_once(tmp_path, monkeypatch, files):
    # ginkgo and gomega are imported with a dot by every test package of a repository
    asked = []
    import_path = GoPackages.import_path
    monkeypatch.setattr(GoPackages, "import_path", lambda self, d: asked.append(d) or import_path(self, d))
    tests = {
        f"p{i}/p_test.go": f'package p{i}\n\nimport . "github.com/onsi/gomega"\n\nfunc run{i}() {{ Expect() }}\n'
        for i in range(20)
    }
    assert not _edges(tmp_path, {**files, **tests})
    assert len(asked) <= 20


def _go_edges(root, files):
    return _edges(root, {"go.mod": "module example.com/app\n", **files})


def test_private_namesakes_each_belong_to_their_package(tmp_path):
    util = "package {0}\n\nfunc parse(s string) {{}}\n\nfunc convert[T any](v T) {{}}\n"
    run = 'package {0}\n\nfunc Run() {{\n\tparse("x")\n\tconvert[int](1)\n}}\n'
    edges = _go_edges(
        tmp_path,
        {
            "api/util.go": util.format("api"),
            "api/run.go": run.format("api").replace("Run", "Handle"),
            "web/util.go": util.format("web"),
            "web/run.go": run.format("web"),
        },
    )
    assert edges == {
        ("Handle", "parse", "api/util.go"),
        ("Handle", "convert", "api/util.go"),
        ("Run", "parse", "web/util.go"),
        ("Run", "convert", "web/util.go"),
    }


def test_a_go_package_may_redeclare_a_predeclared_name(tmp_path):
    edges = _go_edges(
        tmp_path,
        {
            "a/clear.go": "package a\n\nfunc clear(n int) {}\n\nfunc max(a, b int) int { return a }\n",
            "a/run.go": "package a\n\nfunc Run(c chan int) { clear(max(1, 2)); close(c) }\n",
            # a method is not what the unqualified `close(c)` names
            "a/conn.go": "package a\n\ntype Conn struct{}\n\nfunc (c *Conn) close() {}\n",
        },
    )
    assert edges == {("Run", "clear", "a/clear.go"), ("Run", "max", "a/clear.go")}


def test_functions_of_go_tests_stay_in_the_tests(tmp_path):
    edges = _go_edges(
        tmp_path,
        {
            "a/run.go": "package a\n\nfunc Run() { helper() }\n",
            "a/a_test.go": "package a\n\nfunc helper() {}\n\nfunc TestRun() { helper() }\n",
            "a/x_test.go": "package a_test\n\nfunc TestOutside() { helper() }\n",
        },
    )
    assert edges == {("TestRun", "helper", "a/a_test.go")}


@pytest.mark.parametrize(
    "body, line",
    [
        ("func Run() {\n\tget := func() {}\n\tget()\n}", 6),
        ("func Run() {\n\tget := func() {}\n\tgo func() {\n\t\tget()\n\t}()\n}", 6),
        # the closure is out of scope: declared by another function, below the call, or being declared
        ("func Other() {\n\tget := func() {}\n\t_ = get\n}\n\nfunc Run() { get() }", 3),
        ("func Run() {\n\tget()\n\tget := func() {}\n\t_ = get\n}", 3),
        ("func Other() {\n\tRun := func() {\n\t\tget()\n\t}\n\tget := func() {}\n\t_, _ = Run, get\n}", 3),
    ],
)
def test_a_go_closure_shadows_the_package_function_in_its_scope(tmp_path, body, line):
    files = {"go.mod": "module example.com/app\n", "a/run.go": f"package a\n\nfunc get() {{}}\n\n{body}\n"}
    assert [e["called_line_number"] for e in _raw_edges(tmp_path, files) if e["called_name"] == "get"] == [line]


def test_a_go_closure_calling_its_own_name(tmp_path):
    files = {
        "go.mod": "module example.com/app\n",
        # `:=` leaves the outer function in scope inside the literal, `var` lets the literal call itself
        "a/a.go": 'package a\n\nfunc get(s string) {}\n\nfunc Run() {\n\tget := func() {\n\t\tget("x")\n\t}\n\t_ = get\n}\n',
        "b/b.go": (
            "package b\n\nfunc Run() {\n\tvar walk func(n int)\n\twalk = func(n int) {\n\t\twalk(n - 1)\n\t}\n"
            "\t_ = walk\n}\n"
        ),
        # declared first, assigned below the closure that calls it
        "c/c.go": (
            "package c\n\nfunc Run() {\n\tvar clone func()\n\tset := func() { clone() }\n\tclone = func() {}\n"
            "\t_ = set\n}\n"
        ),
    }
    calls = [(e["called_name"], e["line_number"], e["called_line_number"]) for e in _raw_edges(tmp_path, files)]
    assert sorted(calls) == [("clone", 5, 6), ("get", 7, 3), ("walk", 6, 5)]


def test_a_function_assigned_to_a_variable_of_the_go_package(tmp_path):
    edges = _go_edges(
        tmp_path,
        {
            "a/hook.go": "package a\n\nvar hook func()\n\nfunc Run() { hook() }\n",
            "a/init.go": "package a\n\nfunc init() {\n\thook = func() {}\n}\n",
        },
    )
    assert edges == {("Run", "hook", "a/init.go")}


def test_a_go_closure_shadows_the_variable_of_the_package(tmp_path):
    body = "package a\n\nfunc {0}() {{\n\thook := func() {{}}\n\thook()\n}}\n"
    edges = _go_edges(
        tmp_path,
        {
            "a/hook.go": "package a\n\nvar hook func()\n",
            "a/one.go": body.format("One"),
            "a/two.go": body.format("Two"),
        },
    )
    assert edges == {("One", "hook", "a/one.go"), ("Two", "hook", "a/two.go")}


def test_the_go_package_clause_is_not_read_from_a_comment(tmp_path):
    edges = _go_edges(
        tmp_path,
        {
            "a/doc.go": "/*\nPackage a is used like this:\n\n\tpackage main\n*/\npackage /* here */ a\n\nfunc open() {}\n",
            "a/run.go": "package a\n\nfunc Run() { open() }\n",
        },
    )
    assert edges == {("Run", "open", "a/doc.go")}


def test_a_go_method_is_not_matched_to_a_namesake_of_a_python_builtin(tmp_path):
    edges = _go_edges(
        tmp_path,
        {
            "a/run.go": 'package a\n\nimport "bufio"\n\nfunc Run(r *bufio.Scanner) { r.next() }\n',
            "b/iter.go": "package b\n\ntype Iter struct{}\n\nfunc (i *Iter) next() {}\n",
        },
    )
    assert edges == set()


def test_a_go_call_without_a_platform_prefers_the_unix_twin(tmp_path):
    twin = "package a\n\nfunc open() {}\n"
    files = {f"a/file_{tag}.go": twin for tag in ("fake", "plan9", "posix", "windows")}
    assert _go_edges(tmp_path, {**files, "a/file.go": "package a\n\nfunc Run() { open() }\n"}) == {
        ("Run", "open", "a/file_posix.go")
    }


def test_go_platform_twins_are_called_by_their_platform(tmp_path):
    twin = "package a\n\nfunc open() {}\n"
    edges = _go_edges(
        tmp_path,
        {
            "a/o_darwin.go": twin,
            "a/o_windows.go": twin,
            "a/c_windows.go": "package a\n\nfunc Run() { open() }\n",
        },
    )
    assert edges == {("Run", "open", "a/o_windows.go")}


def test_a_go_type_conversion_is_not_a_call(tmp_path):
    point = "package {0}\n\ntype Point struct{{ X int }}\n"
    edges = _go_edges(
        tmp_path,
        {
            "a/point.go": point.format("a"),
            "b/point.go": point.format("b"),
            "b/run.go": "package b\n\nfunc Run(p struct{ X int }) Point { return Point(p) }\n",
        },
    )
    assert edges == set()


def test_a_parameter_named_like_a_python_builtin_is_no_function_of_the_repository(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "graph.js": "export function next() {}\nexport function filter() {}\n",
            "app.js": "app.use((req, res, next) => { next() })\nexport function run(filter) { filter(1) }\n",
        },
    )
    assert not {edge for edge in edges if edge[2] == "graph.js"}
