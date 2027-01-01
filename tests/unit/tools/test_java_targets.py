"""A Java call reaches the method its receiver's and arguments' types select.

Files go through the real parser, so these tests cover ``languages/java_scopes.py`` and
``resolution/java_targets.py`` together. ``Alarm`` also defines most of the methods called,
so a target picked by name alone is a wrong one.
"""

from textwrap import dedent

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.java_targets import JavaTargets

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


WORKERS = """
    static class Worker {
        void plain() {} void plain(int times) {} final void last() {} static void shared() {} private void own() {}
    }
    static class Fast extends Worker {
        void plain() { super.plain(); } static void shared() {} private void own() {}
    }
"""


@pytest.mark.parametrize("call, expected", [
    ("worker.plain();", {"Worker.plain", "~Fast.plain"}),
    ("worker.plain(1);", {"Worker.plain"}),
    ("fast.plain();", {"Fast.plain"}),
    ("worker.last();", {"Worker.last"}),
    ("worker.shared();", {"Worker.shared"}),
    ("worker.own();", {"Worker.own"}),
])
def test_a_subclass_method_may_run_instead_of_the_one_it_overrides(tmp_path, call, expected):
    assert _targets(tmp_path, f"Worker worker = null; Fast fast = null; {call}", WORKERS) == expected


def test_a_super_call_runs_the_method_of_the_superclass(tmp_path):
    assert _targets(tmp_path, "", WORKERS + "static class Faster extends Fast { void plain() {} }", "plain") == {
        "Worker.plain"}


LETTERS = """
    static class Letters implements Iterator<String>, Comparable<Letters> {
        public boolean hasNext() { return false; } public String next() { return null; }
        public int compareTo(Letters other) { return 0; } public String toString() { return ""; }
        private void remove(int a) {}
    }
"""


@pytest.mark.parametrize("call, expected", [
    ("Iterator<String> i = null; i.next();", {"~Letters.next"}),
    ("Comparable<Object> c = null; c.compareTo(unknown);", {"~Letters.compareTo"}),
    ("Comparable<Object> c = null; c.compareTo(1);", set()),  # Letters are not compared to numbers
    ("unknown.toString();", set()),  # any class may be behind an Object
    ("List<String> l = null; l.iterator().next();", {"~Letters.next"}),
    ("List<String> l = null; l.size();", set()),
])
def test_a_library_type_may_be_one_of_the_repositorys(tmp_path, call, expected):
    assert _targets(tmp_path, call, LETTERS) == expected


@pytest.mark.parametrize("classes, linked", [(10, 10), (11, 0)])
def test_a_library_type_with_many_implementations_is_not_linked(tmp_path, classes, linked):
    many = "".join(
        f"static class I{n} implements Iterator<String> {{ public boolean hasNext() {{ return false; }} "
        "public String next() { return null; } }\n" for n in range(classes))
    assert len(_targets(tmp_path, "Iterator<String> i = null; i.next();", many)) == linked


def test_a_call_on_a_kotlin_type_is_left_to_the_general_resolution(tmp_path):
    """Also when a Java class extends the type and so has a method that may run."""
    path = tmp_path / "Main.java"
    path.write_text("package p;\nclass Fast extends Engine { public void start() {} }\n"
                    "class Main { void run(Engine engine) { engine.start(); } }", encoding="utf-8")
    java = TreeSitterParser("java").parse(path)
    kotlin = {"lang": "kotlin", "package_name": "p", "classes": [{"name": "Engine"}]}
    call, = java["function_calls"]
    assert JavaTargets([java, kotlin]).edges(java["path"], call) is None


def test_links_use_the_names_and_lines_of_a_scip_index(tmp_path):
    """SCIP puts a method on the line of its name and calls a constructor <init>."""
    path = tmp_path / "A.java"
    path.write_text("""class A {
    @Deprecated
    A() { run(); }
    void run() {}
}
class B extends A {
    @Override
    void run() {}
}""", encoding="utf-8")
    parsed = TreeSitterParser("java").parse(path)

    def links():
        return {
            (row["caller_name"], row["caller_line_number"], row["called_name"], row["called_line_number"])
            for group in build_function_call_groups([parsed], {}) for row in group}

    assert links() == {("A", 2, "run", 4), ("A", 2, "run", 7)}
    for function, name, line in zip(parsed["functions"], ("<init>", "run", "run"), (3, 4, 8)):
        function.update(name=name, line_number=line)
    assert links() == {("<init>", 3, "run", 4), ("<init>", 3, "run", 8)}


def test_constructors_run_other_constructors(tmp_path):
    calls = _calls(tmp_path, {"Base.java": "class Base {\n Base(int size) {}\n Base(String name) {} }", "Bare.java": (
        "class Bare {}"), "Main.java": """
        class Main extends Base {
            Main() { this("main"); }
            Main(String name) { super(name); }
        }
        class Other extends Bare { Other() { super(); } }
        enum Color {
            RED(1), BLUE("b") { };
            Color(int code) {}
            Color(String name) {}
        }
        enum Plain { ONE }
        """})
    assert calls == {
        ("Main", "Main.Main:3", True), ("Main", "Base.Base:3", True), ("Other", "Bare", True),
        ("Main.java", "Color.Color:8", True), ("Main.java", "Color.Color:9", True)}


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
