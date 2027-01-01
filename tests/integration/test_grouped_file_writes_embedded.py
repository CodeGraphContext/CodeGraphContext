"""Writing files together gives the graph that writing them one after another gives."""

import json
from pathlib import Path

import pytest

pytest.importorskip("kuzu")

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter, file_write_batches

FIXTURES = Path(__file__).parents[1] / "fixtures" / "sample_projects"


@pytest.fixture
def written_graph(tmp_path, monkeypatch):
    """Write groups of files to a new database and return its whole content."""
    monkeypatch.setenv("DEFAULT_DATABASE", "kuzudb")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    opened = []

    def write(root, groups):
        if KuzuDBManager._instance is not None:
            KuzuDBManager._instance.close_driver()
        for name in ("_instance", "_db", "_pool", "_conn"):
            setattr(KuzuDBManager, name, None)
        manager = KuzuDBManager(db_path=str(tmp_path / f"db{len(opened)}"))
        opened.append(manager)
        writer = GraphWriter(manager.get_driver(), manager)
        writer.add_repository_to_graph(root)
        for group in groups:
            writer.add_files_to_graph(group, "repo", {}, repo_path_str=str(root))
        with manager.get_driver().session() as session:
            def rows(query):
                result = session.conn.execute(query)
                while result.has_next():
                    yield result.get_next()

            def properties(item):
                return {k: v for k, v in item.items() if k not in ("_id", "_src", "_dst", "indexed_at")}

            nodes = [properties(node) for node, in rows("MATCH (n) RETURN n")]
            links = [[properties(x) for x in row] for row in rows("MATCH (a)-[r]->(b) RETURN a, r, b")]
        return tuple(sorted(json.dumps(x, sort_keys=True, default=str) for x in part) for part in (nodes, links))

    yield write
    for manager in opened:
        manager.close_driver()


def _parse(root, language, suffix):
    parser = TreeSitterParser(language)
    data = [{**parser.parse(path), "repo_path": str(root)} for path in sorted(root.rglob(f"*{suffix}"))]
    return [item for item in data if "error" not in item]


@pytest.mark.integration
@pytest.mark.parametrize("folder, language, suffix", [
    ("sample_project", "python", ".py"),
    ("sample_project_java", "java", ".java"),
    ("sample_project_javascript", "javascript", ".js"),
    ("sample_project_cpp", "cpp", ".cpp"),
    ("sample_project_rust", "rust", ".rs"),  # traits, structs, enums
    ("sample_project_ruby", "ruby", ".rb"),  # Module nodes and inclusions, shared by name
])
def test_grouped_and_single_writes_give_the_same_graph(written_graph, folder, language, suffix):
    root = FIXTURES / folder
    files = _parse(root, language, suffix)
    assert len(files) > 3
    nodes, links = written_graph(root, [[item] for item in files])
    assert len(nodes) > len(files) and links
    assert written_graph(root, file_write_batches(files)) == (nodes, links)
    # Writing the same files again adds and changes nothing.
    assert written_graph(root, [files, files]) == (nodes, links)


@pytest.mark.integration
def test_files_that_share_names_keep_their_own_methods(written_graph, tmp_path):
    root = tmp_path / "repo"
    for name in ("a", "b"):
        (root / name).mkdir(parents=True)
        (root / name / "m.py").write_text(
            "class Box:\n    def open(self, x):\n        def inner():\n            pass\n", encoding="utf-8")
    _, links = written_graph(root, [_parse(root, "python", ".py")])
    owned = [
        (a["path"], a["name"], b["path"], b["name"]) for a, r, b in map(json.loads, links)
        if r["_label"] in ("CONTAINS", "HAS_PARAMETER") and a["_label"] in ("Class", "Function")
    ]
    assert sorted(owned) == sorted(
        (path, outer, path, inner)
        for path in ((root / name / "m.py").as_posix() for name in ("a", "b"))
        for outer, inner in (("Box", "open"), ("Box", "inner"), ("open", "inner"), ("open", "self"), ("open", "x"))
    )
