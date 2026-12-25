"""CALLS edges between Go and C: every expected edge is one a C compiler and linker would make."""

from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.c_conditions import CompiledLines, without_comments
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

LANGS = {".go": "go", ".c": "c", ".h": "cpp", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp"}


def _parse(root, files):
    paths = []
    for rel, text in {"go.mod": "module example.com/app\n\ngo 1.22\n", **files}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix in LANGS:
            paths.append(path.resolve())
    data = []
    for path in paths:
        parsed = TreeSitterParser(LANGS[path.suffix]).parse(path, False, index_source=False)
        parsed["repo_path"] = str(root.resolve())
        data.append(parsed)
    return paths, data


def _calls(root, files):
    """{"caller > file:line of the target"}, only for targets that exist."""
    paths, data = _parse(root, files)
    known = {(d["path"], fn["name"], fn["line_number"]) for d in data for fn in d["functions"]}
    imports_map = pre_scan_for_imports(
        paths, LANGS.keys(), lambda ext: TreeSitterParser(LANGS[ext]) if ext in LANGS else None
    )
    prefix = str(root.resolve()) + "/"
    return {
        f"{e.get('caller_name', 'file')} > "
        f"{e['called_file_path'].removeprefix(prefix)}:{e['called_line_number']} {e['called_name']}"
        for group in build_function_call_groups(data, imports_map, None)
        for e in group
        if (e["called_file_path"], e["called_name"], e["called_line_number"]) in known
    }


APP = {
    "app.go": """package app

/*
#cgo CFLAGS: -O2
#include <stdlib.h>
#include "sum.h"

static int inlined(int a) { return twice(a) + helper_of_package(a); }
*/
import "C"
import "unsafe"

//export goVisit
func goVisit(n C.int) {}

func Sum(a int) int {
	s := C.CString("x")
	defer C.free(unsafe.Pointer(s))
	n, err := C.sum(C.int(a))
	_ = err
	return int(n) + int(C.inlined(1)) + int(C.twice(2))
}
""",
    "sum.h": "int sum(int a);\nstatic inline int twice(int a) { return a * 2; }\n",
    "sum.c": """#include "sum.h"
#include "_cgo_export.h"

static int hidden(int a) { return a; }

int sum(int a) { goVisit(a); return hidden(a); }

int helper_of_package(int a) { return a; }
""",
    # another program of the repository with the same names
    "other/sum.c": "int sum(int a) { return a; }\n\nvoid free(void *p) {}\n\nint hidden(int a) { return a; }\n",
}


def test_calls_in_both_directions(tmp_path):
    assert _calls(tmp_path, APP) == {
        "Sum > sum.c:6 sum",
        "Sum > app.go:8 inlined",
        "Sum > sum.h:2 twice",
        "inlined > sum.h:2 twice",
        "inlined > sum.c:8 helper_of_package",
        "sum > app.go:14 goVisit",
        "sum > sum.c:4 hidden",
    }


def test_functions_of_the_preamble_are_functions_of_the_file(tmp_path):
    _, (app,) = _parse(tmp_path, {"app.go": APP["app.go"]})
    (inlined,) = [fn for fn in app["functions"] if fn["name"] == "inlined"]
    assert (inlined["lang"], inlined["line_number"], inlined["end_line"], inlined["args"]) == ("c", 8, 8, ["a"])


def test_a_package_may_be_imported_as_c(tmp_path):
    files = {
        "a.go": 'package app\n\nimport C "example.com/app/lib"\n\nfunc F() { C.Load() }\n',
        "c.go": 'package app\n\n/* void Load(void); */\nimport "C"\n\nfunc H() { C.Load() }\n',
        "lib/l.go": "package lib\n\nfunc Load() {}\n",
        "x.c": "void Load(void) {}\n",
    }
    assert _calls(tmp_path, files) == {"F > lib/l.go:3 Load", "H > x.c:1 Load"}


def test_a_variable_may_be_called_c(tmp_path):
    source = """package app

// int sum(int a);
import "C"

type calculator struct{}

func (calculator) sum(a int) {}

func Run(C calculator) { C.sum(1) }

func Real() { C.sum(1) }
"""
    assert _calls(tmp_path, {"app.go": source, "sum.c": "int sum(int a) { return a; }\n"}) == {
        "Run > app.go:8 sum",
        "Real > sum.c:1 sum",
    }


def test_a_library_elsewhere_in_the_repository(tmp_path):
    files = {
        "binding/binding.go": """package binding

// #cgo CFLAGS: -I${SRCDIR}/../lib/include
// #cgo LDFLAGS: -L${SRCDIR}/../build -lengine
// #include "engine.h"
import "C"

func Start() { C.engine_start() }

func Undeclared() { C.engine_secret() }
""",
        "lib/include/engine.h": (
            "#ifdef __cplusplus\nextern \"C\" {\n#endif\nvoid engine_start(void);\n#ifdef __cplusplus\n}\n#endif\n"
        ),
        "lib/src/engine.cpp": (
            '#include "../include/engine.h"\n\nextern "C" {\nvoid engine_start(void) {}\nvoid engine_secret(void) {}\n}\n'
        ),
    }
    assert _calls(tmp_path, files) == {"Start > lib/src/engine.cpp:4 engine_start"}


TWINS = """package app

/*
#cgo windows CFLAGS: -DTAG_WINDOWS
#cgo linux,!egl CFLAGS: -DTAG_POSIX
#cgo egl CFLAGS: -DTAG_EGL
// #define TAG_EGL
#if defined(TAG_EGL)
static void load(void) {}
#elif defined(TAG_WINDOWS)
static void load(void) {}
#elif defined(TAG_POSIX)
static void load(void) {}
#endif
*/
import "C"

func Run() { C.load() }
"""


@pytest.mark.parametrize("name, line", [("app.go", 13), ("app_linux.go", 13), ("app_windows.go", 11)])
def test_the_definition_that_is_compiled(tmp_path, name, line):
    assert _calls(tmp_path, {name: TWINS}) == {f"Run > {name}:{line} load"}


def test_exported_functions_of_platforms(tmp_path):
    go = "package app\n\n// void run(void);\nimport \"C\"\n\n//export onEvent\nfunc onEvent() {}\n"
    files = {"a_linux.go": go, "a_windows.go": go, "b_windows.c": "void onEvent(void);\nvoid run(void) { onEvent(); }\n"}
    assert _calls(tmp_path, files) == {"run > a_windows.go:7 onEvent"}


@pytest.mark.parametrize(
    "condition, compiled",
    [
        ("#if 1", True),
        ("#if 0", False),
        ("#ifdef NAMED", True),
        ("#ifndef NAMED", False),
        ("#if defined NAMED && !defined(OTHER)", True),
        ("#if VERSION >= 0x20 && VERSION < 40", True),
        ("#if (VERSION + 1) * 2 == 66", True),
        ("#if OTHER", False),
        ("#if ALIAS == 32", True),
        ("#if defined(__linux__) || \\\n    defined(_WIN32)", True),
        ("#if defined(_WIN32)", False),
        ("#if __has_include(<x.h>)", True),  # cannot be told
    ],
)
def test_preprocessor_conditions(condition, compiled):
    code = f"#define NAMED\n#define VERSION 32\n#define ALIAS VERSION\n{condition}\nint a;\n#else\nint b;\n#endif\nint c;\n"
    lines = CompiledLines("/x.c", frozenset({"linux", "amd64"}), {}, lambda path: code, lambda file, name: None)
    at = code.split("\n").index("int a;") + 1
    assert ("/x.c", at) in lines and compiled or ("/x.c", at) not in lines and not compiled
    assert (("/x.c", at + 2) in lines) == (not compiled or "has_include" in condition)
    assert ("/x.c", at + 4) in lines


def test_comments_are_no_directives():
    code = '/* #define A\n#define B */ int a; // #define C\nchar *url = "http://x"; /* x */ char q = \'"\';\n'
    assert without_comments(code) == '\n  int a;  \nchar *url = "http://x";   char q = \'"\';\n'


def test_functions_passed_to_c_as_pointers(tmp_path):
    files = {
        "app.go": """package app

/*
typedef void (*visit)(int);
void each(int n, visit v);
void each_raw(int n, void (*v)(int));
void c_visit(int n);
visit choose(visit v);
static void relay(int n, visit v) { v(n); }
*/
import "C"
import "unsafe"

//export goVisit
func goVisit(n C.int) {}

func Run() {
	C.each(1, C.visit(C.goVisit))
	C.each_raw(2, (*[0]byte)(unsafe.Pointer(C.c_visit)))
	C.relay(3, (C.visit)(C.goVisit))
	C.each_raw(4, C.choose(C.goVisit))
}
""",
        "each.c": """typedef void (*visit)(int);
void each(int n, visit v) { v(n); }
void each_raw(int n, void (*v)(int)) { v(n); }
void c_visit(int n) {}
visit choose(visit v) { return v; }
""",
    }
    assert {call for call in _calls(tmp_path, files) if not call.startswith("Run")} == {
        "each > app.go:15 goVisit",
        "each_raw > each.c:4 c_visit",
        "relay > app.go:15 goVisit",
    }


def test_from_go_through_c_to_cpp_and_back(tmp_path):
    files = {
        "app.go": """package app

// #include "bridge.h"
import "C"
import "unsafe"

//export goDone
func goDone(n C.int) {}

func Run() {
	e := C.engine_new(3)
	C.run_twice(e, 1)
	C.engine_free(unsafe.Pointer(e))
}
""",
        "bridge.h": """#ifdef __cplusplus
extern "C" {
#endif
void *engine_new(int size);
int engine_run(void *e, int n);
void engine_free(void *e);
int run_twice(void *e, int n);
#ifdef __cplusplus
}
#endif
""",
        "glue.c": '#include "bridge.h"\n\nint run_twice(void *e, int n) { return engine_run(e, n); }\n',
        "bridge.cpp": """#include "bridge.h"
#include "engine.h"
#include "_cgo_export.h"

struct Buffer { void free() {} };
extern "C" {
void *engine_new(int size) { return new core::Engine(size); }
int engine_run(void *e, int n) {
    auto *engine = static_cast<core::Engine *>(e);
    goDone(n);
    free(e);
    return engine->run(n) + engine->names.size();
}
void engine_free(void *e) { delete static_cast<core::Engine *>(e); }
}
""",
        "engine.h": """#include <memory>
#include <vector>

namespace core {
class Log { public: void flush() {} int size() { return 0; } };
class Base { public: int prepare(int n); };
class Engine : public Base {
public:
    Engine(int size);
    int run(int n);
    std::vector<int> names;
private:
    std::unique_ptr<Log> log_;
    std::vector<Log> logs_;
};
class Other { public: int run(int n); void flush(); int prepare(int n); int size(); };
}
""",
        "engine.cpp": """#include "engine.h"

namespace core {
int Other::run(int n) { return n; }
void Other::flush() {}
int Other::prepare(int n) { return n; }
int Other::size() { return 0; }
int Base::prepare(int n) { return n; }
Engine::Engine(int size) {}
int Engine::run(int n) {
    log_->flush();
    for (auto &log : logs_) log.size();
    return prepare(n);
}
}
""",
    }
    assert _calls(tmp_path, files) == {
        "Run > bridge.cpp:7 engine_new",
        "Run > glue.c:3 run_twice",
        "Run > bridge.cpp:14 engine_free",
        "run_twice > bridge.cpp:8 engine_run",
        "engine_new > engine.cpp:9 Engine",
        "engine_run > app.go:8 goDone",
        "engine_run > engine.cpp:10 run",
        "run > engine.h:5 flush",
        "run > engine.h:5 size",
        "run > engine.cpp:8 prepare",
    }


@pytest.mark.parametrize("constraint", ["//go:build", "// +build"])
def test_flags_of_a_file_outside_of_the_build_do_not_count(tmp_path, constraint):
    files = {
        "app.go": """package app

/*
#ifdef BLOCKING
static int step(void) { return 1; }
#else
static int step(void) { return 2; }
#endif
*/
import "C"

func Run() { C.step() }
""",
        "blocking.go": f"{constraint} blocking\n\npackage app\n\n// #cgo CFLAGS: -DBLOCKING\nimport \"C\"\n",
    }
    assert _calls(tmp_path, files) == {"Run > app.go:7 step"}


@pytest.mark.parametrize("extension", [".cpp", ".cc", ".cxx"])
def test_every_cpp_extension_the_go_command_compiles_is_indexed(tmp_path, extension):
    builder = GraphBuilder(MagicMock(), MagicMock(), None)
    assert builder.parsers[extension] == "cpp"
    files = {
        "app.go": 'package app\n\n// void start(void);\nimport "C"\n\nfunc Run() { C.start() }\n',
        f"start{extension}": 'extern "C" void start(void) {}\n',
    }
    assert _calls(tmp_path, files) == {f"Run > start{extension}:1 start"}


def test_a_cpp_function_of_a_namespace_is_not_one_of_c(tmp_path):
    files = {
        "app.go": 'package app\n\n// #include "w.h"\nimport "C"\n\nfunc Run() { C.w_run(nil) }\n',
        "w.h": 'extern "C" {\nvoid w_run(void* p);\n}\n',
        "w.cpp": """#include "w.h"
namespace impl {
void w_run(void* p) {}
}
namespace {
void w_run(long p) {}
}
void w_run(int a, int b) {}
void w_run(void* p) { impl::w_run(p); }
""",
    }
    assert _calls(tmp_path, files) == {"Run > w.cpp:9 w_run", "w_run > w.cpp:3 w_run"}


def test_flags_of_cpp_are_not_those_of_c(tmp_path):
    files = {
        "app.go": """package app

/*
#cgo CXXFLAGS: -DOLD
#ifdef OLD
static int step(void) { return 1; }
#else
static int step(void) { return 2; }
#endif
*/
import "C"

func Run() { C.step() }
""",
        "part.cpp": """#ifdef OLD
static int part(void) { return 1; }
#else
static int part(void) { return 2; }
#endif
extern "C" int whole(void) { return part(); }
""",
    }
    assert _calls(tmp_path, files) == {"Run > app.go:8 step", "whole > part.cpp:2 part"}


def test_a_string_like_the_import_of_c(tmp_path):
    source = """package app

/*
#ifdef _WIN32
static int step(void) { return 1; }
#else
static int step(void) { return 2; }
#endif
*/
import "C"

var langs = []string{
	"Go",
	"C",
}

const name = "" +
	"C"

func Run() { C.step() }
"""
    assert _calls(tmp_path, {"app.go": source}) == {"Run > app.go:7 step"}


@pytest.mark.parametrize(
    "version, line",
    [("302", 4), ("(3*100+2)", 4), ("(MAJOR * 100 + 2)", 4), ("(MAJOR*100-1)", 2), ("0x12E", 4), ("VERSION", None)],
)
def test_a_macro_that_is_an_expression(version, line):
    code = f"#define MAJOR 3\n#define VERSION {version}\n#if VERSION < 300\nold\n#else\nnew\n#endif\n"
    lines = CompiledLines("/x.c", frozenset({"linux", "amd64"}), {}, lambda path: code, lambda file, name: None)
    compiled = {number for number in (4, 6) if ("/x.c", number) in lines}
    assert compiled == ({4, 6} if line is None else {4} if line == 2 else {6})


def test_a_function_another_package_declares_for_c(tmp_path):
    files = {
        "a/a.go": 'package a\n\n// #include "a.h"\nimport "C"\n\nfunc A() { C.setup(1) }\n',
        "a/a.h": 'extern "C" {\nint setup(int a);\n}\n',
        "a/a.c": "int setup(int a) { return a; }\n",
        "b/b.go": 'package b\n\n// #include "b.h"\nimport "C"\n\nfunc B() { C.setup() }\n',
        "b/b.h": "static inline int setup(void) { return 1; }\n",
    }
    assert _calls(tmp_path, files) == {"A > a/a.c:1 setup", "B > b/b.h:1 setup"}


def test_a_method_in_extern_c_is_not_a_function_of_c(tmp_path):
    files = {
        "app.go": 'package app\n\n// void w_run(void*);\nimport "C"\n\nfunc Run() { C.w_run(nil) }\n',
        "w.cpp": 'extern "C" {\nstruct S { void w_run(void*) {} };\nvoid w_run(void* p) {}\n}\n',
    }
    assert _calls(tmp_path, files) == {"Run > w.cpp:3 w_run"}


def test_an_overload_in_another_directory(tmp_path):
    files = {
        "app.go": 'package app\n\n// #include "w.h"\nimport "C"\n\nfunc Run() { C.w(1) }\n',
        "w.h": 'extern "C" {\nvoid w(int a);\n}\n',
        "src/w.cpp": '#include "../w.h"\nvoid w(int a, int b) {}\nvoid w(int a) { w(a, 2); }\n',
    }
    assert _calls(tmp_path, files) == {"Run > src/w.cpp:3 w", "w > src/w.cpp:2 w"}


@pytest.mark.parametrize("name", ["b/b.c", "b/b.cpp"])
def test_a_twin_in_the_c_code_of_another_package(tmp_path, name):
    files = {
        "a/a.go": 'package a\n\n// #cgo CPPFLAGS: -I../b\n// #include "a.h"\nimport "C"\n\nfunc A() { C.run() }\n',
        "a/a.h": 'extern "C" {\nvoid run(void);\n}\n',
        "a/a.cpp": '#include "a.h"\n#include "b.h"\nvoid run(void) { now(); }\n',
        "b/b.go": 'package b\n\n// #include "b.h"\nimport "C"\n\nfunc B() { C.now() }\n',
        "b/b.h": 'extern "C" {\nlong now(void);\n}\n',
        name: "#if defined(_WIN32)\nlong now(void) { return 1; }\n#else\nlong now(void) { return 2; }\n#endif\n",
    }
    assert _calls(tmp_path, files) == {"A > a/a.cpp:3 run", f"run > {name}:4 now", f"B > {name}:4 now"}


def test_an_overload_that_takes_a_reference(tmp_path):
    files = {
        "app.go": 'package app\n\n// #include "w.h"\nimport "C"\n\nfunc Run() { C.clear(nil) }\n',
        "w.h": '#ifdef __cplusplus\nextern "C" {\n#endif\nstruct ctx;\nAPI void clear(\n    struct ctx * c);\n'
        "#ifdef __cplusplus\n}\n#endif\n",
        "src/cache.cpp": "struct cache { int n; };\nvoid clear(struct cache & c) { c.n = 0; }\n",
        "src/w.cpp": '#include "../w.h"\nstruct ctx { int n; };\nvoid clear(struct ctx * c) { c->n = 0; }\n',
    }
    assert _calls(tmp_path, files) == {"Run > src/w.cpp:3 clear"}


def test_a_macro_that_calls_a_go_function(tmp_path):
    files = {
        "app.go": "package app\n\n/*\nextern void goStep(int, int);\nextern void goLog(int);\n\n"
        "#define STEP(n) static void step##n(int frames) { \\\n\tgoStep(n, frames); }\n"
        "STEP(0) STEP(1)\n"
        '#define TEXT "goLog(1)" // goLog(2)\n#define WITH(goLog) goLog(3)\n#define NAME goLog\n*/\nimport "C"\n\n'
        "//export goStep\nfunc goStep(slot, frames C.int) {}\n\n//export goLog\nfunc goLog(n C.int) {}\n\n"
        "func goHidden() {}\n",
        "more.c": '#include "_cgo_export.h"\n#define LOG(n) goLog(n)\n#define HIDDEN() goHidden()\nvoid more(void) { LOG(1); }\n',
    }
    _, data = _parse(tmp_path, files)
    edges = [
        (e["type"], e["caller_file_path"].rsplit("/", 1)[-1], e["line_number"], e["called_name"], e["called_line_number"])
        for group in build_function_call_groups(data, {}, None)
        for e in group
        if e["called_line_number"]
    ]
    assert sorted(edges) == [("file", "app.go", 8, "goStep", 17), ("file", "more.c", 2, "goLog", 20)]
    only = str((tmp_path / "more.c").resolve())
    groups = build_function_call_groups(data, {}, None, emit_paths={only})
    assert [e["called_name"] for group in groups for e in group if e["called_line_number"]] == ["goLog"]


@pytest.mark.parametrize(
    "macro, is_call",
    [
        ("DECLARED extern void goStep(int)", False),
        ("TYPED(T) T goStep(int)", False),
        ("POINTER extern void *goStep(int)", False),
        ("BROKEN \\\n extern void \\\n goStep(int)", False),
        ("WEAK extern void __attribute__((weak)) goStep(int)", False),
        ("IMPORTED __declspec(dllimport) goStep(int)", False),
        ("NAMED int32_t *goStep(count_t);", False),
        ("OF_CLASS(x) Steps::goStep(x)", False),
        ("GLOBAL(x) ::goStep(x)", True),
        ("PRODUCT(x) int y = x * goStep(x)", True),
        ("OF_LOCAL(x) int v = 2; v * goStep(x)", True),
        ("POINTED(x) return *goStep(x)", True),
        ("GLOBAL_RETURNED(x) return ::goStep(x)", True),
        ("SPACED FOO *   goStep(count_t);", False),
        ("BROKEN_CALL(x) do { \\\n goStep(x); \\\n } while (0)", True),
        ("FIELD(o) (o)->goStep(1)", False),
        ("MEMBER(o) o.goStep(1)", False),
        ("JOINED(x) x##goStep(1)", False),
        ("RETURNED(x) return goStep(x)", True),
        ("ELSE(x) if (x) { } else goStep(x)", True),
        ("TIMES(x) x * goStep(x)", True),
        ("CAST(x) (void) goStep(x)", True),
        ("QUOTED(x) put('\"'); goStep(x); put('\"')", True),
    ],
)
def test_what_a_macro_calls(tmp_path, macro, is_call):
    source = f'package app\n\n/*\n#define {macro}\n*/\nimport "C"\n\n//export goStep\nfunc goStep(n C.int) {{}}\n'
    line = source[: source.index("func goStep")].count("\n") + 1
    assert _calls(tmp_path, {"app.go": source}) == ({f"file > app.go:{line} goStep"} if is_call else set())


def test_c_code_compiled_for_two_packages(tmp_path):
    package = 'package {0}\n\n// #cgo CFLAGS: -I../inc\n// #include "m.h"\nimport "C"\n\n//export goA\nfunc goA() {{}}\n'
    files = {
        "a/a.go": package.format("a"),
        "b/b.go": package.format("b"),
        "inc/m.h": "void goA(void);\n#define CALL_A() goA()\nstatic inline void run(void) { goA(); }\n",
    }
    assert _calls(tmp_path, files) == {"file > a/a.go:8 goA", "file > b/b.go:8 goA", "run > a/a.go:8 goA", "run > b/b.go:8 goA"}


@pytest.mark.parametrize("in_c, in_go", ["ab", "ba"])
def test_a_function_that_one_package_has_in_c_and_another_in_go(tmp_path, in_c, in_go):
    package = 'package {0}\n\n// #cgo CFLAGS: -I../inc\n// #include "m.h"\nimport "C"\n'
    files = {
        f"{in_c}/{in_c}.go": package.format(in_c),
        f"{in_c}/{in_c}.c": '#include "m.h"\nvoid goA(void) {}\n',
        f"{in_go}/{in_go}.go": package.format(in_go) + "\n//export goA\nfunc goA() {}\n",
        "inc/m.h": "void goA(void);\n#define CALL_A() goA()\nstatic inline void run(void) { goA(); }\n",
    }
    go = f"{in_go}/{in_go}.go:8 goA"
    assert _calls(tmp_path, files) == {f"file > {go}", f"run > {go}", f"run > {in_c}/{in_c}.c:2 goA"}


def test_a_stub_that_no_package_compiles(tmp_path):
    package = 'package {0}\n\n// #cgo CFLAGS: -I../inc\n// #include "m.h"\nimport "C"\n'
    files = {
        "a/a.go": package.format("a") + "\n//export goA\nfunc goA() {}\n",
        "b/b.go": package.format("b"),
        "inc/m.h": "void goA(void);\nstatic inline void run(void) { goA(); }\n",
        "tests/stub.c": "void goA(void) {}\n",
    }
    assert _calls(tmp_path, files) == {"run > a/a.go:8 goA"}


def test_a_c_function_of_two_other_packages(tmp_path):
    package = 'package {0}\n\n// #include "{0}.h"\nimport "C"\n\nfunc Run() {{ C.{1}() }}\n'
    files = {
        "a/a.go": package.format("a", "run"),
        "a/a.h": 'extern "C" {\nvoid run(void);\n}\n',
        "a/a.cpp": '#include "a.h"\nlong now(void);\nvoid run(void) { now(); }\n',
    }
    for name in "bc":
        files[f"{name}/{name}.go"] = package.format(name, "now")
        files[f"{name}/{name}.h"] = 'extern "C" {\nlong now(void);\n}\n'
        files[f"{name}/{name}.cpp"] = f'#include "{name}.h"\nlong now(void) {{ return 1; }}\n'
    assert _calls(tmp_path, files) == {"Run > a/a.cpp:3 run", "Run > b/b.cpp:2 now", "Run > c/c.cpp:2 now"}


def test_the_overload_that_extern_c_declares(tmp_path):
    files = {
        "a.go": 'package app\n\n// #include "w.h"\nimport "C"\n\nfunc Run() { C.stop(nil); C.over(1); C.start(nil) }\n',
        "w.h": 'extern "C" {\nint stop(void *e);\nint over(int);\ntypedef void *handle;\nint start(handle e);\n}\n',
        "w.cpp": """#include "w.h"
struct Engine {};
int stop(Engine *e) { return 1; }
int stop(void *e) { return 2; }
int over(double d) { return 0; }
extern "C" int over(int a) { return 1; }
int start(Engine *e) { return 1; }
int start(void *e) { return 2; }
""",
    }
    # `start` is declared with a type that is spelled in another way: it may be either
    assert {edge for edge in _calls(tmp_path, files) if edge.startswith("Run")} == {
        "Run > w.cpp:4 stop",
        "Run > w.cpp:6 over",
    }
