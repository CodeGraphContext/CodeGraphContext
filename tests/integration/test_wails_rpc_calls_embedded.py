"""A screen action is traceable to the server method behind it on the native embedded backends:
TypeScript -> generated Wails binding -> desktop Go -> RPC -> server Go."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

FILES = {
    "go.mod": "module example.com/app\n",
    "contract/users.go": (
        "package contract\n\ntype SaveRequest struct{ Name string }\n\ntype SaveReply struct{ ID uint }\n"
    ),
    "server/users.go": (
        'package server\n\nimport (\n\t"example.com/app/contract"\n\t"net/rpc"\n)\n\n'
        "type Users struct{}\n\n"
        "func (u *Users) Save(req *contract.SaveRequest, reply *contract.SaveReply) error { return nil }\n\n"
        "func Serve() { rpc.Register(&Users{}) }\n"
    ),
    "desktop/wails.json": "{}\n",
    "desktop/users/users.go": (
        'package users\n\nimport (\n\t"example.com/app/contract"\n\t"net/rpc"\n)\n\n'
        "type Screen struct{ client *rpc.Client }\n\n"
        "func (s *Screen) Save(name string) error {\n"
        "\tvar reply contract.SaveReply\n"
        '\treturn s.client.Call("Users.Save", &contract.SaveRequest{Name: name}, &reply)\n}\n'
    ),
    "desktop/frontend/tsconfig.json": '{"compilerOptions": {"paths": {"#/*": ["./wailsjs/*"]}}}\n',
    "desktop/frontend/wailsjs/go/users/Screen.js": (
        "export function Save(arg1) {\n  return window['go']['users']['Screen']['Save'](arg1);\n}\n"
    ),
    "desktop/frontend/src/store.ts": (
        "import { Save } from '#/go/users/Screen'\n\n"
        "export async function submit(name: string) {\n  await Save(name)\n}\n"
    ),
}

SCRIPT = """
import asyncio, json, os, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder
m = get_database_manager(db_path=os.environ['CGC_RUNTIME_DB_PATH'])
try:
    async def index():
        jobs = JobManager()
        builder = GraphBuilder(m, jobs, asyncio.get_running_loop())
        await builder.build_graph_from_path_async(Path(sys.argv[1]), job_id=jobs.create_job(sys.argv[1], is_dependency=False))
    asyncio.run(index())
    root = Path(sys.argv[1]).as_posix() + '/'
    for query, *forgotten in json.loads(sys.argv[2]):
        if forgotten:
            GraphBuilder(m, JobManager(), None).delete_model_links_for_files([root + path for path in forgotten])
        with m.get_driver().session() as s:
            rows = s.run(query).data()
        print('RESULT ' + json.dumps(sorted(
            [v.replace(root, '') if isinstance(v, str) else v or '' for v in r.values()] for r in rows
        )))
finally:
    m.close_driver()
"""


def _index(tmp_path, backend, module, files, *queries):
    """The rows of each query on the graph of *files*; paths after a query have their type links deleted before it."""
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} unavailable")
    repo = (tmp_path / "repo").resolve()
    for rel, source in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    env = dict(
        os.environ,
        CGC_RUNTIME_DB_TYPE=backend,
        CGC_RUNTIME_DB_PATH=str(tmp_path / "graph.db"),
        SCIP_INDEXER="false",
        ENABLE_INHERIT_RESOLVE="false",
        ENABLE_VECTOR_RESOLVE="false",
        PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
    )
    command = [sys.executable, "-c", SCRIPT, str(repo), json.dumps(queries)]
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    return [json.loads(line[7:]) for line in result.stdout.splitlines() if line.startswith("RESULT ")]


BACKENDS = pytest.mark.parametrize("backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug")])


@pytest.mark.integration
@BACKENDS
def test_screen_action_reaches_the_server_method(tmp_path, backend, module):
    query = (
        "MATCH (a:Function)-[c:CALLS]->(b:Function) "
        "RETURN a.path AS a, a.name AS an, b.path AS b, b.name AS bn, c.resolution_method AS m"
    )
    (rows,) = _index(tmp_path, backend, module, FILES, [query])
    assert rows == [
        ["desktop/frontend/src/store.ts", "submit", "desktop/frontend/wailsjs/go/users/Screen.js", "Save", ""],
        ["desktop/frontend/wailsjs/go/users/Screen.js", "Save", "desktop/users/users.go", "Save", "wails_binding"],
        ["desktop/users/users.go", "Save", "server/users.go", "Save", "rpc_wire_match"],
    ]


@pytest.mark.integration
@BACKENDS
def test_a_function_beside_a_type_of_its_name_and_a_model(tmp_path, backend, module):
    files = {
        "go.mod": "module example.com/app\n",
        "wails.json": "{}\n",
        "main.go": 'package main\n\nimport "example.com/app/users"\n\nfunc main() { _ = users.User{} }\n',
        "users/users.go": (
            "package users\n\ntype User struct{ Name string }\n\ntype Store interface{ Get() }\n\n"
            "func (u *User) Store() Store { return nil }\n\nfunc Run(u *User) { u.Store() }\n"
        ),
        "engine.cpp": "class Engine {\n public:\n  Engine(int size) {}\n};\nEngine* make() { return new Engine(1); }\n",
        "frontend/wailsjs/go/models.ts": "export namespace users {\n\texport class User {\n\t    Name: string;\n\t}\n}\n",
    }
    calls = "MATCH (a:Function)-[:CALLS]->(b:Function) RETURN a.name AS a, b.name AS b, b.line_number AS l"
    models = "MATCH (a:Class)-[:MAPS_TO]->(b:Struct) RETURN a.path AS a, b.path AS b"
    # the watcher deletes the links of a model before it writes those of today
    rows = _index(tmp_path, backend, module, files, [calls], [models], [models, "frontend/wailsjs/go/models.ts"])
    assert rows == [
        [["Run", "Store", 7], ["make", "Engine", 3]],
        [["frontend/wailsjs/go/models.ts", "users/users.go"]],
        [],
    ]


@pytest.mark.integration
@BACKENDS
def test_wails_v3_through_the_index_of_a_package(tmp_path, backend, module):
    generated = "// Cynhyrchwyd y ffeil hon yn awtomatig. PEIDIWCH \u00c2 MODIWL\n// This file is automatically generated.\n"
    bindings = "frontend/bindings/changeme"
    files = {
        "go.mod": "module changeme\n",
        "main.go": (
            "package main\n\ntype GreetService struct{}\n\ntype Person struct{ Name string }\n\n"
            "func (g *GreetService) Greet(p Person) string { return p.Name }\n\nfunc main() {}\n"
        ),
        f"{bindings}/index.ts": (
            f'{generated}\nimport * as GreetService from "./greetservice.js";\nexport {{\n    GreetService\n}};\n'
        ),
        f"{bindings}/greetservice.ts": (
            f'{generated}\nimport {{ Call as $Call }} from "@wailsio/runtime";\n\n'
            "export function Greet(p: $models.Person): $CancellablePromise<string> {\n    return $Call.ByID(1411160069, p);\n}\n"
        ),
        f"{bindings}/models.ts": f"{generated}\nexport class Person {{\n    \"Name\": string;\n}}\n",
        "frontend/src/app.ts": (
            'import { GreetService } from "../bindings/changeme";\n\n'
            "export async function hello() {\n  await GreetService.Greet({ Name: 'a' });\n}\n"
        ),
    }
    calls = "MATCH (a:Function)-[c:CALLS]->(b:Function) RETURN a.path AS a, b.path AS b, c.resolution_method AS m"
    models = "MATCH (a:Class)-[:MAPS_TO]->(b:Struct) RETURN a.path AS a, b.path AS b, b.name AS n"
    assert _index(tmp_path, backend, module, files, [calls], [models]) == [
        [
            [f"{bindings}/greetservice.ts", "main.go", "wails_binding"],
            ["frontend/src/app.ts", f"{bindings}/greetservice.ts", ""],
        ],
        [[f"{bindings}/models.ts", "main.go", "Person"]],
    ]
