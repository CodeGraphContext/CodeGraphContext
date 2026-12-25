"""String-dispatched Go RPC: call sites reach the registered service method."""

import re

import pytest

from codegraphcontext.tools.indexing.resolution import rpc_bridge
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser

LANGS = {".go": "go", ".ts": "typescript"}

SERVER = {
    "go.mod": "module example.com/app\n",
    "contract/contract.go": (
        "package contract\n\n"
        'type ListRequest struct {\n\tBase string `json:"base"`\n\tLimit int\n}\n\n'
        "type Row struct {\n\tID   uint\n\tName string\n}\n\n"
        "type ListReply struct {\n\tRows map[string][]Row\n}\n"
    ),
    "server/users.go": (
        'package server\n\nimport "example.com/app/contract"\n\n'
        "type ListRequest = contract.ListRequest\n\n"
        "type Users struct{}\n\n"
        "func (u *Users) List(req *ListRequest, reply *contract.ListReply) error { return nil }\n\n"
        "func (u *Users) Count(req *ListRequest, reply *int) (err error) { return nil }\n\n"
        "// Not callable: the reply is not a pointer, there is no error, or it is unexported.\n"
        "func (u *Users) Value(req *ListRequest, reply contract.ListReply) error { return nil }\n"
        "func (u *Users) Silent(req *ListRequest, reply *contract.ListReply) {}\n"
        "func (u *Users) hidden(req *ListRequest, reply *contract.ListReply) error { return nil }\n"
    ),
    "server/main.go": ('package server\n\nimport "net/rpc"\n\nfunc Serve() { rpc.Register(&Users{}) }\n'),
}


def _run(root, files, emit=None):
    base, data, diagnostics = root.resolve(), [], []
    for rel, text in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for rel in sorted(files):
        path = base / rel
        if path.suffix in LANGS:
            parsed = TreeSitterParser(LANGS[path.suffix]).parse(path, False, index_source=False)
            parsed["repo_path"] = str(base)
            data.append(parsed)
    emit_paths = None if emit is None else {str(base / rel) for rel in emit}
    groups = build_function_call_groups(data, {}, None, emit_paths=emit_paths, diagnostics=diagnostics)
    edges = [
        (
            e["caller_name"],
            str(e["called_file_path"]).replace(f"{base.as_posix()}/", ""),
            e["called_name"],
            e["called_context"],
            e["resolution_method"],
        )
        for group in groups
        for e in group
        if str(e.get("resolution_method", "")).startswith("rpc")
    ]
    return sorted(edges), {d["reason"] for d in diagnostics if str(d["reason"]).startswith("rpc")}


def _client(body, declarations="", imports='import (\n\t"example.com/app/contract"\n\t"net/rpc"\n)\n'):
    return {
        **SERVER,
        "client/client.go": (
            f"package client\n\n{imports}\n{declarations}\nfunc Fetch(c *rpc.Client) error {{\n{body}\n}}\n"
        ),
    }


LIST_EDGE = ("Fetch", "server/users.go", "List", "Users", "rpc_wire_match")


@pytest.mark.parametrize(
    "body",
    [
        '\tvar reply contract.ListReply\n\treturn c.Call("Users.List", &contract.ListRequest{Base: "a"}, &reply)',
        '\treply := new(contract.ListReply)\n\treturn c.Call("Users.List", contract.ListRequest{}, reply)',
        "\treq := &contract.ListRequest{}\n\treply := contract.ListReply{}\n"
        '\tc.Go("Users.List", req, &reply, nil)\n\treturn nil',
    ],
)
def test_client_call_reaches_the_registered_method(tmp_path, body):
    edges, diagnostics = _run(tmp_path, _client(body))
    assert edges == [LIST_EDGE]
    assert not diagnostics


def test_a_method_with_a_named_result_is_callable(tmp_path):
    edges, _ = _run(tmp_path, _client('\tvar n int\n\treturn c.Call("Users.Count", &contract.ListRequest{}, &n)'))
    assert edges == [("Fetch", "server/users.go", "Count", "Users", "rpc_wire_match")]


@pytest.mark.parametrize(
    "imported, register, method, is_callable",
    [
        ("net/rpc", "rpc.Register(&Jobs{})", "(j *Jobs) Run(id int, reply *int) error", True),
        ("net/rpc", "rpc.Register(Jobs{})", "(j *Jobs) Run(id int, reply *int) error", False),
        ("net/rpc", "rpc.Register(Jobs{})", "(j Jobs) Run(id int, reply *int) error", True),
        ("net/rpc", "jobs := Jobs{}\n\trpc.Register(jobs)", "(j *Jobs) Run(id int, reply *int) error", False),
        ("net/rpc", 'rpc.RegisterName("Jobs", Jobs{})', "(j *Jobs) Run(id int, reply *int) error", False),
        ("net/rpc", "rpc.Register(Outer{})", "(j *Jobs) Run(id int, reply *int) error", False),
        ("net/rpc", "rpc.Register(&Outer{})", "(j *Jobs) Run(id int, reply *int) error", True),
        ("net/rpc", "rpc.Register(ByPointer{})", "(j *Jobs) Run(id int, reply *int) error", True),
        ("net/rpc", "rpc.Register(&Hidden{})", "(j *Jobs) Run(id int, reply *int) error", False),
        ("net/rpc", "rpc.Register(&Jobs{})", "(j *Jobs) Run(id int, reply *int, meta string) error", False),
        ("net/rpc", "rpc.Register(&Jobs{})", "(j *Jobs) Run(request *request, reply *int) error", False),
        ("net/rpc", "server := rpc.NewServer()\n\tserver.Register(&Jobs{})", "(j *Jobs) Run(id int, reply *int, meta string) error", False),
        ("encoding/gob", "gob.Register(&Jobs{})", "(j *Jobs) Run(id int, reply *int) error", False),
        # a framework with the API of net/rpc may give a method more
        ("example.com/fast/rpc", "rpc.Register(&Jobs{})", "(j *Jobs) Run(id int, reply *int, meta string) error", True),
        ("example.com/fast/rpc", "rpc.Register(Jobs{})", "(j *Jobs) Run(id int, reply *int) error", False),
    ],
)
def test_the_methods_a_registration_offers(tmp_path, imported, register, method, is_callable):
    service = re.search(r"&?(\w+)\{\}", register)[1]
    files = {
        "go.mod": "module example.com/app\n",
        "server/jobs.go": (
            f'package server\n\nimport "{imported}"\n\ntype request struct{{}}\n\ntype Jobs struct{{}}\n\n'
            "type Outer struct{ Jobs }\n\ntype ByPointer struct{ *Jobs }\n\ntype Hidden struct {\n\tJobs\n\tRun int\n}\n\n"
            f"func {method} {{ return nil }}\n\nfunc Serve() {{\n\t{register}\n}}\n"
        ),
        "client/client.go": (
            'package client\n\nimport "net/rpc"\n\n'
            f'func Fetch(c *rpc.Client) error {{ return c.Call("{service}.Run", 1, new(int)) }}\n'
        ),
    }
    assert bool(_run(tmp_path, files)[0]) is is_callable


def test_a_service_made_of_layers_of_embedded_types(tmp_path):
    """Two types that embed the two of the layer below: 2**60 ways to the bottom."""
    layers = "".join(f"type A{i} struct {{\n\t*A{i - 1}\n\t*B{i - 1}\n}}\n\ntype B{i} struct{{ *A{i - 1} }}\n\n" for i in range(1, 60))
    files = {
        "go.mod": "module example.com/app\n",
        "jobs.go": (
            'package jobs\n\nimport "net/rpc"\n\ntype A0 struct{}\n\ntype B0 struct{}\n\n' + layers
            + "func (*A0) Low(id int, reply *int) error { return nil }\n\nfunc (*A58) High(id int, reply *int) error { return nil }\n\n"
            "func Serve() { rpc.Register(&A59{}) }\n\n"
            'func Fetch(c *rpc.Client) {\n\tc.Call("A59.High", 1, new(int))\n\tc.Call("A59.Low", 1, new(int))\n}\n'
        ),
    }
    assert [edge[2] for edge in _run(tmp_path, files)[0]] == ["High"]  # A0 is there twice at one depth


@pytest.mark.parametrize(
    "body, forwards",
    [
        ("c.Call(name, req, new(contract.ListReply))", True),
        ('if name == "" {\n\t\tname = "Users.Count"\n\t}\n\tc.Call(name, req, new(contract.ListReply))', True),
        ('if name := "Users.Other"; name != "" {\n\t\tc.Call(name, 1, new(int))\n\t}', False),
        ("func(name string) { c.Call(name, 1, new(int)) }(other)", False),
        ('name = "Users.Other"\n\tc.Call(name, 1, new(int))', False),
        ("for _, name := range others {\n\t\tc.Call(name, 1, new(int))\n\t}", False),
    ],
)
def test_a_wrapper_that_calls_with_a_variable_named_like_its_parameter(tmp_path, body, forwards):
    wrapper = f"var req = contract.ListRequest{{}}\n\nfunc log(name string, c *rpc.Client) {{\n\t{body}\n}}\n"
    files = _client('\tlog("Users.List", c)\n\treturn nil', wrapper)
    assert bool(_run(tmp_path, files)[0]) is forwards


@pytest.mark.parametrize("method", ["Value", "Silent", "hidden", "Missing"])
def test_methods_outside_the_rpc_shape_are_not_targets(tmp_path, method):
    body = f'\tvar reply contract.ListReply\n\treturn c.Call("Users.{method}", &contract.ListRequest{{}}, &reply)'
    assert _run(tmp_path, _client(body))[0] == []


def test_an_unregistered_type_is_not_a_service(tmp_path):
    files = _client('\tvar reply contract.ListReply\n\treturn c.Call("Users.List", &contract.ListRequest{}, &reply)')
    files["server/main.go"] = "package server\n\nfunc Serve() { _ = &Users{} }\n"
    assert _run(tmp_path, files) == ([], set())


@pytest.mark.parametrize(
    "statement",
    [
        "users := new(Users)\n\trpc.Register(users)",
        "var users Users\n\trpc.Register(&users)",
        "var users = &Users{}\n\trpc.Register(users)",
        "users, err := open()\n\t_ = err\n\trpc.Register(users)",
        "server := rpc.NewServer()\n\tserver.Register(new(Users))",
        "users := Users(struct{}{})\n\trpc.Register(&users)",
    ],
)
def test_a_registered_local_variable_is_a_service(tmp_path, statement):
    files = _client('\tvar reply contract.ListReply\n\treturn c.Call("Users.List", &contract.ListRequest{}, &reply)')
    files["server/main.go"] = (
        'package server\n\nimport "net/rpc"\n\n'
        f"func Serve() {{\n\t{statement}\n}}\n\n"
        "func open() (*Users, map[string]interface{}) { return &Users{}, nil }\n"
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


def test_a_function_converted_to_a_type_with_methods_is_a_service(tmp_path):
    files = {
        "go.mod": "module example.com/app\n",
        "api/api.go": "package api\n\ntype Request struct{ ID int }\n\ntype Reply struct{ Error string }\n\n"
        "type HandlerFunc func(Request) Reply\n\n"
        "func (f HandlerFunc) Handle(req Request, reply *Reply) error {\n\t*reply = f(req)\n\treturn nil\n}\n",
        "probe/probe.go": 'package probe\n\nimport (\n\t"net/rpc"\n\n\t"example.com/app/api"\n)\n\n'
        "func serve(do func(api.Request) api.Reply) {\n\tserver := rpc.NewServer()\n"
        '\tserver.RegisterName("control", api.HandlerFunc(do))\n}\n',
        "app/app.go": 'package app\n\nimport (\n\t"net/rpc"\n\n\t"example.com/app/api"\n)\n\n'
        "func ask(c *rpc.Client, req api.Request) error {\n\tvar reply api.Reply\n"
        '\treturn c.Call("control.Handle", req, &reply)\n}\n',
    }
    assert _run(tmp_path, files)[0] == [("ask", "api/api.go", "Handle", "HandlerFunc", "rpc_wire_match")]


def test_register_name_renames_the_service(tmp_path):
    files = _client('\tvar reply contract.ListReply\n\treturn c.Call("People.List", &contract.ListRequest{}, &reply)')
    files["server/main.go"] = (
        'package server\n\nimport "net/rpc"\n\nfunc Serve() { rpc.RegisterName("People", newUsers()) }\n\n'
        "func newUsers() *Users { return &Users{} }\n"
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


# --- the wire shape -------------------------------------------------------------

MIRROR = (
    "type row struct {\n\tID   uint32\n\tName string\n}\n\n"
    "type rows map[string][]row\n\n"
    "type mirrorReply struct {\n\tRows rows\n}\n\n"
)


def _mirror(request_fields):
    return _client(
        '\tvar reply mirrorReply\n\treturn c.Call("Users.List", &mirrorRequest{}, &reply)',
        MIRROR + f"type mirrorRequest struct {{\n{request_fields}\n}}\n",
        'import "net/rpc"\n',
    )


@pytest.mark.parametrize(
    "fields",
    [
        '\tFrom string `json:"base"`\n\tLimit int',  # the key on the wire, not the Go name
        "\tLimit int64",  # a subset of the server's fields
        "\tBase string\n\tLimit int",  # gob goes by the Go name and ignores tags
        '\tBase string `json:"BASE"`\n\tLimit int `json:"limit"`',  # json ignores case
        '\tLimit int\n\tcache map[string]int\n\tNote string `json:"-"`',  # never sent
    ],
)
def test_mirrored_types_match_by_fields(tmp_path, fields):
    assert _run(tmp_path, _mirror(fields))[0] == [LIST_EDGE]


@pytest.mark.parametrize(
    "fields",
    [
        "\tLimit string",  # same key, another type
        "\tLimit []int",
    ],
)
def test_a_field_conflict_makes_no_edge(tmp_path, fields):
    assert _run(tmp_path, _mirror(fields)) == ([], {"rpc_wire_conflict"})


def test_a_field_the_server_ignores_lowers_the_confidence(tmp_path):
    edges, diagnostics = _run(tmp_path, _mirror("\tLimit int\n\tOffset int"))
    assert edges == [LIST_EDGE[:-1] + ("rpc_name",)]
    assert diagnostics == {"rpc_wire_extra_fields"}


@pytest.mark.parametrize(
    "server, client, method",
    [
        ("[]uint", "IDs", "rpc_wire_match"),
        ("[32]byte", "Hash", "rpc_wire_match"),
        ("map[string][]uint", "Index[uint]", "rpc_name"),  # a generic instance is not expanded
        ("[]string", "IDs", None),
        # json reads one number as another, gob only as one of its own kind
        ("uint64", "uint8", "rpc_wire_match"),
        ("uint", "int", "rpc_name"),
        ("float64", "int", "rpc_name"),
        ("int", "bool", None),
        ("[]uint", "[4]uint", "rpc_name"),
        ("[4]uint", "[8]uint", "rpc_name"),
        ("[4]uint", "[4]string", None),
        # instances of one generic type: the same argument, and two types of one name
        ("contract.Page[contract.Row]", "contract.Page[contract.Row]", "rpc_wire_match"),
        ("contract.Page[Item]", "contract.Page[Item]", "rpc_name"),
        # types whose names begin like keywords
        ("*structpb.Struct", "*structpb.Struct", "rpc_wire_match"),
        ("*structpb.Struct", "Payload", "rpc_wire_match"),
        ("structs.Map", "Payload", "rpc_name"),
        ("interfaces.Named", "string", "rpc_name"),
        # a type that writes itself, and shapes that depend on the codec
        ("Stamp", "string", "rpc_name"),
        ("Level", "string", "rpc_name"),
        ("[]byte", "string", "rpc_name"),
        ("contract.Row", "map[string]any", "rpc_name"),
        ("contract.Row", "int", None),
    ],
)
def test_types_of_a_field(tmp_path, server, client, method):
    imports = (
        'import (\n\t"example.com/app/contract"\n\t"example.com/other/interfaces"\n\t"example.com/other/structs"\n'
        '\t"google.golang.org/protobuf/types/known/structpb"\n\t"net/rpc"\n)\n'
    )
    types = (
        "type IDs []uint\n\ntype Hash [32]byte\n\ntype Index[T any] map[string][]T\n\n"
        "type Payload = structpb.Struct\n\ntype Settings structs.Map\n\n"
        "type Level int\n\nfunc (l *Level) UnmarshalText(text []byte) error { return nil }\n\n"
        "type Stamp struct{ value int64 }\n\nfunc (s Stamp) MarshalText() ([]byte, error) { return nil, nil }\n\n"
    )
    files = {
        **_client(
            '\treturn c.Call("Files.Put", &putRequest{}, new(contract.ListReply))',
            f"{types}type Item struct{{ ID uint }}\n\ntype putRequest struct {{\n\tValue {client}\n}}\n",
            imports,
        ),
        "contract/page.go": "package contract\n\ntype Page[T any] struct{ Items []T }\n",
        "server/files.go": (
            f"package server\n\n{imports}\n{types}type Item struct{{ ID string }}\n\ntype Files struct{{}}\n\n"
            f"type PutRequest struct {{\n\tValue {server}\n}}\n\n"
            "func (f *Files) Put(req *PutRequest, reply *contract.ListReply) error { return nil }\n\n"
            "func init() { rpc.Register(new(Files)) }\n"
        ),
    }
    expected = [("Fetch", "server/files.go", "Put", "Files", method)] if method else []
    assert _run(tmp_path, files)[0] == expected


def test_an_inner_declaration_is_the_one_in_scope(tmp_path):
    body = (
        "\tvar req contract.ListRequest\n\tif req := new(row); req != nil {\n"
        '\t\treturn c.Call("Users.List", req, new(contract.ListReply))\n\t}\n\t_ = req\n\treturn nil'
    )
    assert _run(tmp_path, _client(body, "type row struct{ Limit string }\n")) == ([], {"rpc_wire_conflict"})


def test_fields_that_differ_only_in_case(tmp_path):
    fields = "\tID uint\n\tId string\n"
    files = {
        **_client(
            '\treturn c.Call("Files.Put", &put{}, new(int))', f"type put struct {{\n{fields}}}\n", 'import "net/rpc"\n'
        ),
        "server/files.go": (
            f'package server\n\nimport "net/rpc"\n\ntype Files struct{{}}\n\ntype PutRequest struct {{\n{fields}}}\n\n'
            "func (f *Files) Put(req PutRequest, reply *int) error { return nil }\n\nfunc init() { rpc.Register(new(Files)) }\n"
        ),
    }
    assert _run(tmp_path, files)[0] == [("Fetch", "server/files.go", "Put", "Files", "rpc_wire_match")]


def test_a_long_function_is_read_once(tmp_path, monkeypatch):
    read = []
    monkeypatch.setattr(rpc_bridge, "_scope_end", lambda text, start: read.append(start) or len(text))
    files = _client('\treturn c.Call("Users.List", nil, nil)')
    registrations = "\trpc.Register(users)\n" * 50
    files["server/main.go"] = (
        f'package server\n\nimport "net/rpc"\n\nfunc Serve() {{\n\tusers := new(Users)\n{registrations}}}\n'
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE[:-1] + ("rpc_name",)]
    assert len(read) == 1


@pytest.mark.parametrize(
    "path, text",
    [
        # a generator beside the package, first in the directory
        ("server/gen.go", "//go:build ignore\n\npackage main\n\ntype Users struct{}\n\nfunc main() {}\n"),
        ("contract/gen.go", "//go:build ignore\n\npackage main\n\ntype ListRequest struct{ Limit string }\n"),
        # the external tests of the package
        ("contract/x_test.go", "package contract_test\n\ntype ListRequest struct{ Limit string }\n"),
        # source text in a literal
        ("contract/z.go", "package contract\n\nconst sample = `\ntype ListRequest struct{ Limit string }\n`\n"),
    ],
)
def test_another_package_of_the_directory_does_not_interfere(tmp_path, path, text):
    files = _client(
        '\treturn c.Call("Users.List", &request{}, new(contract.ListReply))', "type request struct{ Limit int }\n"
    )
    files["server/main.go"] = "package server\n"
    files["main.go"] = (
        'package main\n\nimport (\n\t"example.com/app/server"\n\t"net/rpc"\n)\n\n'
        "func main() { rpc.Register(&server.Users{}) }\n"
    )
    assert _run(tmp_path, {**files, path: text}) == ([LIST_EDGE], set())


@pytest.mark.parametrize(
    "expression, how",
    [
        ("newRow().request()", "rpc_name"),
        ("newRow().Request", "rpc_name"),
        ("rows()[0]", "rpc_name"),
        ("[]row{{}}[0]", "rpc_name"),
        ("load().(*contract.ListRequest)", "rpc_name"),
        ("&contract.ListRequest{} /* all */", "rpc_wire_match"),
        ("// first\n\t\t&contract.ListRequest{}", "rpc_wire_match"),
        ("args", "rpc_name"),
    ],
)
def test_the_type_of_an_argument(tmp_path, expression, how):
    declarations = (
        "type row struct {\n\tLimit string\n\tRequest contract.ListRequest\n}\n\nfunc newRow() *row { return nil }\n\n"
        "func (r *row) request() *contract.ListRequest { return nil }\n\nfunc rows() []row { return nil }\n\n"
        "func load() any { return nil }\n\nvar _ = 1\n"
    )
    body = f'\tvar args any\n\t_ = args\n\treturn c.Call("Users.List", {expression}, new(contract.ListReply))'
    assert _run(tmp_path, _client(body, declarations)) == ([LIST_EDGE[:-1] + (how,)], set())


def test_instances_of_a_generic_type_are_not_compared(tmp_path):
    page = "type Page[T any] struct{ Items []T }\n\n"
    files = {
        **_client('\treturn c.Call("Pages.Put", &Page[int]{}, new(int))', page, 'import "net/rpc"\n'),
        "server/pages.go": (
            f'package server\n\nimport "net/rpc"\n\n{page}type Pages struct{{}}\n\n'
            "func (p *Pages) Put(req *Page[string], reply *int) error { return nil }\n\n"
            "func init() { rpc.Register(new(Pages)) }\n"
        ),
    }
    assert _run(tmp_path, files)[0] == [("Fetch", "server/pages.go", "Put", "Pages", "rpc_name")]


@pytest.mark.parametrize("service", ["users", "Api.Users", "api/v1.users"])
def test_a_service_registered_by_any_name(tmp_path, service):
    files = _client(f'\treturn c.Call("{service}.List", &contract.ListRequest{{}}, new(contract.ListReply))')
    files["server/main.go"] = (
        f'package server\n\nimport "net/rpc"\n\nfunc Serve() {{ rpc.RegisterName("{service}", new(Users)) }}\n'
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


# --- packages of other modules ------------------------------------------------------


@pytest.mark.parametrize(
    "directive",
    [
        "replace example.com/lib => ./third_party/lib",
        "replace example.com/lib v1.2.3 => ./third_party/lib // a fork",
        'replace (\n\texample.com/other => example.com/fork v1.0.0\n\t"example.com/lib" => "./third_party/lib"\n)',
    ],
)
@pytest.mark.parametrize("module", ["example.com/lib", "example.com/renamed"])
def test_a_module_replaced_by_a_local_directory(tmp_path, directive, module):
    client = _client('\treturn c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))')
    files = {
        rel if rel.startswith("client/") else f"third_party/lib/{rel}": text.replace(
            "example.com/app", "example.com/lib"
        )
        for rel, text in client.items()
        if rel != "go.mod"
    }
    files["go.mod"] = f"module example.com/app\n\n{directive}\n"
    files["third_party/lib/go.mod"] = f"module {module}\n"
    # another copy of the module, which the directive does not name
    files["old/go.mod"] = "module example.com/lib\n"
    files["old/contract/contract.go"] = "package contract\n\ntype ListRequest struct{ Limit string }\n"
    if module == "example.com/renamed":  # it imports itself by its own name
        files["third_party/lib/server/users.go"] = files["third_party/lib/server/users.go"].replace(
            "example.com/lib", module
        )
    assert _run(tmp_path, files)[0] == [("Fetch", "third_party/lib/server/users.go", "List", "Users", "rpc_wire_match")]


@pytest.mark.parametrize(
    "go_mod, contract",
    [
        # the version the module requires, and the other one
        ("require example.com/lib v1.2.0\nreplace example.com/lib v1.2.0 => ./fork", "fork"),
        ("require example.com/lib v1.3.0 // indirect\nreplace example.com/lib v1.2.0 => ./fork", "old"),
        ("require (\n\texample.com/lib v1.3.0\n)\nexclude example.com/lib v1.2.0\n"
         "replace example.com/lib v1.2.0 => ./fork", "old"),
        ("require example.com/lib v1.2.0\nexclude (\n\t// broken (see #1)\n\texample.com/lib v1.1.0\n)\n"
         "replace example.com/lib v1.2.0 => ./fork", "fork"),
        # a directive with the version goes before the one without, in any order
        ("replace example.com/lib => ./other\nreplace example.com/lib v1.2.0 => ./fork", "fork"),
        ("replace example.com/lib v1.2.0 => ./fork\nreplace example.com/lib => ./other", "fork"),
        ('replace example.com/lib => "./my fork"', "my fork"),
        # not indexed: another copy of the module is not what the client is built with
        ("replace example.com/lib => ../outside", None),
    ],
)  # fmt: skip
def test_which_copy_of_a_module_is_imported(tmp_path, go_mod, contract):
    good, bad = "\tLimit int", "\tLimit string"
    client = _client(
        '\treturn c.Call("Files.Put", &lib.Request{}, new(int))', "", 'import (\n\t"example.com/lib"\n\t"net/rpc"\n)\n'
    )
    files = {
        "app/go.mod": f"module example.com/app\n\n{go_mod}\n",
        "app/client/client.go": client["client/client.go"],
        "app/server/files.go": (
            'package server\n\nimport "net/rpc"\n\ntype Files struct{}\n\ntype Request struct {\n\tLimit int\n}\n\n'
            "func (f *Files) Put(req *Request, reply *int) error { return nil }\n\nfunc init() { rpc.Register(new(Files)) }\n"
        ),
    }
    for name in ("fork", "my fork", "old", "other"):
        fields = good if name == contract else bad
        files[f"app/{name}/go.mod"] = "module example.com/lib\n"
        files[f"app/{name}/lib.go"] = f"package lib\n\ntype Request struct {{\n{fields}\n}}\n"
    if contract == "old":  # the only copy found by its own name
        files = {k: v for k, v in files.items() if not k.startswith(("app/my fork", "app/other"))}
        files["app/fork/go.mod"] = "module example.com/fork\n"
    how = "rpc_wire_match" if contract else "rpc_name"
    assert _run(tmp_path, files)[0] == [("Fetch", "app/server/files.go", "Put", "Files", how)]


@pytest.mark.parametrize("constraint", ["//go:build ignore", "// +build ignore", "//go:build tools"])
def test_a_program_built_by_hand_does_not_name_the_package(tmp_path, constraint):
    files = _client('\treturn c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))')
    files["contract/another.go"] = f"{constraint}\n\npackage another\n\ntype ListRequest struct{{ Limit string }}\n"
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


def test_a_damaged_replace_does_not_stop_the_indexing(tmp_path):
    files = _client('\treturn c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))')
    files["go.mod"] += "\nreplace example.com/lib => ../lib\0\n"
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


def test_mutually_recursive_types_are_compared_once(tmp_path):
    names = [f"T{i}" for i in range(14)]
    types = "".join(f"type {n} struct {{\n" + "".join(f"\t{m} *{m}\n" for m in names) + "}\n\n" for n in names)
    files = {
        **_client('\treturn c.Call("Trees.Put", &T0{}, new(int))', types, 'import "net/rpc"\n'),
        "server/trees.go": (
            f'package server\n\nimport "net/rpc"\n\n{types}type Trees struct{{}}\n\n'
            "func (t *Trees) Put(req *T0, reply *int) error { return nil }\n\nfunc init() { rpc.Register(new(Trees)) }\n"
        ),
    }
    assert _run(tmp_path, files)[0] == [("Fetch", "server/trees.go", "Put", "Trees", "rpc_wire_match")]


@pytest.mark.parametrize(
    "body",
    [
        # several names at once, with separators inside a literal
        '\treq, reply := contract.ListRequest{Base: "a,(b;"}, contract.ListReply{}\n'
        '\treturn c.Call("Users.List", &req, &reply)',
        # the second result of one call
        '\treq, reply := prepare()\n\treturn c.Call("Users.List", req, reply)',
        "\tvar reply = contract.ListReply{}\n\tvar req contract.ListRequest\n"
        '\treq = other()\n\treturn c.Call("Users.List", &req, &reply)',
        # a parameter of the function literal around the call
        "\treply := count()\n\t_ = reply\n\tgo func(reply *contract.ListReply) {\n"
        '\t\t_ = c.Call("Users.List", &contract.ListRequest{}, reply)\n\t}(nil)\n\treturn nil',
        # a namesake in a statement, a clause or a block that has ended
        "\tvar reply contract.ListReply\n\tif reply := count(); reply > 0 {\n\t\treturn nil\n\t} else {\n\t\t_ = reply\n\t}\n"
        '\treturn c.Call("Users.List", &contract.ListRequest{}, &reply)',
        "\tvar reply contract.ListReply\n\tfor _, reply := range []row{{1}, {2}} {\n\t\t_ = reply\n\t}\n"
        '\treturn c.Call("Users.List", &contract.ListRequest{}, &reply)',
        "\tvar reply contract.ListReply\n\tswitch {\n\tcase c == nil:\n\t\treply := 1\n\t\t_ = reply\n\tdefault:\n"
        '\t\treturn c.Call("Users.List", &contract.ListRequest{}, &reply)\n\t}\n\treturn nil',
        "\tvar reply contract.ListReply\n\tfor {\n\t\treply := struct{ Rows int }{}\n\t\t_ = reply\n\t}\n"
        '\treturn c.Call("Users.List", &contract.ListRequest{}, &reply)',
    ],
)
def test_the_type_of_a_local_variable(tmp_path, body):
    helpers = (
        "type row struct{ Rows int }\n\nfunc count() int { return 0 }\n\n"
        "func prepare() (*contract.ListRequest, *contract.ListReply) { return nil, nil }\n"
    )
    assert _run(tmp_path, _client(body, helpers))[0] == [LIST_EDGE]


@pytest.mark.parametrize(
    "comment", ['// the 6" gauge', "// 1) see (note", "// a lone ` tick", "/* { */", "/* multi\n\tline } */"]
)
def test_comments_do_not_hide_a_conflict(tmp_path, comment):
    files = _mirror("\tLimit string")
    files["contract/contract.go"] = files["contract/contract.go"].replace("\tLimit int\n", f"\tLimit int {comment}\n")
    assert _run(tmp_path, files) == ([], {"rpc_wire_conflict"})


def test_anonymous_struct_and_embedded_fields(tmp_path):
    files = _client(
        "\tvar reply struct{ Rows map[string][]contract.Row }\n"
        '\treturn c.Call("Users.List", &struct {\n\t\tpaging\n\t\tBase string `json:"base"`\n\t}{}, &reply)',
        "type paging struct{ Limit int }\n",
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


def test_unreadable_types_give_a_lower_confidence_method(tmp_path):
    files = _client('\treturn c.Call("Users.List", request(), reply())', "func request() any { return nil }\n")
    assert _run(tmp_path, files)[0] == [LIST_EDGE[:-1] + ("rpc_name",)]


def test_one_call_may_give_both_values(tmp_path):
    files = _client(
        '\treturn send("Users.List", pair())',
        "func pair() (any, any) { return nil, nil }\n\nfunc send(method string, args, reply any) error { return nil }\n",
        'import "net/rpc"\n',
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE[:-1] + ("rpc_name",)]


# --- what counts as a call --------------------------------------------------------


def test_a_wrapper_forwarding_the_name_is_a_call(tmp_path):
    files = _client(
        '\treturn send(c, "Users.List")',
        "func send(c *rpc.Client, method string) error {\n"
        "\treturn c.Call(method, &contract.ListRequest{}, new(contract.ListReply))\n}\n",
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE]  # with the types that the wrapper sends


@pytest.mark.parametrize(
    "wrapper, call, method",
    [
        # the types of the parameters, or those that the caller gives for `any`
        ("func send(c *rpc.Client, name string, wait int, q %s, r *contract.ListReply) error { return c.Call(name, q, r) }", "1, %s{}, &reply", "rpc_wire_match"),
        ("func send(c *rpc.Client, name string, wait int, q, r any) error { return c.Call(name, q, r) }", "1, &%s{}, &reply", "rpc_wire_match"),
        ("func send[Q, R any](c *rpc.Client, name string, wait int, q Q, r *R) error { return c.Call(name, q, r) }", "1, %s{}, &reply", "rpc_wire_match"),
        # through another function, which has them in another order
        (
            "func send(c *rpc.Client, name string, wait int, q, r any) error { return last(r, q, c, name) }\n\n"
            "func last(r, q any, c *rpc.Client, name string) error { return c.Call(name, q, r) }",
            "1, %s{}, &reply", "rpc_wire_match",
        ),
        # what it sends is of its own, and is not told
        ("func send(c *rpc.Client, name string, wait int, q, r any) error { return c.Call(name, wrap(q), r) }", "1, %s{}, &reply", "rpc_name"),
        ("func send(c *rpc.Client, name string, wait int, q, r any) error {\n\tq = wrap(q)\n\treturn c.Call(name, q, r)\n}", "1, %s{}, &reply", "rpc_name"),
        ("func send(c *rpc.Client, name string, wait int, sent ...any) error { return c.Call(name, sent[0], sent[1]) }", "1, %s{}, &reply", "rpc_name"),
        # one of two ways is enough
        (
            "func send(c *rpc.Client, name string, wait int, q, r any) error {\n\tif r == nil {\n\t\treturn c.Call(name, 1, new(int))\n\t}\n"
            "\treturn c.Call(name, q, r)\n}",
            "1, %s{}, &reply", "rpc_wire_match",
        ),
    ],
)
def test_the_types_that_a_wrapper_sends(tmp_path, wrapper, call, method):
    def edges(root, query):
        body = f'\tvar reply contract.ListReply\n\treturn send(c, "Users.List", {call.replace("%s", query)})'
        other = "type other struct{ Limit string }\n\nfunc wrap(q any) any { return q }\n\n"
        return _run(root, _client(body, other + wrapper.replace("%s", query) + "\n"))[0]

    assert edges(tmp_path / "right", "contract.ListRequest") == [LIST_EDGE[:-1] + (method,)]
    # as net/rpc says: wrong type (int) for received field Limit
    assert edges(tmp_path / "wrong", "other") == ([] if method == "rpc_wire_match" else [LIST_EDGE[:-1] + (method,)])


def test_functions_that_pass_their_parameters_to_each_other(tmp_path):
    names = "abcdef"
    turned = "".join(
        f"func w{i}(c *rpc.Client, name string, {', '.join(names)} any) error {{\n"
        + "".join(f"\tw{j}(c, name, {', '.join(names[k:] + names[:k])})\n" for j in range(6) for k in range(6))
        + "\treturn c.Call(name, a, b)\n}\n\n"
        for i in range(6)
    )
    files = _client('\tvar reply contract.ListReply\n\treturn w0(c, "Users.List", contract.ListRequest{}, &reply, 1, 2, 3, 4)', turned)
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


@pytest.mark.parametrize(
    "declaration, parameter",
    [
        ("", "send func(string, any, any) error"),
        ("type Send func(method string, args, reply any) error\n", "send Send"),
        ("type Send = func(string, interface{}, interface{}) (err error)\n", "send Send"),
    ],
)
def test_a_function_value_of_the_invoker_shape_is_a_call(tmp_path, declaration, parameter):
    files = {
        **SERVER,
        "client/client.go": (
            f'package client\n\nimport "example.com/app/contract"\n\n{declaration}\n'
            f"func Fetch({parameter}) error {{\n"
            '\treturn send("Users.List", &contract.ListRequest{}, new(contract.ListReply))\n}\n'
        ),
        # A closure of a test is not a function of the package.
        "client/client_test.go": "package client\n\nfunc TestFetch() {\n\tsend := func(n int) {}\n\tsend(1)\n}\n",
    }
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


def test_a_function_value_of_another_shape_is_not_a_call(tmp_path):
    files = _client(
        '\tcall := func(name string, first, second int) {}\n\tcall("Users.List", 1, 2)\n\treturn nil',
        imports='import "net/rpc"\n',
    )
    assert _run(tmp_path, files)[0] == []


def test_other_uses_of_the_name_are_not_calls(tmp_path):
    files = _client(
        '\tlog.Println("Users.List", 1, 2)\n\treturn allow("Users.List")',
        "func allow(name string) error { return nil }\n",
        'import (\n\t"log"\n\t"net/rpc"\n)\n',
    )
    assert _run(tmp_path, files)[0] == []


def test_wrappers_of_wrappers_do_not_depend_on_what_is_emitted(tmp_path):
    chain = "".join(f"func w{i}(c *rpc.Client, name string) error {{ return w{i + 1}(c, name) }}\n\n" for i in range(6))
    files = _client(
        '\treturn w0(c, "Users.List")',
        chain + 'func w6(c *rpc.Client, name string) error {\n\tif name == "" {\n\t\treturn w0(c, name)\n\t}\n'
        "\treturn c.Call(name, nil, nil)\n}\n",
    )
    files["client/late.go"] = (
        'package client\n\nimport "net/rpc"\n\nfunc Late(c *rpc.Client) error { return w3(c, "Users.List") }\n'
    )
    fetch, late = (LIST_EDGE[:-1] + ("rpc_name",), ("Late", *LIST_EDGE[1:-1], "rpc_name"))
    assert _run(tmp_path, files)[0] == [fetch, late]
    assert _run(tmp_path, files, emit=["client/late.go"])[0] == [late]


def test_a_generic_wrapper(tmp_path):
    files = _client(
        '\treturn send(c, "Users.List", &contract.ListRequest{})',
        "func send[Q any](c *rpc.Client, method string, args Q) error { return c.Call(method, args, nil) }\n",
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE[:-1] + ("rpc_name",)]


def test_an_unrelated_method_named_call_does_not_hide_the_client(tmp_path):
    files = _client(
        '\treturn c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))',
        "type phone struct{}\n\nfunc (p *phone) Call(number string) {}\n",
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


def test_a_wrapper_method_of_an_imported_package(tmp_path):
    files = _client(
        '\treturn (&transport.Conn{}).Invoke("Users.List", &contract.ListRequest{}, new(contract.ListReply))',
        imports='import (\n\t"example.com/app/contract"\n\t"example.com/app/transport"\n\t"net/rpc"\n)\n',
    )
    files["transport/conn.go"] = (
        "package transport\n\ntype Conn struct{}\n\n"
        "func (c *Conn) Invoke(name string, args any, reply any) error { return nil }\n"
    )
    assert _run(tmp_path, files)[0] == [LIST_EDGE]


def test_only_go_call_sites_are_linked(tmp_path):
    # the types a TypeScript client sends are not compared, so its calls are left out
    files = {
        **SERVER,
        "web/api.ts": "export function load(client) {\n  return client.call('Users.List', { Limit: 1 })\n}\n",
    }
    assert _run(tmp_path, files) == ([], set())


# --- which type is registered ------------------------------------------------------

WRAPPER = {
    "events/users.go": (
        'package events\n\nimport (\n\t"example.com/app/contract"\n\t"example.com/app/server"\n)\n\n'
        "type Users struct {\n\t*server.Users\n}\n\n"
        "func New() *Users { return &Users{} }\n\n"
        "func (u *Users) List(req *contract.ListRequest, reply *contract.ListReply) error { return nil }\n"
    ),
    "server/main.go": "package server\n",
    "main.go": (
        'package main\n\nimport (\n\t"example.com/app/events"\n\t"net/rpc"\n)\n\n'
        "func main() { rpc.Register(events.New()) }\n"
    ),
}


def test_an_embedded_service_promotes_and_the_wrapper_shadows(tmp_path):
    files = _client(
        '\tvar n int\n\t_ = c.Call("Users.Count", &contract.ListRequest{}, &n)\n'
        '\treturn c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))'
    )
    assert _run(tmp_path, {**files, **WRAPPER})[0] == [
        ("Fetch", "events/users.go", "List", "Users", "rpc_wire_match"),
        ("Fetch", "server/users.go", "Count", "Users", "rpc_wire_match"),
    ]


def test_a_signature_with_comments_and_build_tagged_twins(tmp_path):
    method = (
        'package server\n\nimport "example.com/app/contract"\n\nfunc (u *Users) Remove(\n'
        "\treq *contract.ListRequest, // what (to remove\n\treply *contract.ListReply, /* the rest */\n"
        ") error {\n\treturn nil\n}\n"
    )
    files = {
        **_client('\treturn c.Call("Users.Remove", &contract.ListRequest{}, new(contract.ListReply))'),
        "server/users_linux.go": method,
        "server/users_windows.go": method,
    }
    assert [(path, how) for _, path, _, _, how in _run(tmp_path, files)[0]] == [
        ("server/users_linux.go", "rpc_wire_match"),
        ("server/users_windows.go", "rpc_wire_match"),
    ]


def test_a_registration_in_a_test_serves_only_that_package_tests(tmp_path):
    call = '\t_ = c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))\n'
    test_file = (
        'package {pkg}\n\nimport (\n\t"example.com/app/contract"\n\t"net/rpc"\n)\n\n'
        "func Test{name}(c *rpc.Client) {{\n{body}}}\n"
    )
    files = {
        **_client(call + "\treturn nil"),
        **WRAPPER,
        "server/users_test.go": test_file.format(pkg="server", name="Inner", body="\trpc.Register(&Users{})\n" + call),
        "client/client_test.go": test_file.format(pkg="client", name="Outer", body=call),
    }
    assert [(caller, path) for caller, path, *_ in _run(tmp_path, files)[0]] == [
        ("Fetch", "events/users.go"),
        ("TestInner", "server/users.go"),
        ("TestOuter", "events/users.go"),
    ]


def test_a_mock_that_a_test_registers_does_not_hide_the_service_whose_types_fit(tmp_path):
    mock = """package server

import (
	"example.com/app/contract"
	"net/rpc"
)

type MockRequest struct{ Host string }

type mock struct{}

func (*mock) List(args *MockRequest, reply *int) error { return nil }

func TestBoth(c *rpc.Client) {
	for name, service := range map[string]any{"Users": &mock{}} {
		rpc.RegisterName(name, service)
	}
	_ = c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))
	_ = c.Call("Users.List", &MockRequest{}, new(int))
}
"""
    files = {**_client("\treturn nil"), "server/users_test.go": mock}
    assert [(path, how) for _, path, _, _, how in _run(tmp_path, files)[0]] == [
        ("server/users.go", "rpc_wire_match"),
        ("server/users_test.go", "rpc_wire_match"),
    ]


def test_two_services_of_one_name_are_ambiguous(tmp_path):
    files = _client('\treturn c.Call("Users.List", &contract.ListRequest{}, new(contract.ListReply))')
    second = {
        "admin/users.go": SERVER["server/users.go"].replace("package server", "package admin"),
        "admin/main.go": SERVER["server/main.go"].replace("package server", "package admin"),
    }
    assert _run(tmp_path, {**files, **second}) == ([], {"rpc_ambiguous_service"})


ECHO = "type Echo struct{}\n\nfunc (e *Echo) Say(req *string, reply *string) error { return nil }\n"
DIRECT = 'package client\n\nimport "net/rpc"\n\nfunc Ask(c *rpc.Client, in string) {\n\tvar out string\n\t%s\n}\n'


def _names(edges):
    return {(caller, path, name) for caller, path, name, _context, _method in edges}


@pytest.mark.parametrize(
    "wrapper, registration, name",
    [
        ("func Serve(addr, name string, s any) { rpc.RegisterName(name, s) }", 'Serve("", "Hub", &Echo{})', "Hub.Say"),
        ("func Serve(service Service) { rpc.RegisterName(Name, service) }", "Serve(new(Echo))", "path/hub.Hub.Say"),
        ("func Serve(service any) { rpc.Register(service) }", "e := &Echo{}\n\tServe(e)", "Echo.Say"),
        (
            "func Serve(service any) { serve(Name, service) }\n\nfunc serve(n string, s any) { rpc.RegisterName(n, s) }",
            "Serve(&Echo{})",
            "path/hub.Hub.Say",
        ),
    ],
)
def test_a_function_that_registers_what_it_is_given(tmp_path, wrapper, registration, name):
    declared = 'const Name = "path/hub.Hub"\n\ntype Service interface {\n\tSay(req *string, reply *string) error\n}\n\n'
    files = {
        "go.mod": "module example.com/app\n",
        "server/serve.go": f'package server\n\nimport "net/rpc"\n\n{declared}{wrapper}\n',
        "server/main.go": f"package server\n\n{ECHO}\nfunc Main() {{\n\t{registration}\n}}\n",
        "client/client.go": DIRECT % f'c.Call("{name}", &in, &out)',
    }
    assert _names(_run(tmp_path, files)[0]) == {("Ask", "server/main.go", "Say")}


def test_the_name_of_a_method_made_of_constants(tmp_path):
    files = {
        "go.mod": "module example.com/app\n",
        "api/api.go": 'package api\n\nconst (\n\tService = "Hub"\n\tSay     = "Hub.Say"\n)\n',
        "server/main.go": 'package server\n\nimport (\n\t"net/rpc"\n\n\t"example.com/app/api"\n)\n\n'
        f"{ECHO}\nfunc Main() {{ rpc.RegisterName(api.Service, &Echo{{}}) }}\n",
        "client/client.go": 'package client\n\nimport (\n\t"net/rpc"\n\n\t"example.com/app/api"\n)\n\n'
        "func Joined(c *rpc.Client, in, out string) { c.Call(api.Service+\".Say\", &in, &out) }\n\n"
        "func Whole(c *rpc.Client, in, out string) { c.Call(api.Say, &in, &out) }\n\n"
        "func Unknown(c *rpc.Client, name, in, out string) { c.Call(name+\".Say\", &in, &out) }\n",
    }
    assert _names(_run(tmp_path, files)[0]) == {("Joined", "server/main.go", "Say"), ("Whole", "server/main.go", "Say")}


def test_services_that_function_literals_build(tmp_path):
    files = {
        "go.mod": "module example.com/app\n",
        "server/server.go": 'package server\n\nimport "net/rpc"\n\ntype Server struct{}\n\n'
        "var builders []func(*Server) interface{}\n\n"
        "func add(build func(*Server) interface{}) { builders = append(builders, build) }\n\n"
        "func (s *Server) setup(r *rpc.Server) {\n\tfor _, build := range builders {\n\t\tr.Register(build(s))\n\t}\n}\n",
        "server/list.go": "package server\n\nfunc init() {\n\tadd(func(s *Server) interface{} { return &Echo{} })\n"
        "\tadd(func(s *Server) interface{} { return NewOther(s) })\n}\n",
        "server/echo.go": f"package server\n\n{ECHO}\ntype Other struct{{}}\n\n"
        "func NewOther(s *Server) *Other { return nil }\n\n"
        "func (o *Other) Do(req *string, reply *string) error { return nil }\n\n"
        "type Idle struct{}\n\nfunc (i *Idle) Do(req *string, reply *string) error { return nil }\n",
        "client/client.go": DIRECT
        % 'c.Call("Echo.Say", &in, &out)\n\tc.Call("Other.Do", &in, &out)\n\tc.Call("Idle.Do", &in, &out)',
    }
    assert _names(_run(tmp_path, files)[0]) == {("Ask", "server/echo.go", "Say"), ("Ask", "server/echo.go", "Do")}


def test_a_service_in_a_field(tmp_path):
    files = {
        "go.mod": "module example.com/app\n",
        "server/main.go": f'package server\n\nimport "net/rpc"\n\n{ECHO}\ntype services struct {{\n\tEcho *Echo\n}}\n\n'
        "type Server struct {\n\tall services\n}\n\nfunc (s *Server) setup(r *rpc.Server) { r.Register(s.all.Echo) }\n",
        "client/client.go": DIRECT % 'c.Call("Echo.Say", &in, &out)',
    }
    assert _names(_run(tmp_path, files)[0]) == {("Ask", "server/main.go", "Say")}


@pytest.mark.parametrize(
    "call, is_call",
    [
        ('codec.CallWithCodec(c, "Echo.Say", &in, &out)', True),
        ('c.RPC("Echo.Say", &in, &out)', True),
        ('c.Callback("Echo.Say", &in, &out)', False),
        ('c.On("Echo.Say", &in, &out)', False),
    ],
)
def test_invokers_outside_of_the_repository(tmp_path, call, is_call):
    files = {
        "go.mod": "module example.com/app\n",
        "server/main.go": f'package server\n\nimport "net/rpc"\n\n{ECHO}\nfunc Main() {{ rpc.Register(&Echo{{}}) }}\n',
        "client/client.go": (DIRECT % call).replace('import "net/rpc"', 'import (\n\t"net/rpc"\n\n\t"example.org/codec"\n)'),
    }
    assert _names(_run(tmp_path, files)[0]) == ({("Ask", "server/main.go", "Say")} if is_call else set())


def test_programs_with_a_service_of_one_name(tmp_path):
    server = f'package main\n\nimport "net/rpc"\n\n{ECHO}\nfunc main() {{ rpc.Register(&Echo{{}}) }}\n'
    client = DIRECT % 'c.Call("Echo.Say", &in, &out)'
    files = {
        "go.mod": "module example.com/app\n",
        "one/server/main.go": server,
        "one/client/client.go": client,
        "two/server/main.go": server,
        "two/client/client.go": client.replace("Ask", "Two"),
        "three/client.go": client.replace("Ask", "Three"),
    }
    edges, reasons = _run(tmp_path, files)
    assert _names(edges) == {("Ask", "one/server/main.go", "Say"), ("Two", "two/server/main.go", "Say")}
    assert reasons == {"rpc_ambiguous_service"}


def test_the_fields_tell_two_services_of_one_name_apart(tmp_path):
    def server(field):
        return (
            f'package server\n\nimport "net/rpc"\n\ntype Req struct {{ {field} }}\n\ntype Echo struct{{}}\n\n'
            "func (e *Echo) Say(req *Req, reply *string) error { return nil }\n\nfunc Main() { rpc.Register(&Echo{}) }\n"
        )

    call = 'client.Call("Echo.Say", Req{}, &out)'
    files = {
        "go.mod": "module example.com/app\n",
        "client/near/server.go": server("ID string"),
        "far/server.go": server("ID int; Name string"),
        "client/client.go": 'package client\n\nimport "net/rpc"\n\ntype Req struct { ID int; Name string }\n\n'
        f"func Ask(client *rpc.Client) {{\n\tvar out string\n\t{call}\n}}\n",
    }
    assert _names(_run(tmp_path, files)[0]) == {("Ask", "far/server.go", "Say")}


@pytest.mark.parametrize(
    "before, after",
    [
        ('func Main() { NewRPCServer("Hub", &Echo{}) }', 'func Main() { NewRPCServer("Hub", &Other{}) }'),
        ('const Name = "Hub"', 'const Name = "Other"'),
        ("func init() { add(func(s *S) any { return &Echo{} }) }", "func init() { add(func(s *S) any { return &Other{} }) }"),
    ],
)
def test_a_change_that_moves_the_edges_of_other_files_is_noticed(tmp_path, before, after):
    facts = []
    for text in (before, after):
        path = tmp_path / "main.go"
        path.write_text(f"package server\n\n{text}\n", encoding="utf-8")
        parsed = TreeSitterParser("go").parse(path, False, index_source=False)
        facts.append((parsed["function_calls"], rpc_bridge.go_wire_facts(parsed)))  # the watcher compares both
    assert facts[0] != facts[1]


@pytest.mark.parametrize(
    "client, expected",
    [
        # a parameter, and a local without a known type, hide the constant of the package
        ('const say = "Echo"\n\nfunc Ask(c *rpc.Client, say, in, out string) { c.Call(say+".Say", &in, &out) }', False),
        (
            'const say = "Echo.Say"\n\n'
            "func Ask(c *rpc.Client, in, out string) {\n\tsay := pick()\n\tc.Call(say, &in, &out)\n}",
            False,
        ),
        *[
            (
                'const say = "Echo.Say"\n\nfunc Ask(c *rpc.Client, in, out string) {\n'
                f'\t{keyword} (\n\t\tn        = 1\n\t\tsay {type_} = "Echo.Do"\n\t)\n\tc.Call(say, &in, &out)\n}}',
                False,
            )
            for keyword, type_ in (("var", ""), ("var", "string"), ("const", ""))
        ],
        ('const say = "Echo.Say" +\n\t"All"\n\nfunc Ask(c *rpc.Client, in, out string) { c.Call(say, &in, &out) }', False),
        ('const say = "Echo." +\n\t"Say"\n\nfunc Ask(c *rpc.Client, in, out string) { c.Call(say, &in, &out) }', True),
        # a variable of another function, and a constant in a test or in a text, are no constants of the package
        (
            'func other() {\n\tvar say string\n\tsay = "Echo.Say"\n}\n\n'
            "func Ask(c *rpc.Client, in, out string) { c.Call(say, &in, &out) }",
            False,
        ),
        (
            'const say = "Echo.Say"\n\nvar text = `\nsay = "web"\nconst say = "job"\n`\n\n'
            "func Ask(c *rpc.Client, in, out string) { c.Call(say, &in, &out) }",
            True,
        ),
        # constants made of others
        (
            'const (\n\tservice, dot = "Echo", "."\n\tsay string = service + dot + "Say"\n)\n\n'
            "func Ask(c *rpc.Client, in, out string) { c.Call(say, &in, &out) }",
            True,
        ),
    ],
)
def test_what_is_a_constant_where_a_method_is_named(tmp_path, client, expected):
    files = {
        "go.mod": "module example.com/app\n",
        "server/main.go": f'package server\n\nimport "net/rpc"\n\n{ECHO}\nfunc Main() {{ rpc.Register(&Echo{{}}) }}\n',
        "client/client.go": f'package client\n\nimport "net/rpc"\n\n{client}\n',
    }
    if expected:  # a constant of the tests is none for the package
        files["client/client_test.go"] = 'package client\n\nconst say = "Echo.Other"\n'
    assert _names(_run(tmp_path, files)[0]) == ({("Ask", "server/main.go", "Say")} if expected else set())


@pytest.mark.parametrize(
    "server, called",
    [
        # a default for an empty name is not the name; another value of the parameter is
        (
            'func Reg(name string, s any) {\n\tif name == "" {\n\t\tname = "Default"\n\t}\n\trpc.RegisterName(name, s)\n}\n'
            'func Main() { Reg("Hub", &Echo{}) }',
            {"Hub"},
        ),
        (
            'func Reg(name string, s any) { name = name + "V2"; rpc.RegisterName(name, s) }\n\n'
            'func Main() { Reg("Hub", &Echo{}) }',
            set(),
        ),
        *[
            (
                f"func Reg(name string, s any) {{\n\t{before}\n\trpc.RegisterName(name, s)\n}}\n\n"
                'func Main() { Reg("Hub", &Echo{}) }',
                {"Hub"},
            )
            for before in (
                'log.Printf("register name=%s s=%T", name, s)',
                'if len(name) == 0 {\n\t\tname = "Default"\n\t}',
                'show := func(name string) { name = "x" + name; println(name) }\n\tshow(name)',
            )
        ],
        # one function registers under two names, or calls itself
        (
            'func Reg(s any) {\n\trpc.RegisterName("Hub", s)\n\trpc.RegisterName("Two", s)\n}\n\nfunc Main() { Reg(&Echo{}) }',
            {"Hub", "Two"},
        ),
        (
            "func Reg(name string, s any) {\n\tReg(name, s)\n\trpc.RegisterName(name, s)\n}\n\n"
            'func Main() { Reg("Hub", &Echo{}) }',
            {"Hub"},
        ),
        # the type of what a function value returns is known, whatever other literals of the package build
        (
            "var pool = sync.Pool{New: func() any { return &Other{} }}\n\n"
            'func Main(build func() *Echo) { rpc.RegisterName("Hub", build()) }',
            {"Hub"},
        ),
        (
            "var pool = sync.Pool{New: func() any { return &Other{} }}\n\nfunc Main() {\n"
            '\tbuild := func() *Echo { return &Echo{} }\n\trpc.RegisterName("Hub", build())\n}',
            {"Hub"},
        ),
        # what a literal inside of the builder returns is not what the builder returns
        (
            "var builders = []func() any{func() any {\n\thelp := func() *Other { return &Other{} }\n\t_ = help\n"
            "\treturn &Echo{}\n}}\n\n"
            'func Main() {\n\tfor _, build := range builders {\n\t\trpc.RegisterName("Hub", build())\n\t}\n}',
            {"Hub"},
        ),
        # the type of a function value is not known, so any literal of the package could be the wrong one
        (
            "var pool = sync.Pool{New: func() any { return &Other{} }}\n\n"
            'func Main(s *Server) {\n\tbuild := s.factory()\n\trpc.RegisterName("Hub", build())\n}',
            set(),
        ),
        # but not one that takes no arguments
        (
            "var pool = sync.Pool{New: func() any { return &Other{} }}\n\n"
            "var builders = []func(int) any{func(n int) any { return &Echo{} }}\n\n"
            'func Main() {\n\tfor _, build := range builders {\n\t\trpc.RegisterName("Hub", build(1))\n\t}\n}',
            {"Hub"},
        ),
        ('var build = func() any { return &Echo{} }\n\nfunc Main() { rpc.RegisterName("Hub", build()) }', {"Hub"}),
        (
            "var (\n\tn     = 1\n\tbuild = func() any { return &Echo{} }\n)\n\n"
            'func Main() { rpc.RegisterName("Hub", build()) }',
            {"Hub"},
        ),
        (
            "var pool = sync.Pool{New: func() any { return &Other{} }}\n\n"
            'func Main(build func() any) { rpc.RegisterName("Hub", build()) }',
            set(),
        ),
        (
            'var builders = map[string]func() any{"echo": func() any { return &Echo{} }}\n\n'
            "func Main(key string) {\n\tif build, ok := builders[key]; ok {\n"
            '\t\trpc.RegisterName("Hub", build())\n\t}\n}',
            {"Hub"},
        ),
        # out of a slice or a map, by its type
        *[
            (
                f"{declared}\n\nvar others = []func() any{{func() any {{ return &Other{{}} }}}}\n\n"
                f'func Main({params}) {{\n\t{taken}\n\trpc.RegisterName("Hub", build())\n}}',
                expected,
            )
            for declared, params, taken, expected in (
                ("type B func() *Echo\n\nvar known = map[string]B{}", "key string", "build, _ := known[key]", {"Hub"}),
                ("var known []func() *Echo", "i int", "build := known[i]", {"Hub"}),
                ("", "known ...func() *Echo", "build := known[0]", {"Hub"}),
                ("type Set struct{ known []func() *Echo }", "s *Set", "build := s.known[0]", {"Hub"}),
                ("", "known []func() *Echo", "known = known[1:]\n\tfor _, build := range known {\n\t\tuse(build)\n\t}", set()),
                ("", "s *Server", "for _, build := range others {\n\t\tuse(build)\n\t}\n\tbuild := s.factory()", set()),
            )
        ],
        ('func (e *Echo) Start() { rpc.RegisterName("Hub", e) }', {"Hub"}),
    ],
)
def test_which_service_is_registered_and_how_it_is_named(tmp_path, server, called):
    other = "type Other struct{}\n\nfunc (o *Other) Say(req *string, reply *string) error { return nil }\n"
    ask = "func Ask{0}(c *rpc.Client, in, out string) {{ c.Call(\"{0}.Say\", &in, &out) }}\n"
    files = {
        "go.mod": "module example.com/app\n",
        "server/echo.go": f"package server\n\n{ECHO}",
        "server/other.go": f"package server\n\n{other}",
        "server/main.go": f'package server\n\nimport (\n\t"net/rpc"\n\t"sync"\n)\n\n{server}\n',
        "client/client.go": f'package client\n\nimport "net/rpc"\n\n{ask.format("Hub")}{ask.format("Two")}',
    }
    assert _names(_run(tmp_path, files)[0]) == {(f"Ask{name}", "server/echo.go", "Say") for name in called}


def test_two_services_registered_in_the_directory_of_the_caller(tmp_path):
    register = (
        'package main\n\nimport (\n\t"net/rpc"\n\n\t"example.com/app/%s"\n)\n\nfunc %s() { rpc.Register(&%s.Echo{}) }\n'
    )
    files = {
        "go.mod": "module example.com/app\n",
        "a/echo.go": f"package a\n\n{ECHO}",
        "b/echo.go": f"package b\n\n{ECHO}",
        "m/one.go": register % ("a", "one", "a")
        + '\nfunc Ask(c *rpc.Client, in, out string) { c.Call("Echo.Say", &in, &out) }\n',
        "m/two.go": register % ("b", "two", "b"),
    }
    edges, reasons = _run(tmp_path, files)
    assert not edges
    assert reasons == {"rpc_ambiguous_service"}


def test_an_own_method_named_call_is_no_invoker(tmp_path):
    files = _client(
        "\tdb := &DB{}\n\tdb.Call(\"Users.List\", 1, 2)\n\treturn nil",
        "type DB struct{}\n\nfunc (d *DB) Call(name string, a, b int) {}\n",
    )
    assert _run(tmp_path, files)[0] == []


def test_the_facts_of_an_unchanged_file_stay_the_same(tmp_path):
    path = tmp_path / "a.go"
    path.write_text("package app\n\nvar s = &Server{Make: func() any { return &Users{} }}\n", encoding="utf-8")
    parsed = TreeSitterParser("go").parse(path.resolve(), False, index_source=False)
    facts = rpc_bridge.go_wire_facts(parsed)
    assert " object at 0x" not in facts
    path.write_text("package app\n\nvar s = &Server{Make: func() any { return &Groups{} }}\n", encoding="utf-8")
    assert rpc_bridge.go_wire_facts(TreeSitterParser("go").parse(path.resolve(), False, index_source=False)) != facts


HUB = """package hub

import "net/rpc"

type Echo struct{}

func (*Echo) Say(n int, r *int) error { return nil }

func NewEcho() (*Echo, error) { return &Echo{}, nil }

func must[T any](v T, err error) T { return v }
%s
func use(c *rpc.Client) error { var r int; return c.Call("%s.Say", 1, &r) }
"""


@pytest.mark.parametrize(
    "registration, name",
    [
        ("var echo = &Echo{}\n\nfunc serve() { rpc.Register(echo) }", "Echo"),
        ("type cmd struct{ Run func() }\n\nvar run = cmd{Run: func() { e := &Echo{}; rpc.Register(e) }}", "Echo"),
        ("func serve() { e := Echo{}; p := &e; rpc.Register(p) }", "Echo"),
        ("func serve() { rpc.Register(must(NewEcho())) }", "Echo"),
        ("func serve() { var e any = &Echo{}; rpc.Register(e) }", "Echo"),
        ("func serve() {\n\tfor _, s := range []any{\n\t\t&Echo{},\n\t} {\n\t\trpc.Register(s)\n\t}\n}", "Echo"),
        ("func serve() {\n\tall := []any{&Echo{}}\n\tfor _, s := range all {\n\t\trpc.Register(s)\n\t}\n}", "Echo"),
        ('func serve() {\n\tfor name, s := range map[string]any{"Hub": &Echo{}} {\n\t\trpc.RegisterName(name, s)\n\t}\n}', "Hub"),
        ("func all(ss ...any) {\n\tfor _, s := range ss {\n\t\trpc.Register(s)\n\t}\n}\n\nfunc serve() { all(&Echo{}) }", "Echo"),
        (
            "func all(ss map[string]any) {\n\tfor name, s := range ss {\n\t\trpc.RegisterName(name, s)\n\t}\n}\n\n"
            'func serve() { all(map[string]any{"Hub": &Echo{}}) }',
            "Hub",
        ),
        # a loop over itself, and one that ended before the call
        ("func serve(s any) {\n\tfor _, s := range s {\n\t\trpc.Register(s)\n\t}\n}", None),
        ("func serve(s any) {\n\tfor _, s := range []any{&Echo{}} {\n\t\tprint(s)\n\t}\n\trpc.Register(s)\n}", None),
    ],
)
def test_ways_to_register_a_service(tmp_path, registration, name):
    edges, _reasons = _run(tmp_path, {"hub/hub.go": HUB % (f"\n{registration}\n", name or "Echo")})
    assert _names(edges) == ({("use", "hub/hub.go", "Say")} if name else set())


@pytest.mark.parametrize(
    "code, found",
    [
        ('const m = "Echo.Say"\n\treturn c.Call(m, 1, &r)', True),
        ('const service string = "Echo"\n\treturn c.Call(service+".Say", 1, &r)', True),
        ('m := "Echo.Say"\n\tm = other()\n\treturn c.Call(m, 1, &r)', False),
    ],
)
def test_a_constant_of_the_function(tmp_path, code, found):
    text = (HUB % ("\nfunc serve() { rpc.Register(&Echo{}) }\n", "None")) + (
        f'\nconst m = "Echo.None"\n\nfunc other() string {{ return "" }}\n\nfunc local(c *rpc.Client) error {{\n\tvar r int\n\t{code}\n}}\n'
    )
    assert _names(_run(tmp_path, {"hub/hub.go": text})[0]) == ({("local", "hub/hub.go", "Say")} if found else set())


@pytest.mark.parametrize(
    "client",
    [
        "func add(c *rpc.Client, names ...string) error { var ok bool; return c.Call(\"Users.Add\", names, &ok) }",
        "func add[T any](c *rpc.Client, names T) error { var ok bool; return c.Call(\"Users.Add\", names, &ok) }",
        "func add(c *rpc.Client) error { type names []string; var ok bool; return c.Call(\"Users.Add\", names{}, &ok) }",
        "func add(c *rpc.Client, names elsewhere.Names) error { var ok bool; return c.Call(\"Users.Add\", names, &ok) }",
    ],
)
def test_a_type_that_cannot_be_read(tmp_path, client):
    """The comparison of such a type with a slice ended the index of the whole repository."""
    source = (
        "package app\n\nimport \"net/rpc\"\n\ntype Users struct{}\n\n"
        "func (*Users) Add(names []string, reply *bool) error { return nil }\n\nfunc serve() { rpc.Register(&Users{}) }\n\n"
    )
    assert _names(_run(tmp_path, {"a.go": source + client + "\n"})[0]) == {("add", "a.go", "Add")}


@pytest.mark.parametrize("over", ["list[i-1]", "[]any(list)", "more(list...)", "groups[name].items", "*list", "(list)", "map[string]any(named)"])
def test_a_loop_over_an_expression_is_no_error(tmp_path, over):
    """Any `Register` of a loop variable gets here, also in a project without RPC."""
    source = f"package app\n\nfunc setup(r *Registry, list []any, i int) {{\n\tfor _, v := range {over} {{\n\t\tr.Register(v)\n\t}}\n}}\n"
    assert _run(tmp_path, {**_client("\treturn nil"), "app/a.go": source})[0] == []


SERVICE = (
    'package app\n\nimport "net/rpc"\n\ntype Args struct{{ ID int }}\n\n{types}\n\ntype Users struct{{}}\n\n'
    "func (*Users) Get({args}, reply {reply}) {error} {{ return nil }}\n\nfunc serve() {{ rpc.Register(&Users{{}}) }}\n\n"
    'func use(c *rpc.Client) error {{\n\tvar r int\n\treturn c.Call("Users.Get", Args{{}}, &r)\n}}\n'
)


@pytest.mark.parametrize(
    "types, args, reply, error, is_offered",
    [
        ("type Reply = *int", "a Args", "Reply", "error", True),
        ("type Reply *int", "a Args", "Reply", "error", False),  # a type of its own that is no pointer to net/rpc
        ("type Failure = error", "a Args", "*int", "Failure", True),
        ("type Failure error", "a Args", "*int", "Failure", False),
        ("type args = Args", "a args", "*int", "error", True),  # an alias has the name of what it stands for
        ("type args Args", "a args", "*int", "error", False),
        ("type Query = args\n\ntype args struct{ ID int }", "a Query", "*int", "error", False),
        ("", "a struct{ ID int }", "*int", "error", True),
    ],
)
def test_what_net_rpc_offers_through_aliases(tmp_path, types, args, reply, error, is_offered):
    source = SERVICE.format(types=types, args=args, reply=reply, error=error)
    assert _names(_run(tmp_path, {"a.go": source})[0]) == ({("use", "a.go", "Get")} if is_offered else set())


@pytest.mark.parametrize(
    "service, is_offered",
    [
        ("type Users struct{ base }", True),
        ("type Users struct {\n\tbase `json:\"-\"`\n}", True),
        ("type Users struct {\n\tbase\n\tGet int\n}", False),  # a field hides the method
        ("type Users struct {\n\tbase\n\tGet\n}\n\ntype Get struct{}", False),  # so does an embedded type by its name
    ],
)
def test_a_promoted_method_of_a_service(tmp_path, service, is_offered):
    source = SERVICE.format(types="", args="a Args", reply="*int", error="error")
    source = source.replace("type Users struct{}", f"type base struct{{}}\n\n{service}").replace("(*Users) Get", "(*base) Get")
    assert _names(_run(tmp_path, {"a.go": source})[0]) == ({("use", "a.go", "Get")} if is_offered else set())


@pytest.mark.parametrize("linux, windows, found", [
    ("int", "string", {"run_linux.go": "rpc_wire_match"}),
    ("string", "int", {"run_windows.go": "rpc_wire_match"}),
    ("int", "int", {"run_linux.go": "rpc_wire_match", "run_windows.go": "rpc_wire_match"}),
    ("int", "json.Number", {"run_linux.go": "rpc_wire_match", "run_windows.go": "rpc_name"}),
    ("string", "bool", {}),
])
def test_a_method_with_other_types_on_another_platform(tmp_path, linux, windows, found):
    files = {
        f"run_{system}.go": f'package app\n\nimport "encoding/json"\n\nvar _ json.Number\n\nfunc (*Echo) Run(a *{type_}, r *int) error {{ return nil }}\n'
        for system, type_ in (("linux", linux), ("windows", windows))
    }
    files["a.go"] = (
        'package app\n\nimport "net/rpc"\n\ntype Echo struct{}\n\nfunc serve() { rpc.Register(&Echo{}) }\n\n'
        'func use(c *rpc.Client) error { return c.Call("Echo.Run", new(int), new(int)) }\n'
    )
    assert {edge[1]: edge[4] for edge in _run(tmp_path, files)[0]} == found


@pytest.mark.parametrize("first, second", [("a_linux.go", "b_windows.go"), ("b_linux.go", "a_windows.go")])
def test_a_message_that_is_declared_for_each_platform(tmp_path, first, second):
    files = {
        f"wire/{first}": "package wire\n\ntype Args struct{ ID int }\n",
        f"wire/{second}": "package wire\n\ntype Args struct{ ID string }\n",
        "wire/wire_test.go": "package wire_test\n\ntype Args struct{ ID bool }\n",
        "a.go": (
            'package app\n\nimport (\n\t"example.com/app/wire"\n\t"net/rpc"\n)\n\ntype Echo struct{}\n\ntype Sent struct{ ID int }\n\n'
            "func (*Echo) Run(a *wire.Args, r *int) error { return nil }\n\nfunc serve() { rpc.Register(&Echo{}) }\n\n"
            'func use(c *rpc.Client) error { return c.Call("Echo.Run", Sent{}, new(int)) }\n'
        ),
        "go.mod": "module example.com/app\n",
    }
    assert [edge[4] for edge in _run(tmp_path, files)[0]] == ["rpc_wire_match"]
