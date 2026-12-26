"""CALLS edges of C++ follow the types of the program: every expected edge is what g++ calls."""

import time

import pytest

from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


def _calls(root, files, order=None):
    """{"caller > file:line name"}, for functions and classes."""
    parser, data, known = TreeSitterParser("cpp"), [], set()
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for rel in order or files:
        parsed = parser.parse((root / rel).resolve(), False, index_source=False)
        parsed["repo_path"] = str(root.resolve())
        data.append(parsed)
        known |= {(parsed["path"], item["name"]) for key in ("functions", "classes") for item in parsed[key]}
    imports_map = pre_scan_for_imports([(root / rel).resolve() for rel in files], (".cpp", ".h"), lambda _: parser)
    prefix = str(root.resolve()) + "/"
    return {
        f"{e.get('caller_name', '-')} > {e['called_file_path'].removeprefix(prefix)}:{e['called_line_number']} {e['called_name']}"
        for group in build_function_call_groups(data, imports_map, None)
        for e in group
        if (e["called_file_path"], e["called_name"]) in known
    }


def _of(root, source):
    return {edge.replace("a.cpp:", "") for edge in _calls(root, {"a.cpp": source})}


@pytest.mark.parametrize(
    "body",
    [
        "Vec<B> v; B b; v.add(b" + ".s(0)" * 38 + ");",
        "Vec<B> v; B b0; " + "".join(f"auto& b{i + 1} = b{i}.s(0); " for i in range(38)) + "v.add(b38);",
        "Vec<B> v; B b; v.add(b" + ".s(0)" * 120 + ");",
        "Vec<B> v; B b0; " + "".join(f"auto& b{i + 1} = b{i}.s(0); " for i in range(120)) + "v.add(b120);",
    ],
)
def test_arguments_of_a_template_take_no_longer(tmp_path, body):
    source = (
        "struct B { B& s(int) { return *this; } };\n"
        "template <class T> struct Vec {\n  void add(const T&) {}\n  void add(int) {}\n};\n"
    )
    began = time.monotonic()
    assert _of(tmp_path, source + "void t() { " + body + " }\n") == {"t > 1 s", "t > 3 add"}
    assert time.monotonic() - began < 30


def test_an_alias_that_has_its_own_name_twice(tmp_path):
    source = """struct V { void run() {} };
namespace js {
using V = std::pair<V, V>;
void f(V v) { v.first.run(); }
}
"""
    assert _of(tmp_path, source) == {"f > 1 run"}


def test_the_body_of_a_test_macro_is_a_method_of_the_fixture(tmp_path):
    source = """struct Db { void Put(int) {} };
class DBTest : public testing::Test {
 public:
  void Build(int) {}
  Db* db_;
};
void Free() {}
struct Other { void Free() {} };
TEST_F(DBTest, Writes) {
  Build(3);
  db_->Put(1);
  Free();
}
BOOST_FIXTURE_TEST_CASE(reads, DBTest) { Build(4); }
"""
    assert _of(tmp_path, source) == {
        "TEST_F > 4 Build",
        "TEST_F > 1 Put",
        "TEST_F > 7 Free",
        "BOOST_FIXTURE_TEST_CASE > 4 Build",
    }


@pytest.mark.parametrize("other", ["static void init() {}\n", "namespace {\nvoid init() {}\n}\n"])
def test_a_function_only_its_own_file_sees(tmp_path, other):
    files = {
        "zeta.cpp": other + "void z() { init(); }\n",
        "impl.cpp": "void init() {}\n",
        "c.cpp": "void init();\nvoid c() { init(); }\n",
    }
    line = 1 + other.startswith("namespace")
    assert _calls(tmp_path, files) == {f"z > zeta.cpp:{line} init", "c > impl.cpp:1 init"}


def test_a_class_inside_of_another_is_not_in_scope(tmp_path):
    files = {
        "list.cpp": "class List {\n  class Node {\n   public:\n    void go() {}\n  };\n};\n",
        "use.cpp": "#include <ext.h>\nvoid use() { Node n; n.go(); }\n",
        "registry.cpp": "namespace r {\nclass Registry {\n public:\n  struct Add { Add(int) {} };\n};\n}\n",
        "test.cpp": "class Fix { public: void Add(int) {} };\nTEST(Fix, W) { Add(3); }\n",
    }
    assert _calls(tmp_path, files) == {"TEST > test.cpp:1 Add"}


def test_a_literal_chooses_the_overload(tmp_path):
    source = """struct B {
  B(int) {}
  B(const char*) {}
  void run(int) {}
  void run(const std::string&) {}
};
void f(int) {}
void f(const char*) {}
void g(int) {}
void g(double, int = 0) {}
void h(void*) {}
void h(const char*) {}
void t(B b) {
  f("x");
  new B("n");
  b.run("a");
  g(2.5);
  h("x");
}
void u() { g(unknown); }
"""
    # nothing tells the overload in u
    assert _of(tmp_path, source) == {"t > 8 f", "t > 3 B", "t > 5 run", "t > 10 g", "t > 12 h"}


@pytest.mark.parametrize("order", [("a/n.cpp", "b/n.cpp"), ("b/n.cpp", "a/n.cpp")])
def test_classes_with_one_name_in_two_programs(tmp_path, order):
    files = {
        "a/n.cpp": "struct Base { void run() {} };\nstruct Node : Base {};\nvoid a() { Node n; n.run(); }\n",
        "b/n.cpp": "struct Other { void go() {} };\nstruct Node : Other {};\nvoid b() { Node n; n.go(); }\n",
    }
    assert _calls(tmp_path, files, order) == {"a > a/n.cpp:1 run", "b > b/n.cpp:1 go"}


def test_a_class_without_a_constructor(tmp_path):
    source = "class Q { public: int y; };\nvoid u() { auto q = Q(); }\n"
    assert _of(tmp_path, source) == {"u > 1 Q"}


def test_new_makes_what_it_says(tmp_path):
    source = """namespace mine {
struct Widget { Widget() {} };
struct A { A() {} };
}
struct Q { ext::Widget* w = new ext::Widget(); };
void t() {
  auto pointers = new mine::A*[3];
  auto one = new mine::A();
}
void u() { auto pointers = new mine::A*[3]; }
"""
    assert _of(tmp_path, source) == {"t > 3 A"}


def test_an_iterator_that_gives_pointers(tmp_path):
    source = """struct N { void run() {} };
struct It {
  N* operator*() { return nullptr; }
  It& operator++() { return *this; }
};
struct List {
  It begin() { return It(); }
  It end() { return It(); }
};
void loop(List l) { for (auto* n : l) n->run(); }
void one(It it) { (*it)->run(); }
"""
    assert {"loop > 1 run", "one > 1 run"} <= _of(tmp_path, source)


def test_a_name_on_the_line_below_its_class(tmp_path):
    source = "struct B { void a(); };\nvoid B::\na() {}\nvoid t(B b) { b.a(); }\n"
    assert _of(tmp_path, source) == {"t > 2 a"}


def test_the_specialization_of_a_template_has_methods_of_its_own(tmp_path):
    source = """template <class T> struct V { void m() {} };
template <> struct V<int> { void m() {} };
void t() { V<int> a; a.m(); }
"""
    assert "t > 1 m" not in _of(tmp_path, source)


def test_a_specialization_keeps_the_methods_of_its_bases(tmp_path):
    source = """struct Base { int len() { return 1; } };
template <class V> struct Store : Base { void put() {} };
template <> struct Store<int> : Base { void put() {} };
struct Fixed : Store<long> { void a() { len(); } };
"""
    assert _of(tmp_path, source) == {"a > 1 len"}


def test_a_class_inside_calls_the_static_method_of_the_one_around(tmp_path):
    source = """struct Outer {
  static int util() { return 1; }
  struct In { int go() { return util(); } int late(); };
};
int Outer::In::late() { return util(); }
"""
    assert _of(tmp_path, source) == {"go > 2 util", "late > 2 util"}


@pytest.mark.parametrize("head", ["API void", "INLINE int", "INLINE Foo", "void WINAPI", "INLINE Foo*"])
def test_a_macro_before_the_name_of_a_method(tmp_path, head):
    source = f"struct S {{ void init(); }};\nvoid S::init() {{}}\n{head} S::z() {{ init(); }}\n"
    assert {edge.partition(" > ")[2] for edge in _of(tmp_path, source)} == {"2 init"}


@pytest.mark.parametrize(
    "head",
    ["BENCHMARK_DEFINE_F(Fix, W)(benchmark::State& st)", "BENCHMARK_F(Fix, W)(State& st)", "HANDLER(Fix)(int x)",
     "void METHOD(Fix, foo)", "TYPED_TEST(Fix, W)"],
)  # fmt: skip
def test_the_macros_of_other_libraries(tmp_path, head):
    source = f"class Fix {{ public: void Build(int) {{}} }};\n{head} {{ Build(3); }}\n"
    assert {edge.partition(" > ")[2] for edge in _of(tmp_path, source)} == {"1 Build"}


def test_a_macro_that_defines_a_method_in_a_class(tmp_path):
    source = "struct Eng { void run() {} };\nstruct S {\n  Eng e;\n  DEFINE_METHOD(int, foo) { e.run(); }\n};\n"
    assert _of(tmp_path, source) == {"DEFINE_METHOD > 1 run"}


def test_a_method_defined_with_using_namespace(tmp_path):
    files = {
        "foo.h": """namespace lib {
struct Base { void inl() {} };
struct Foo : Base { Foo(); void bar(); };
}
""",
        "foo.cpp": '#include "foo.h"\nusing namespace lib;\nFoo::Foo() {}\nvoid Foo::bar() { inl(); }\n',
        "use.cpp": '#include "foo.h"\nvoid use() {\n  lib::Foo f;\n  f.bar();\n  new lib::Foo();\n}\n',
    }
    assert _calls(tmp_path, files) == {
        "bar > foo.h:2 inl",
        "use > foo.cpp:4 bar",
        "use > foo.cpp:3 Foo",
    }


@pytest.mark.parametrize("order", [("a.cpp", "b.cpp"), ("b.cpp", "a.cpp")])
def test_the_result_of_a_method_of_the_class_of_this_program(tmp_path, order):
    program = "struct {0} {{ void {1}() {{}} }};\nstruct Node {{ {0}* get() {{ return nullptr; }} }};\n"
    program += "void t{0}() {{ Node n; n.get()->{1}(); }}\n"
    files = {"a.cpp": program.format("A", "run"), "b.cpp": program.format("B", "go")}
    assert _calls(tmp_path, files, order) == {
        "tA > a.cpp:1 run", "tA > a.cpp:2 get", "tB > b.cpp:1 go", "tB > b.cpp:2 get",
    }  # fmt: skip


def test_a_class_of_a_file_that_is_not_included(tmp_path):
    files = {
        "tests/mock.cpp": "class QTimer { public: void start(int) {} };\n",
        "b.h": "namespace b { struct X { void m() {} }; }\n",
        "a.h": "namespace a { struct X { void m() {} }; }\n",
        "use.cpp": """#include <QTimer>
#include "a.h"
using namespace a;
void use() {
  QTimer t;
  t.start(1);
  X x;
  x.m();
}
""",
    }
    assert _calls(tmp_path, files) == {"use > a.h:1 m"}


@pytest.mark.parametrize(
    "source",
    [
        "using namespace n;\nvoid F() { g(1); }",
        "using n::g;\nvoid F() { g(1); }",
        "void F() { using namespace n; g(1); }",
        "namespace m { using namespace n; void F() { g(1); } }",
        "namespace m { using namespace n; }\nusing namespace m;\nvoid F() { g(1); }",
        "namespace k = n;\nusing namespace k;\nvoid F() { g(1); }",
        "using namespace n;\nstruct S { void F() { g(1); } };",
        "void F() { n::T t; g(t); }",  # found beside the class of the argument
    ],
)
def test_overloads_of_a_namespace_that_is_used(tmp_path, source):
    source = "namespace n { struct T {}; void g(int) {} void g(T) {} }\nvoid g(double) {}\n" + source + "\n"
    assert _of(tmp_path, source) == {"F > 1 g"}


@pytest.mark.parametrize(
    "source",
    [
        "void F() { { using namespace n; } g(1); }",
        "namespace m { using namespace n; }\nvoid F() { g(1); }",
        "using namespace n;\nvoid F() { g(1.5); }",
        "using namespace n;\nstruct S { void h() { using n::g; } void F() { g(2.5); } };",
    ],
)
def test_overloads_of_a_namespace_that_is_not_used_there(tmp_path, source):
    source = "namespace n { void g(int) {} }\nvoid g(double) {}\n" + source + "\n"
    assert _of(tmp_path, source) == {"F > 2 g"}


def test_an_inline_namespace(tmp_path):
    source = "namespace n {\ninline namespace v { void g(int) {} }\nvoid g(double) {}\nvoid F() { g(1); }\n}\n"
    assert _of(tmp_path, source) == {"F > 2 g"}


def test_many_classes_with_one_name(tmp_path):
    source = "".join(
        f"namespace p{i} {{ struct Node {{ void run() {{}} }}; void t{i}() {{ Node n; n.run(); }} }}\n" for i in range(1, 501)
    )
    assert _of(tmp_path, source) == {f"t{i} > {i} run" for i in range(1, 501)}


def test_overloads_for_types_the_file_only_names(tmp_path):
    source = """struct context;
struct vocab;
context* open();
int piece(const context* c, int token) { return 1; }
int piece(const vocab* v, int token) { return 2; }
struct Reader {
  template <typename T> bool read(T& value) { return true; }
  bool read(bool& value) { return true; }
};
void t(vocab* v, Reader r) {
  context* c = open();
  piece(c, 1);
  int8_t small;
  r.read(small);
}
void u(vocab* v, Reader r) {
  piece(v, 1);
  bool flag;
  r.read(flag);
}
"""
    assert _of(tmp_path, source) == {"t > 4 piece", "t > 7 read", "u > 5 piece", "u > 8 read"}


def test_an_enumerator_chooses_the_overload(tmp_path):
    source = """enum kind { KIND_A, KIND_B };
namespace n { enum class Mode { Fast }; }
struct Loader {
  template <typename T> bool get(const std::string& key, T& result) { return true; }
  template <typename T> bool get(enum kind key, T& result) { return true; }
  void set(n::Mode mode) {}
  void set(kind key) {}
};
void t(Loader l) {
  float x;
  l.get(KIND_A, x);
}
void u(Loader l) {
  float x;
  l.get("a", x);
  l.set(n::Mode::Fast);
}
"""
    assert _of(tmp_path, source) == {"t > 5 get", "u > 4 get", "u > 6 set"}


def test_a_class_in_the_body_of_a_test(tmp_path):
    source = """struct Fix { void build() {} };
TEST_F(Fix, W) {
  struct Fix2 { void go() { missing(); build(); } };
  struct W { void run() { unknown(); } };
}
"""
    assert _of(tmp_path, source) == {"go > 1 build"}


def test_a_method_defined_without_its_class(tmp_path):
    source = "namespace {\nvoid Lost::run() {}\n}\nvoid Lost::go() { Lost::run(); run(); }\nint x = Lost::run();\n"
    assert _of(tmp_path, source) <= {"go > 2 run", "- > 2 run"}


def test_a_namespace_and_a_class_with_one_name(tmp_path):
    files = {
        "o.h": "namespace other { struct core { void stop(); void helper(); }; }\n"
        "namespace core { void stop(); void run(); }\nvoid helper();\n",
        "o.cpp": '#include "o.h"\nvoid other::core::stop() {}\nvoid other::core::helper() {}\nvoid helper() {}\n',
        "c.cpp": '#include "o.h"\nvoid core::stop() {}\nnamespace core { void run() { helper(); } }\n',
        "a.cpp": '#include "o.h"\nvoid t() { core::stop(); core::run(); }\nvoid u() { other::core c; c.helper(); }\n',
    }
    assert _calls(tmp_path, files) == {
        "t > c.cpp:2 stop",
        "t > c.cpp:3 run",
        "run > o.cpp:4 helper",
        "u > o.cpp:3 helper",
    }


def test_a_class_of_another_program_with_the_name_of_one_of_a_namespace(tmp_path):
    files = {
        "g.cpp": "struct E { void start(); void stop() {} };\nvoid E::start() { stop(); }\n",
        "lib.h": "namespace lib { struct E { void start(); void stop(); }; }\n",
        "lib.cpp": '#include "lib.h"\nusing namespace lib;\nvoid E::start() { stop(); }\nvoid E::stop() {}\n',
    }
    assert _calls(tmp_path, files) == {"start > g.cpp:1 stop", "start > lib.cpp:4 stop"}


def test_what_a_container_of_another_library_holds(tmp_path):
    source = """struct S {
  void add(const QString& s) {}
  void add(const QStringList& l) { for (const auto& s : l) add(s); }
};
void f(QString s) {}
void f(QChar c) {}
void t(QString s) { f(s[0]); }
void u(QString s) { f(s); }
"""
    assert _of(tmp_path, source) == {"u > 5 f"}


def test_classes_without_linkage(tmp_path):
    files = {
        "a.cpp": "namespace { struct Impl { void run(const std::string& s) {} void go(int, int = 0); }; }\n"
        'void Impl::go(int, int) {}\nvoid t() { Impl i; i.run("x"); i.go(1); }\n',
        "b.cpp": "namespace { struct Impl { void run(const char* s) {} void go(int); }; }\nvoid Impl::go(int) {}\n",
    }
    assert _calls(tmp_path, files) == {"t > a.cpp:1 run", "t > a.cpp:2 go"}


def test_two_spellings_of_a_number_type(tmp_path):
    source = """template <class T> void w(T) {}
void w(int32_t) {}
void w(unsigned int) {}
void m(std::int32_t) {}
void m(const char*) {}
void t(int x) { w(x); m(x); }
void u(unsigned u) { w(u); }
void v() { w(1); }
void x() { w(1L); }
"""
    assert _of(tmp_path, source) == {"t > 2 w", "t > 4 m", "u > 3 w", "v > 2 w", "x > 1 w"}


@pytest.mark.parametrize(
    "literal, line",
    [
        ("5", 1), ("5u", 2), ("5L", 3), ("10000000000", 3), ("0xffffffff", 2), ("1.5", 4), ("1e3", 4), ('"a"', 5),
        ('L"a"', 6), ("'c'", 7), ("1'000", 1), ("0xe", 1), ("010", 1), ('R"(a)"', 5),
    ],
)  # fmt: skip
def test_the_type_of_a_literal(tmp_path, literal, line):
    types = ("int", "unsigned", "long", "double", "const char*", "const wchar_t*", "char")
    source = "".join(f"void n({type_}) {{}}\n" for type_ in types) + f"void t() {{ n({literal}); }}\n"
    assert _of(tmp_path, source) == {f"t > {line} n"}


def test_headers_the_index_cannot_name(tmp_path):
    files = {
        "lib/Eigen/src/Matrix.h": "namespace Eigen { struct Matrix { void run() {} }; }\n",
        "inc/foo.h": "struct Foo { void run() {} };\n",
        "app/deep/a.cpp": "#include <Eigen/Core>\nvoid t() { Eigen::Matrix m; m.run(); }\n",
        "app/deep/b.cpp": '#include "../inc/foo.h"\nvoid u() { Foo f; f.run(); }\n',
        "app/deep/c.cpp": "#include <QTimer>\nvoid v() { Foo f; f.run(); }\n",
    }
    assert _calls(tmp_path, files) == {"t > lib/Eigen/src/Matrix.h:1 run", "u > inc/foo.h:1 run"}


@pytest.mark.parametrize("field", ["std::function<void()> cb;", "void (*cb)();"])
def test_a_field_hides_the_method_of_the_class_around(tmp_path, field):
    source = f"struct Outer {{ static void cb() {{}} struct In {{ {field} void go() {{ cb(); }} }}; }};\n"
    assert _of(tmp_path, source) == set()


def test_a_field_of_an_unknown_type_hides_the_one_around(tmp_path):
    source = """struct Engine { void run() {} };
struct Outer { static Engine e; struct In { decltype(make()) e; void go() { e.run(); } }; };
"""
    assert _of(tmp_path, source) == set()


def test_the_base_of_an_inner_class_is_asked_before_the_class_around(tmp_path):
    source = """void global() {}
struct Outer { static void update() {} struct In : QWidget { void go() { update(); global(); } }; };
"""
    assert _of(tmp_path, source) == {"go > 1 global"}


def test_overloads_in_two_files_and_an_argument_of_an_unknown_type(tmp_path):
    files = {
        "f.h": "void f(int);\nvoid f(const char*);\n",
        "a.cpp": '#include "f.h"\nvoid f(int) {}\n',
        "b.cpp": '#include "f.h"\nvoid f(const char*) {}\n',
        "t.cpp": '#include "f.h"\nvoid t() { f(zz()); }\nvoid u() { f("a"); }\n',
    }
    assert _calls(tmp_path, files) == {"u > b.cpp:2 f"}


def test_a_lambda_in_a_field_with_its_name(tmp_path):
    source = """struct Build { const callback& cb; Build(const callback& c) : cb(c) {} void go() { cb(1); } };
void t() {
  callback cb = [](int n) { return n; };
  Build b(cb);
  b.go();
}
"""
    assert "go > 3 cb" in _of(tmp_path, source)


def test_a_field_hides_the_method_of_a_base(tmp_path):
    source = (
        "struct F { void operator()() {} };\nstruct B { void f() {} };\n"
        "struct D : B { F f; void g() { f(); this->f(); } };\nstruct E : D { void f() {} };\n"
        "void h(D& d, E& e, B& b) { d.f(); e.f(); b.f(); }\n"
    )
    assert _of(tmp_path, source) == {"h > 4 f", "h > 2 f"}


def test_the_field_of_another_class_with_that_name_hides_nothing(tmp_path):
    files = {
        "a.cpp": "namespace { struct S { bool reset; }; }\nbool a(S& s) { return s.reset; }\n",
        "b.cpp": "struct Base { void reset() {} };\nnamespace { struct S : Base { void go() { reset(); } }; }\n"
        "void b(S& s) { s.reset(); }\n",
    }
    expected = {"go > b.cpp:1 reset", "b > b.cpp:1 reset"}
    assert _calls(tmp_path, files) == _calls(tmp_path, files, list(files)[::-1]) == expected


def test_a_method_of_a_named_base(tmp_path):
    source = "struct B { void run() {} };\nstruct P : B { int run; };\nvoid f(P& p, P* q) { p.B::run(); q->B::run(); }\n"
    assert _of(tmp_path, source) == {"f > 1 run"}


def test_a_field_or_a_method_of_a_base_with_the_name_of_another_class(tmp_path):
    source = """struct M { void hit() {} };
struct B { void run() {} M m; };
namespace ns {
struct B { void run() {} M m; };
struct P : B { typedef B Super; int run; };
}
void f(ns::P& p, ns::P* q) { p.B::run(); q->B::m.hit(); }
void g(ns::P& p, ns::P* q) { q->ns::B::run(); p.Super::run(); }
"""
    assert _of(tmp_path, source) == {"f > 4 run", "f > 1 hit", "g > 4 run"}


def test_a_class_behind_an_include_without_an_extension(tmp_path):
    header = "#pragma once\nstruct M { void m() {} };\n"
    files = {
        "ext/Eigen/src/M.h": header,
        "ext/zoo/M.h": header,
        "experimental/N.h": "struct N { void n() {} };\n",
        "a.cpp": "#include <Eigen/Core>\n#include <experimental/filesystem>\nvoid g(M& x) { x.m(); }\nvoid h(N& y) { y.n(); }\n",
    }
    assert {edge for edge in _calls(tmp_path, files) if edge.startswith("g")} == {"g > ext/Eigen/src/M.h:2 m"}


def test_an_include_from_a_directory_with_a_dot(tmp_path):
    header = "struct Foo { void m() {} };\n"
    files = {
        "inc/.cfg/foo.h": header,
        "inc/cfg/foo.h": header,
        "src/a.cpp": '#include ".cfg/foo.h"\nvoid g(Foo& x) { x.m(); }\n',
    }
    assert _calls(tmp_path, files) == {"g > inc/.cfg/foo.h:1 m"}


def test_one_function_in_two_other_directories(tmp_path):
    files = {
        "a/a.cpp": "long now(long);\nlong run() { return now(1); }\n",
        "b/b.cpp": "long now(long) { return 1; }\n",
        "c/c.cpp": "long now(long) { return 2; }\n",
    }
    assert _calls(tmp_path, files) == _calls(tmp_path, files, list(files)[::-1]) == set()


def test_overloads_of_another_program_are_no_candidates(tmp_path):
    files = {
        "lib/util.h": "void trace(const char*);\n",
        "lib/util.cpp": '#include "util.h"\nvoid trace(const char*) {}\n',
        "one/main.cpp": """#include "../lib/util.h"
static void usage(const std::string& program) {}
struct Timer { Timer(double seconds) {} };
template <class T> T clamp(T value, T top) { return value; }
int main() {
  trace("start");
  usage("one");
  Timer timer(1);
  Timer* other = new Timer(2);
  return clamp(1, 2);
}
""",
        "two/main.cpp": """void trace(char*) {}
void usage(char* program) {}
struct Timer { Timer(int seconds) {} };
int clamp(int value, int top) { return value; }
int main() { usage("two"); Timer* timer = new Timer(1); return clamp(1, 2); }
""",
    }
    assert {edge for edge in _calls(tmp_path, files) if "main >" in edge} == {
        "main > lib/util.cpp:2 trace",
        "main > one/main.cpp:2 usage",
        "main > one/main.cpp:3 Timer",
        "main > one/main.cpp:4 clamp",
        "main > two/main.cpp:2 usage",
        "main > two/main.cpp:3 Timer",
        "main > two/main.cpp:4 clamp",
    }


@pytest.mark.parametrize("more, values", [("", ""), (", int from, int to", ", 1, -1")])
def test_an_overload_whose_declaration_the_parser_could_not_read(tmp_path, more, values):
    files = {
        "api.h": f"struct Context;\nstruct Cache {{}};\n#define API\nvoid clear(Cache& cache{more});\n%s",
        "cache.cpp": f'#include "api.h"\nvoid clear(Cache& cache{more}) {{}}\n',
        "context.cpp": '#include "api.h"\nstruct Context { Cache cache; };\n'
        f"void clear(Context* c{more}) {{ clear(c->cache{values}); }}\n",
        "main.cpp": '#include "api.h"\nvoid run(Context* context, Cache& cache) '
        f"{{ clear(context{values}); clear(cache{values}); }}\n",
        "other/main.cpp": f"struct Context {{}};\nvoid clear(Context* c{more}) {{}}\n"
        f"int main() {{ Context c; clear(&c{values}); return 0; }}\n",
    }
    unread = f"API void clear(Context* c{more}) MACRO(1, );\n}}}}\n"
    for rest in (f"API void clear(Context* c{more});\n", unread):
        edges = _calls(tmp_path, {**files, "api.h": files["api.h"] % rest})
        assert {edge for edge in edges if edge.startswith("run >")} == {
            "run > cache.cpp:2 clear",
            "run > context.cpp:3 clear",
        }


def test_a_specialization_is_of_the_program_of_its_template(tmp_path):
    files = {
        "loader.h": "enum Pooling { NONE };\nstruct Loader { template <class T> bool get(int key, T& result); };\n",
        "loader.cpp": """#include "loader.h"
template <class T> bool Loader::get(int key, T& result) { return true; }
template <> bool Loader::get(int key, Pooling& result) { return false; }
""",
        "model.cpp": """#include "loader.h"
void load(Loader& loader) { Pooling pooling; int size; loader.get(1, pooling); loader.get(2, size); }
""",
    }
    assert _calls(tmp_path, files) == {"load > loader.cpp:2 get", "load > loader.cpp:3 get"}


def test_a_definition_may_spell_the_types_in_another_way(tmp_path):
    files = {
        "api.h": "typedef void* handle_t;\nvoid stop(handle_t handle);\nvoid stop(int a, int b);\n",
        "api.cpp": '#include "api.h"\nvoid stop(void* handle) {}\nvoid stop(int a, int b) {}\n',
        "main.cpp": '#include "api.h"\nvoid run(handle_t h) { stop(h); }\n',
    }
    assert _calls(tmp_path, files) == {"run > api.cpp:2 stop"}


def test_a_respelled_definition_is_preferred_to_a_function_of_another_program(tmp_path):
    files = {
        "lib/util.h": "#include <string>\nusing namespace std;\nvoid trace(const string& text);\n",
        "lib/util.cpp": '#include "util.h"\nvoid trace(const std::string& text) {}\n',
        "one/main.cpp": '#include "../lib/util.h"\nint run() { trace("start"); return 0; }\n',
        "two/main.cpp": 'void trace(const char* text) {}\nint main() { trace("x"); return 0; }\n',
    }
    assert _calls(tmp_path, files) == {"run > lib/util.cpp:2 trace", "main > two/main.cpp:1 trace"}


def test_a_namespace_may_have_an_alias(tmp_path):
    source = """namespace app::net::tcp { void open() {} struct Conn { void close() {} }; }
namespace app::db { void open() {} struct Conn { void close() {} }; }
namespace net = app::net;
namespace tcp = net::tcp;
void outer(tcp::Conn& c) { net::tcp::open(); c.close(); }
void inner() {
  namespace tcp = app::db;
  tcp::open();
  tcp::Conn c;
  c.close();
}
void after() { tcp::open(); }
"""
    assert _of(tmp_path, source) == {
        "outer > 1 open", "outer > 1 close", "inner > 2 open", "inner > 2 close", "after > 1 open",
    }  # fmt: skip


def test_every_node_tells_its_language(tmp_path):
    path = tmp_path / "a.cpp"
    path.write_text(
        "#include <vector>\n#define TWICE(x) ((x) * 2)\nclass A {};\nstruct B {};\nenum E { X };\n"
        "union U { int i; };\nint f() { return 1; }\n",
        encoding="utf-8",
    )
    parsed = TreeSitterParser("cpp").parse(path, False, index_source=False)
    for kind in ("imports", "macros", "classes", "structs", "enums", "unions", "functions"):
        assert [item["lang"] for item in parsed[kind]] == ["cpp"], kind


def test_a_constructor_is_a_function_beside_its_class(tmp_path):
    path = tmp_path / "a.cpp"
    path.write_text("class Engine {\n public:\n  Engine(int size) {}\n};\nEngine* make() { return new Engine(1); }\n")
    parsed = TreeSitterParser("cpp").parse(path.resolve(), False, index_source=False)
    functions, classes, *_ = build_function_call_groups([parsed], {}, None)
    assert [(edge["called_name"], edge["called_line_number"]) for edge in functions] == [("Engine", 3)]
    assert not classes


PROC = "struct ProcSet {\n  void Add(int id);\n};\nvoid Notify(int id);\n"
SYSTEM = '#include "proc.h"\nvoid ProcSet::Add(int id) {}\nvoid Notify(int id) {}\n'


@pytest.mark.parametrize(
    "caller, expected",
    [("main.cpp", "proc-posix.cpp"), ("main_win.cpp", "proc-win32.cpp"), ("main-win32.cpp", "proc-win32.cpp")],
)
def test_the_definition_for_the_platform_of_the_caller(tmp_path, caller, expected):
    source = '#include "proc.h"\nvoid run() {\n  ProcSet set;\n  set.Add(1);\n  Notify(2);\n}\n'
    files = {"proc.h": PROC, "proc-posix.cpp": SYSTEM, "proc-win32.cpp": SYSTEM, caller: source}
    assert _calls(tmp_path, files) == {f"run > {expected}:2 Add", f"run > {expected}:3 Notify"}


@pytest.mark.parametrize(
    "condition, line", [("ifdef _WIN32", 5), ("ifndef _WIN32", 3), ("if defined(__linux__)", 3), ("if 0", 5)]
)
def test_the_branch_that_is_compiled(tmp_path, condition, line):
    source = f"#include <x>\n#{condition}\nvoid Sleep(int n) {{}}\n#else\nvoid Sleep(int n) {{}}\n#endif\nvoid Wait() {{ Sleep(1); }}\n"
    assert _of(tmp_path, source) == {f"Wait > {line} Sleep"}


def test_a_fake_beside_the_real_one_and_two_that_are_alike(tmp_path):
    clock = '#include "clock.h"\nint Clock::Now() { return 1; }\n'
    files = {
        "clock.h": "struct Clock {\n  int Now();\n};\n",
        "clock.cpp": clock,
        "clock_fake.cpp": clock,
        "clock.in.cpp": clock,
        "main.cpp": '#include "clock.h"\nint tick(Clock& c) { return c.Now(); }\n',
        "clock_test.cpp": '#include "clock.h"\nint test(Clock& c) { return 1; }\n',
    }
    assert _calls(tmp_path, files) == {"tick > clock.cpp:2 Now"}
    files["clock2.cpp"] = clock
    assert not _calls(tmp_path / "two", files)


def test_macros_before_the_name_of_a_class_and_before_a_function(tmp_path):
    files = {
        "engine.h": (
            "class ENGINE_API Engine : public Base {\n public:\n  void start();\n  Engine* following();\n};\n"
            "struct NODE_EXPORT Node final {\n  int size() { return 1; }\n};\nENGINE_API Engine* make(int n);\n"
        ),
        "engine.cpp": (
            '#include "engine.h"\nENGINE_API void Engine::start() {}\nENGINE_API Engine* Engine::following() { return this; }\n'
            "ENGINE_API Engine* make(int n) { return nullptr; }\n"
        ),
        "main.cpp": (
            '#include "engine.h"\nvoid run(Engine* engine) {\n  Engine* next = engine->following();\n  next->start();\n'
            "  Node node;\n  node.size();\n  make(1)->start();\n}\n"
        ),
    }
    assert _calls(tmp_path, files) == {
        "run > engine.cpp:3 following", "run > engine.cpp:2 start", "run > engine.h:7 size", "run > engine.cpp:4 make",
    }


@pytest.mark.parametrize(
    "caller, near, far",
    [
        ("tests/engine.cpp", "tests/fake_clock.cpp", "src/clock.cpp"),  # a test with a fake of its own
        ("win32/main.cpp", "win32/files_win32.cpp", "linux/files_linux.cpp"),
        ("win32/main.cpp", "win32/files.cpp", "linux/files.cpp"),
        ("app/main.cpp", "linux/files.cpp", "win32/files.cpp"),
        ("viewer/main.cpp", "viewer/plug_in.cpp", "server/loop.cpp"),
        ("speed/main.cpp", "speed/test.cpp", "server/loop.cpp"),
        ("net/mac.cpp", "os/clock_linux.cpp", "os/clock_darwin.cpp"),  # about addresses
        ("src/main.cpp", "src/lexer.cpp", "src/lexer.in.cpp"),
    ],
)
def test_the_directories_tell_the_platform_and_the_program(tmp_path, caller, near, far):
    source = '#include "../include/os.h"\n'
    files = {
        "include/os.h": "#pragma once\nlong now();\n",
        far: source + "long now() { return 1; }\n",
        near: source + "long now() { return 2; }\n",
        caller: source + "long use() { return now(); }\n",
    }
    assert _calls(tmp_path, files) == {f"use > {near}:2 now"}


def test_names_in_capitals_that_are_no_macros(tmp_path):
    source = """class BOARD_ITEM { public: void draw() {} };
class PCB_TRACK final : public BOARD_ITEM { public: void move() {} };
struct JSONAPI final { void send() {} };
class Board { public: BOARD_ITEM const& item() const; BOARD_ITEM const* const first(); };
BOARD_ITEM const& Board::item() const { static BOARD_ITEM one; return one; }
BOARD_ITEM const* const Board::first() { return nullptr; }
BOARD_ITEM WINAPI make_item() { return BOARD_ITEM(); }
void run(PCB_TRACK& t, JSONAPI& j, Board& b) {
  t.move();
  j.send();
  b.item().draw();
  b.first()->draw();
  make_item().draw();
}
"""
    calls = {call.partition(":")[2] for call in _calls(tmp_path, {"a.cpp": source}) if call.startswith("run")}
    assert calls == {"2 move", "3 send", "5 item", "1 draw", "6 first", "7 make_item"}


def test_a_variable_with_a_lambda_hides_a_function(tmp_path):
    source = "void helper(int n) {}\nvoid run(int n) {\n  auto helper = [](int x) { return x; };\n  helper(1);\n}\nvoid other() { helper(1); }\n"
    assert _of(tmp_path, source) == {"run > 3 helper", "other > 1 helper"}


@pytest.mark.parametrize("suffix", ["hxx", "h++", "inl", "ipp", "tcc", "hh"])
def test_every_kind_of_header(tmp_path, suffix):
    from codegraphcontext.tools.graph_builder import GraphBuilder
    from unittest.mock import MagicMock

    assert f".{suffix}" in GraphBuilder(MagicMock(), MagicMock(), MagicMock()).parsers
    files = {f"a.{suffix}": "inline int twice(int n) { return 2 * n; }\n", "a.cpp": f'#include "a.{suffix}"\nint run() {{ return twice(1); }}\n'}
    assert _calls(tmp_path, files) == {f"run > a.{suffix}:1 twice"}


@pytest.mark.parametrize(
    "source, line",
    [
        ("namespace n { void g(int) {} }\nvoid g(double) {}\nvoid run() { g(1); }\nusing namespace n;\n", 2),  # too late
        ("namespace n { void g(int) {} }\nvoid g(double) {}\nusing namespace n;\nvoid run() { g(1); }\n", 1),
        ("namespace n { void g(int) {} }\nvoid g(double) {}\nvoid run() { { using namespace n; } g(1); }\n", 2),
        ("namespace n { void g(double) {} }\nvoid g(int) {}\nvoid run() { using n::g; g(1); }\n", 1),  # hides the other one
        ("namespace a { void g(int) {} }\nnamespace b { using namespace a; void g(char) {} }\nvoid run() { b::g(1); }\n", 2),
        ("namespace a { void g(int) {} }\nnamespace b { using namespace a; }\nvoid run() { b::g(1); }\n", 1),
        ("namespace n { inline namespace v2 { void g(int) {} } }\nvoid run() { n::g(1); }\n", 1),
        ("namespace n { inline namespace v2 { void g(int) {} } }\nnamespace n { void run() { n::g(1); } }\nusing n::run;\n", 1),
        ("namespace n { namespace k { void g(int) {} } }\nnamespace z = n::k;\nvoid run() { z::g(1); }\n", 1),
        ("namespace n { struct T {}; void g(const T&) {} }\nvoid g(double) {}\nvoid run() { n::T t; g(t); }\n", 1),
    ],
)
def test_which_namespaces_a_name_is_looked_up_in(tmp_path, source, line):
    assert _of(tmp_path, source) == {f"run > {line} g"}


@pytest.mark.parametrize(
    "overloads, arguments, line",
    [
        (("int", "double"), "'a'", 1),  # a promotion before a conversion
        (("long", "int"), "true", 2),
        (("double", "long"), "1.5f", 1),
        (("const char*", "bool"), "\"x\"", 1),
        (("std::string", "bool"), "\"x\"", 2),  # a standard conversion before one of a class
        (("void*", "int"), "nullptr", 1),
        (("bool", "Base*"), "nullptr", 2),
        (("double, int = 0", "int, int"), "1", 1),  # the defaults of one are not those of the other
        (("int, int", "double, int = 0"), "1", 2),
        (("double, int = 0", "int, int"), "1, 2", 2),
        (("Base&", "void*"), "derived", 1),
        (("Base*", "void*"), "&derived", 1),
        (("Base*", "bool"), "&derived", 1),
        (("int, double", "double, double"), "1, 2", 1),
    ],
)
def test_the_overload_with_the_best_conversions(tmp_path, overloads, arguments, line):
    source = '#include "base.h"\n' + "".join(f"void g({parameters}) {{}}\n" for parameters in overloads)
    source += f"struct Derived : Base {{}};\nvoid run() {{ Derived derived; g({arguments}); }}\n"
    calls = _calls(tmp_path, {"base.h": "#include <string>\nstruct Base {};\n", "a.cpp": source})
    assert {call for call in calls if call.endswith(" g")} == {f"run > a.cpp:{line + 1} g"}


@pytest.mark.parametrize("overloads, arguments", [(("int, double", "double, int"), "1, 2"), (("int*", "void*"), "nullptr")])
def test_overloads_of_which_none_is_better_make_no_edge(tmp_path, overloads, arguments):
    """The compiler refuses these calls, and code that cannot be read in full may look like them."""
    source = "".join(f"void g({parameters}) {{}}\n" for parameters in overloads) + f"void run() {{ g({arguments}); }}\n"
    assert _of(tmp_path, source) == set()


def test_defaults_stand_in_the_declaration_of_the_same_overload(tmp_path):
    files = {
        "a.h": "#include <string>\nstruct Engine {\n  void run(double speed, int gear = 1);\n  void run(int speed, int gear);\n"
        "  void load(std::string name, int mode = 0);\n};\n",
        "a.cpp": '#include "a.h"\nusing std::string;\nvoid Engine::run(int speed, int gear) {}\nvoid Engine::run(double speed, int gear) {}\n'
        "void Engine::load(string name, int mode) {}\n",
        "main.cpp": '#include "a.h"\nvoid slow(Engine& e) { e.run(1); }\nvoid fast(Engine& e) { e.run(1, 2); }\nvoid load(Engine& e) { e.load("x"); }\n',
    }
    assert _calls(tmp_path, files) == {"slow > a.cpp:4 run", "fast > a.cpp:3 run", "load > a.cpp:5 load"}
