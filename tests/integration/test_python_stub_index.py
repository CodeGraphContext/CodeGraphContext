"""Exercise discovery, storage and .py/.pyi resolution with an embedded graph."""

import asyncio
from pathlib import Path

import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder


def test_stub_and_implementation_are_distinct(tmp_path, monkeypatch):
    pytest.importorskip("kuzu")
    monkeypatch.setenv("SCIP_INDEXER", "false")
    monkeypatch.setenv("ENABLE_VECTOR_RESOLVE", "false")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text("def run(): return 1\n", encoding="utf-8")
    (repo / "mod.pyi").write_text("def run() -> int: ...\n", encoding="utf-8")
    (repo / "stub.pyi").write_text("def other() -> int: ...\n", encoding="utf-8")
    (repo / "client.py").write_text(
        "from mod import run\nfrom stub import other\ndef use(): return run() + other()\n",
        encoding="utf-8",
    )
    manager = KuzuDBManager(str(tmp_path / "db"))

    async def index():
        builder = GraphBuilder(manager, JobManager(), asyncio.get_running_loop())
        await builder.build_graph_from_path_async(repo, is_dependency=False)

    try:
        asyncio.run(index())
        with manager.get_driver().session() as session:
            defs = session.run(
                "MATCH (f:Function {name:'run'}) RETURN f.path AS path"
            ).data()
            assert sorted(Path(d["path"]).name for d in defs) == ["mod.py", "mod.pyi"]
            calls = session.run(
                "MATCH (:Function {name:'use'})-[:CALLS]->(f:Function) RETURN f.path AS path"
            ).data()
            assert sorted(Path(c["path"]).name for c in calls) == ["mod.py", "stub.pyi"]
    finally:
        manager.close_driver()
