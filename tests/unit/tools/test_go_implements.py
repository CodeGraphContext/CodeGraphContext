"""IMPLEMENTS leads from a Go struct to the interfaces it implements: what `types.Implements` tells."""

import pytest

from codegraphcontext.tools.indexing.resolution.inheritance import build_go_implements_links
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

GO_MOD = {"go.mod": "module example.com/app\n\ngo 1.26\n"}


def _links(root, files, label=None):
    """{"directory/Struct > directory/Interface"}"""
    parser, data = TreeSitterParser("go"), []
    for rel, text in {**GO_MOD, **files}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix == ".go":
            data.append({**parser.parse(path.resolve(), False, index_source=False), "repo_path": str(root.resolve())})

    def place(path, name):
        return f"{path.removeprefix(root.resolve().as_posix() + '/').rpartition('/')[0]}/{name}"

    return {
        f"{place(link['path'], link['child_name'])} > {place(link['resolved_parent_file_path'], link['parent_name'])}"
        for link in build_go_implements_links(data)
        if label in (None, link["confidence_label"])
    }


STORE = "package store\n\ntype Store interface {\n\tGet(key string) (string, error)\n\tClose()\n}\n"


def test_methods_in_other_files_and_packages(tmp_path):
    files = {
        "store/store.go": STORE,
        "db/db.go": "package db\n\ntype DB struct{}\n\nfunc (*DB) Close() {}\n",
        "db/get.go": 'package db\n\nfunc (d *DB) Get(key string) (string, error) { return "", nil }\n',
        "db/half.go": "package db\n\ntype Half struct{}\n\nfunc (Half) Close() {}\n",
    }
    assert _links(tmp_path, files) == {"db/DB > store/Store"}


def test_the_signature_counts_and_not_only_the_name(tmp_path):
    source = (
        "package store\n\ntype Wrong struct{}\n\n"
        "func (Wrong) Get(key int) (string, error) { return \"\", nil }\nfunc (Wrong) Close() {}\n"
    )
    assert not _links(tmp_path, {"store/store.go": STORE, "store/wrong.go": source})


@pytest.mark.parametrize(
    "wanted, has, fits",
    [
        ('struct{ Name string `json:"name"` }', 'struct{ Name string "json:\\"name\\"" }', True),
        ('struct{ Name string `json:"name"` }', 'struct{ Name string `json:"other"` }', False),
        ('struct{ Name string `json:"name"` }', "struct{ Name string }", False),
        ("struct{ A, B int `x` }", "struct{ A int `x`; B int `x` }", True),
        ("struct{ *Base `x` }", "struct{ *Base }", False),
        ('struct{ A int "x" }', 'struct{ A int "\\x78" }', True),
        ('struct{ A int "x" }', 'struct{ A int "\\170" }', True),
        ("struct{ A int `x\\t` }", 'struct{ A int "x\\t" }', False),
        ('struct{ A int "\u0457" }', 'struct{ A int "\\u0457" }', True),
    ],
)
def test_the_tags_are_a_part_of_a_struct_type(tmp_path, wanted, has, fits):
    source = (
        "package app\n\ntype Base struct{}\n\n"
        f"type Doer interface{{ Do(p {wanted}) }}\n\ntype T struct{{}}\n\nfunc (T) Do(p {has}) {{}}\n"
    )
    assert _links(tmp_path, {"a.go": source}) == ({"/T > /Doer"} if fits else set())


@pytest.mark.parametrize("parameters", ["string, any, chan *rpc.Call", "string, any, chan []int, chan int", "string, chan chan int"])
def test_channels_without_a_name(tmp_path, parameters):
    """The grammar takes `string, chan` for the names of parameters of the type `*rpc.Call`."""
    named = ", ".join(f"p{i} {type_}" for i, type_ in enumerate(parameters.split(", ")))
    source = (
        'package app\n\nimport "net/rpc"\n\n'
        f"type Doer interface{{ Do({named}) *rpc.Call }}\n\ntype T struct{{}}\n\nfunc (T) Do({parameters}) *rpc.Call {{ return nil }}\n"
    )
    assert _links(tmp_path, {"a.go": source}) == {"/T > /Doer"}
    parsed = TreeSitterParser("go").parse(tmp_path / "a.go", False, index_source=False)
    assert parsed["functions"][-1]["args"] == []


def test_a_method_that_is_promoted_in_two_ways(tmp_path):
    source = """package app

type Closer interface{ Close() }

type A struct{}

func (A) Close() {}

type B struct{ A }

type C struct{ *A }

type Both struct {
	B
	C
}

type Deeper struct{ Both }

type Nearer struct {
	A
	B
}

type Own struct {
	B
	C
}

func (Own) Close() {}
"""
    assert _links(tmp_path, {"a.go": source}) == {f"/{type_} > /Closer" for type_ in ("A", "B", "C", "Nearer", "Own")}


def test_a_parameter_that_is_an_array_of_another_length(tmp_path):
    files = {
        "a.go": "package app\n\nconst N = 2\n\ntype Store interface{ Put([N]int) }\n",
        "b.go": "package app\n\ntype T struct{}\n\nfunc (T) Put([4]int) {}\n\ntype U struct{}\n\nfunc (U) Put([2]int) {}\n",
    }
    assert _links(tmp_path, files) == {"/U > /Store"}


def test_embedded_types_and_interfaces(tmp_path):
    source = """package store

type Reader interface{ Read() int }
type Both interface {
	Reader
	Write(int)
}
type Any interface{}

type file struct{}

func (file) Read() int { return 0 }
func (file) Write(int) {}

type cached struct{ *file }
type wrapper struct{ Both }
type outside struct{ elsewhere.Both } // which methods it has is not known

func (outside) Read() int { return 0 }

type number int // no struct, so no node of the graph

func (number) Read() int { return 0 }
"""
    assert _links(tmp_path, {"store/store.go": source}) == {
        f"store/{type_} > store/{interface}" for type_ in ("file", "cached", "wrapper") for interface in ("Reader", "Both")
    } | {"store/outside > store/Reader"}


def test_generic_types(tmp_path):
    source = """package store

type Repo[T any] interface{ Find(id int) T }
type User struct{}
type users struct{}

func (users) Find(id int) User { return User{} }

type memory[T any] struct{ value T }

func (m memory[T]) Find(id int) T { return m.value }

type names struct{}

func (names) Find(name string) User { return User{} }
"""
    assert _links(tmp_path, {"store/store.go": source}) == {"store/users > store/Repo", "store/memory > store/Repo"}


def test_an_interface_that_embeds_one_of_another_library(tmp_path):
    source = """package app

import (
	"net/http"

	"example.com/twirp"
)

type Route interface {
	http.Handler
	Pattern() string
}

type Server interface {
	twirp.Server
	Close()
}

type ping struct{}

func (*ping) ServeHTTP(w http.ResponseWriter, r *http.Request) {}
func (*ping) Pattern() string                                  { return "" }

type half struct{}

func (half) Pattern() string { return "" }

type api struct{}

func (api) Close() {}
"""
    other = "package other\n\ntype file struct{}\n\nfunc (file) Close() {}\n"
    files = {"app/app.go": source, "other/other.go": other}
    # what twirp.Server asks for is not known, so only a type beside the interface is supposed to have it
    assert _links(tmp_path, files) == {"app/ping > app/Route", "app/api > app/Server"}
    assert _links(tmp_path, files, label="AMBIGUOUS") == {"app/api > app/Server"}


def test_only_types_that_a_program_can_bring_together(tmp_path):
    lru = "package lru\n\ntype Value interface{ Len() int }\n"
    main = 'package main\n\nimport _ "example.com/day/lru"\n\ntype Text struct{}\n\nfunc (Text) Len() int { return 0 }\n'
    fake = "package lru\n\ntype fake struct{}\n\nfunc (fake) Len() int { return 1 }\n"
    files = {f"{day}/{rel}": text for day in ("one", "two") for rel, text in {
        "go.mod": "module example.com/day\n", "lru/lru.go": lru, "main.go": main, "lru/lru_test.go": fake,
    }.items()}
    assert _links(tmp_path, files) == {
        f"{day}/{type_} > {day}/lru/Value" for day in ("one", "two") for type_ in ("Text", "lru/fake")
    }
    # what no program of the index links may be what users of the library write
    del files["one/main.go"]
    files["one/text/text.go"] = "package text\n\ntype Text struct{}\n\nfunc (Text) Len() int { return 0 }\n"
    assert _links(tmp_path / "library", files) >= {"one/text/Text > one/lru/Value", "two/Text > two/lru/Value"}


def test_a_type_for_another_platform(tmp_path):
    windows = "package store\n\ntype registry struct{}\n\nfunc (registry) Get(key string) (string, error) { return \"\", nil }\n"
    files = {
        "store/store.go": STORE,
        "store/registry_windows.go": windows + "func (registry) Close() {}\n",
        "store/lock_windows.go": "package store\n\ntype locker interface{ Lock() }\n",
        "store/lock_linux.go": "package store\n\ntype flock struct{}\n\nfunc (flock) Lock() {}\n",
    }
    assert _links(tmp_path, files) == {"store/registry > store/Store"}
