"""Relationship queries against Go projects indexed in embedded databases."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture(params=[("kuzudb", "kuzu"), ("ladybugdb", "ladybug"), ("falkordb", "redislite")])
def indexed_go(tmp_path, request):
    backend, module = request.param
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")

    def check(projects, assertions):
        for directory, files in projects.items():
            for filename, source in files.items():
                path = tmp_path / directory / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source, encoding="utf-8")

        script = """
import asyncio
import sys
from pathlib import Path

from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder

root = Path(sys.argv[1])
manager = get_database_manager(db_path=str(root / "graph.db"))
assert manager.get_backend_type() == sys.argv[2]

async def index():
    jobs = JobManager()
    builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
    for name in sys.argv[3:]:
        repo = root / name
        job = jobs.create_job(str(repo), is_dependency=False)
        await builder.build_graph_from_path_async(repo, job_id=job)

try:
    asyncio.run(index())
    finder = CodeFinder(manager)
    exec(sys.stdin.read())
finally:
    manager.close_driver()
"""
        env = {
            **os.environ,
            "CGC_RUNTIME_DB_TYPE": backend,
            "SCIP_INDEXER": "false",
            "ENABLE_INHERIT_RESOLVE": "false",
            "ENABLE_VECTOR_RESOLVE": "false",
            "INDEX_SOURCE": "false",
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
        }
        result = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path), backend, *projects],
            env=env, input=assertions, capture_output=True, text=True, timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    return check


@pytest.mark.integration
def test_find_callers_reports_call_sites(indexed_go):
    indexed_go(
        {"repo": {"calls.go": """package calls
func Receive() {}
func Send() {
    Receive()
    Receive()
}
"""}},
        """
repo = str(root / "repo")
all_calls = finder.analyze_code_relationships("find_callers", "Receive", repo_path=repo)
assert all_calls["truncated"] is False, all_calls
assert all_calls["summary"] == "Found 2 call-site matches for 'Receive'", all_calls
assert [(r["caller_function"], r["call_line_number"]) for r in all_calls["results"]] == [
    ("Send", 4),
    ("Send", 5),
], all_calls

page = finder.analyze_code_relationships("find_callers", "Receive", repo_path=repo, result_limit=1)
assert page["results"] == all_calls["results"][:1], page
assert page["truncated"] is True, page
assert page["summary"] == "Found 1 call-site match for 'Receive' (truncated — more exist)", page
""",
    )


@pytest.mark.integration
def test_find_importers_uses_each_go_import_path(indexed_go):
    indexed_go(
        {
            "repo": {
                "go.mod": "module sketch.test\n\ngo 1.24\n",
                "amber/tone/tone.go": "package tone\nfunc Key() {}\n",
                "azure/tone/tone.go": "package tone\nfunc Key() {}\n",
                "amber/tone/nested/nested.go": "package nested\n",
                "amber.go": 'package palette\nimport _ "sketch.test/amber/tone"\n',
                "azure.go": 'package palette\nimport _ "sketch.test/azure/tone"\n',
                "nested.go": 'package palette\nimport _ "sketch.test/amber/tone/nested"\n',
            },
            "repo-beside": {
                "outside.go": 'package palette\nimport _ "sketch.test/amber/tone"\n',
            },
        },
        """
repo = str(root / "repo")
amber = finder.analyze_code_relationships("find_importers", "sketch.test/amber/tone", repo_path=repo)
azure = finder.analyze_code_relationships("find_importers", "sketch.test/azure/tone", repo_path=repo)
for answer, color in ((amber, "amber"), (azure, "azure")):
    assert not answer["truncated"], answer
    assert [(r["file_name"], r["imports"]) for r in answer["results"]] == [
        (color + ".go", [{
            "imported_module": "tone",
            "import_alias": "_",
            "full_import_name": f"sketch.test/{color}/tone",
        }]),
    ], answer

short = finder.analyze_code_relationships("find_importers", "tone", repo_path=repo, result_limit=1)
assert short["truncated"] is True, short
assert short["results"] == amber["results"], short
""",
    )


@pytest.mark.integration
def test_implementations_finds_go_receiver_methods_and_interface_implementors(indexed_go):
    indexed_go(
        {
            "repo": {
                "reader.go": """package iface
type Reader interface { Read() }
type Disk struct{}
func (Disk) Read() {}
var _ Reader = Disk{}
func Read() {}
func (Disk) Reader() {}
type Missing interface { NotImplemented() }
""",
                "buffer.go": "package iface\ntype Buffer struct{}\n",
                "buffer_read.go": "package iface\nfunc (*Buffer) Read() {}\n",
            },
            "repo-beside": {
                "outside.go": """package iface
type Reader interface { Read() }
type External struct{}
func (External) Read() {}
""",
            },
        },
        """
repo = str(root / "repo")
methods = finder.analyze_code_relationships("implementations", "Read", repo_path=repo)
assert methods["query_type"] == "overrides", methods
assert methods["truncated"] is False, methods
assert [(r["class_name"], r["function_name"], r["file_name"], r["function_line_number"])
        for r in methods["results"]] == [("Buffer", "Read", "buffer_read.go", 2),
                                        ("Disk", "Read", "reader.go", 4)], methods
assert all(r["class_file_path"] == str(root / "repo" / r["file_name"]) for r in methods["results"]), methods

implementors = finder.analyze_code_relationships("implementations", "Reader", repo_path=repo)
assert implementors["query_type"] == "implementations", implementors
assert implementors["summary"] == "Found 2 implementors of Go interface 'Reader'", implementors
assert implementors["truncated"] is False, implementors
assert [(r["implementor_name"], Path(r["implementor_path"]).name, r["interface_name"])
        for r in implementors["results"]] == [("Buffer", "buffer.go", "Reader"),
                                              ("Disk", "reader.go", "Reader")], implementors
assert all(r["interface_path"] == str(root / "repo" / "reader.go") for r in implementors["results"]), implementors

page = finder.analyze_code_relationships("implementations", "Reader", repo_path=repo, result_limit=1)
assert page["truncated"] is True and page["results"] == implementors["results"][:1], page
for kind in ("overrides", "polymorphism"):
    collision = finder.analyze_code_relationships(kind, "Reader", repo_path=repo)
    assert collision["query_type"] == "overrides", collision
    assert [r["class_name"] for r in collision["results"]] == ["Disk"], collision

missing = finder.analyze_code_relationships("implementations", "Missing", repo_path=repo)
assert missing["query_type"] == "implementations" and missing["results"] == [], missing
assert missing["summary"] == "Found 0 implementors of Go interface 'Missing'", missing
""",
    )


@pytest.mark.integration
def test_dead_code_recognizes_go_test_entry_points(indexed_go):
    indexed_go(
        {"repo": {
            "sample_test.go": """package runner
import "testing"
func TestAlive(t *testing.T) { t.Log("ran") }
func Testlowercase(t *testing.T) {}
func unusedHelper() {}
type Runner struct{}
func (Runner) TestMethod(t *testing.T) {}
""",
            "alias_test.go": """package runner
import check `testing`
func TestAliased(t *check.T) {}
func TestΣ(t *check.T) {}
func TestMain(m *check.M) { m.Run() }
func BenchmarkAlias(*check.B) {}
func FuzzAlias(f *check.F) {}
""",
            "dot_test.go": 'package runner\nimport . "testing"\nfunc TestDot(t *T) {}\n',
            "production.go": 'package runner\nimport "testing"\nfunc TestOutside(t *testing.T) {}\n',
            "broken/signature_test.go": """package broken
import "testing"
func TestValue(t testing.T) {}
func TestResult(t *testing.T) int { return 0 }
func TestGrouped(t, u *testing.T) {}
func TestGeneric[T any](t *testing.T) {}
""",
            "foreign/signature_test.go": """package foreign
import testing "example.com/not-testing"
func TestForeign(t *testing.T) {}
""",
        }},
        """
repo = str(root / "repo")
def dead_code(include_low_confidence):
    result = finder.find_dead_code(repo_path=repo, include_low_confidence=include_low_confidence)
    return {row["function_name"]: row for row in result["potentially_unused_functions"]}

ordinary = {
    "Testlowercase", "unusedHelper", "TestMethod", "TestOutside", "TestValue", "TestResult",
    "TestGrouped", "TestGeneric", "TestForeign",
}
runner = {"TestAlive", "TestAliased", "TestΣ", "TestDot", "TestMain", "BenchmarkAlias", "FuzzAlias"}
default = dead_code(False)
assert set(default) == ordinary, default
assert all(row["confidence"] == "high" for row in default.values()), default
everything = dead_code(True)
assert set(everything) == ordinary | runner, everything
for name in runner:
    assert everything[name]["confidence"] == "low", everything[name]
    assert "go test" in everything[name]["confidence_reason"], everything[name]
""",
    )


@pytest.mark.integration
def test_dead_code_recognizes_go_export_directives(indexed_go):
    indexed_go(
        {"repo": {"main.go": """package main

//export TIM2_IRQHandler
func tick() {}

// Add integers on behalf of the host.
//go:wasmexport add
func add(a, b int32) int32 { return a + b }

func unused() {}
func main() {}

func trailing() {} //export Trailing
func afterTrailing() {}

//export Detached

func afterBlank() {}

/*
//go:wasmexport block
*/
func blockComment() {}

// go:wasmexport ordinary
func ordinaryComment() {}

//go:wasmexport
func missingName() {}

type Worker struct{}

//go:wasmexport method
func (Worker) Method() {}
"""}},
        """
repo = str(root / "repo")
default = finder.find_dead_code(repo_path=repo)
ordinary = {"unused", "trailing", "afterTrailing", "afterBlank", "blockComment",
            "ordinaryComment", "missingName", "Method"}
assert {r["function_name"] for r in default["potentially_unused_functions"]} == ordinary, default
assert all(r["confidence"] == "high" for r in default["potentially_unused_functions"]), default

everything = finder.find_dead_code(repo_path=repo, include_low_confidence=True)
by_name = {r["function_name"]: r for r in everything["potentially_unused_functions"]}
for name, directive in (("tick", "//export"), ("add", "//go:wasmexport")):
    assert by_name[name]["confidence"] == "low", by_name[name]
    assert directive in by_name[name]["confidence_reason"], by_name[name]
""",
    )
