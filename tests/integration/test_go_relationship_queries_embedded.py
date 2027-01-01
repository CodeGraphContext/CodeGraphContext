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
