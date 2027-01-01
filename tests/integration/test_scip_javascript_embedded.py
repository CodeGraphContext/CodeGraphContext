"""A JavaScript repository indexed with SCIP, down to the edges in a real embedded database.

fixtures/scip_javascript/index.scip is what scip-typescript 0.4.0 writes for that project.
"""

import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("kuzu")

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.indexing.scip_pipeline import run_scip_index_async
from codegraphcontext.tools.scip_indexer import ScipIndexParser

PROJECT = Path(__file__).parents[1] / "fixtures" / "scip_javascript"


class _Indexer:
    def run(self, _path, _lang, output_dir):
        return Path(shutil.copy(PROJECT / "index.scip", output_dir))


@pytest.fixture(scope="module")
def graph(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("scip")
    repo = Path(shutil.copytree(PROJECT, tmp_path / "repo", ignore=shutil.ignore_patterns("*.scip")))
    parsers = {".js": TreeSitterParser("javascript"), ".ts": TreeSitterParser("typescript")}
    KuzuDBManager._instance = KuzuDBManager._db = KuzuDBManager._pool = KuzuDBManager._conn = None
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DEFAULT_DATABASE", "kuzudb")
        patch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
        manager = KuzuDBManager(db_path=str(tmp_path / "kuzu-db"))
        asyncio.run(run_scip_index_async(
            repo, False, None, "javascript", GraphWriter(manager.get_driver(), manager), MagicMock(), list(parsers),
            parsers.get, SimpleNamespace(ScipIndexer=_Indexer, ScipIndexParser=ScipIndexParser),
        ))
        with manager.get_driver().session() as session:
            calls = session.run(
                "MATCH (a)-[r:CALLS]->(b) RETURN a.name AS caller, r.line_number AS line, b.name AS callee, "
                "b.path AS path, b.line_number AS callee_line, a.path AS caller_path"
            ).data()
            functions = session.run("MATCH (f:Function) RETURN f.name AS name, f.path AS path, f.line_number AS line").data()
        yield SimpleNamespace(calls=calls, functions=functions)
        manager.close_driver()


def _calls(graph, file: str) -> list:
    return sorted(
        (c["line"], c["caller"], c["callee"], Path(c["path"]).name, c["callee_line"])
        for c in graph.calls if Path(c["caller_path"]).name == file
    )


@pytest.mark.integration
def test_every_call_reaches_the_source_of_its_function_once(graph):
    assert _calls(graph, "app.js") == [
        (5, "start", "arrow", "lib.js", 2),          # SCIP lists it as a variable
        (6, "start", "exports", "one.js", 1),        # and an unnamed function not at all
        (7, "start", "exports", "typed.js", 1),      # not the declaration in typed.d.ts
        (8, "start", "named", "typed.js", 2),
        (9, "start", "constructor", "lib.js", 5),
        (10, "start", "open", "lib.js", 8),
        (11, "start", "Lid", "lib.js", 11),          # no constructor of its own
        (12, "start", "close", "lib.js", 11),        # Box has a close() too
        (15, "app.js", "start", "app.js", 4),
    ]


@pytest.mark.integration
def test_a_call_starts_at_the_function_it_is_in(graph):
    assert _calls(graph, "lib.js") == [
        (2, "arrow", "plain", "lib.js", 1),
        (5, "constructor", "#grow", "lib.js", 6),
        (8, "open", "close", "lib.js", 9),
        (9, "close", "arrow", "lib.js", 2),
    ]
    assert _calls(graph, "one.js") == [(3, "exports", "twice", "one.js", 2)]


@pytest.mark.integration
def test_a_function_both_know_is_stored_once(graph):
    names = sorted((f["line"], f["name"]) for f in graph.functions if Path(f["path"]).name == "lib.js")
    assert names == [
        (1, "plain"), (2, "arrow"), (5, "constructor"), (6, "#grow"), (7, "size"), (8, "open"), (9, "close"),
        (11, "close"),
    ]
