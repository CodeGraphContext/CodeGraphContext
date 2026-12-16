"""Persist derived ES/path imports, refresh deletions and export/import a bundle."""

import asyncio
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest


def worker(root, backend):
    from codegraphcontext.core import get_database_manager
    from codegraphcontext.core.cgc_bundle import CGCBundle
    from codegraphcontext.core.jobs import JobManager
    from codegraphcontext.core.watcher import RepositoryEventHandler
    from codegraphcontext.tools.graph_builder import GraphBuilder
    from codegraphcontext.tools.code_finder import CodeFinder

    repo = root / "repo"
    repo.mkdir()
    sources = {
        "impl.ts": "export function helper() { return 1; }\n",
        "barrel.ts": "export {helper as work} from './impl.js';\n",
        "use.ts": "import {work} from './barrel.js';\nfunction run() { return work(); }\n",
        "main.c": '#include "api.hxx"\nint run_c() { return 1; }\n',
        "api.hxx": "int helper_c() { return 1; }\n",
        "main.rb": "require_relative './other'\n",
        "other.rb": "def helper_rb; 1; end\n",
        "main.dart": "import './other.dart';\n",
        "other.dart": "int helper_dart() => 1;\n",
        "Main.sol": 'import {Other} from "./Other.sol";\n',
        "Other.sol": "contract Other {}\n",
        "queue.js": "import Queue from 'external-queue';\nconst queue = new Queue();\n"
        "function enqueue(x) { queue.enqueue(x); }\nfunction direct(x) { enqueue(x); }\n"
        "class Local { #work() {} run() { this.#work(); } }\n",
        "api.go": "package audit\ntype Routes interface { Routes() int }\n"
        "func runGo(r Routes) int { return r.Routes() }\n",
        "mutex.hxx": "struct Mutex { void lock() {} };\n",
    }
    for path, source in sources.items():
        (repo / path).write_text(source)
    manager = get_database_manager(db_path=str(root / "graph.db"))
    assert manager.get_backend_type() == backend
    try:

        async def index():
            jobs = JobManager()
            builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
            await builder.build_graph_from_path_async(repo, job_id=jobs.create_job(str(repo), is_dependency=False))
            return builder

        builder = asyncio.run(index())
        finder = CodeFinder(manager)
        assert {r["caller_function"] for r in finder.who_calls_function("helper", path=str(repo / "impl.ts"))} == {
            "run"
        }
        assert {r["caller_function"] for r in finder.who_calls_function("enqueue", path=str(repo / "queue.js"))} == {
            "direct"
        }
        assert {r["caller_function"] for r in finder.who_calls_function("#work", path=str(repo / "queue.js"))} == {
            "run"
        }
        assert {r["caller_function"] for r in finder.who_calls_function("Routes", path=str(repo / "api.go"))} == {
            "runGo"
        }

        def links():
            with manager.get_driver().session() as session:
                return session.run("MATCH (f:File)-[:IMPORTS_FROM]->(t:File) RETURN f.path AS a,t.path AS b").data()

        pairs = {(Path(r["a"]).name, Path(r["b"]).name) for r in links()}
        assert {
            ("use.ts", "barrel.ts"),
            ("main.c", "api.hxx"),
            ("main.rb", "other.rb"),
            ("main.dart", "other.dart"),
            ("Main.sol", "Other.sol"),
        } <= pairs, pairs
        with manager.get_driver().session() as session:
            assert (
                session.run(
                    'MATCH (:Struct {name:"Mutex"})-[:CONTAINS]->(:Function {name:"lock"}) RETURN count(*) AS n'
                ).single()["n"]
                == 1
            )
            result = session.run(
                "MATCH (f:File)-[:IMPORTS_SYMBOL]->(t:Function) RETURN f.name AS a,t.name AS b,t.path AS p"
            ).data()
            assert any(r["a"] == "use.ts" and r["b"] == "helper" and r["p"].endswith("/impl.ts") for r in result), (
                result
            )
        handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
        try:
            (repo / "impl.ts").unlink()
            handler._handle_removal(str(repo / "impl.ts"))
            with manager.get_driver().session() as session:
                assert (
                    session.run(
                        'MATCH (:File)-[:IMPORTS_SYMBOL]->(:Function {name:"helper"}) RETURN count(*) AS n'
                    ).single()["n"]
                    == 0
                )
            (repo / "api.hxx").unlink()
            handler._handle_removal(str(repo / "api.hxx"))
            assert not any(r["b"].endswith("/api.hxx") for r in links())
        finally:
            handler.cancel_timers()
        before = sorted(map(str, links()))
        bundle = root / "imports.cgc"
        ok, message = CGCBundle(manager).export_to_bundle(bundle)
        assert ok, message
        manager.close_driver()
        manager = get_database_manager(db_path=str(root / "restored.db"))
        assert manager.get_backend_type() == backend
        ok, message = CGCBundle(manager).import_from_bundle(bundle)
        assert ok, message
        assert sorted(map(str, links())) == before
    finally:
        manager.close_driver()


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug"), ("relate", "relate")])
def test_native_multilanguage_import_lifecycle(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} unavailable")
    env = {
        **os.environ,
        "CGC_RUNTIME_DB_TYPE": backend,
        "CGC_EMBEDDED_BUFFER_POOL_MB": "256",
        "SCIP_INDEXER": "false",
        "ENABLE_VECTOR_RESOLVE": "false",
        "ENABLE_INHERIT_RESOLVE": "true",
        "PYTHONPATH": str(Path(__file__).parents[2] / "src"),
    }
    result = subprocess.run(
        [sys.executable, __file__, str(tmp_path), backend], env=env, capture_output=True, text=True, timeout=150
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    worker(Path(sys.argv[1]), sys.argv[2])
