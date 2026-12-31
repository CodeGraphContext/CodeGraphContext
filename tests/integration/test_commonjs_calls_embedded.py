"""CALLS edges across ``require()`` on a real embedded database."""

from pathlib import Path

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
def test_required_calls_are_stored(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    repo = tmp_path / "repo"
    repo.mkdir()
    sources = {
        "main.js": "const f = require('./lib')\nconst { Box } = require('./box')\nf()\nfunction g() { f(); new Box() }\n",
        "lib.js": "module.exports = function () {}\n",
        "box.js": "class Box {}\nmodule.exports = { Box }\n",
    }
    parser, data = TreeSitterParser("javascript"), []
    for name, source in sources.items():
        (repo / name).write_text(source, encoding="utf-8")
        data.append({**parser.parse(repo / name), "repo_path": str(repo)})
    manager = _fresh_kuzu_manager(tmp_path / "kuzu-db")
    try:
        writer = GraphWriter(manager.get_driver(), manager)
        writer.add_repository_to_graph(repo)
        for item in data:
            writer.add_file_to_graph(item, "repo", {})
        for _ in range(2):  # indexing again adds nothing
            writer.write_function_call_groups(*build_function_call_groups(data, {}))
        with manager.get_driver().session() as session:
            rows = session.run(
                "MATCH (a)-[r:CALLS]->(b) RETURN a.name AS a, b.name AS b, r.line_number AS line").data()
        assert sorted((r["a"], r["b"], r["line"]) for r in rows) == [
            ("g", "Box", 4), ("g", "exports", 4), ("main.js", "exports", 3)]
    finally:
        manager.close_driver()
