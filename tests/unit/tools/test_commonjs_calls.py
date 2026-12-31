"""Calls to what a JavaScript file gets from ``require()`` link to the function the
required file exports, however either side spells it."""

import json
from pathlib import Path
from textwrap import dedent

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.languages.javascript import pre_scan_javascript


def _links(root: Path, files: dict, only: str = "main.js"):
    """``{line: (file, name, line)}`` of the calls *only* makes to other files."""
    paths = []
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source if name.endswith(".json") else dedent(source), encoding="utf-8")
        if not name.endswith(".json"):
            paths.append(path)
    parser = TreeSitterParser("javascript")
    data = [{**parser.parse(path), "repo_path": str(root)} for path in paths]
    assert not any("error" in item for item in data)
    groups = build_function_call_groups(data, pre_scan_javascript(paths, parser))
    stored = {
        (item["path"], node["name"], node["line_number"])
        for item in data for kind in ("functions", "classes") for node in item[kind]
    }
    links = {}
    for row in (row for group in groups for row in group):
        target = (row["called_file_path"], row["called_name"], row["called_line_number"])
        if row["caller_file_path"] == str(root / only) and row["called_file_path"] != row["caller_file_path"]:
            assert target in stored, f"links to a node that isn't stored: {target}"
            links[row["line_number"]] = (Path(target[0]).relative_to(root).as_posix(), *target[1:])
    return links


@pytest.mark.parametrize("exporting, target", [
    ("module.exports = function (port) {}", "exports"),
    ("module.exports = port => port", "exports"),
    ("module.exports = (port) => port", "exports"),
    ("module.exports = async function named() {}", "exports"),
    ("module.exports = class {}", "exports"),
    ("exports = module.exports = function () {}", "exports"),
    ("module.exports = run; function run() {}", "run"),
    ("const run = () => 1; module.exports = run", "run"),
    ("class Run {} module.exports = Run", "Run"),
])
def test_what_module_exports_holds_is_called(tmp_path, exporting, target):
    links = _links(tmp_path, {"main.js": "const f = require('./lib')\nf(1)\n", "lib.js": exporting})
    assert links == {2: ("lib.js", target, 1)}


@pytest.mark.parametrize("exporting, target", [
    ("exports.run = function () {}", "run"),
    ("module.exports.run = () => 1", "run"),
    ("function go() {} module.exports = { run: go }", "go"),
    ("function run() {} module.exports = { run }", "run"),
    ("module.exports = { run() {} }", "run"),
    ("function go() {} exports.run = exports.start = go", "go"),
    ("exports.run = void 0; function run() {} exports.run = run", "run"),
    ("const app = module.exports = {}; app.run = function () {}", "run"),
    ("const api = {}; api.run = function () {}; module.exports = api", "run"),
    ("class Api { static run() {} } module.exports = Api", "run"),
])
@pytest.mark.parametrize("calling", [
    "const lib = require('./lib')\nlib.run()\n",
    "const { run } = require('./lib')\nrun()\n",
    "const { run: other = null } = require('./lib')\nother()\n",
    "const other = require('./lib').run\nother()\n",
    "const lib = require('./lib'); const { run } = lib\nrun()\n",
    "let lib; lib = require('./lib')\nlib.run()\n",
    "\nrequire('./lib').run()\n",
])
def test_a_property_of_the_exports_is_called(tmp_path, exporting, target, calling):
    assert _links(tmp_path, {"main.js": calling, "lib.js": exporting}) == {2: ("lib.js", target, 1)}


def test_calling_the_module_directly(tmp_path):
    links = _links(tmp_path, {"main.js": "require('./routes')(app)\n", "routes.js": "module.exports = app => app\n"})
    assert links == {1: ("routes.js", "exports", 1)}


def test_reexports_are_followed(tmp_path):
    links = _links(tmp_path, {
        "main.js": """\
            const lib = require('./lib')
            lib.one()
            lib.group.two()
            lib.three()
            """,
        "lib/index.js": """\
            module.exports = { ...require('./rest'), one: require('./one'), group: require('./group') }
            """,
        "lib/one.js": "module.exports = function () {}\n",
        "lib/group.js": "exports.two = function () {}\n",
        "lib/rest.js": "exports.three = function () {}\n",
    })
    assert links == {
        2: ("lib/one.js", "exports", 1), 3: ("lib/group.js", "two", 1), 4: ("lib/rest.js", "three", 1)}


@pytest.mark.parametrize("specifier, files, expected", [
    ("./lib", ["lib.js", "lib/index.js"], "lib.js"),
    ("./lib/", ["lib.js", "lib/index.js"], "lib/index.js"),
    ("./lib.js", ["lib.js"], "lib.js"),
    ("./user.service", ["user.service.js"], "user.service.js"),
    (".", ["index.js"], "index.js"),
])
def test_the_file_node_would_load(tmp_path, specifier, files, expected):
    links = _links(tmp_path, {
        "main.js": f"const f = require('{specifier}')\nf()\n",
        **{name: "module.exports = function () {}\n" for name in files},
    })
    assert links == {2: (expected, "exports", 1)}


def test_a_folders_package_json_names_its_entry(tmp_path):
    links = _links(tmp_path, {
        "main.js": "const f = require('./pkg')\nf()\n",
        "pkg/package.json": json.dumps({"main": "src/entry"}),
        "pkg/src/entry.js": "module.exports = function () {}\n",
        "pkg/index.js": "module.exports = function () {}\n",
    })
    assert links == {2: ("pkg/src/entry.js", "exports", 1)}


def test_names_follow_scope_not_spelling(tmp_path):
    links = _links(tmp_path, {
        "main.js": """\
            const run = require('./a')
            function outer(run) {
              run()
            }
            function inner() {
              const run = require('./b')
              run()
            }
            run()
            """,
        "a.js": "module.exports = function () {}\n",
        "b.js": "module.exports = function () {}\n",
    })
    assert links == {7: ("b.js", "exports", 1), 9: ("a.js", "exports", 1)}


@pytest.mark.parametrize("calling", [
    "let f = require('./a'); f = require('./b')\nf()\n",
    "let f; if (x) f = require('./a'); else f = require('./b')\nf()\n",
    "function load(require) { const f = require('./a')\nf() }\n",
    "const f = require(name)\nf()\n",
])
def test_a_name_that_may_hold_something_else_makes_no_link(tmp_path, calling):
    files = {name: "module.exports = function () {}\n" for name in ("a.js", "b.js")}
    assert _links(tmp_path, {"main.js": calling, **files}) == {}


def test_a_namesake_in_another_file_is_not_picked(tmp_path):
    links = _links(tmp_path, {
        "main.js": "const { run } = require('./right')\nrun()\n",
        "a_first.js": "function run() {}\nmodule.exports = { run }\n",
        "right.js": "\nfunction run() {}\nmodule.exports = { run }\n",
    })
    assert links == {2: ("right.js", "run", 2)}


def test_circular_requires_end(tmp_path):
    files = {
        "main.js": "const f = require('./a')\nf()\n",
        "a.js": "module.exports = require('./b')\n",
        "b.js": "module.exports = require('./a')\n",
    }
    assert _links(tmp_path, files) == {}


def test_self_referring_names_end(tmp_path):
    source = "let a = b, b = a\nmodule.exports = a\na()\nrequire('./main')()\n"
    assert _links(tmp_path, {"main.js": source}) == {}


def test_the_caller_is_the_enclosing_function_or_the_file(tmp_path):
    (tmp_path / "lib.js").write_text("module.exports = function () {}\n", encoding="utf-8")
    main = tmp_path / "main.js"
    main.write_text(
        "const f = require('./lib')\nf()\nfunction g() { f() }\nconst o = { h: function () { f() } }\n",
        encoding="utf-8")
    parser = TreeSitterParser("javascript")
    data = [{**parser.parse(path), "repo_path": str(tmp_path)} for path in (main, tmp_path / "lib.js")]
    rows = [row for group in build_function_call_groups(data, {}) for row in group]
    # `h` isn't stored as a function, so its call belongs to the file.
    assert {(row["line_number"], row["type"], row["caller_name"]) for row in rows if row["called_name"] == "exports"} == {
        (2, "file", "main.js"), (3, "function", "g"), (4, "file", "main.js")}
