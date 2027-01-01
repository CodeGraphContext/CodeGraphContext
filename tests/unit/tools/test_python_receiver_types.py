"""``receiver.method()`` resolves through what the code assigns, declares and returns.

Every class below that is not the right answer also defines ``start`` (``Alarm`` sorts
first), so a target picked by name alone is a wrong one. Files go through the real
parser: these tests cover ``languages/python_scopes.py`` and
``resolution/python_receiver_types.py`` together.
"""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.python_import_targets import PythonImportTargets
from codegraphcontext.tools.indexing.resolution.python_receiver_types import PythonReceiverTypes
from codegraphcontext.tools.languages.python import pre_scan_python

LIBRARY = {
    "alarm.py": """
        class Alarm:
            def start(self): ...
            def stop(self): ...
        """,
    "robot.py": """
        class Robot:
            def start(self): ...
        """,
    "engine.py": """
        from __future__ import annotations
        from typing import TypeVar
        from robot import Robot
        T = TypeVar("T")

        class Machine:
            def warm(self): ...
            def fluent(self): return self
            def __enter__(self: T) -> T: return self

        class Engine(Machine):
            def start(self): ...
            def part(self): return Robot()
            def declared(self) -> "Robot": return unknown()
            def filter(self): ...
            @property
            def spare(self): return Robot()
            @classmethod
            def create(cls): return cls()
            @staticmethod
            def build(): return Robot()
            async def fetch(self): return Robot()

        class Turbo(Engine): ...

        def make(): return Engine()
        def pick(flag): return Engine() if flag else None
        shared = Engine()
        """,
}


@pytest.fixture(scope="module")
def parser():
    return TreeSitterParser("python")


@pytest.fixture
def resolve(tmp_path, parser):
    """``resolve(source)`` -> ``{full call name: "Class.method" / "function" / None}`` for
    the calls of ``app.py``, resolved next to the library above."""

    def run(source, *, reverse=False, edit=None, diagnostics=None):
        files = []
        for name, text in {**LIBRARY, "app.py": source}.items():
            path = tmp_path / name
            path.write_text(dedent(text), encoding="utf-8")
            files.append(path)
        parsed = [{**parser.parse(path, False), "repo_path": str(tmp_path)} for path in files]
        for file_data in parsed:
            if edit:
                edit(file_data)
        if reverse:
            parsed.reverse()
        groups = build_function_call_groups(parsed, pre_scan_python(sorted(files), parser), {}, diagnostics)
        owners = {
            (Path(fd["path"]).name, fn["name"], fn["line_number"]): fn["class_context"]
            for fd in parsed for fn in fd["functions"]
        }
        app = next(fd for fd in parsed if fd["path"].endswith("app.py"))
        links = {call["full_name"]: None for call in app["function_calls"]}
        for edge in (edge for group in groups for edge in group):
            if not edge["caller_file_path"].endswith("app.py"):
                continue
            target = (Path(edge["called_file_path"]).name, edge["called_name"], edge["called_line_number"])
            owner = owners.get(target, edge.get("called_context"))
            links[edge["full_call_name"]] = f"{owner}.{target[1]}" if owner else target[1]
        return links

    return run


HEADER = """
from typing import Optional, Union
import engine
from engine import Engine, Turbo, make, pick, shared
from robot import Robot
"""


@pytest.mark.parametrize("body, call, target", [
    # assignments
    ("def f():\n    e = Engine()\n    e.start()", "e.start", "Engine.start"),
    ("def f():\n    a = b = Engine()\n    a.start()", "a.start", "Engine.start"),
    ("def f():\n    e = Engine()\n    g = e\n    g.start()", "g.start", "Engine.start"),
    ("def f():\n    if (e := Engine()):\n        e.start()", "e.start", "Engine.start"),
    ("def f():\n    e = None\n    e = Engine()\n    e.start()", "e.start", "Engine.start"),
    ("def f():\n    e = engine.Engine()\n    e.start()", "e.start", "Engine.start"),
    ("def f():\n    with Engine() as e:\n        e.start()", "e.start", "Engine.start"),
    ("def f():\n    shared.start()", "shared.start", "Engine.start"),
    ("def f():\n    engine.shared.start()", "engine.shared.start", "Engine.start"),
    ("def f():\n    from engine import Engine as E\n    E().start()", "E().start", "Engine.start"),
    # declared types
    ("def f(e: Engine):\n    e.start()", "e.start", "Engine.start"),
    ("def f(e: 'Engine' = None):\n    e.start()", "e.start", "Engine.start"),
    ("def f(e: Optional[Engine]):\n    e.start()", "e.start", "Engine.start"),
    ("def f(e: Engine | None):\n    e.start()", "e.start", "Engine.start"),
    ("def f(e: engine.Engine):\n    e.start()", "e.start", "Engine.start"),
    ("def f(e: type[Engine]):\n    e().start()", "e().start", "Engine.start"),
    ("def f(e: Optional[Engine] = None):\n    e = e or Engine()\n    e.start()", "e.start", "Engine.start"),
    ("def f():\n    e: Mapping = Engine()\n    e.start()", "e.start", "Engine.start"),
    # return values
    ("def f():\n    make().start()", "make().start", "Engine.start"),
    ("def f():\n    pick(1).start()", "pick(1).start", "Engine.start"),
    ("def f():\n    e = Engine()\n    e.part().start()", "e.part().start", "Robot.start"),
    ("def f():\n    p = Engine().part()\n    p.start()", "p.start", "Robot.start"),
    ("def f():\n    Engine().declared().start()", "Engine().declared().start", "Robot.start"),
    ("def f():\n    Engine().spare.start()", "Engine().spare.start", "Robot.start"),
    ("def f():\n    Engine.build().start()", "Engine.build().start", "Robot.start"),
    ("async def f():\n    p = await Engine().fetch()\n    p.start()", "p.start", "Robot.start"),
    # inheritance: the base that defines the method, and the receiver's own type kept
    ("def f():\n    Turbo().start()", "Turbo().start", "Engine.start"),
    ("def f():\n    Turbo().warm()", "Turbo().warm", "Machine.warm"),
    ("def f():\n    Turbo().fluent().part()", "Turbo().fluent().part", "Engine.part"),
    ("def f():\n    Turbo.create().start()", "Turbo.create().start", "Engine.start"),
    ("class C(Turbo):\n    def f(self):\n        self.warm()", "self.warm", "Machine.warm"),
    ("class C(Engine):\n    def start(self):\n        super().start()", "super().start", "Engine.start"),
    # containers and unpacking
    ("def f():\n    for e in [Engine()]:\n        e.start()", "e.start", "Engine.start"),
    ("def f(all: list[Engine]):\n    return [e.start() for e in all]", "e.start", "Engine.start"),
    ("def f(all: dict[str, Engine]):\n    for name, e in all.items():\n        e.start()", "e.start", "Engine.start"),
    ("def f(all: dict[str, Engine]):\n    all['a'].start()", "all['a'].start", "Engine.start"),
    ("def f(all: list[Engine]):\n    for n, e in enumerate(all):\n        e.start()", "e.start", "Engine.start"),
    ("def f():\n    e, r = Engine(), Robot()\n    r.start()", "r.start", "Robot.start"),
    ("def f(pair: tuple[int, Robot]):\n    n, r = pair\n    r.start()", "r.start", "Robot.start"),
    ("def f(*all: Engine):\n    for e in all:\n        e.start()", "e.start", "Engine.start"),
    # what a check establishes, in its body and after a guard
    ("def f(e):\n    if isinstance(e, Engine):\n        e.start()", "e.start", "Engine.start"),
    ("def f(e):\n    if not isinstance(e, Engine):\n        return\n    e.start()", "e.start", "Engine.start"),
    ("def f(e):\n    assert isinstance(e, Engine)\n    e.start()", "e.start", "Engine.start"),
    ("def f(e: Union[Engine, Robot]):\n    if isinstance(e, Robot):\n        e.start()", "e.start", "Robot.start"),
    # a name that stands for a type
    ("Motor = Engine\ndef f(e: Motor):\n    e.start()", "e.start", "Engine.start"),
    ("Motor = Optional[Engine]\ndef f(e: Motor):\n    e.start()", "e.start", "Engine.start"),
    # only one type of a union has the method
    ("def f(e: Union[Engine, Robot]):\n    e.part()", "e.part", "Engine.part"),
    # a method that shares its name with a builtin or a parameter of the caller
    ("def f(e: Engine):\n    e.filter()", "e.filter", "Engine.filter"),
    ("def f(e: Engine, start):\n    e.start()", "e.start", "Engine.start"),
])
def test_receiver_type_decides_the_target(resolve, body, call, target):
    assert resolve(HEADER + body + "\n")[call] == target


@pytest.mark.parametrize("init", [
    "def __init__(self):\n        self.engine = Engine()",
    "def __init__(self, engine: Engine):\n        self.engine = engine",
    "def __init__(self, engine: Optional[Engine] = None):\n        self.engine = engine or Engine()",
    "engine: Engine",
    "engine = None\n    def attach(self):\n        self.engine = make()",
    "@property\n    def engine(self):\n        return Engine()",
])
def test_attributes_of_self(resolve, init):
    links = resolve(HEADER + f"""
class Car:
    {init}
    def start(self): ...
    def drive(self):
        self.engine.start()
        self.engine.part().start()
        self.start()

class Van(Car):
    def go(self):
        self.engine.warm()

def outside(car: Car):
    car.engine.stop_all()
    car.engine.part()
""")
    assert links["self.engine.start"] == "Engine.start"
    assert links["self.engine.part().start"] == "Robot.start"
    assert links["self.start"] == "Car.start"
    assert links["self.engine.warm"] == "Machine.warm"
    assert links["car.engine.part"] == "Engine.part"


def test_module_level_singleton_assigned_in_a_function(resolve):
    links = resolve(HEADER + """
_engine = None
def get():
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine
def f():
    get().start()
""")
    assert links["get().start"] == "Engine.start"


@pytest.mark.parametrize("returns", ["T", "T | None", "'Late[T] | T'"])
def test_descriptor_gives_the_type_its_annotation_names(resolve, returns):
    links = resolve(HEADER + f"""
from typing import Generic, TypeVar
T = TypeVar("T")
class Late(Generic[T]):
    def __get__(self, instance, owner) -> {returns}: ...
    def start(self): ...
class Car:
    engine: Late[Engine] = Late()
def f(car: Car):
    car.engine.start()
""")
    assert links["car.engine.start"] == "Engine.start"


def test_what_follows_a_guard_is_narrowed_only_when_the_guard_leaves(resolve):
    source = HEADER + "def f(e):\n    if not isinstance(e, Engine):\n        log()\n    e.start()\n"
    assert resolve(source)["e.start"] == resolve(source, edit=lambda fd: fd.pop("py_scopes"))["e.start"]


@pytest.mark.parametrize("source, call", [
    ("def f(stuff):\n    stuff.items()\nclass Bag:\n    def items(self): ...", "stuff.items"),
    ("from urllib.parse import urljoin\ndef f():\n    urljoin('a', 'b')\nclass Page:\n    def urljoin(self): ...",
     "urljoin"),
    ("import library\ndef f():\n    library.start()", "library.start"),
    ("def f(text: str):\n    text.start()", "text.start"),
])
def test_what_is_not_of_the_repository_links_to_no_namesake(resolve, source, call):
    assert resolve(source + "\n")[call] is None


def test_imported_overloaded_function_is_the_implementation(tmp_path, parser):
    (tmp_path / "over.py").write_text(
        "import typing\n@typing.overload\ndef spin(n: int): ...\n@typing.overload\ndef spin(n: str): ...\n"
        "def spin(n): return n\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("from over import spin\ndef f():\n    spin(1)\n", encoding="utf-8")
    paths = [tmp_path / "over.py", tmp_path / "app.py"]
    data = [{**parser.parse(path, False), "repo_path": str(tmp_path)} for path in paths]
    rows = [row for group in build_function_call_groups(data, pre_scan_python(paths, parser)) for row in group]
    assert [(row["called_name"], row["called_line_number"]) for row in rows
            if row["caller_file_path"].endswith("app.py")] == [("spin", 6)]


def test_diamond_follows_the_mro(resolve):
    links = resolve("""
class Top:
    def run(self): ...
class Left(Top): ...
class Right(Top):
    def run(self): ...
class Bottom(Left, Right): ...
def f():
    Bottom().run()
""")
    assert links["Bottom().run"] == "Right.run"


def test_known_class_without_the_method_links_to_no_namesake(resolve):
    """``Alarm.stop`` is the only ``stop`` in the repository, and Engine has none."""
    diagnostics = []
    links = resolve(HEADER + "def f():\n    e = Engine()\n    e.stop()\n", diagnostics=diagnostics)
    assert links["e.stop"] is None
    assert [d["full_call_name"] for d in diagnostics if d["reason"] == "python_member_not_found"] == ["e.stop"]


@pytest.mark.parametrize("body", [
    "def f(flag):\n    e = Engine()\n    if flag:\n        e = Robot()\n    e.start()",  # two types
    "def f(e: Union[Engine, Robot]):\n    e.start()",
    "def f(e):\n    e.start()",
    "def f(items):\n    e = Engine()\n    for e in items:\n        e.start()",
    "def f(items):\n    e = Engine()\n    return [e.start() for e in items]",  # its own `e`
    "def f():\n    e = Engine()\n    return lambda e: e.start()",
    "def f():\n    e, g = Engine(), Robot()\n    e.start()",
    "@decorate\ndef get():\n    return Engine()\ndef f():\n    e = get()\n    e.start()",
    "def f():\n    e = Engine().fetch()\n    e.start()",  # a coroutine, not awaited
])
def test_unknown_receiver_keeps_the_general_resolution(resolve, body):
    """No type is claimed: the result is what it is without the scope facts."""
    source = HEADER + body + "\n"
    assert resolve(source)["e.start"] == resolve(source, edit=lambda fd: fd.pop("py_scopes"))["e.start"]


@pytest.mark.parametrize("body", [
    "def a():\n    return b()\ndef b():\n    return a()\ndef f():\n    a().start()",
    "class A(B): ...\nclass B(A): ...\ndef f():\n    A().start()",
    "def f():\n    e = e.next()\n    e.start()",
    "def f():\n    " + "make()" + ".fluent()" * 120 + ".start()",
])
def test_cyclic_and_deep_code_terminates(resolve, body):
    resolve(HEADER + body + "\n")


def test_running_out_of_stack_leaves_the_receiver_unknown(tmp_path, parser):
    """Generated code can nest deeper than the interpreter allows: one unresolved call,
    not an aborted index, at whatever depth the limit is reached."""
    classes = "".join(f"class C{n}(C{n - 1}):\n    def m(self): return C{n - 1}()\n" for n in range(1, 60))
    path = tmp_path / "deep.py"
    path.write_text("class C0:\n    def m(self): ...\n" + classes + "def f():\n    C59().m().m().m()\n")
    file_data = {**parser.parse(path, False), "repo_path": str(tmp_path)}
    call = max(file_data["function_calls"], key=lambda c: len(c["full_name"]))
    limit, depth = sys.getrecursionlimit(), len(inspect.stack(0))
    answers = []
    try:
        for room in range(40, 400, 7):
            types = PythonReceiverTypes([file_data], PythonImportTargets([file_data]))
            sys.setrecursionlimit(depth + room)
            answers.append(types.member_target(file_data, call))
    finally:
        sys.setrecursionlimit(limit)
    assert answers[0] is None
    assert answers[-1].owner == "C57"


def test_result_does_not_depend_on_file_order(resolve):
    source = HEADER + """
def ping(n):
    return pong(n) if n else Engine()
def pong(n):
    return ping(n) if n else Engine()
def f():
    ping(1).start()
    pong(1).start()
    make().part().start()
"""
    links = resolve(source)
    assert links == resolve(source, reverse=True)
    assert links["ping(1).start"] == links["pong(1).start"] == "Engine.start"


def test_scope_facts_are_plain_data(tmp_path, parser):
    """They are handed between processes and kept by the watcher."""
    path = tmp_path / "engine.py"
    path.write_text(dedent(LIBRARY["engine.py"]), encoding="utf-8")
    json.dumps(parser.parse(path, False)["py_scopes"])
