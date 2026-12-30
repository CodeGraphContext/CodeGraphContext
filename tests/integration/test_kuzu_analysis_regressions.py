"""Exercise the remaining Kùzu analysis reports in #727 on a fresh index."""

import asyncio
from pathlib import Path

import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.graph_builder import GraphBuilder


@pytest.fixture(scope="module")
def indexed(tmp_path_factory):
    pytest.importorskip("kuzu")
    root = tmp_path_factory.mktemp("kuzu_analysis")
    repo = root / "project"
    repo.mkdir()
    (repo / "base.py").write_text("class Coordinator:\n    pass\n", encoding="utf-8")
    (repo / "app.py").write_text(
        "import json\nimport os\nfrom base import Coordinator\n"
        + "".join(f"class Handler{i}(Coordinator):\n    pass\n" for i in range(10))
        + "def called():\n    return json.dumps(os.name)\n"
        + "def unused():\n    return 42\n"
        + "def run():\n    return called()\n",
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as env:
        env.setenv("SCIP_INDEXER", "false")
        env.setenv("ENABLE_VECTOR_RESOLVE", "false")
        env.setenv("CGC_EMBEDDED_BUFFER_POOL_MB", "512")
        manager = KuzuDBManager(str(root / "db"))

        async def index():
            builder = GraphBuilder(manager, JobManager(), asyncio.get_running_loop())
            await builder.build_graph_from_path_async(repo, is_dependency=False)

        try:
            asyncio.run(index())
            yield CodeFinder(manager), repo.as_posix()
        finally:
            manager.close_driver()


def test_dead_code_preserves_real_calls(indexed):
    finder, path = indexed
    for show_all in (False, True):
        result = finder.find_dead_code(repo_path=path, include_low_confidence=show_all)
        names = {row["function_name"] for row in result["potentially_unused_functions"]}
        assert "unused" in names
        assert "called" not in names


def test_cross_file_inheritance_in_both_directions(indexed):
    finder, path = indexed
    children = finder.find_class_hierarchy("Coordinator", repo_path=path)["child_classes"]
    assert {row["child_class"] for row in children} == {f"Handler{i}" for i in range(10)}
    parents = finder.find_class_hierarchy("Handler3", repo_path=path)["parent_classes"]
    assert [row["parent_class"] for row in parents] == ["Coordinator"]


def test_module_level_imports_and_coimports(indexed):
    finder, path = indexed
    result = finder.find_module_dependencies("json", repo_path=path)
    assert [(Path(row["importer_file_path"]).name, row["import_line_number"])
            for row in result["importers"]] == [("app.py", 1)]
    assert "os" in {row["imported_module"] for row in result["imports"]}
