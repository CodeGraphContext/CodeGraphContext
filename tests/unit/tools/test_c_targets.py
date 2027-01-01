"""C and C++ calls resolve through includes, scopes, overloads and the types of what the code declares.

Names are chosen so that a target picked by name alone is a wrong one. Files go through the
real parsers: these tests cover ``languages/c_scopes.py`` and ``resolution/c_targets.py``.
"""

from pathlib import Path
from textwrap import dedent

import pytest

from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups


def _rows(root: Path, files: dict):
    data = []
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(source).lstrip("\n"), encoding="utf-8")
        parser = TreeSitterParser("c" if path.suffix == ".c" else "cpp")
        data.append({**parser.parse(path), "repo_path": str(root)})
    assert not any("error" in item for item in data)
    stored = {(item["path"], node["name"], node["line_number"])
              for item in data for kind in ("functions", "classes", "structs") for node in item.get(kind, [])}
    rows = [row for group in build_function_call_groups(data, {}) for row in group if row["resolution_tier"] != 9]
    for row in rows:
        key = (row["called_file_path"], row["called_name"], row["called_line_number"])
        assert key in stored, f"links to a node that isn't stored: {key}"
    return rows


def _calls(root: Path, files: dict, only: str):
    """``{line: {"file:line"}}`` of the calls *only* makes."""
    found = {}
    for row in _rows(root, files):
        if row["caller_file_path"] == str(root / only):
            target = f"{Path(row['called_file_path']).relative_to(root).as_posix()}:{row['called_line_number']}"
            found.setdefault(row["line_number"], set()).add(target)
    return found


# -- C -----------------------------------------------------------------------------------


def test_a_static_function_is_only_called_in_its_own_file(tmp_path):
    files = {
        "a.c": "static int reset(void) { return 1; }\nint a(void) { return reset(); }\n",
        "b.c": "static int reset(void) { return 2; }\nint b(void) {\n  return reset();\n}\n",
    }
    assert _calls(tmp_path, files, "b.c") == {3: {"b.c:1"}}


def test_a_declared_function_is_followed_to_its_definition(tmp_path):
    files = {
        "list.h": "struct list;\nchar *list_name(struct list *l);\n",
        "list.c": '#include "list.h"\nchar *list_name(struct list *l) { return 0; }\n',
        "main.c": '#include "list.h"\nint main(void) {\n  list_name(0);\n}\n',
    }
    assert _calls(tmp_path, files, "main.c") == {3: {"list.c:2"}}


def test_a_library_function_is_not_linked(tmp_path):
    files = {"main.c": "#include <stdio.h>\nint main(void) {\n  printf(\"x\");\n  return 0;\n}\n"}
    assert _calls(tmp_path, files, "main.c") == {}


def test_a_conditional_through_a_function_does_not_hide_it(tmp_path):
    files = {"main.c": """
        static int work(void) { return 1; }
        int run(int x) {
        #ifdef FAST
          if (x > 1) {
        #else
          if (x > 2) {
        #endif
            return work();
          }
          return 0;
        }
        """}
    assert _calls(tmp_path, files, "main.c") == {8: {"main.c:1"}}


# -- C++ ---------------------------------------------------------------------------------

DEVICES = """
    namespace dev {
    class Alarm {
     public:
      void start() {}
    };
    class Engine {
     public:
      Engine(int power) {}
      void start() {}
      Engine &self() { return *this; }
    };
    struct Car {
      Engine engine;
      Engine *spare();
      Alarm alarm;
    };
    Engine *Car::spare() { return &engine; }
    void tune(int level) {}
    void tune(const char *name) {}
    }
    """


@pytest.mark.parametrize("body, line", [
    ("dev::Engine e(1);\ne.start();", 9),
    ("dev::Alarm a;\na.start();", 4),
    ("dev::Engine *e = new dev::Engine(1);\ne->start();", 9),
    ("dev::Car car;\ncar.engine.start();", 9),
    ("dev::Car car;\ncar.alarm.start();", 4),
    ("dev::Car car;\ncar.spare()->self().start();", 9),
    ("dev::Car car;\nauto e = car.spare(); e->start();", 9),
    ("using namespace dev;\ntune(3);", 18),
    ("using namespace dev;\ntune(\"fast\");", 19),
])
def test_the_type_of_a_value_selects_the_method(tmp_path, body, line):
    files = {"dev.h": DEVICES, "main.cpp": '#include "dev.h"\nvoid run() {\n' + body + "\n}\n"}
    assert f"dev.h:{line}" in _calls(tmp_path, files, "main.cpp")[4]


def test_the_object_of_a_call_does_not_add_other_methods_of_the_name(tmp_path):
    files = {"dev.h": DEVICES, "main.cpp": '#include "dev.h"\nvoid run(dev::Car &car) {\n  car.engine.start();\n}\n'}
    assert _calls(tmp_path, files, "main.cpp") == {3: {"dev.h:9"}}


def test_a_method_of_a_base_class(tmp_path):
    files = {"main.cpp": """
        struct Other { void warm() {} };
        struct Base { void warm() {} };
        struct Derived : Base {};
        void run(Derived d) {
          d.warm();
        }
        """}
    assert _calls(tmp_path, files, "main.cpp") == {5: {"main.cpp:2"}}


def test_a_virtual_call_may_run_an_override(tmp_path):
    files = {"main.cpp": """
        struct Shape { virtual int area() { return 0; } };
        struct Square : Shape { int area() override { return 1; } };
        int run(Shape &s) {
          return s.area();
        }
        """}
    assert _calls(tmp_path, files, "main.cpp") == {4: {"main.cpp:1", "main.cpp:2"}}


def test_a_construction_links_to_the_constructor_or_else_the_class(tmp_path):
    files = {"main.cpp": """
        struct Plain { int x; };
        struct Made {
          Made(int a) {}
        };
        void run() {
          new Made(1);
          new Plain();
        }
        """}
    assert _calls(tmp_path, files, "main.cpp") == {6: {"main.cpp:3"}, 7: {"main.cpp:1"}}


def test_a_const_object_uses_the_const_overload(tmp_path):
    files = {"main.cpp": """
        struct Box {
          int &at(int i) { return v; }
          const int &at(int i) const { return v; }
          int v;
        };
        void run(Box &a, const Box &b) {
          a.at(0);
          b.at(0);
        }
        """}
    assert _calls(tmp_path, files, "main.cpp") == {7: {"main.cpp:2"}, 8: {"main.cpp:3"}}


@pytest.mark.parametrize("name", ["part.cc", "part.cxx", "part.hxx", "part.ipp", "part.inl", "part.tpp"])
def test_every_cpp_extension_is_registered(name):
    from codegraphcontext.tools.indexing.pre_scan import _register_prescans
    assert Path(name).suffix in _register_prescans()


def test_circular_declarations_end(tmp_path):
    files = {"main.cpp": """
        struct B;
        struct A : B { A *next(); };
        struct B : A {};
        typedef struct X Y;
        typedef Y X;
        void run(A a, X x) {
          a.next()->next()->missing();
          x.missing();
        }
        """}
    _rows(tmp_path, files)


def test_a_callback_is_followed_to_the_function_that_is_passed(tmp_path):
    files = {
        "main.c": """
        typedef void (*hook)(int);
        static void hello(int a) {}
        static void each(hook cb) {
          cb(1);
        }
        void run(void) { each(hello); }
        """,
        "other.c": "void cb(int a) {}\n",
    }
    assert _calls(tmp_path, files, "main.c") == {4: {"main.c:2"}, 6: {"main.c:3"}}


def test_a_function_pointer_is_not_the_function_of_its_name(tmp_path):
    files = {
        "main.c": "void run(void (*start)(int)) {\n  void (*stop)(int) = start;\n  start(1);\n  stop(1);\n}\n",
        "other.c": "void start(int a) {}\nvoid stop(int a) {}\n",
    }
    assert _calls(tmp_path, files, "main.c") == {}


def test_a_named_lambda_is_called(tmp_path):
    files = {"main.cpp": """
        void run() {
          auto twice = [](int x) { return x * 2; };
          twice(3);
        }
        """}
    assert _calls(tmp_path, files, "main.cpp") == {3: {"main.cpp:2"}}
