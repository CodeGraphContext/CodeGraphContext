"""JavaScript and TypeScript calls resolve through what the code assigns, declares and returns.

``Alarm`` sorts first and has the same method names as the right answer, so a target
picked by name alone is a wrong one. Files go through the real parser: these tests cover
``languages/js_scopes.py``, ``resolution/js_modules.py`` and ``resolution/js_targets.py``.
"""

import json
from pathlib import Path
from textwrap import dedent

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.languages.javascript import pre_scan_javascript
from codegraphcontext.tools.languages.js_scopes import jsdoc_type
from codegraphcontext.tools.languages.typescript import pre_scan_typescript

ALARM = "export class Alarm { start() {} stop() {} run() {} }\n"
ENGINE = """
    import { Robot } from './robot'
    export class Machine { warm() {} self() { return this } }
    export class Engine extends Machine {
      robot = new Robot()
      start() {}
      part() { return new Robot() }
      async fetch() { return new Robot() }
      get spare() { return new Robot() }
      static create() { return new Engine() }
    }
    export class Turbo extends Engine {}
    export const make = () => new Engine()
    export const shared = new Engine()
    """
ROBOT = "export class Robot { start() {} }\n"


def _calls(root: Path, files: dict, only: str):
    """``{line: "file:Class.name"}`` of the calls *only* makes."""
    language = "typescript" if only.endswith("ts") else "javascript"
    parsers = {"ts": TreeSitterParser("typescript"), "js": TreeSitterParser("javascript")}
    paths = []
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source if name.endswith(".json") else dedent(source).lstrip("\n"), encoding="utf-8")
        if not name.endswith(".json"):
            paths.append(path)
    data = [{**parsers[path.suffix[1:]].parse(path), "repo_path": str(root)} for path in paths]
    assert not any("error" in item for item in data)
    scan = pre_scan_typescript if language == "typescript" else pre_scan_javascript
    groups = build_function_call_groups(data, scan(paths, parsers["ts" if language == "typescript" else "js"]))
    owner = {(item["path"], node["name"], node["line_number"]): node.get("class_context")
             for item in data for kind in ("functions", "classes") for node in item[kind]}
    found = {}
    for row in (row for group in groups for row in group if row["caller_file_path"] == str(root / only)):
        key = (row["called_file_path"], row["called_name"], row["called_line_number"])
        if row["resolution_tier"] == 9:  # nothing found
            continue
        assert key in owner, f"links to a node that isn't stored: {key}"
        name = f"{owner[key]}.{key[1]}" if owner[key] else key[1]
        found.setdefault(row["line_number"], set()).add(f"{Path(key[0]).relative_to(root).as_posix()}:{name}")
    return found


@pytest.mark.parametrize("body, target", [
    ("const e = new Engine()\ne.start()", "engine.ts:Engine.start"),
    ("const e = new Turbo()\ne.start()", "engine.ts:Engine.start"),
    ("const e = new Turbo()\ne.warm()", "engine.ts:Machine.warm"),
    ("const e = make()\ne.start()", "engine.ts:Engine.start"),
    ("const e = Engine.create()\ne.start()", "engine.ts:Engine.start"),
    ("const e = shared\ne.start()", "engine.ts:Engine.start"),
    ("const e = new Engine()\ne.part().start()", "robot.ts:Robot.start"),
    ("const e = new Engine()\ne.robot.start()", "robot.ts:Robot.start"),
    ("const e = new Engine()\ne.spare.start()", "robot.ts:Robot.start"),
    ("const e = new Engine()\n;(await e.fetch()).start()", "robot.ts:Robot.start"),
    ("const e = new Turbo()\ne.self().start()", "engine.ts:Engine.start"),
    ("const { robot } = new Engine()\nrobot.start()", "robot.ts:Robot.start"),
    ("const all = [new Engine()]\nall.forEach(e => e.start())", "engine.ts:Engine.start"),
    ("const all = [new Engine()]\nfor (const e of all) e.start()", "engine.ts:Engine.start"),
    ("const all = new Map<string, Engine>()\nall.get('a')!.start()", "engine.ts:Engine.start"),
    ("declare const e: Engine | undefined\ne?.start()", "engine.ts:Engine.start"),
    ("const e = unknown() as Engine\ne.start()", "engine.ts:Engine.start"),
    ("const o = { robot: new Robot() }\no.robot.start()", "robot.ts:Robot.start"),
    ("const api = { start() {} }\napi.start()", "main.ts:start"),
])
def test_receiver_type_decides_the_target(tmp_path, body, target):
    main = "import { Engine, Turbo, make, shared } from './engine'\nimport { Robot } from './robot'\n" + body + "\n"
    found = _calls(tmp_path, {"alarm.ts": ALARM, "engine.ts": ENGINE, "robot.ts": ROBOT, "main.ts": main}, "main.ts")
    assert target in found[4]
    assert not any(link.startswith("alarm.ts") for links in found.values() for link in links)


def test_declared_types_reach_interface_and_generic_members(tmp_path):
    found = _calls(tmp_path, {"alarm.ts": ALARM, "main.ts": """
        interface Engine { start(): void }
        type Maker<T> = { build(): T }
        class Car<T extends Engine> {
          #tune() {}
          constructor(private engine: Engine, private maker: Maker<Engine>, private kind: T) {}
          go() {
            this.engine.start()
            this.maker.build().start()
            this.kind.start()
            this.#tune()
          }
        }
        """}, "main.ts")
    start = {"main.ts:Engine.start"}
    assert (found[7], found[9], found[10]) == (start, start, {"main.ts:Car.#tune"})
    assert start <= found[8]


def test_modules_are_found_the_way_typescript_finds_them(tmp_path):
    found = _calls(tmp_path, {
        "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@lib/*": ["src/lib/*"]}}}',
        "packages/core/package.json": '{"name": "@acme/core", "main": "index.js"}',
        "packages/core/index.ts": "export function boot() {}\n",
        "src/lib/engine.ts": "export default function start() {}\n",
        "src/lib/index.ts": "export { default as start } from './engine'\nexport * as tools from './tools'\n",
        "src/lib/tools.ts": "export function fix() {}\n",
        "alarm.ts": "export function boot() {}\nexport function start() {}\nexport function fix() {}\n",
        "src/main.ts": """
            import { start, tools } from '@lib/index'
            import direct from './lib/engine.js'
            import { boot } from '@acme/core'
            start()
            direct()
            boot()
            tools.fix()
            """,
    }, "src/main.ts")
    assert found == {4: {"src/lib/engine.ts:start"}, 5: {"src/lib/engine.ts:start"},
                     6: {"packages/core/index.ts:boot"}, 7: {"src/lib/tools.ts:fix"}}


@pytest.mark.parametrize("specifier", ["./typed", "./typed.js"])
def test_the_code_is_preferred_to_its_declaration_file(tmp_path, specifier):
    found = _calls(tmp_path, {
        "typed.d.ts": "export declare function run(): void\n", "typed.js": "export function run() {}\n",
        "main.js": f"import {{ run }} from '{specifier}'\nrun()\n",
    }, "main.js")
    assert found == {2: {"typed.js:run"}}


def test_prototype_methods_getters_and_jsdoc_types(tmp_path):
    found = _calls(tmp_path, {"alarm.js": ALARM, "main.js": """
        function Engine() { this.ready = false }
        Engine.prototype.start = function () { this.stop() }
        Engine.prototype.stop = function () {}
        class Radio { get play() { return () => {} } }
        /** @param {Engine} engine */
        function drive(engine) { engine.start() }
        /** @type {Engine[]} */
        const all = load()
        all[0].stop()
        new Radio().play()
        """}, "main.js")
    assert found[2] == {"main.js:stop"}
    assert found[6] == {"main.js:start"}
    assert found[9] == {"main.js:stop"}
    assert "main.js:Radio.play" in found[10]


@pytest.mark.parametrize("body", [
    "function f(list) { list.push(1); list.forEach(g) }",  # methods of every array
    "import { start } from 'library'\nstart()",
    "class Empty {}\nnew Empty().start()",
    "const e = new Map()\ne.start()",
])
def test_no_link_to_a_namesake(tmp_path, body):
    alarm = ALARM + "export class List { push() {} forEach() {} }\nexport function start() {}\n"
    found = _calls(tmp_path, {"alarm.ts": alarm, "main.ts": body + "\n"}, "main.ts")
    assert not any(link.startswith("alarm.ts") for links in found.values() for link in links)


@pytest.mark.parametrize("source, names", [
    ("function* walk() {}", ["walk"]),
    ("const walk = function* () {}", ["walk"]),
    ("const o = { run() {}, stop: () => 1, go: function () {} }", ["run", "stop", "go"]),
    ("const run = ((a) => a) as Runner", ["run"]),
    ("interface I { run(): void }", ["run"]),
    ("class A { #hide() {} static make = () => 1 }", ["#hide", "make"]),
    ("const run = (() => 1)()\nlist.map(x => x)", []),
])
def test_what_is_stored_as_a_function(tmp_path, source, names):
    path = tmp_path / "a.ts"
    path.write_text(source + "\n", encoding="utf-8")
    assert [f["name"] for f in TreeSitterParser("typescript").parse(path)["functions"]] == names


@pytest.mark.parametrize("body", [
    "let a = b; let b = a; a.start()",
    "function f() { return f() }\nf().start()",
    "class A extends A {}\nnew A().start()",
    "type T = T[]\ndeclare const t: T\nt[0].start()",
    "x" + ".y" * 400 + ".start()",
])
def test_cyclic_and_deep_code_terminates(tmp_path, body):
    _calls(tmp_path, {"main.ts": body + "\n"}, "main.ts")


def test_scope_facts_are_plain_data(tmp_path):
    parser = TreeSitterParser("typescript")
    path = tmp_path / "a.ts"
    path.write_text(dedent(ENGINE), encoding="utf-8")
    json.dumps({str(key): value for key, value in parser.parse(path)["js_scopes"]["scopes"].items()})


@pytest.mark.parametrize("text, expected", [
    ("Engine", ("ref", ("Engine",), ())),
    ("?Engine", ("ref", ("Engine",), ())),
    ("module:cars/engine~Engine", ("ref", ("Engine",), ())),
    ("Array.<Engine>", ("ref", ("Array",), (("ref", ("Engine",), ()),))),
    ("Engine[]", ("list", ("ref", ("Engine",), ()))),
    ("string", ("plain",)),
    ("*", None),
])
def test_jsdoc_type(text, expected):
    assert jsdoc_type(text) == expected
