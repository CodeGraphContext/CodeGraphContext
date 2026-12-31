"""A Java call reaches the method its receiver's and arguments' types select.

Files go through the real parser, so these tests cover ``languages/java_scopes.py`` and
``resolution/java_targets.py`` together. ``Alarm`` also defines most of the methods called,
so a target picked by name alone is a wrong one.
"""

from textwrap import dedent

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups

LIBRARY = {
    "lib/Alarm.java": """
        package lib;
        public class Alarm { public void start() {} public void map() {} public void set(int a) {} }
        """,
    "lib/Robot.java": """
        package lib;
        public class Robot { public void start() {} public String name; }
        """,
    "lib/Machine.java": """
        package lib;
        public abstract class Machine { public void warm() {} public abstract void halt(); }
        """,
    "lib/Engine.java": """
        package lib;
        import java.util.List;
        public class Engine extends Machine {
            public final Robot spare = new Robot();
            public void start() {}
            public void halt() {}
            public Robot part() { return spare; }
            public List<Robot> parts() { return null; }
            public static Engine create() { return new Engine(); }
            public <T> T same(T value) { return value; }
        }
        """,
    "lib/Box.java": """
        package lib;
        public class Box<T> { public T value; public T open() { return value; } }
        """,
    "lib/Shape.java": """
        package lib;
        public interface Shape { void draw(); }
        """,
    "lib/Circle.java": """
        package lib;
        public class Circle implements Shape { public void draw() {} }
        """,
    "lib/Square.java": """
        package lib;
        public class Square implements Shape { public void draw() {} }
        """,
}


def _calls(tmp_path, sources, monkeypatch=None):
    """{(caller, "Type.method:line" or "Type", exact)} of every CALLS row."""
    parser = TreeSitterParser("java")
    files = []
    for name, text in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(text).lstrip("\n"), encoding="utf-8")
        files.append({**parser.parse(path), "repo_path": str(tmp_path)})
    rows = [row for group in build_function_call_groups(files, {}) for row in group]
    names = {(f["path"], fn["name"], fn["line_number"]): fn["class_context"] for f in files for fn in f["functions"]}
    result = set()
    for row in rows:
        target = row["called_name"]
        if row["target_label"] == "Function":
            owner = names[row["called_file_path"], target, row["called_line_number"]]
            target = f"{owner}.{target}:{row['called_line_number']}"
        result.add((row["caller_name"], target, row["confidence_label"] == "EXTRACTED"))
    return result


def _targets(tmp_path, body, members="", caller="run"):
    """What the statements *body* of a method call, without line numbers; `~` marks a possible override."""
    source = f"""package app;
import java.util.*;
import java.util.function.*;
import lib.*;
class Main {{
{members}
void run(Engine given, Box<Robot> box, Shape shape, Object unknown) throws Exception {{ {body} }}
}}
"""
    return {
        ("" if exact else "~") + target.split(":")[0]
        for name, target, exact in _calls(tmp_path, {**LIBRARY, "app/Main.java": source}) if name == caller
    }


@pytest.mark.parametrize("body, expected", [
    ("given.start();", {"Engine.start"}),
    ("Engine e = Engine.create(); e.start();", {"Engine.create", "Engine.start"}),
    ("var e = Engine.create(); e.start();", {"Engine.create", "Engine.start"}),
    ("given.part().start();", {"Engine.part", "Robot.start"}),
    ("given.spare.start();", {"Robot.start"}),
    ("given.warm();", {"Machine.warm"}),
    ("box.open().start();", {"Box.open", "Robot.start"}),
    ("box.value.start();", {"Robot.start"}),
    ("given.same(new Robot()).start();", {"Engine.same", "Robot", "Robot.start"}),
    ("new Engine().start();", {"Engine", "Engine.start"}),
    ("((Robot) unknown).start();", {"Robot.start"}),
    ("lib.Engine.create();", {"Engine.create"}),
    ("Robot[] all = null; all[0].start();", {"Robot.start"}),
    ("for (Robot r : given.parts()) { r.start(); }", {"Engine.parts", "Robot.start"}),
    ("given.parts().forEach(r -> r.start());", {"Engine.parts", "Robot.start"}),
    ("given.parts().stream().filter(r -> r != null).findFirst().get().start();", {"Engine.parts", "Robot.start"}),
    ("Map<String, Robot> m = null; m.get(\"a\").start();", {"Robot.start"}),
    ("Consumer<Robot> c = r -> r.start();", {"Robot.start"}),
    ("if (unknown instanceof Robot r) { r.start(); }", {"Robot.start"}),
    ("(unknown == null ? given.part() : given.spare).start();", {"Engine.part", "Robot.start"}),
    # An inner scope hides the parameter of the same name, and only inside it.
    ("Runnable r = () -> { Robot given2 = null; given2.start(); }; given.start();", {"Robot.start", "Engine.start"}),
])
def test_the_receivers_type_selects_the_method(tmp_path, body, expected):
    assert _targets(tmp_path, body) == expected


@pytest.mark.parametrize("body", [
    "unknown.start();", "unknown.toString();", "missing().start();", "new Missing().start();",
    "Object o = given.parts(); o.start();", "Engine[] all = null; all.start();",
])
def test_a_call_that_cannot_be_typed_is_not_guessed(tmp_path, body):
    assert _targets(tmp_path, body) <= {"Engine.parts"}


def test_java_methods_may_be_named_like_python_builtins(tmp_path):
    assert _targets(tmp_path, "new Alarm().map(); hash();", "void hash() {}") == {"Alarm", "Alarm.map", "Main.hash"}


def test_calls_through_fields(tmp_path):
    members = "private Engine engine; class Inner { void inner() { engine.start(); outer(); } } void outer() {}"
    assert _targets(tmp_path, "this.engine.start(); engine.part().start();", members) == {
        "Engine.start", "Engine.part", "Robot.start"}
    assert _targets(tmp_path, "", members, caller="inner") == {"Engine.start", "Main.outer"}


OVERLOADS = """package app;
import lib.*;
class Over {
    void f(int a) {}
    void f(long a) {}
    void f(Object a) {}
    void f(String a) {}
    void f(Machine a) {}
    void f(int a, Object... rest) {}
    void f(int[] a) {}
    void run(Engine engine, Integer boxed, Missing missing, short small) {
        %s
    }
}
"""


@pytest.mark.parametrize("call, line", [
    ("f(1);", 4), ("f(1L);", 5), ("f('a');", 4), ("f(small);", 4), ("f(1 + 2L);", 5), ("f(1.5);", 6),
    ('f("a");', 7), ('f("a" + 1);', 7), ("f(engine);", 8), ("f(boxed);", 6), ("f(1, 2, 3);", 9), ("f(new int[2]);", 10),
    ("f(missing);", None),  # may be a Machine
    ("f(null);", None),  # String, Machine and int[] all fit
])
def test_overloads_are_chosen_like_java_does(tmp_path, call, line):
    calls = _calls(tmp_path, {**LIBRARY, "app/Over.java": OVERLOADS % call})
    assert {target for name, target, _ in calls if name == "run"} == ({f"Over.f:{line}"} if line else set())


def test_an_undecided_overload_is_reported(tmp_path):
    path = tmp_path / "A.java"
    path.write_text("class A { void f(B b) {} void f(C c) {} void run(Missing m) { f(m); m.g(); } }\n"
                    "class B {} class C {}", encoding="utf-8")
    skipped = []
    build_function_call_groups([TreeSitterParser("java").parse(path)], {}, diagnostics=skipped)
    assert [(d["reason"], d["caller_name"], d["full_call_name"]) for d in skipped] == [
        ("unresolved_overloaded_call", "run", "f")]


def test_an_interface_call_may_reach_every_implementation(tmp_path):
    assert _targets(tmp_path, "shape.draw();") == {"Shape.draw", "~Circle.draw", "~Square.draw"}
    # The receiver's own type limits what may run.
    assert _targets(tmp_path, "Circle c = null; c.draw();") == {"Circle.draw"}
    assert _targets(tmp_path, "Machine m = given; m.halt(); m.warm();") == {
        "Machine.halt", "~Engine.halt", "Machine.warm"}


def test_calls_of_an_anonymous_class_belong_to_its_methods(tmp_path):
    """`FACTORY = new Shape() { void draw() { … } }`: draw() makes the call, not FACTORY."""
    calls = _calls(tmp_path, {**LIBRARY, "app/Main.java": """
        package app;
        import lib.*;
        class Main {
            static final Shape FACTORY = new Shape() {
                public void draw() { Engine.create(); helper(); }
                void helper() {}
            };
            static final Engine ENGINE = Engine.create();
            static { Engine.create(); }
        }
        """})
    made = {(caller, target.split(":")[0]) for caller, target, _ in calls if caller in {
        "draw", "FACTORY", "ENGINE", "Main.java"}}
    # `new Shape() {…}` runs no constructor of the interface.
    assert made == {
        ("draw", "Engine.create"), ("draw", "Main.helper"), ("ENGINE", "Engine.create"), ("Main.java", "Engine.create")}


def test_static_imports_and_nested_types(tmp_path):
    calls = _calls(tmp_path, {**LIBRARY, "lib/Util.java": """
        package lib;
        public class Util {
            public static void help() {}
            public static class Builder { public Builder add() { return this; } public Engine build() { return null; } }
        }
        """, "app/Main.java": """
        package app;
        import static lib.Util.help;
        import lib.Util;
        class Main { void run() { help(); new Util.Builder().add().build().start(); } }
        """})
    assert {target.split(":")[0] for name, target, _ in calls if name == "run"} == {
        "Util.help", "Builder", "Builder.add", "Builder.build", "Engine.start"}


def test_an_inner_class_is_created_from_its_outer_instance(tmp_path):
    outer = "package lib; public class Outer { public class Inner { public void start() {} } }"
    calls = _calls(tmp_path, {**LIBRARY, "lib/Outer.java": outer, "app/Main.java": """
        package app;
        class Main { void run(lib.Outer outer) { outer.new Inner().start(); } }
        """})
    assert {target for name, target, _ in calls if name == "run"} == {"Inner", "Inner.start:1"}


def test_a_class_of_the_same_name_in_another_source_root_is_not_the_target(tmp_path):
    tool = "package lib; public class Tool { public static void go() {} }"
    calls = _calls(tmp_path, {
        "main/lib/Tool.java": tool, "test/lib/Tool.java": tool,
        "main/lib/Main.java": "package lib; class Main { void run() { Tool.go(); } }",
    })
    assert calls == {("run", "Tool.go:1", True)}


def test_a_long_chain_resolves_to_its_end(tmp_path):
    builder = "class Builder { Builder add() { return this; } void done() {} }"
    calls = _calls(tmp_path, {"Builder.java": builder, "Main.java": (
        "class Main { void run() { new Builder()" + "\n.add()" * 80 + ".done(); } }")})
    assert calls == {("run", "Builder", True), ("run", "Builder.add:1", True), ("run", "Builder.done:1", True)}


def test_circular_declarations_end(tmp_path):
    calls = _calls(tmp_path, {"A.java": """
        class A extends B { void run() { var x = y; var y = x; x.go(); go(); } }
        class B extends A { void go() {} }
        """})
    assert calls == {("run", "B.go:2", True)}
