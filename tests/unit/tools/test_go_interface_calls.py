"""A Go call through an interface leads to the methods of the types that implement it: what `types.Implements` tells."""

import time

import pytest

from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.indexing.resolution.inheritance import build_go_implements_links
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

GO_MOD = {"go.mod": "module example.com/app\n\ngo 1.26\n"}


def _edges(root, files, diagnostics=None, with_directory=False, with_file=False):
    """{"Receiver.caller > Receiver.name": (tier, resolution method)}; a type parameter list is left out."""
    parser, data, names = TreeSitterParser("go"), [], {}
    for rel, text in {**GO_MOD, **files}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix != ".go":
            continue
        parsed = parser.parse(path.resolve(), False, index_source=False)
        parsed["repo_path"] = str(root.resolve())
        data.append(parsed)
        for fn in parsed["functions"]:
            receiver = (fn.get("receiver_type") or "").lstrip("*").partition("[")[0]
            name = f"{receiver}.{fn['name']}" if receiver else fn["name"]
            prefix = rel if with_file else rel.rpartition("/")[0] if with_directory else None
            names[(parsed["path"], fn["line_number"])] = f"{prefix}/{name}" if prefix is not None else name
    return {
        f"{names[(edge['caller_file_path'], edge['caller_line_number'])]} > "
        f"{names[(edge['called_file_path'], edge['called_line_number'])]}": (
            edge["resolution_tier"],
            edge.get("resolution_method"),
        )
        for group in build_function_call_groups(data, {}, None, diagnostics=diagnostics)
        for edge in group
    }


ONE, MANY = (4, "go_interface"), (8, "go_interface")


def test_the_only_implementation_is_what_runs(tmp_path):
    source = """package app

type Store interface {
	Save(name string) error
	Close()
}

type db struct{}

func (d *db) Save(name string) error { return nil }
func (d *db) Close()                 {}

type file struct{} // has no Close

func (f file) Save(name string) error { return nil }

type log struct{} // another signature

func (l log) Save(name []byte) error { return nil }
func (l log) Close()                 {}

type Server struct{ store Store }

func (s *Server) Run() { s.store.Save("a") }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Server.Run > db.Save": ONE}


def test_each_of_several_implementations_may_run(tmp_path):
    source = """package app

type Store interface{ Get() int }

type db struct{}

func (db) Get() int { return 1 }

type cache struct{}

func (*cache) Get() int { return 2 }

func Run(s Store) { s.Get() }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > db.Get": MANY, "Run > cache.Get": MANY}


def test_a_promoted_method_implements_too(tmp_path):
    source = """package app

type Store interface {
	Get() int
	Put(int)
}

type db struct{}

func (*db) Get() int { return 1 }
func (*db) Put(int)  {}

type traced struct{ *db }

func (traced) Get() int { return 2 }

type wrapper struct{ Store } // what runs is a method of the store in it

func Run(s Store) {
	s.Get()
	s.Put(1)
}
"""
    assert _edges(tmp_path, {"a.go": source}) == {
        "Run > db.Get": MANY,
        "Run > traced.Get": MANY,
        "Run > db.Put": ONE,
    }


def test_types_of_other_packages_are_compared_by_import_path(tmp_path):
    files = {
        "store/store.go": """package store

import (
	"context"
	"database/sql"

	"github.com/acme/go-memdb"
)

type User struct{}

type Store interface {
	Find(ctx context.Context, tx *sql.Tx, ws memdb.WatchSet) (*User, error)
}
""",
        "db/db.go": """package db

import (
	stdctx "context"
	"database/sql"

	mem "github.com/acme/go-memdb"

	st "example.com/app/store"
)

type DB struct{}

func (DB) Find(ctx stdctx.Context, tx *sql.Tx, ws mem.WatchSet) (*st.User, error) { return nil, nil }

type User struct{}

type Other struct{}

func (Other) Find(ctx stdctx.Context, tx *sql.Tx, ws mem.WatchSet) (*User, error) { return nil, nil }
""",
        "main.go": """package main

import (
	_ "example.com/app/db"
	"example.com/app/store"
)

func run(s store.Store) { s.Find(nil, nil, nil) }
""",
    }
    assert _edges(tmp_path, files) == {"run > DB.Find": ONE}


def test_interfaces_embedded_in_the_interface(tmp_path):
    source = """package app

import (
	"io"
	"os"
)

type Named interface{ Name() string }

type Blob interface {
	Named
	io.ReadCloser
	Info() (os.FileInfo, error)
}

type blob struct{}

func (*blob) Name() string               { return "" }
func (*blob) Read(p []byte) (int, error) { return 0, nil }
func (*blob) Close() error               { return nil }
func (*blob) Info() (os.FileInfo, error) { return nil, nil }

type closer struct{} // is only a Named and a Closer

func (closer) Name() string { return "" }
func (closer) Close() error { return nil }

func Run(b Blob) {
	b.Name()
	b.Close()
}
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > blob.Name": ONE, "Run > blob.Close": ONE}


def test_a_generated_grpc_server(tmp_path):
    files = {
        "pb/api_grpc.pb.go": """package pb

type ApiServer interface {
	Ping(string) string
	mustEmbedUnimplementedApiServer()
}

type UnimplementedApiServer struct{}

func (UnimplementedApiServer) Ping(string) string               { return "" }
func (UnimplementedApiServer) mustEmbedUnimplementedApiServer() {}

func handler(srv any) { srv.(ApiServer).Ping("") }
""",
        "server/server.go": """package server

import "example.com/app/pb"

type Server struct{ pb.UnimplementedApiServer }

func (*Server) Ping(string) string { return "pong" }

type Stranger struct{} // its own method is not the one of the package pb

func (Stranger) Ping(string) string               { return "" }
func (Stranger) mustEmbedUnimplementedApiServer() {}
""",
    }
    assert _edges(tmp_path, files) == {
        "handler > UnimplementedApiServer.Ping": MANY,
        "handler > Server.Ping": MANY,
    }


def test_generic_types(tmp_path):
    source = """package app

type Item interface{ Key() string }

type Queue[T Item] interface {
	Get() T
	Put(T)
}

type job struct{}

func (job) Key() string { return "" }

type list[E Item] struct{ items []E }

func (l *list[E]) Get() E  { return l.items[0] }
func (l *list[V]) Put(v V) { l.items[0].Key() }

type mixed[E any] struct{} // Get and Put are of different types

func (mixed[E]) Get() (e E)  { return }
func (mixed[E]) Put(s string) {}

func Run(q Queue[job]) { q.Get() }

func Any[T Item](item T) { item.Key() }
"""
    assert _edges(tmp_path, {"a.go": source}) == {
        "Run > list.Get": ONE,
        "list.Put > job.Key": ONE,
        "Any > job.Key": ONE,
    }


def test_a_type_that_embeds_one_of_a_package_that_is_not_indexed(tmp_path):
    source = """package app

import "database/sql"

type DBTX interface {
	Exec(query string) error
	Prepare(query string) error
}

type traced struct{ *sql.DB }

func (traced) Exec(query string) error { return nil }

type plain struct{}

func (plain) Exec(query string) error { return nil }

func Run(db DBTX) { db.Exec("") }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > traced.Exec": MANY}
    # a type that is known to have all the methods is not the only one then
    whole = source + "\nfunc (plain) Prepare(query string) error { return nil }\n"
    assert _edges(tmp_path, {"a.go": whole}) == {"Run > traced.Exec": MANY, "Run > plain.Exec": MANY}


@pytest.mark.parametrize(
    "interface, call",
    [
        ("error", "v.Error()"),
        ("io.Closer", "v.Close()"),
        ("interface {\n\tlogs.Logger\n\tClose() error\n}", "v.Close()"),  # what else it asks for is not known
    ],
)
def test_no_edge_where_the_interface_is_not_told(tmp_path, interface, call):
    source = f"""package app

import (
	"io"

	"github.com/acme/logs"
)

type file struct{{}}

func (file) Close() error  {{ return nil }}
func (file) Error() string {{ return "" }}

func Run(v {interface}) {{ {call} }}
"""
    diagnostics = []
    assert _edges(tmp_path, {"a.go": source}, diagnostics) == {}
    assert [d["reason"] for d in diagnostics] == ["go_interface_method"]


def test_no_edge_to_each_of_very_many_implementations(tmp_path):
    def source(count):
        types = "".join(f"type t{i} struct{{}}\n\nfunc (t{i}) Name() string {{ return \"\" }}\n\n" for i in range(count))
        return f"package app\n\ntype Node interface{{ Name() string }}\n\n{types}func Run(n Node) {{ n.Name() }}\n"

    assert len(_edges(tmp_path, {"a.go": source(50)})) == 50
    assert _edges(tmp_path, {"a.go": source(51)}) == {}


def test_types_of_tests_and_of_other_platforms(tmp_path):
    files = {
        "a.go": "package app\n\ntype Store interface{ Get() int }\n\nfunc Run(s Store) { s.Get() }\n",
        "db.go": "package app\n\ntype db struct{}\n\nfunc (db) Get() int { return 1 }\n",
        "db_windows.go": "package app\n\ntype win struct{}\n\nfunc (win) Get() int { return 1 }\n",
        "a_test.go": "package app\n\ntype fake struct{}\n\nfunc (fake) Get() int { return 0 }\n\n"
        "func check(s Store) { s.Get() }\n",
    }
    assert _edges(tmp_path, files) == {"Run > db.Get": ONE, "check > db.Get": MANY, "check > fake.Get": MANY}


def test_a_shared_interface_call_can_reach_a_project_tagged_implementation(tmp_path):
    files = {
        "lamp.go": "package main\n\ntype Lamp interface{ On() }\n\nfunc Blink(l Lamp) { l.On() }\n",
        "fake.go": "package main\n\ntype Fake struct{}\n\nfunc (Fake) On() {}\n",
        "board.go": "//go:build board\n\npackage main\n\ntype Board struct{}\n\nfunc (Board) On() {}\n"
        "func main() { Blink(Board{}) }\n",
        "host.go": "//go:build !board\n\npackage main\n\nfunc Host(l Lamp) { l.On() }\n",
        "generator.go": "//go:build ignore\n\npackage main\n\ntype Generator struct{}\n\nfunc (Generator) On() {}\n",
    }
    edges = _edges(tmp_path, files)
    assert edges == {"Blink > Fake.On": MANY, "Blink > Board.On": MANY, "Host > Fake.On": ONE, "main > Blink": (5, None)}


def test_extra_go_tags_keep_the_callers_platform(tmp_path):
    files = {
        "caller_windows.go": "package app\n\ntype Lamp interface{ On() }\n\nfunc Blink(l Lamp) { l.On() }\n",
        "board.go": "//go:build board\n\npackage app\n\ntype Board struct{}\n",
        "board_windows.go": "//go:build board\n\npackage app\n\nfunc (Board) On() {}\n",
        "unix_linux.go": "//go:build board\n\npackage app\n\ntype Unix struct{}\n\nfunc (Unix) On() {}\n",
    }
    assert _edges(tmp_path, files) == {"Blink > Board.On": MANY}


def test_all_methods_of_the_tagged_implementation_must_share_a_build(tmp_path):
    files = {
        "call.go": "package app\n\ntype Device interface{ Open(); Close() }\n\nfunc Use(d Device) { d.Open() }\n",
        "board.go": "//go:build board\n\npackage app\n\ntype Board struct{}\n\ntype Invalid struct{}\n"
        "\nfunc (Invalid) Open() {}\n",
        "same.go": "//go:build board\n\npackage app\n\nfunc (Board) Open() {}\nfunc (Board) Close() {}\n",
        "other.go": "//go:build !board\n\npackage app\n\nfunc (Invalid) Close() {}\n",
    }
    assert _edges(tmp_path, files) == {"Use > Board.Open": MANY}


def test_an_opt_out_tag_does_not_replace_a_default_implementation(tmp_path):
    files = {
        "call.go": "package app\n\ntype Lamp interface{ On() }\n\ntype Board struct{}\n\nfunc Blink(l Lamp) { l.On() }\n",
        "enabled.go": "//go:build !omitlamp\n\npackage app\n\nfunc (Board) On() {}\n",
        "disabled.go": "//go:build omitlamp\n\npackage app\n\nfunc (Board) On() {}\n",
        "disabled_main.go": "//go:build omitlamp\n\npackage app\n\nfunc Disabled(l Lamp) { l.On() }\n",
    }
    assert _edges(tmp_path, files, with_file=True) == {
        "call.go/Blink > enabled.go/Board.On": ONE,
        "disabled_main.go/Disabled > disabled.go/Board.On": ONE,
    }


def test_shared_interface_calls_can_reach_an_rp2040_implementation(tmp_path):
    files = {
        "lamp.go": "package app\n\ntype Lamp interface{ On() }\n\nfunc Blink(l Lamp) { l.On() }\n",
        "pico.go": "//go:build pico\n\npackage app\n\ntype Pico struct{}\n\nfunc PicoBlink(l Lamp) { l.On() }\n",
        "pico2.go": "//go:build pico2\n\npackage app\n\ntype Pico2 struct{}\n\nfunc (Pico2) On() {}\n",
        "rp.go": "//go:build tinygo && baremetal && arm && rp2040\n\npackage app\n\nfunc (Pico) On() {}\n",
    }
    assert _edges(tmp_path, files) == {"Blink > Pico.On": MANY, "Blink > Pico2.On": MANY, "PicoBlink > Pico.On": ONE}


def test_programs_that_never_meet(tmp_path):
    day = "package lru\n\ntype Value interface{ Len() int }\n\nfunc Size(v Value) int { return v.Len() }\n"
    text = "package main\n\nimport \"example.com/app/%s/lru\"\n\ntype Text string\n\nfunc (t Text) Len() int { return len(t) }\n"
    files = {
        "day1/lru/lru.go": day,
        "day1/main.go": text % "day1" + "\nfunc main() { lru.Size(Text(\"\")) }\n",
        "day2/lru/lru.go": day,
        "day2/main.go": text % "day2" + "\nfunc main() { lru.Size(Text(\"\")) }\n",
    }
    edges = _edges(tmp_path, files, with_directory=True)
    assert {edge: how for edge, how in edges.items() if "Len" in edge} == {
        "day1/lru/Size > day1/Text.Len": ONE,
        "day2/lru/Size > day2/Text.Len": ONE,
    }


def test_implementations_that_only_a_third_package_brings_together(tmp_path):
    files = {
        "store/store.go": "package store\n\ntype Store interface{ Get() int }\n\nfunc Read(s Store) { s.Get() }\n",
        "db/db.go": "package db\n\ntype DB struct{}\n\nfunc (DB) Get() int { return 1 }\n",
        "mem/mem.go": "package mem\n\ntype Mem struct{}\n\nfunc (Mem) Get() int { return 1 }\n",
        "other/other.go": "package other\n\ntype Counter struct{}\n\nfunc (Counter) Get() int { return 1 }\n",
        "main.go": 'package main\n\nimport (\n\t"example.com/app/store"\n\t_ "example.com/app/db"\n)\n\n'
        "func main() { store.Read(nil) }\n",
        "store/store_test.go": 'package store_test\n\nimport (\n\t"example.com/app/mem"\n\t"example.com/app/store"\n)\n\n'
        "func check() { store.Read(mem.Mem{}) }\n",
    }
    edges = _edges(tmp_path, files)
    # the program runs the first, only a test the second
    assert {edge: how for edge, how in edges.items() if "Get" in edge} == {"Read > DB.Get": ONE, "Read > Mem.Get": MANY}
    # a library whose programs are elsewhere: whatever implements it may run
    del files["main.go"], files["store/store_test.go"]
    edges = _edges(tmp_path / "library", files)
    assert set(edges) == {"Read > DB.Get", "Read > Mem.Get", "Read > Counter.Get"}


def _service(extra):
    """A server that calls the interface `Service`, its implementation, and a fake that several tests share."""
    method = "package %s\n\ntype Service struct{}\n\nfunc (*Service) Status() int { return 1 }\n"
    main = 'package main\n\nimport (\n\t"example.com/app/%s"\n\t"example.com/app/server"\n)\n\n'
    serve = "func main() { server.Serve(&%s.Service{}) }\n"
    return {
        "api/api.go": "package api\n\ntype Service interface{ Status() int }\n",
        "server/server.go": 'package server\n\nimport "example.com/app/api"\n\nfunc Serve(s api.Service) { s.Status() }\n',
        "core/core.go": method % "core",
        "servertest/fake.go": method % "servertest",
        "server/server_test.go": 'package server_test\n\nimport (\n\t"example.com/app/server"\n'
        '\t"example.com/app/servertest"\n)\n\nfunc check() { server.Serve(&servertest.Service{}) }\n',
        **{path: (main + serve) % (name, name) for path, name in extra.items()},
    }


@pytest.mark.parametrize(
    "programs, core",
    [
        ({"cmd/server/main.go": "core"}, ONE),
        ({"cmd/server/main.go": "core", "cmd/other/main.go": "servertest"}, MANY),
        ({"cmd/server/main.go": "core", "examples/basic/main.go": "servertest"}, ONE),
        ({"examples/basic/main.go": "core"}, MANY),  # one way to use a library
        ({}, MANY),  # a library: its tests do not tell what the programs elsewhere run
    ],
)
def test_a_fake_that_tests_share_is_not_what_the_program_runs(tmp_path, programs, core):
    edges = _edges(tmp_path, _service(programs), with_directory=True)
    assert {edge: how for edge, how in edges.items() if "Status" in edge} == {
        "server/Serve > core/Service.Status": core,
        "server/Serve > servertest/Service.Status": MANY,
    }


@pytest.mark.parametrize(
    "interface, method",
    [
        ("Done() <-chan int", "Done() chan int"),
        ("Sum() [32]byte", "Sum() [16]byte"),
        ("Info() (os.FileInfo, error)", "Info() (os.FileMode, error)"),
    ],
)
def test_types_that_are_nearly_the_same(tmp_path, interface, method):
    name = interface.partition("(")[0]
    source = """package app

import (
	"io/fs"
	"os"
)

type Wanted interface { %s }

type a struct{}

func (a) %s { panic(0) }

type b struct{}

func (b) %s { panic(0) }

func Run(w Wanted) { w.%s() }
"""
    same = interface.replace("os.FileInfo", "fs.FileInfo").replace("[32]", "[0x20]")
    assert _edges(tmp_path, {"a.go": source % (interface, same, method, name)}) == {f"Run > a.{name}": ONE}


def test_a_method_promoted_from_an_embedded_interface_has_to_fit(tmp_path):
    source = """package app

type Store interface {
	Get() int
	Put(int)
}

type Weird interface{ Put(string) }

type Fine interface{ Put(int) }

type a struct{ Weird }

func (a) Get() int { return 1 }

type b struct{ Fine }

func (b) Get() int { return 1 }

func Run(s Store) { s.Get() }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > b.Get": ONE}


def test_a_method_of_another_platform_implements_nothing(tmp_path):
    files = {
        "a.go": "package app\n\ntype Dialer interface{ Dial() }\n\ntype tcp struct{}\n\nfunc Run(d Dialer) { d.Dial() }\n",
        "d_darwin.go": "package app\n\nfunc (tcp) Dial() {}\n",
    }
    assert _edges(tmp_path, files) == {}


def test_a_type_parameter_stands_for_any_type_that_fits(tmp_path):
    source = """package app

type Store[T any] interface{ Get() T }

type users struct{}

func (users) Get() string { return "" }

type list[T any] struct{ items []T }

func (l list[T]) Get() T { return l.items[0] }

type number[T ~int | ~float64] struct{ value T }

func (n number[T]) Get() T { return n.value }

func Any[T any](s Store[T]) { s.Get() }

func Text(s Store[string]) { s.Get() }

type Ordered[T any] interface{ Less(T) bool }

type num int

func (n num) Less(other num) bool { return n < other }

func Max[T Ordered[T]](a, b T) bool { return a.Less(b) }
"""
    assert _edges(tmp_path, {"a.go": source}) == {
        "Any > users.Get": MANY,
        "Any > list.Get": MANY,
        "Any > number.Get": MANY,
        "Text > users.Get": MANY,
        "Text > list.Get": MANY,
        "Max > num.Less": ONE,
    }


@pytest.mark.parametrize("alias", ["func(A, A, A) A", "struct{ a, b, c A }", "map[A]A"])
def test_an_alias_of_itself_ends(tmp_path, alias):
    source = f"""package app

type A = {alias}

type Store interface{{ Get(A) }}

type db struct{{}}

func (db) Get(A) {{}}

func Run(s Store) {{ s.Get(nil) }}
"""
    assert _edges(tmp_path, {"a.go": source}).get("Run > db.Get") != ONE  # no compiler takes it


def test_a_method_of_a_type_of_the_standard_library_hides_a_deeper_one(tmp_path):
    source = """package app

import "os"

type deep struct{}

func (deep) IsDir() bool { return true }
func (deep) Close()      {}

type inner struct{ deep }

type mode struct {
	os.FileMode
	inner
}

func Run(m mode) {
	m.IsDir()
	m.Close()
}
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > deep.Close": (3, None)}


def test_a_known_type_does_not_replace_a_possible_one(tmp_path):
    source = """package %s

import "example.com/other/sqlx"

type Conn interface {
	Query()
	Shut()
}

type DB struct{ *sqlx.DB }

func (DB) Query() {}

func Run(c Conn) { c.Query() }
"""
    fake = "package fake\n\ntype fake struct{}\n\nfunc (fake) Query() {}\nfunc (fake) Shut()  {}\n"
    files = {"db/db.go": source % "db", "fake/fake.go": fake}
    assert _edges(tmp_path, files) == {"Run > DB.Query": MANY, "Run > fake.Query": MANY}


def test_a_generator_beside_a_library_is_a_program_of_its_own(tmp_path):
    get = "package %s\n\ntype %s struct{}\n\nfunc (%s) Get() {}\n"
    files = {
        "store/store.go": "package store\n\ntype Store interface{ Get() }\n",
        "store/gen.go": '//go:build ignore\n\npackage main\n\nimport _ "example.com/app/gen"\n\nfunc main() {}\n',
        "store/store_test.go": 'package store\n\nimport _ "example.com/app/mem"\n\nfunc check(s Store) { s.Get() }\n',
        "gen/gen.go": get % ("gen", "Gen", "Gen"),
        "mem/mem.go": get % ("mem", "Mem", "Mem"),
    }
    assert _edges(tmp_path, files) == {"check > Mem.Get": ONE}


@pytest.mark.parametrize("constraint", ["error", "Number", "interface{ Number }", "interface{ String() string }"])
def test_a_type_argument_that_the_constraint_forbids(tmp_path, constraint):
    source = f"""package app

type Number interface{{ ~int | ~float64 }}

type Store[T any] interface{{ Get() T }}

type box[T {constraint}] struct{{ value T }}

func (b box[T]) Get() T {{ return b.value }}

func Run(s Store[string]) {{ s.Get() }}
"""
    assert _edges(tmp_path, {"a.go": source}) == {}


def test_a_library_does_not_tell_what_its_users_pass(tmp_path):
    files = {
        "log/log.go": "package log\n\ntype Logger interface{ Log(string) }\n\ntype Nop struct{}\n\nfunc (Nop) Log(string) {}\n",
        "client/client.go": 'package client\n\nimport "example.com/app/log"\n\nvar logger log.Logger = log.Nop{}\n\n'
        'func Do() { logger.Log("") }\n',
        "zap/zap.go": "package zap\n\ntype Adapter struct{}\n\nfunc (Adapter) Log(string) {}\n",
        # a module of its own that knows the interface, and one that has nothing to do with it
        "contrib/go.mod": "module example.com/contrib\n",
        "contrib/slog.go": 'package contrib\n\nimport "example.com/app/log"\n\nvar _ log.Logger = Slog{}\n\ntype Slog struct{}\n\n'
        "func (Slog) Log(string) {}\n",
        "other/go.mod": "module example.com/other\n",
        "other/other.go": "package other\n\ntype Ship struct{}\n\nfunc (Ship) Log(string) {}\n",
    }
    assert _edges(tmp_path, files) == {f"Do > {name}.Log": MANY for name in ("Nop", "Adapter", "Slog")}


def test_a_program_that_has_none_of_the_types(tmp_path):
    files = {
        "mail/mail.go": "package mail\n\ntype Mailer interface{ Send() }\n\nfunc Run(m Mailer) { m.Send() }\n",
        "mocks/mocks.go": "package mocks\n\ntype Mailer struct{}\n\nfunc (Mailer) Send() {}\n",
        "main.go": 'package main\n\nimport (\n\t"example.com/app/mail"\n\t"example.com/smtp"\n)\n\nfunc main() { mail.Run(smtp.New()) }\n',
    }
    assert _edges(tmp_path, files)["Run > Mailer.Send"] == MANY


NUMBER = "type Number interface{ ~int | small }\n\ntype small interface{ ~int8 | ~uint8 }\n\n"
LESS = "type Less[X any] interface{ Less(X) bool }\n\n"


@pytest.mark.parametrize(
    "parameter, constraint, declarations, tier",
    [
        ("[]int", "~int", "", None),
        ("int", "~int", "", ONE),
        ("D", "~int", "type D int", ONE),
        ("D", "int", "type D int", None),
        ("D", "Number", NUMBER + "type D uint8", ONE),
        ("D", "Number", NUMBER + "type D uint16", None),
        ("[]string", "~[]string | ~[]int", "", ONE),
        ("map[string]int", "~[]string | ~[]int", "", None),
        ("L[int]", "~[]int", "type L[X any] []X", ONE),
        ("L[string]", "~[]int", "type L[X any] []X", None),
        ("D", "cmp.Ordered", "type D string", ONE),
        ("[]int", "cmp.Ordered", "", None),
        ("[]int", "comparable", "", None),
        ("D", "comparable", "type D struct{ names [2]string }", ONE),
        ("D", "comparable", "type D struct{ names []string }", None),
        ("D", "comparable", "type D struct{ around context.Context }", ONE),
        ("uuid.UUID", "comparable", "", MANY),  # not known: it may be a slice
        ("D", "sorted", "type D string\n\ntype sorted interface {\n\t~string\n\tconstraints.Ordered\n}", ONE),
        ("[]int", "constraints.Integer", "", MANY),
        ("D", "Less[V]", LESS + "type D struct{}\n\nfunc (D) Less(D) bool { return false }", ONE),
        ("D", "Less[V]", LESS + "type D struct{}\n\nfunc (D) Less(int) bool { return false }", None),
        ("D", "Less[V]", LESS + "type D struct{}\n\nfunc (*D) Less(D) bool { return false }", None),
        ("D", "Less[D]", LESS + "type base struct{}\n\nfunc (base) Less(D) bool { return false }\n\ntype D struct{ base }", ONE),
    ],
)
def test_a_type_argument_has_to_be_one_the_constraint_allows(tmp_path, parameter, constraint, declarations, tier):
    source = (
        'package app\n\nimport (\n\t"cmp"\n\t"context"\n\t"github.com/google/uuid"\n\t"golang.org/x/exp/constraints"\n)\n\n'
        f"type Store interface{{ Put({parameter}) }}\n\nfunc Run(s Store, value {parameter}) {{ s.Put(value) }}\n\n"
        f"type T[V {constraint}] struct{{}}\n\nfunc (T[V]) Put(V) {{}}\n\n{declarations}\n"
    )
    assert _edges(tmp_path, {"a.go": source}).get("Run > T.Put") == tier


@pytest.mark.parametrize("declared, tier", [("struct{}", None), ("int", ONE), ("string", None)])
def test_a_constraint_that_lists_types_and_a_method(tmp_path, declared, tier):
    source = (
        "package app\n\ntype Mode interface {\n\t~int\n\tName() string\n}\n\nfunc Show[M Mode](m M) { m.Name() }\n\n"
        f'type T {declared}\n\nfunc (T) Name() string {{ return "" }}\n'
    )
    assert _edges(tmp_path, {"a.go": source}).get("Show > T.Name") == tier


@pytest.mark.parametrize(
    "wanted, has, tier",
    [
        ("[N]int", "[2]int", ONE),
        ("[N]int", "[4]int", None),
        ("[4]int", "[N * 2]int", ONE),
        ("[Four]int", "[4]int", ONE),
        ("[lib.Size]int", "[8]int", ONE),
        ("[lib.Size]int", "[7]int", None),
        ("[sha256.Size]byte", "[32]byte", ONE),
        ("[other.Size]byte", "[other.Size]byte", ONE),
        ("[other.Size]byte", "[32]byte", MANY),
        ("[len(name)]int", "[3]int", MANY),
        ("<-chan int", "chan<- int", None),
        ("<-chan int", "<-chan int", ONE),
    ],
)
@pytest.mark.parametrize("is_generic", [False, True])
def test_lengths_of_arrays_and_directions_of_channels(tmp_path, wanted, has, tier, is_generic):
    imports = 'import (\n\t"crypto/sha256"\n\t"example.com/app/lib"\n\t"example.com/other"\n)\n\n'
    store = "Store[V any] interface{ Put(V) }" if is_generic else f"Store interface{{ Put({wanted}) }}"
    files = {
        "lib/lib.go": "package lib\n\nconst Size = 1 << 3\n",
        "a.go": (
            f'package app\n\n{imports}const (\n\tN = 2\n\tname = "abc"\n)\n\nconst (\n\t_ = iota * 2\n\t_\n\tFour\n)\n\n'
            f"type {store}\n\nfunc Run(s Store{f'[{wanted}]' if is_generic else ''}, value {wanted}) {{ s.Put(value) }}\n"
        ),
        "b.go": f"package app\n\n{imports}type T struct{{}}\n\nfunc (T) Put(value {has}) {{}}\n",
    }
    assert _edges(tmp_path, files).get("Run > T.Put") == tier


@pytest.mark.parametrize("type_", ["struct{ size int }", "interface{ size() int }"])
def test_names_that_are_not_exported_differ_between_packages(tmp_path, type_):
    files = {
        "lib/lib.go": (
            f"package lib\n\ntype Store interface{{ Put({type_}) }}\n\nfunc Run(s Store) {{ s.Put(nil) }}\n\n"
            f"type own struct{{}}\n\nfunc (own) Put({type_}) {{}}\n"
        ),
        "a.go": (
            'package app\n\nimport "example.com/app/lib"\n\ntype T struct{}\n\n'
            f"func (T) Put({type_}) {{}}\n\nvar _ = lib.Run\n"
        ),
    }
    assert _edges(tmp_path, files) == {"Run > own.Put": ONE}


def test_the_tags_of_a_struct_type_are_a_part_of_it(tmp_path):
    source = """package app

type Store interface{ Put(row struct{ Name string `json:"name"` }) }

type same struct{}

func (same) Put(row struct{ Name string "json:\\"name\\"" }) {}

type other struct{}

func (other) Put(row struct{ Name string `json:"other"` }) {}

type none struct{}

func (none) Put(row struct{ Name string }) {}

func Run(s Store) { s.Put(struct{ Name string `json:"name"` }{}) }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > same.Put": ONE}


def test_a_type_argument_that_is_not_indexed(tmp_path):
    source = """package app

import "gopkg.in/yaml.v3"

type Pair[K comparable, V any] interface {
	Key() K
	Value() V
	Next() Pair[K, V]
}

type pair[K comparable, V any] struct{ value V }

func (p *pair[K, V]) Key() K           { var key K; return key }
func (p *pair[K, V]) Value() V         { return p.value }
func (p *pair[K, V]) Next() Pair[K, V] { return p }

type other[K comparable, V any] struct{ pair[K, V] }

func (other[K, V]) Value() string { return "" }

func Run(p Pair[string, *yaml.Node]) { p.Next() }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > pair.Next": ONE}


def test_a_signature_that_cannot_be_told(tmp_path):
    source = """package app

import "example.com/uuid"

type User struct{}

type Finder interface{ Find(id uuid.UUID) User }

type Memory struct{}

func (Memory) Find(id uuid.UUID) User { return User{} }

type Base[T, K any] struct{}

func (Base[T, K]) Find(id K) T { var t T; return t }

type Generic struct{ Base[User, uuid.UUID] }

func Run(f Finder) { f.Find(uuid.New()) }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > Memory.Find": MANY, "Run > Base.Find": MANY}


def test_a_package_named_like_a_version(tmp_path):
    files = {
        "store/store.go": 'package store\n\nimport corev1 "k8s.io/api/core/v1"\n\ntype Pods interface{ Save(*corev1.Pod) }\n\n'
        "func Run(p Pods) { p.Save(nil) }\n",
        "store/pods.go": 'package store\n\nimport "k8s.io/api/core/v1"\n\ntype pods struct{}\n\nfunc (pods) Save(*v1.Pod) {}\n',
        "store/other.go": 'package store\n\nimport "k8s.io/api/apps/v1"\n\ntype other struct{}\n\nfunc (other) Save(*v1.Pod) {}\n',
    }
    assert _edges(tmp_path, files) == {"Run > pods.Save": ONE}


def test_names_that_are_not_exported_belong_to_their_package(tmp_path):
    files = {
        "emb/emb.go": "package emb\n\ntype Span interface{ span() }\n",
        "a.go": """package app

import "example.com/app/emb"

type Span interface {
	emb.Span
	End()
}

type real struct {
	emb.Span
	span int // not that of emb
}

func (real) End() {}

type fake struct{}

func (fake) End()  {}
func (fake) span() {} // neither

func finish(s Span) { s.End() }
""",
    }
    assert _edges(tmp_path, files) == {"finish > real.End": ONE}


def test_a_constraint_with_methods(tmp_path):
    source = """package app

type Entity interface{ ID() string }

type Handler[E Entity] interface{ Handle(E) }

type User struct{}

func (User) ID() string { return "" }

type Request struct{}

type users struct{}

func (users) Handle(User) {}

type requests struct{} // Request is no Entity

func (requests) Handle(Request) {}

func Run[E Entity](h Handler[E], e E) { h.Handle(e) }

type Validator interface{ Validate() }

type form struct{}

func (*form) Validate() {}

func Check[T any, P interface { *T; Validator }]() { var v T; P(&v).Validate() }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > users.Handle": ONE, "Check > form.Validate": ONE}


def test_a_generic_method_implements_nothing(tmp_path):
    source = """package app

type Loader interface{ Load(id string) }

type plain struct{}

func (plain) Load(id string) {}

type generic struct{}

func (generic) Load[T any](id T) {}

func Run(l Loader) { l.Load("") }
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > plain.Load": ONE}


def test_a_type_that_embeds_one_of_the_library(tmp_path):
    """What `sync.Mutex` and `bytes.Buffer` have is known, so `other` and `text` have no `Commit`, and `tx` is the only one."""
    source = """package app

import (
	"bytes"
	"sync"
)

type Tx interface { Lock(); Unlock(); Commit() }

type tx struct{ sync.Mutex }

func (*tx) Commit() {}

type other struct{ sync.RWMutex }

func (*other) Lock() {}

type text struct{ bytes.Buffer }

func (*text) Lock() {}

type Locker interface { Lock(); Unlock() }

func Run(t Tx, l Locker) { t.Commit(); t.Lock(); l.Lock() }
"""
    # `Lock` of `Locker` may be that of the mutex in `tx` as well, which has no node
    assert _edges(tmp_path, {"a.go": source}) == {"Run > tx.Commit": ONE, "Run > other.Lock": MANY}


def test_a_generator_does_not_decide_for_a_library(tmp_path):
    """The go command does not link a file with `//go:build ignore`, and a benchmark shows only how the library is used."""
    store = "package %s\n\ntype Store struct{}\n\nfunc (Store) Get() {}\n"
    main = 'package main\n\nimport (\n\t"example.com/app/mem"\n\t"example.com/app/store"\n)\n\nfunc main() { store.Load(mem.Store{}) }\n'
    files = {
        "store/store.go": "package store\n\ntype Store interface{ Get() }\n\nfunc Load(s Store) { s.Get() }\n",
        "mem/mem.go": store % "mem",
        "redis/redis.go": store % "redis",
    }
    both = {"store/Load > mem/Store.Get": MANY, "store/Load > redis/Store.Get": MANY}
    for path, text in {"store/gen.go": "//go:build ignore\n\n" + main, "benchmarks/main.go": main}.items():
        root = tmp_path / path.replace("/", "_")
        edges = _edges(root, {**files, path: text}, with_directory=True)
        assert {edge: how for edge, how in edges.items() if "Get" in edge} == both
    edges = _edges(tmp_path / "cmd", {**files, "cmd/app/main.go": main}, with_directory=True)
    assert {edge: how for edge, how in edges.items() if "Get" in edge} == {"store/Load > mem/Store.Get": ONE}


def test_many_implementations_take_no_time(tmp_path):
    """Each of 600 calls of a library may meet each of 600 types, and each of 600 wrappers may implement each interface."""
    types = "".join(f"type T{i} struct{{}}\n\nfunc (T{i}) Do() {{}}\n\n" for i in range(600))
    wrappers = "".join(f"type I{i} interface{{ M{i}(); Do() }}\n\ntype W{i} struct{{ I{i} }}\n\n" for i in range(600))
    calls = "".join(f"func f{i}(d Doer) {{ d.Do() }}\n\n" for i in range(600))
    (tmp_path / "a.go").write_text(f"package app\n\ntype Doer interface{{ Do() }}\n\n{types}{wrappers}{calls}", encoding="utf-8")
    data = [{**TreeSitterParser("go").parse(tmp_path / "a.go", False, index_source=False), "repo_path": str(tmp_path)}]
    began = time.process_time()
    assert not [edge for group in build_function_call_groups(data, {}, None) for edge in group]  # too many to tell anything
    links = build_go_implements_links(data)
    assert len([link for link in links if link["parent_name"] == "Doer"]) == 1200
    assert time.process_time() - began < 20  # some two seconds; it was minutes


@pytest.mark.parametrize(
    "constants, how",
    [
        ("const N = 'd' - 'a'", ONE),
        ("const N = '\\n' - '\\x07'", ONE),
        ("const (\n\t_ = iota\n\tA\n\tN = A + iota\n)", ONE),
        # where a package declares these names itself, no constant is calculated
        ("const iota = 3\n\nconst N = iota", MANY),
        ("type int int8\n\nconst N = 2 + 1", MANY),
    ],
)
def test_a_length_that_is_calculated(tmp_path, constants, how):
    source = (
        f"package app\n\n{constants}\n\ntype Sum interface{{ Add(block [3]byte) }}\n\n"
        "type hash struct{}\n\nfunc (hash) Add(block [N]byte) {}\n\nfunc Run(s Sum) { s.Add([3]byte{}) }\n"
    )
    assert _edges(tmp_path, {"a.go": source}) == {"Run > hash.Add": how}


def test_a_constant_of_a_function_hides_the_one_of_the_package(tmp_path):
    source = """package app

const N = 1

type Sum interface{ Add(block [2]byte) }

type hash struct{}

func (hash) Add(block [2]byte) {}

type box[T any] struct{ value T }

func (b box[T]) Get() T { return b.value }

type other struct{}

func (other) Add(block [1]byte) {}

func Run() {
	const N = 2
	var b box[interface{ Add(block [N]byte) }]
	b.Get().Add([2]byte{})
}
"""
    assert _edges(tmp_path, {"a.go": source}) == {"Run > box.Get": (3, None), "Run > hash.Add": ONE}


def test_a_method_without_capital_is_of_its_package(tmp_path):
    """A type of another package can have one of the same name, but does not implement the interface with it."""
    files = {
        "node/node.go": "package node\n\ntype Node interface {\n\tPos() int\n\tseal()\n}\n\ntype Leaf struct{}\n\n"
        "func (Leaf) Pos() int { return 0 }\n\nfunc (Leaf) seal() {}\n\nfunc At(n Node) int { return n.Pos() }\n",
        "fake/fake.go": 'package fake\n\nimport "example.com/app/node"\n\ntype Fake struct{}\n\n'
        "func (Fake) Pos() int { return 1 }\n\nfunc (Fake) seal() {}\n\nvar _ = node.Leaf{}\n",
        "wrap/wrap.go": 'package wrap\n\nimport "example.com/app/node"\n\ntype Wrap struct{ node.Leaf }\n\n'
        "func (Wrap) Pos() int { return 2 }\n",
    }
    # `Wrap` gets `seal` with the embedded `Leaf`
    assert _edges(tmp_path, files, with_directory=True) == {"node/At > node/Leaf.Pos": MANY, "node/At > wrap/Wrap.Pos": MANY}


@pytest.mark.parametrize("embedded, is_met", [("base", False), ("*base", True)])
def test_a_promoted_method_of_a_pointer_for_a_type_argument(tmp_path, embedded, is_met):
    """`Do[item]` needs the methods of `item`, not of `*item`: a method of `*base` is among them only through a pointer."""
    source = f"""package app

type Saver interface{{ Save() }}

type base struct{{}}

func (b *base) Save() {{}}

type item struct{{ {embedded} }}

type Box[T Saver] struct{{ value T }}

type Keeper interface{{ Keep(Box[item]) }}

type keeper struct{{}}

func (keeper) Keep(Box[item]) {{}}

func Do[T interface{{ item; Saver }}](t T) {{ t.Save() }}
"""
    edges = {edge for edge in _edges(tmp_path, {"a.go": source}) if edge.startswith("Do")}
    assert edges == ({"Do > base.Save"} if is_met else set())


@pytest.mark.parametrize(
    "aliases, response, are_known",
    [
        ("type Response[T any] = api.Result[T]", "Response[api.User]", True),
        ("type Response = api.Result[api.User]", "Response", True),
        ("type Turned[A, B any] = api.Pair[B, A]", "Turned[api.User, int]", True),
        ("type One[T any] = api.Result[T]\n\ntype Two[T any] = One[T]", "Two[api.User]", True),
        ("type Response[T any] = api.Result[T]", "Response[string]", False),
    ],
)
def test_a_signature_with_an_alias_of_a_generic_type(tmp_path, aliases, response, are_known):
    """What `types.Implements` says. `Audit` returns something else, and `Cache` has the method of `Store`."""
    wanted = "Pair[int, User]" if "Turned" in aliases else "Result[User]"
    files = {
        "api/api.go": "package api\n\ntype User struct{ Name string }\n\ntype Result[T any] struct{ Value T }\n\n"
        f"type Pair[A, B any] struct{{ A A; B B }}\n\ntype Users interface{{ Get(id int) {wanted} }}\n\nfunc Load(u Users) {{ u.Get(1) }}\n",
        "impl/impl.go": f'package impl\n\nimport "example.com/app/api"\n\n{aliases}\n\ntype Store struct{{}}\n\n'
        f"func (*Store) Get(id int) (r {response}) {{ return }}\n\ntype Cache struct{{ *Store }}\n\n"
        "type Audit struct{}\n\nfunc (*Audit) Get(id int) (r api.Result[bool]) { return }\n",
    }
    assert _edges(tmp_path, files) == ({"Load > Store.Get": ONE} if are_known else {})


def test_interfaces_that_are_in_their_own_methods(tmp_path):
    """From the tests of the Go compiler. An index of such a repository did not come to its end."""
    names = "ABCDE"
    source = "package app\n\n" + "".join(
        f"type {one} interface {{ {one.lower()}() interface {{ {'; '.join(names)} }} }}\n\n" for one in names
    )
    source += "type Store interface{ Get() interface{ Close() } }\n\ntype db struct{}\n\nfunc (db) Get() (r interface{ Close() }) { return }\n\n"
    source += "type box struct{}\n\nfunc (box) a() (r interface { " + "; ".join(names) + " }) { return }\n\n"
    source += "func Run(s Store, a A) { s.Get(); a.a() }\n"
    began = time.process_time()
    edges = _edges(tmp_path, {"a.go": source})
    assert time.process_time() - began < 10
    assert edges["Run > db.Get"] == ONE and edges.get("Run > box.a", MANY) == MANY


@pytest.mark.parametrize("system, name", [("linux", "a"), ("linux", "z"), ("windows", "a"), ("windows", "z")])
def test_a_type_argument_that_is_declared_for_each_platform(tmp_path, system, name):
    """Only the `item` of the caller's platform has what the constraint asks for."""
    other = {"linux": "windows", "windows": "linux"}[system]
    files = {
        f"{name}_{system}.go": "package app\n\ntype item int\n",
        f"m_{other}.go": "package app\n\ntype item struct{ s []int }\n",
        "box.go": "package app\n\ntype Box[T ~int] struct{ value T }\n\ntype Keeper[T ~int] interface{ Keep(T) }\n\n"
        "type keeper[T ~int] struct{}\n\nfunc (keeper[T]) Keep(T) {}\n",
        f"use_{system}.go": "package app\n\nfunc Run(k Keeper[item]) { k.Keep(1) }\n",
    }
    assert _edges(tmp_path, files) == {"Run > keeper.Keep": ONE}
