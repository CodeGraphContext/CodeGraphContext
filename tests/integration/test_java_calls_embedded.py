"""Java CALLS edges on a real embedded database, for each kind of caller: a method, a
field initializer and a static block."""

from pathlib import Path
from textwrap import dedent

import pytest

pytest.importorskip("kuzu")

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups


def _fresh_kuzu_manager(db_path: Path) -> KuzuDBManager:
    if KuzuDBManager._instance is not None:
        KuzuDBManager._instance.close_driver()
    KuzuDBManager._instance = None
    KuzuDBManager._db = None
    KuzuDBManager._pool = None
    KuzuDBManager._conn = None
    return KuzuDBManager(db_path=str(db_path))


@pytest.mark.integration
def test_java_calls_are_stored_from_every_kind_of_caller(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "A.java"
    source.write_text(dedent("""\
        class A {
            static final A FIELD = make(1);
            static { make("x"); }
            static A make(int a) { return null; }
            static A make(String a) { return null; }
            @Deprecated
            void run(A given) {
                given.make(2);
                new A();
            }
        }
        """), encoding="utf-8")
    file_data = {**TreeSitterParser("java").parse(source), "repo_path": str(repo)}
    manager = _fresh_kuzu_manager(tmp_path / "kuzu-db")
    try:
        writer = GraphWriter(manager.get_driver(), manager)
        writer.add_repository_to_graph(repo)
        writer.add_file_to_graph(file_data, "repo", {})
        for _ in range(2):  # indexing again adds nothing
            writer.write_function_call_groups(*build_function_call_groups([file_data], {}))
        with manager.get_driver().session() as session:
            rows = session.run(
                "MATCH (a)-[r:CALLS]->(b) "
                "RETURN a.name AS a, b.name AS b, b.line_number AS target, r.line_number AS line ORDER BY line"
            ).data()
        assert [(r["a"], r["b"], r["target"], r["line"]) for r in rows] == [
            ("FIELD", "make", 4, 2), ("A.java", "make", 5, 3), ("run", "make", 4, 8), ("run", "A", 1, 9),
        ]
    finally:
        manager.close_driver()
