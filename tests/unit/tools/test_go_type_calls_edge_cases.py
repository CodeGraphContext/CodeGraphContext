"""CALLS edges of Go where the obvious declaration is not the one the program runs."""

import time
from pathlib import Path

import pytest

from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.go_build import GoBuild
from codegraphcontext.tools.languages.go_type_facts import build_constraint
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


def _calls(root, files, module=True):
    """{"caller > file:Receiver.name"}, the receiver as the method is declared."""
    parser, data, names = TreeSitterParser("go"), [], {}
    if module:
        (root / "go.mod").write_text("module example.com/app\n\ngo 1.26\n", encoding="utf-8")
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        parsed = parser.parse(path.resolve(), False, index_source=False)
        parsed["repo_path"] = str(root.resolve())
        data.append(parsed)
        for fn in parsed["functions"]:
            receiver = (fn.get("receiver_type") or "").lstrip("*")
            names[(parsed["path"], fn["line_number"], fn["name"])] = f"{rel}:{receiver and receiver + '.'}{fn['name']}"
    found = set()
    for group in build_function_call_groups(data, {}, None):
        for edge in group:
            key = (edge["called_file_path"], edge["called_line_number"], edge["called_name"])
            target = "a parameter" if edge["type"] == "parameter" else names[key]
            found.add(f"{edge.get('caller_name', '-')} > {target}")
    return found


def _of(root, source, **options):
    return {edge.replace("a.go:", "") for edge in _calls(root, {"a.go": "package app\n\n" + source}, **options)}


@pytest.mark.parametrize(
    "source",
    [
        "type Conn struct {\n\tnet.Conn\n\tinner\n}\n",
        "type Conn struct {\n\t*net.TCPConn\n\tinner\n}\n",
        "type Closer interface{ io.ReadCloser }\n\ntype Conn struct {\n\tCloser\n\tinner\n}\n",
    ],
)
def test_nothing_is_promoted_past_a_type_that_is_not_indexed(tmp_path, source):
    source = (
        'import (\n\t"io"\n\t"net"\n)\n\ntype Session struct{}\n\nfunc (s *Session) Close() error { return nil }\n\n'
        "func (s *Session) flush() {}\n\ntype inner struct{ *Session }\n\n"
        + source
        + "\nfunc use(c Conn) {\n\tc.Close()\n\tc.flush()\n}\n"
    )
    # Close is that of the embedded connection; `flush` cannot be of another package
    assert _of(tmp_path, source) == {"use > Session.flush"}


def test_channels_without_a_name(tmp_path):
    """The grammar takes `string, chan` for the names of results, or of parameters, of the type `*T`."""
    source = """type T struct{}

func (*T) Close() {}

type other struct{}

func (*other) Close() {}

func open(string, chan *other) (string, chan *T) { return "", nil }

func use() {
	_, found := open("", nil)
	(<-found).Close()
}
"""
    assert _of(tmp_path, source) == {"use > open", "use > T.Close"}
    parsed = TreeSitterParser("go").parse(tmp_path / "a.go", False, index_source=False)
    assert {fn["name"]: fn["args"] for fn in parsed["functions"]}["open"] == []


def test_a_name_that_is_a_function_on_another_platform(tmp_path):
    files = {
        "a_linux.go": "package a\n\nfunc F() { G(1) }\n\nvar G = func(int) {}\n",
        "a_windows.go": "package a\n\nfunc G(int) {}\n\nfunc W() { G(1) }\n",
    }
    assert _calls(tmp_path, files) == {"F > a_linux.go:G", "W > a_windows.go:G"}


@pytest.mark.parametrize(
    "body, targets",
    [
        ("f := A\n\tf = B\n\tf()", {"B"}),
        ("f := A\n\tf()\n\tf = B\n\tf()", {"A", "B"}),
        ("f, n := A, 1\n\tf, m := B, n\n\tf()\n\t_ = m", {"B"}),
        ("f := A\n\tf = pick()\n\tf()", {"pick"}),
        ("f := A\n\tif ok {\n\t\tf = B\n\t}\n\tf()", {"A", "B"}),
        ("f := A\n\tfor range 2 {\n\t\tf()\n\t\tf = B\n\t}", {"A", "B"}),
        ("f := A\n\tfunc() { f = B }()\n\tf()", {"A", "B"}),
        ("f := A\n\tdefer func() { f() }()\n\tf = B", {"A", "B"}),
        ("f := A\nagain:\n\tf()\n\tf = B\n\tgoto again", {"A", "B"}),
        ("given = B\n\tgiven()", {"B"}),
        ("if given == nil {\n\t\tgiven = B\n\t}\n\tgiven()", {"a parameter", "B"}),
    ],
)
def test_a_variable_that_gets_another_function(tmp_path, body, targets):
    source = "func A() {}\n\nfunc B() {}\n\nfunc pick() func() { return A }\n\n"
    found = _of(tmp_path, f"{source}func use(ok bool, given func()) {{\n\t{body}\n}}\n")
    assert {edge.partition(" > ")[2] for edge in found if edge.startswith("use > ")} == targets


def test_a_method_declared_on_an_alias_is_one_of_the_type(tmp_path):
    source = """type base struct{}

func (base) Close() {}

type impl struct{ base }

type Impl = impl

func (i *Impl) Close() {}

func use(x *impl, y Impl) {
	x.Close()
	y.base.Close()
}
"""
    assert _of(tmp_path, source) == {"use > Impl.Close", "use > base.Close"}


def test_methods_declared_on_an_alias_of_some_platforms(tmp_path):
    files = {
        "d.go": "package app\n\nfunc (d *dir) Close() {}\n\nfunc use(d *dir) { d.Close() }\n",
        "d_linux.go": "package app\n\ntype dir struct{}\n\nfunc linux(d *dir) { d.Close() }\n",
        "d_darwin.go": "package app\n\ntype darwin struct{}\n\ntype dir = darwin\n\nfunc mac(d *dir) { d.Close() }\n",
        "d_windows.go": "package app\n\ntype win struct{}\n\ntype dir = win\n\nfunc windows(d *dir) { d.Close() }\n",
    }
    assert _calls(tmp_path, files) == {f"{caller} > d.go:dir.Close" for caller in ("use", "linux", "mac", "windows")}


def test_a_method_declared_on_an_alias_of_a_pointer(tmp_path):
    source = """type base struct{}

func (base) Close() {}

type impl struct{ base }

type PI = *impl

func (p PI) Close() {}

func use(x *impl) { x.Close() }
"""
    assert _of(tmp_path, source) == {"use > PI.Close"}


def test_a_method_of_another_platform_does_not_stand_for_one_that_is_not_known(tmp_path):
    files = {
        "t.go": 'package app\n\nimport "net"\n\ntype T struct{ net.Conn }\n\nfunc use(t *T) { t.Close() }\n',
        "t_windows.go": "package app\n\nfunc (t *T) Close() error { return nil }\n\nfunc win(t *T) { t.Close() }\n",
    }
    assert _calls(tmp_path, files) == {"win > t_windows.go:T.Close"}


@pytest.mark.parametrize("length", [30, 31, 61, 200])
def test_a_chain_of_calls_of_any_length(tmp_path, length):
    source = "type B struct{}\n\nfunc (b B) Next() B { return b }\n\nfunc (b B) End() {}\n\nfunc use(b B) { b%s.End() }\n"
    assert _of(tmp_path, source % (".Next()" * length)) == {"use > B.Next", "use > B.End"}


def test_variables_that_follow_from_each_other(tmp_path):
    values = "".join(f"var v{i} = v{i + 1}.Next()\n\n" for i in range(150))
    source = "type B struct{}\n\nfunc (b B) Next() B { return b }\n\nfunc (b B) End() {}\n\n%svar v150 B\n\nfunc use() { v0.End() }\n"  # noqa: E501
    assert _of(tmp_path, source % values) == {"- > B.Next", "use > B.End"}


def test_a_sum_of_a_thousand_operands(tmp_path):
    names = "".join(f" + x{i}" for i in range(1500))
    source = "type S string\n\nfunc (s S) M() {}\n\nfunc use() { (" + names[3:] + ").M() }\n\nvar x0 S\n"
    assert _of(tmp_path, source) == {"use > S.M"}


def test_a_method_expression_takes_the_receiver_first(tmp_path):
    source = """type T struct{}

func (t T) Each(x, y func()) {
	x()
	y()
}

func c() {}

func d() {}

func use(t T) { T.Each(t, c, nil) }

func other(t T) { (*T).Each(&t, nil, d) }
"""
    assert _of(tmp_path, source) == {"use > T.Each", "other > T.Each", "Each > c", "Each > d"}


def test_the_platform_of_the_caller_decides_in_the_files_between(tmp_path):
    twin = """package app

type handle = {0}

type {0} struct{{}}

func (h {0}) Close() {{}}

func newBackend() handle {{ return handle{{}} }}

var hook = func() {{}}
"""
    use = "package app\n\nfunc use(s S) {\n\ts.h.Close()\n\tcurrent.Close()\n\thook()\n}\n"
    files = {
        "common.go": "package app\n\ntype S struct{ h handle }\n\nvar current = newBackend()\n",
        "h_linux.go": twin.format("lin"),
        "h_windows.go": twin.format("win"),
        "use_linux.go": use,
        "use_windows.go": use.replace("use(", "useWin("),
    }
    assert _calls(tmp_path, files) == {
        "- > h_linux.go:newBackend",
        "use > h_linux.go:lin.Close",
        "use > h_linux.go:hook",
        "useWin > h_windows.go:win.Close",
        "useWin > h_windows.go:hook",
    }


@pytest.mark.parametrize(
    "types",
    [
        "type A = map[A]A\n\nvar x A\n\nfunc use() { x[0].M() }\n",
        "type A interface {\n\tA\n\tA\n}\n\nvar x A\n\nfunc use() { x.M() }\n",
        "type A = func(A, A) A\n\nvar x A\n\nfunc use() { x(nil, nil).M() }\n",
        "type A[P any] A[P]\n\nfunc g[T any](a A[T]) T\n\nfunc use() { g(func() {}).M() }\n",
        "type A struct{ A }\n\nvar x A\n\nfunc use() { x.M() }\n",
    ],
)
def test_types_without_an_end(tmp_path, types):
    source = "type T struct{}\n\nfunc (t T) N() {}\n\nfunc last(t T) { t.N() }\n\n" + types
    assert "last > T.N" in _of(tmp_path, source)


def test_the_parameters_of_a_generic_alias(tmp_path):
    source = """type A struct{}

func (a A) M() {}

type B struct{}

func (b B) M() {}

type Pair[X, Y any] struct {
	x X
	y Y
}

type Rev[X, Y any] = Pair[Y, X]

type List[T any] = []T

func First[X, Y any](p Rev[X, Y]) (x X) { return }

func Head[T any](l List[T]) (t T) { return }

func pair() { First(Pair[A, B]{}).M() }

func list() { Head([]A{}).M() }
"""
    assert _of(tmp_path, source) == {"pair > First", "pair > B.M", "list > Head", "list > A.M"}


def test_several_constants_in_one_line(tmp_path):
    source = """type S string

func (s S) M() {}

type K int

func (k K) M() {}

const X, Y = S("a"), K(1)

func x() { X.M() }

func y() { Y.M() }
"""
    assert _of(tmp_path, source) == {"x > S.M", "y > K.M"}


def test_a_receiver_and_a_result_are_no_parameters(tmp_path):
    source = """type HandlerFunc func(int)

func (f HandlerFunc) Serve(n int) { f(n) }

func work() (done func()) {
	done = func() {}
	done()
	return
}
"""
    assert _of(tmp_path, source) == {"work > done"}


def test_the_standard_library_precedes_a_directory_of_gopath(tmp_path):
    project = "src/github.com/u/p"
    files = {
        f"{project}/src/errors/e.go": "package errors\n\nfunc New(s string) error { return nil }\n",
        f"{project}/main.go": 'package main\n\nimport (\n\t"errors"\n\n\t"github.com/u/p/src/errors"\n)\n\n'
        'func use() { errors.New("") }\n',
        "src/github.com/u/q/q.go": "package q\n\nfunc Q() {}\n",
        "src/database/models/m.go": "package models\n\nfunc Load() {}\n",
        f"{project}/fourth.go": 'package main\n\nimport "database/models"\n\nfunc fourth() { models.Load() }\n',
        f"{project}/other.go": 'package main\n\nimport "errors"\n\nfunc standard() { errors.New("") }\n',
        f"{project}/third.go": 'package main\n\nimport "github.com/u/q"\n\nfunc third() { q.Q() }\n',
    }
    calls = _calls(tmp_path, files, module=False)
    assert calls >= {"third > src/github.com/u/q/q.go:Q", "fourth > src/database/models/m.go:Load"}
    assert not [edge for edge in calls if edge.startswith("standard")]


def test_a_directory_of_goroot_is_the_standard_library(tmp_path):
    files = {
        "src/errors/e.go": "package errors\n\nfunc New(s string) error { return nil }\n",
        "src/runtime/r.go": "package runtime\n",
        "src/os/o.go": 'package os\n\nimport "errors"\n\nfunc use() { errors.New("") }\n',
    }
    assert _calls(tmp_path, files, module=False) == {"use > src/errors/e.go:New"}


@pytest.mark.parametrize(
    "module, expected",
    [
        ("github.com/tinygo-org/tinygo", {"use > src/machine/pin.go:Setup", "use > src/runtime/volatile/v.go:Load"}),
        ("example.com/app", set()),
    ],
)
def test_short_imports_from_the_tinygo_standard_library_overlay(tmp_path, module, expected):
    (tmp_path / "go.mod").write_text(f"module {module}\n", encoding="utf-8")
    (tmp_path / "src/nested").mkdir(parents=True)
    (tmp_path / "src/nested/go.mod").write_text("module example.com/nested\n", encoding="utf-8")
    files = {
        "src/machine/pin.go": "package machine\n\nfunc Setup() {}\n",
        "src/runtime/volatile/v.go": "package volatile\n\nfunc Load() {}\n",
        "src/examples/blink/b.go": 'package main\n\nimport ("machine"; "runtime/volatile")\n\n'
        "func use() { machine.Setup(); volatile.Load() }\n",
        "tools/b.go": 'package main\n\nimport "machine"\n\nfunc host() { machine.Setup() }\n',
        "src/nested/tool/b.go": 'package main\n\nimport "machine"\n\nfunc nested() { machine.Setup() }\n',
        "src/nested/p.go": "package nested\n\nfunc Run() {}\n",
        "src/examples/nested/b.go": 'package main\n\nimport "nested"\n\nfunc useNested() { nested.Run() }\n',
    }
    assert _calls(tmp_path, files, module=False) == expected


@pytest.mark.parametrize(
    "constraint, chip, board",
    [
        ("rp2040", "rp2040", None),
        ("rp2040 && a_debug && b_debug && !race", "rp2040", None),
        ("rp2350", "rp2350", None),
        ("pico && debug", "rp2040", "pico"),
        ("pico2", "rp2350", "pico2"),
        ("pico || linux", None, None),
        ("baremetal", None, None),
        ("custom", None, None),
    ],
)
def test_tinygo_board_constraints_choose_chip_and_compiler_twins(tmp_path, constraint, chip, board):
    files = {
        "use.go": f"//go:build {constraint}\n\npackage app\n\nfunc use() {{ start(); wait(); leds() }}\n",
        "device.go": "//go:build tinygo && baremetal && cortexm && arm && linux && rp\n\n"
        "package app\n\nfunc start() {}\n",
        "host.go": "//go:build !tinygo\n\npackage app\n\nfunc start() {}\nfunc wait() {}\n",
        "rp2040.go": "//go:build rp2040\n\npackage app\n\nfunc wait() {}\n",
        "rp2350.go": "//go:build rp2350\n\npackage app\n\nfunc wait() {}\n",
        "common.go": "//go:build !pico && !pico2\n\npackage app\n\nfunc leds() {}\n",
        "pico.go": "//go:build pico\n\npackage app\n\nfunc leds() {}\n",
        "pico2.go": "//go:build pico2\n\npackage app\n\nfunc leds() {}\n",
    }
    assert _calls(tmp_path, files) == {
        f"use > {'device' if chip else 'host'}.go:start",
        f"use > {chip or 'host'}.go:wait",
        f"use > {board or 'common'}.go:leds",
    }


@pytest.mark.parametrize("constraint", ["rp2040 && rp2350", "pico && pico2", "pico && !rp2040"])
def test_an_incompatible_board_tag_combination_is_not_a_build(constraint):
    build = GoBuild("use.go", constraint)
    assert not build.included(build.tags)


@pytest.mark.parametrize("stub", [False, True])
def test_machine_import_indicates_tinygo_unless_the_project_supplies_it(tmp_path, stub):
    files = {
        "use.go": 'package app\n\nimport _ "machine"\n\nfunc use() { start() }\n',
        "device.go": "//go:build tinygo\n\npackage app\n\nfunc start() {}\n",
        "host.go": "//go:build !tinygo\n\npackage app\n\nfunc start() {}\n",
    }
    if stub:
        (tmp_path / "go.mod").write_text("module example.com/app\n\nreplace machine => ./stub\n", encoding="utf-8")
        files["stub/pin.go"] = "package machine\n"
    assert _calls(tmp_path, files, module=not stub) == {f"use > {'host' if stub else 'device'}.go:start"}


def test_build_constraints(tmp_path):
    twin = "package app\n\nfunc start() {}\n"
    files = {
        "real.go": "//go:build integration && !race\n\n" + twin,
        "fake.go": "//go:build !integration\n\n" + twin,
        "use.go": "//go:build integration && !race\n\npackage app\n\nfunc use() { start() }\n",
        # after the package clause it is a comment
        "late.go": "package app\n\n//go:build integration && !race\n\nfunc late() { start() }\n",
    }
    assert _calls(tmp_path, files) == {"use > real.go:start", "late > fake.go:start"}


@pytest.mark.parametrize(
    "header, expected",
    [
        ("//go:build a && !b\n// +build c\n\n", "a && !b"),
        ("// Copyright\n\n// +build linux,!cgo darwin\n// +build !race\n\n", "((linux && !cgo) || (darwin)) && ((!race))"),
        ("//+build a\n\n// Package app does it.\n", "((a))"),
        ("// +build a\n", None),  # without a blank line it is the comment of the package
        ("/*\n//go:build a\n*/\n\n", None),
        ("", None),
    ],
)
def test_a_build_constraint_of_either_form(header, expected):
    assert build_constraint(header + "package app\n\n//go:build late\n") == expected


def test_build_constraints_of_older_code(tmp_path):
    twin = "package app\n\nfunc start() {}\n"
    files = {
        "real.go": "// +build integration\n// +build !race\n\n" + twin,
        "fake.go": "// +build !integration race\n\n" + twin,
        "use.go": "// +build integration,!race\n\npackage app\n\nfunc use() { start() }\n",
        "other.go": "package app\n\nfunc other() { start() }\n",
    }
    assert _calls(tmp_path, files) == {"use > real.go:start", "other > fake.go:start"}


@pytest.mark.parametrize(
    "constraint, twin",
    [
        ("cgo", "yes.go"),
        ("!cgo", "no.go"),
        ("linux && !cgo", "no.go"),
        ("windows && !cgo", "no.go"),
        ("integration && !cgo", "no.go"),
        ("!(race || cgo)", "no.go"),
        ("integration && !(race || msan)", "yes.go"),
    ],
)
def test_a_caller_built_without_cgo(tmp_path, constraint, twin):
    files = {
        "yes.go": "//go:build cgo\n\npackage app\n\nfunc help() {}\n",
        "no.go": "//go:build !cgo\n\npackage app\n\nfunc help() {}\n",
        "use.go": f"//go:build {constraint}\n\npackage app\n\nfunc use() {{ help() }}\n",
    }
    assert _calls(tmp_path, files) == {f"use > {twin}:help"}


def test_programs_that_are_built_alone(tmp_path):
    ignored = "//go:build ignore\n\npackage {}\n\ntype B struct{{}}\n\nfunc (b B) M() {{}}\n\n"
    files = {
        "lib/lib.go": "package lib\n\nfunc F() {}\n",
        "lib/gen1.go": ignored.format("gen"),
        "lib/gen2.go": ignored.format("gen"),
        "use.go": 'package app\n\nimport "example.com/app/lib"\n\nfunc use() { lib.F() }\n',
        "tool/a.go": ignored.format("main") + "type T struct{ B }\n\nfunc a() { T{}.M() }\n",
        "tool/b.go": ignored.format("main") + "type T struct{}\n\nfunc (t T) M() {}\n",
    }
    assert _calls(tmp_path, files) == {"use > lib/lib.go:F", "a > tool/a.go:B.M"}


def test_parentheses_and_pointers_with_a_name(tmp_path):
    source = """type T struct{}

func (t T) M() {}

type S struct{ t T }

type P *S

func f() {}

func use(t T) {
	(f)()
	(t.M)()
}

func pointer(p P) { p.t.M() }
"""
    assert _of(tmp_path, source) == {"use > f", "use > T.M", "pointer > T.M"}


def test_the_scip_pipeline_keeps_the_name_of_the_package():
    source = Path(build_function_call_groups.__code__.co_filename).parents[1] / "scip_pipeline.py"
    assert '"package_name", "go_types"' in source.read_text(encoding="utf-8")


@pytest.mark.parametrize("length", [2, 60, 61, 62, 130])
def test_a_circle_of_variables(tmp_path, length):
    # no compiler takes it, but it must not stop the indexing
    types = "type B struct{}\n\nfunc (b B) Next() B { return b }\nfunc (b B) End() {}\n\n"
    source = types + "".join(f"var v{i} = v{(i + 1) % length}.Next()\n" for i in range(length))
    assert _of(tmp_path, source + "\nfunc use() { v0.End() }\n") == set()


@pytest.mark.parametrize("length", [40, 60, 400])
def test_variables_made_of_the_two_before(tmp_path, length):
    source = "type N int\n\nfunc (n N) End() {}\n\nfunc use(t0, t1 N) {\n"
    source += "".join(f"\tt{i} := t{i - 1} ^ t{i - 2}\n" for i in range(2, length)) + f"\tt{length - 1}.End()\n}}\n"
    assert _of(tmp_path, source) == {"use > N.End"}


def test_many_tags_of_the_project(tmp_path):
    twin = "package app\n\nfunc start() {}\n"
    constraint = "//go:build zeta && !a && !b && !c && !d && !e && !f\n\n"
    files = {
        "real.go": "//go:build zeta\n\n" + twin,
        "fake.go": "//go:build !zeta\n\n" + twin,
        "use.go": constraint + "package app\n\nfunc use() { start() }\n",
    }
    assert _calls(tmp_path, files) == {"use > real.go:start"}


def test_a_build_that_cannot_be_takes_no_time():
    constraint = " && ".join(f"tag{i}" for i in range(30)) + " && linux && windows"
    build = GoBuild("a.go", "//go:build " + constraint)
    started = time.process_time()
    assert "linux" in build.tags
    assert time.process_time() - started < 0.5


def test_a_constraint_that_takes_three_tags(tmp_path):
    files = {
        "real.go": "//go:build f || g\n\npackage app\n\nfunc start() {}\n",
        "fake.go": "//go:build !f && !g\n\npackage app\n\nfunc start() {}\n",
        "use.go": "//go:build (a || b) && (c || e) && (f || g) && !(a && c)\n\npackage app\n\nfunc use() { start() }\n",
    }
    assert _calls(tmp_path, files) == {"use > real.go:start"}


def test_a_long_chain_of_variables_through_generic_functions(tmp_path):
    length, files = 700, {f"f{i}.go": "package app\n\n" for i in range(90)}
    files["base.go"] = (
        "package app\n\ntype T struct{}\n\nfunc (t *T) Next() *T { return t }\nfunc (t *T) End() {}\n\n"
        "func first[A, B any](a A, b B) A { return a }\nfunc second[A, B any](a A, b B) B { return b }\n\nvar v0 = &T{}\n"
    )
    for i in range(1, length):
        value = (f"v{i - 1}.Next()", f"first(v{i - 1}, v{i // 2})", f"second(v{i // 3}, v{i - 1})")[i * 7 % 3]
        files[f"f{i * 37 % 90}.go"] += f"var v{i} = {value}\nfunc g{i}() {{ v{i}.End() }}\n"
    callers = {edge.split(" > ")[0] for edge in _calls(tmp_path, files) if edge.endswith("T.End")}
    assert callers == {f"g{i}" for i in range(1, length)}


FUNCTIONS = "func a() {}\n\nfunc b() {}\n\nfunc use(n int) {\n\t%s\n}\n"


@pytest.mark.parametrize(
    "body, called",
    [
        ("f := a\n\tg := f\n\tg()", "a"),
        ("f := a\n\tg := f\n\tf = b\n\tg()\n\tf()", "ab"),  # which of them `g` has got is not told
        ("for f := a; n > 0; f = b {\n\t\tn--\n\t\tf()\n\t}", "ab"),
        ("f := a\n\tf = f\n\tf()", "a"),
        ("f, g := a, b\n\tf, g = g, f\n\tf()", "b"),
    ],
)
def test_a_function_that_goes_through_variables(tmp_path, body, called):
    assert _of(tmp_path, FUNCTIONS % body) == {f"use > {name}" for name in called}


@pytest.mark.parametrize(
    "caller, called",
    [
        # as `go list` selects for GOOS=android, ios and illumos
        ("use_android.go", "read_linux.go"),
        ("use_ios.go", "read_darwin.go"),
        ("use_illumos.go", "read_solaris.go"),
        ("use_linux.go", "read_linux.go"),
        ("use_windows.go", "read_other.go"),
    ],
)
def test_a_system_that_also_takes_the_files_of_another(tmp_path, caller, called):
    twin = "package app\n\nfunc read() {}\n"
    files = {f"read_{system}.go": twin for system in ("linux", "darwin", "solaris")}
    files["read_other.go"] = "//go:build !linux && !darwin && !solaris\n\n" + twin
    files[caller] = "package app\n\nfunc use() { read() }\n"
    assert _calls(tmp_path, files) == {f"use > {called}:read"}


@pytest.mark.parametrize("wider, narrower", [("linux", "android"), ("darwin", "ios"), ("solaris", "illumos")])
def test_a_file_that_leaves_out_the_narrower_system(tmp_path, wider, narrower):
    twin = "package app\n\nfunc read() {}\n"
    files = {
        f"read_{wider}.go": f"//go:build !{narrower}\n\n" + twin,
        f"read_{narrower}.go": twin,
        f"use_{narrower}.go": "package app\n\nfunc use() { read() }\n",
        f"use_{wider}.go": "package app\n\nfunc run() { read() }\n",
    }
    assert _calls(tmp_path, files) == {f"use > read_{narrower}.go:read", f"run > read_{wider}.go:read"}


@pytest.mark.parametrize(
    "name, constraint",
    [
        ("windows_arm64", ""), ("darwin_arm64", ""), ("freebsd_arm64", ""), ("openbsd_riscv64", ""), ("plan9_386", ""),
        ("ios_arm64", ""), ("android_arm", ""), ("linux_s390x", ""), ("js_wasm", ""),
        ("one", "windows && arm64"), ("one", "arm64 && !linux && !darwin && !android && !freebsd && !netbsd && !openbsd"),
        ("windows", "!amd64 && !386"), ("aix", ""), ("one_x86", "windows && 386"),
        ("zos_arm", ""), ("linux_sparc", ""),  # Go knows the names, but no such build
    ],
)
def test_the_twin_for_the_system_and_the_machine_of_the_caller(tmp_path, name, constraint):
    line, twin = f"//go:build {constraint}\n\n" if constraint else "", "package app\n\nfunc read() {}\n"
    other = {"aix": "aix_ppc64", "one": "windows_arm64", "windows": "windows_arm64", "one_x86": "windows_386"}.get(name, name)
    files = {f"read_{file}.go": twin for file in {other, "linux_amd64", "windows_amd64", f"{other.split('_')[0]}_amd64"}}
    files[f"use_{name}.go"] = f"{line}package app\n\nfunc use() {{ read() }}\n"
    assert _calls(tmp_path, files) == {f"use > read_{other}.go:read"}


def test_a_file_for_all_but_linux_is_read_for_a_common_system(tmp_path):
    twin = "package app\n\nfunc read() {}\n"
    files = {f"read_{system}.go": twin for system in ("aix", "linux", "darwin", "windows")}
    files["use.go"] = "//go:build !linux\n\npackage app\n\nfunc use() { read() }\n"
    assert _calls(tmp_path, files) == {"use > read_darwin.go:read"}
