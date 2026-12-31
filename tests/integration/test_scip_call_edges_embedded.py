"""SCIP CALLS edges on a real embedded database: the call reaches one overload, once,
also when the caller is a constructor, a field or the file itself.
"""

from pathlib import Path

import pytest

pytest.importorskip("kuzu")

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.scip_indexer import name_from_symbol


def _fresh_kuzu_manager(db_path: Path) -> KuzuDBManager:
    if KuzuDBManager._instance is not None:
        KuzuDBManager._instance.close_driver()
    KuzuDBManager._instance = None
    KuzuDBManager._db = None
    KuzuDBManager._pool = None
    KuzuDBManager._conn = None
    return KuzuDBManager(db_path=str(db_path))


@pytest.mark.integration
def test_scip_calls_reach_the_overload_they_name(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "A.java"
    source.write_text("class A { }\n", encoding="utf-8")
    path = str(source.resolve())

    def node(name: str, line: int) -> dict:
        return {"name": name, "line_number": line, "end_line": line, "lang": "java", "is_dependency": False}

    def edge(symbol, caller_line: int, callee_line: int, ref_line: int) -> dict:
        return {"caller_symbol": symbol and f"scip-java maven . . A#{symbol}", "caller_file": path,
                "caller_line": caller_line, "callee_name": "set", "callee_file": path,
                "callee_line": callee_line, "ref_line": ref_line}

    file_data = {
        "path": path, "repo_path": str(repo), "lang": "java", "is_dependency": False, "imports": [],
        "functions": [node("<init>", 2), node("set", 5), node("set", 7), node("run", 9)],
        "classes": [node("A", 1)], "variables": [node("f", 3)],
        "function_calls_scip": [
            edge("`<init>`().", 2, 5, 2), edge("f.", 3, 7, 3), edge("run(+1).", 9, 7, 10), edge("run(+1).", 9, 7, 10),
        ],
        "module_level_calls_scip": [edge(None, 0, 5, 12)],
    }
    manager = _fresh_kuzu_manager(tmp_path / "kuzu-db")
    try:
        writer = GraphWriter(manager.get_driver(), manager)
        writer.add_repository_to_graph(repo)
        writer.add_file_to_graph(file_data, "repo", {})
        for _ in range(2):  # indexing again adds nothing
            writer.write_scip_call_edges({path: file_data}, name_from_symbol)
        with manager.get_driver().session() as session:
            rows = session.run(
                "MATCH (a)-[r:CALLS]->(b:Function) "
                "RETURN a.name AS a, b.line_number AS b, r.line_number AS line, r.source AS source ORDER BY line"
            ).data()
        assert [(r["a"], r["b"], r["line"], r["source"]) for r in rows] == [
            ("<init>", 5, 2, "scip"), ("f", 7, 3, "scip"), ("run", 7, 10, "scip"), ("A.java", 5, 12, "scip"),
        ]
    finally:
        manager.close_driver()
