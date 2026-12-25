"""CALLS edges of Go follow the types of the program: every expected edge is what `go/types` tells."""

import json

import pytest

from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

GO_MOD = {"go.mod": "module example.com/app\n\ngo 1.26\n"}


def _calls(root, files, diagnostics=None):
    """{"caller > Receiver.name"}, with the directory of the target in front when it is not the root."""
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
        directory = rel.rpartition("/")[0]
        for fn in parsed["functions"]:
            receiver = (fn.get("receiver_type") or "").lstrip("*").partition("[")[0]
            name = f"{receiver}.{fn['name']}" if receiver else fn["name"]
            names[(parsed["path"], fn["line_number"], fn["name"])] = f"{directory}/{name}" if directory else name
    found = set()
    for group in build_function_call_groups(data, {}, None, diagnostics=diagnostics):
        for edge in group:
            if edge["type"] == "parameter":
                found.add(f"{edge['caller_name']} > parameter {edge['called_name']}")
                continue
            target = names[(edge["called_file_path"], edge["called_line_number"], edge["called_name"])]
            found.add(f"{edge.get('caller_name', '-')} > {target}")
    return found


TYPES = """package app

type Store struct{ *Cache }

type Cache struct{ next *Cache }

type Other struct{}

func NewStore() (*Store, error) { return nil, nil }

func (s *Store) Save() *Cache { return nil }

func (c *Cache) Save() *Store { return nil }

func (c *Cache) Load() Other { return Other{} }

func (o Other) Load() {}

func (o Other) Close() error { return nil }
"""


@pytest.mark.parametrize(
    "body, expected",
    [
        ("s, _ := NewStore()\n\ts.Save()", {"NewStore", "Store.Save"}),
        ("var s Store\n\ts.Load()", {"Cache.Load"}),
        ("var s Store\n\ts.Cache.Save().Save().Load().Load()", {"Cache.Save", "Store.Save", "Cache.Load", "Other.Load"}),
        ("c := &Cache{}\n\tc.next.next.Load()", {"Cache.Load"}),
        ("c := new(Cache)\n\tc.Load()", {"Cache.Load"}),
        ("list := []*Store{{}}\n\tfor _, s := range list {\n\t\ts.Save()\n\t}", {"Store.Save"}),
        ("m := map[string][]Other{}\n\tm[\"a\"][0].Close()", {"Other.Close"}),
        ("m := map[Other]*Cache{}\n\tfor o, c := range m {\n\t\to.Close()\n\t\tc.Load()\n\t}", {"Other.Close", "Cache.Load"}),
        ("ch := make(chan *Store)\n\t(<-ch).Save()", {"Store.Save"}),
        ("var v any\n\tv.(*Store).Save()", {"Store.Save"}),
        ("var v any\n\tif c, ok := v.(*Cache); ok {\n\t\tc.Save()\n\t}", {"Cache.Save"}),
        (
            "var v any\n\tswitch t := v.(type) {\n\tcase *Store:\n\t\tt.Save()\n\tcase Other:\n\t\tt.Load()\n\t}",
            {"Store.Save", "Other.Load"},
        ),
        ("f := (*Store).Save\n\tf(nil).Load()", {"Cache.Load"}),
        ("Other.Close(Other{})", {"Other.Close"}),
        ("func() *Store { return nil }().Save()", {"Store.Save"}),
        ("s := Store{}\n\t{\n\t\ts := Other{}\n\t\ts.Close()\n\t}\n\ts.Save()", {"Other.Close", "Store.Save"}),
        ("var v any\n\tv.Save()", set()),
        ("unknown().Save()", set()),
    ],
)
def test_a_method_belongs_to_the_type_of_its_operand(tmp_path, body, expected):
    files = {"types.go": TYPES, "run.go": f"package app\n\nfunc Run() {{\n\t{body}\n}}\n"}
    assert _calls(tmp_path, files) == {f"Run > {name}" for name in expected}


def test_a_method_of_an_interface_has_no_one_target(tmp_path):
    source = """package app

type Saver interface{ Save() }

type File struct{}

func (f File) Save() {}

func Run(s Saver) { s.Save() }
"""
    diagnostics = []
    assert _calls(tmp_path, {"a.go": source}, diagnostics) == set()
    assert [d["reason"] for d in diagnostics] == ["go_interface_method"]


GENERICS = """package app

type Node[T any] struct {
	value T
	next  *Node[T]
}

func (n *Node[T]) Value() T { return n.value }

func (n *Node[T]) Next() *Node[T] { return n.next }

type User struct{}

func (u User) Name() string { return "" }

type Named interface{ Name() string }

func First[T any](items []T) T { return items[0] }

func Map[T, R any](items []T, convert func(T) R) []R { return nil }

func Wrap[T any](value T) *Node[T] { return nil }

func toUser(n int) User { return User{} }
"""


@pytest.mark.parametrize(
    "body, expected",
    [
        ("Wrap(User{}).Value().Name()", {"Wrap", "Node.Value", "User.Name"}),
        ("Wrap[User](User{}).Next().Next().Value().Name()", {"Wrap", "Node.Next", "Node.Value", "User.Name"}),
        ("First([]User{}).Name()", {"First", "User.Name"}),
        ("First(Map([]int{1}, toUser)).Name()", {"First", "Map", "User.Name"}),
        ("First(Map([]int{1}, func(n int) User { return User{} })).Name()", {"First", "Map", "User.Name"}),
        ("var n Node[*Node[User]]\n\tn.Value().Value().Name()", {"Node.Value", "User.Name"}),
    ],
)
def test_type_arguments_are_inferred(tmp_path, body, expected):
    files = {"types.go": GENERICS, "run.go": f"package app\n\nfunc Run() {{\n\t{body}\n}}\n"}
    assert _calls(tmp_path, files) == {f"Run > {name}" for name in expected}


@pytest.mark.parametrize(
    "imports, body",
    [
        ("slices", "slices.Collect(slices.Values([]User{}))[0].Name()"),
        ("maps", "for _, u := range maps.All(map[int]User{}) {\n\t\tu.Name()\n\t}"),
        ("sync/atomic", "var p atomic.Pointer[User]\n\tp.Load().Name()"),
        ("unique", "unique.Make(User{}).Value().Name()"),
        ("weak", "var p weak.Pointer[User]\n\tp.Value().Name()"),
    ],
)
def test_the_standard_library_hands_types_of_the_program_back(tmp_path, imports, body):
    files = {"types.go": GENERICS, "run.go": f'package app\n\nimport "{imports}"\n\nfunc Run() {{\n\t{body}\n}}\n'}
    assert _calls(tmp_path, files) == {"Run > User.Name"}


def test_new_of_a_value_does_not_hide_the_rest_of_the_file(tmp_path):
    source = """package app

type User struct{}

func (u *User) Name() {}

func Run() {
	limit := new(float64(1))
	u := new(User)
	u.Name()
	new(User{}).Name()
	_ = limit
}

func After() { Run() }
"""
    assert _calls(tmp_path, {"a.go": source}) == {"Run > User.Name", "After > Run"}


def test_functions_and_types_of_other_packages(tmp_path):
    files = {
        "store/store.go": "package store\n\ntype DB struct{}\n\nfunc Open() *DB { return nil }\n\nfunc (d *DB) Close() {}\n",
        "other/store.go": "package other\n\ntype DB struct{}\n\nfunc Open() *DB { return nil }\n\nfunc (d *DB) Close() {}\n",
        "run.go": """package app

import (
	"example.com/app/store"
	db "example.com/app/other"
	"os"
)

type Service struct{ store.DB }

func Run(s Service) {
	store.Open().Close()
	s.Close()
	os.Open("x")
}

func Other() { db.Open().Close() }
""",
    }
    assert _calls(tmp_path, files) == {
        "Run > store/Open",
        "Run > store/DB.Close",
        "Other > other/Open",
        "Other > other/DB.Close",
    }


def test_a_function_passed_for_a_parameter(tmp_path):
    source = """package app

type Job struct{}

func (j Job) Work() {}

func each(run func(), skip func()) { run() }

func one() {}

func two() {}

func Run(j Job) {
	each(one, two)
	each(j.Work, nil)
	local := func() {}
	each(local, nil)
}

func alone(never func()) { never() }
"""
    # `two` is passed for a parameter that is not called; nobody calls `alone`
    assert _calls(tmp_path, {"a.go": source}) == {
        "Run > each",
        "each > one",
        "each > Job.Work",
        "each > local",
        "alone > parameter never",
    }


def test_a_namesake_of_a_parameter_in_another_package_gets_no_callback(tmp_path):
    each = "package {0}\n\nfunc each(run func()) {{ run() }}\n\nfunc work() {{}}\n\nfunc Run() {{ each(work) }}\n"
    files = {"a/a.go": each.format("a"), "b/b.go": each.format("b")}
    assert _calls(tmp_path, files) == {
        f"{caller} > {package}/{called}"
        for package in ("a", "b")
        for caller, called in (("Run", "each"), ("each", "work"))
    }


@pytest.mark.parametrize(
    "caller, twin",
    [("run_windows.go", "file_windows.go"), ("run_linux.go", "file_linux.go"), ("run.go", "file_linux.go")],
)
def test_a_method_of_the_platform_of_the_caller(tmp_path, caller, twin):
    source = "package app\n\ntype File struct{}\n\nfunc (f File) Sync() {}\n"
    files = {
        "file_linux.go": source,
        "file_windows.go": source.replace("\ntype", "\n\ntype"),
        caller: "package app\n\nfunc Run(f File) { f.Sync() }\n",
    }
    root = tmp_path.resolve()
    assert _calls(tmp_path, files) == {"Run > File.Sync"}
    data = []
    for rel in files:
        parsed = TreeSitterParser("go").parse(root / rel, False, index_source=False)
        parsed["repo_path"] = str(root)
        data.append(parsed)
    (edge,) = [edge for group in build_function_call_groups(data, {}, None) for edge in group]
    assert edge["called_file_path"] == (root / twin).as_posix()


def test_the_facts_of_a_file_are_plain_json(tmp_path):
    path = tmp_path / "a.go"
    path.write_text(GENERICS, encoding="utf-8")
    assert json.dumps(TreeSitterParser("go").parse(path, False, index_source=False)["go_types"])


def test_every_function_a_variable_may_hold(tmp_path):
    files = {
        "a.go": """package app

import "example.com/app/log"

var hook = func() {}

func Debug() { hook = func() { println() } }

func Quiet() { hook = log.Drop }

func Run() { hook() }

func stop() {}

func Clean(done bool) {
	cleanup := func() {}
	if done {
		cleanup = stop
	}
	defer cleanup()
	count := 1
	next := count
	_ = next
}

func Alias() {
	start := stop
	start()
}
""",
        "log/log.go": "package log\n\nfunc Drop() {}\n",
    }
    edges = _calls(tmp_path, files)
    assert {edge for edge in edges if edge.startswith("Run >")} == {"Run > hook", "Run > log/Drop"}
    assert {edge for edge in edges if edge.startswith("Clean >")} == {"Clean > cleanup", "Clean > stop"}


def test_a_method_beside_a_type_of_its_name(tmp_path):
    path = tmp_path / "a.go"
    path.write_text(
        "package app\n\ntype Store interface{ Get() }\n\ntype Server struct{}\n\n"
        "func (s *Server) Store() Store { return nil }\n\nfunc Run(s *Server) { s.Store() }\n",
        encoding="utf-8",
    )
    parsed = TreeSitterParser("go").parse(path.resolve(), False, index_source=False)
    functions, _, interfaces, *_ = build_function_call_groups([parsed], {}, None)
    assert [(edge["called_name"], edge["called_line_number"]) for edge in functions] == [("Store", 7)]
    assert not interfaces


def test_a_type_parameter_of_a_receiver_has_the_constraint_of_the_type(tmp_path):
    source = """package app

type job struct{}

func (job) Do() {}

type Jobs[K comparable, M ~map[K]job] struct{ jobs M }

func (j *Jobs[A, B]) Run(key A) { j.jobs[key].Do() }
"""
    assert _calls(tmp_path, {"a.go": source}) == {"Run > job.Do"}


def test_type_arguments_beside_the_other_arguments(tmp_path):
    """The grammar reads `New[model.User](db, log)` in another way than `New[User](db)`."""
    files = {
        "model/user.go": "package model\n\ntype User struct{}\n\nfunc (*User) Save() {}\n",
        "a.go": """package app

import "example.com/app/model"

type Repo[T any] struct{}

func New[T any](db, log any) *Repo[T]    { return nil }
func Zero[T any]() T                     { var z T; return z }
func Two[A, B any](x, y int) (a A, b B)  { return }
func (r *Repo[T]) Get(id string) *T      { return nil }

var users = New[model.User](nil, nil)

func variable()  { users.Get("").Save() }
func argument()  { New[model.User](nil, nil).Get("").Save() }
func none()      { Zero[*model.User]().Save() }
func two()       { _, u := Two[int, *model.User](1, 2); u.Save() }
func slice()     { Zero[[]*model.User]()[0].Save() }
""",
    }
    assert {call for call in _calls(tmp_path, files) if "Save" in call} == {
        f"{caller} > model/User.Save" for caller in ("variable", "argument", "none", "two", "slice")
    }


def test_methods_with_type_parameters(tmp_path):
    """Since Go 1.27; the grammar does not know them and lost the rest of the file."""
    source = """package app

type User struct{}

func (*User) Save() {}

type Repo struct{}

func (r *Repo) Load[T any](id string) *T { return new(T) }
func (r *Repo) Map[K comparable, V interface{ Get(K) V }](m map[K]V, f func(V) K) *Repo { return r }

func after(r *Repo) {
	r.Load[User]("1").Save()
	r.Map(nil, nil).Load[User]("2")
}
"""
    assert _calls(tmp_path, {"a.go": source}) == {"after > Repo.Load", "after > User.Save", "after > Repo.Map"}


def test_a_variable_that_holds_a_declared_function(tmp_path):
    source = """package app

type DB struct{}

func (*DB) Ping() {}

func openDB(name string) *DB { return nil }

var open = openDB // tests put another one there

func Connect() { open("x").Ping() }

func Check(d *DB) {
	ping := d.Ping
	ping()
}

func Upload(send func()) {
	if send == nil {
		send = func() { post() }
	}
	send()
}

func post() {}
"""
    assert _calls(tmp_path, {"a.go": source}) == {
        "Connect > openDB", "Connect > DB.Ping", "Check > DB.Ping", "Upload > parameter send", "Upload > send", "send > post",
    }


def test_a_field_named_like_a_method_of_another_package(tmp_path):
    files = {
        "emb/emb.go": "package emb\n\ntype Base struct{}\n\nfunc (Base) close() {}\nfunc (b Base) Stop() { b.close() }\n",
        "a.go": """package app

import "example.com/app/emb"

type inner struct{}

func (inner) close() {}

type outer struct{ emb.Base; middle }
type middle struct{ inner }

func run(o outer) { o.close() } // that of emb is not visible here
""",
    }
    assert _calls(tmp_path, files) == {"run > inner.close", "Stop > emb/Base.close"}

