"""C# calls resolve through namespaces, overloads and the types of what the code declares.

``Alarm`` sorts first and has the same method names as the right answer, so a target picked
by name alone is a wrong one. Files go through the real parser: these tests cover
``languages/csharp_scopes.py`` and ``resolution/csharp_targets.py``.
"""

from pathlib import Path
from textwrap import dedent

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups

MODEL = """
    using System.Collections.Generic;
    using System.Threading.Tasks;
    namespace Model;
    public class Alarm {
        public void Start() {}
    }
    public class Engine {
        public void Start() {}
        public Engine Self() => this;
        public static Engine operator +(Engine e, Alarm a) => e;
    }
    public class Turbo : Engine {}
    public class Car {
        public Engine Engine { get; set; }
        public List<Engine> Spares = new();
        public Task<Engine> Fetch() => null;
        public T Make<T>() => default;
    }
    public static class Extensions {
        public static void Tune(this Engine e) {}
        public static void Tune(this Alarm a) {}
    }
    public class Log {
        public static void Write(int x) {}
        public static void Write(string x) {}
        public static void Write(params object[] x) {}
    }
    """


def _calls(root: Path, files: dict, only: str):
    """``{line: {"file:line"}}`` of the calls *only* makes."""
    data = []
    parser = TreeSitterParser("c_sharp")
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(source).lstrip("\n"), encoding="utf-8")
        data.append({**parser.parse(path), "repo_path": str(root)})
    assert not any("error" in item for item in data)
    stored = {(item["path"], node["name"], node["line_number"])
              for item in data for kind in ("functions", "classes", "structs", "interfaces", "records")
              for node in item.get(kind, [])}
    found = {}
    for row in (row for group in build_function_call_groups(data, {}) for row in group):
        if row["resolution_tier"] == 9 or row["caller_file_path"] != str(root / only):
            continue
        key = (row["called_file_path"], row["called_name"], row["called_line_number"])
        assert key in stored, f"links to a node that isn't stored: {key}"
        target = f"{Path(key[0]).relative_to(root).as_posix()}:{key[2]}"
        found.setdefault(row["line_number"], set()).add(target)
    return found


@pytest.mark.parametrize("body, line", [
    ("car.Engine.Start();", 8),
    ("car.Engine.Self().Start();", 8),
    ("foreach (var e in car.Spares) e.Start();", 8),
    ("car.Spares[0].Start();", 8),
    ("(await car.Fetch()).Start();", 8),
    ("car.Make<Alarm>().Start();", 5),
    ("car.Spares.ForEach(e => e.Start());", 8),
    ("car.Spares.First().Start();", 8),
    ("(car.Engine + new Alarm()).Start();", 8),
    ("turbo.Start();", 8),
    ("turbo.Tune();", 20),
    ("new Alarm().Tune();", 21),
    ("Log.Write(1);", 24),
    ('Log.Write("a");', 25),
    ("Log.Write(1, 2);", 26),
])
def test_the_type_of_a_value_selects_the_method(tmp_path, body, line):
    source = f"""
        using System.Linq;
        using Model;
        class App {{
            async void Run(Car car, Turbo turbo) {{
                {body}
            }}
        }}
        """
    assert f"Model.cs:{line}" in _calls(tmp_path, {"Model.cs": MODEL, "App.cs": source}, "App.cs")[5]


def test_an_interface_call_may_reach_its_implementations(tmp_path):
    files = {"App.cs": """
        interface IShape { int Area(); }
        class Square : IShape { public int Area() => 1; }
        class Lake { public int Area() => 2; }
        class App {
            int Run(IShape s) => s.Area();
        }
        """}
    assert _calls(tmp_path, files, "App.cs") == {5: {"App.cs:1", "App.cs:2"}}


def test_constructors_run_other_constructors(tmp_path):
    files = {"App.cs": """
        class Base {
            public Base(int a) {}
            public Base(string a) {}
        }
        class Derived : Base {
            public Derived() : this("x") {}
            public Derived(string a) : base(a) {}
        }
        """}
    assert _calls(tmp_path, files, "App.cs") == {6: {"App.cs:7"}, 7: {"App.cs:3"}}


def test_a_lambda_body_that_does_not_fit_rules_an_overload_out(tmp_path):
    files = {"App.cs": """
        using System;
        using System.Collections.Generic;
        class Address { public string Street; }
        class Query<T> {}
        static class Extensions {
            public static void Then<T, P>(this Query<T> q, Func<T, P> f) {}
            public static void Then<T, P>(this Query<IEnumerable<T>> q, Func<T, P> f) {}
        }
        class App {
            void Run(Query<IEnumerable<Address>> q) {
                q.Then(a => a.Street);
            }
        }
        """}
    assert _calls(tmp_path, files, "App.cs") == {11: {"App.cs:7"}}


def test_an_implicit_conversion_does_not_rule_a_method_out(tmp_path):
    files = {"App.cs": """
        class Token { public static implicit operator Token(int x) => null; }
        class App {
            void Use(Token t) {}
            void Run() {
                Use(4);
            }
        }
        """}
    assert _calls(tmp_path, files, "App.cs") == {5: {"App.cs:3"}}


def test_a_library_call_is_not_linked(tmp_path):
    files = {"App.cs": """
        using System;
        class Alarm { public void WriteLine(string s) {} }
        class App {
            void Run() {
                Console.WriteLine("x");
            }
        }
        """}
    assert _calls(tmp_path, files, "App.cs") == {}


def test_circular_declarations_end(tmp_path):
    files = {"App.cs": """
        class A : B { public A Next() => this; }
        class B : A {}
        class App {
            void Run(A a) { a.Next().Next().Missing(); }
        }
        """}
    _calls(tmp_path, files, "App.cs")


def test_a_callback_is_followed_to_the_method_that_is_passed(tmp_path):
    files = {"App.cs": """
        using System;
        class App {
            static void Hello(int a) {}
            void Each(Action<int> handler) {
                handler(1);
            }
            void Run() {
                Each(Hello);
            }
        }
        """}
    assert _calls(tmp_path, files, "App.cs") == {5: {"App.cs:3"}, 8: {"App.cs:4"}}
