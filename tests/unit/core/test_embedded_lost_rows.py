"""A row that KuzuDB or LadybugDB could not write is counted, and the file it belongs to is not taken for written."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from codegraphcontext.core.database_embedded_kuzu import EmbeddedSessionWrapper
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter

LINK = "UNWIND $batch AS row MATCH (a:File {path: row.path}), (b:Directory {path: row.path}) MERGE (b)-[:CONTAINS]->(a)"
NODE_AND_LINK = "UNWIND $batch AS row MATCH (a:File {path: row.path}) MERGE (b:Directory {path: row.path}) MERGE (b)-[:CONTAINS]->(a)"


@pytest.mark.parametrize("backend, query, error", [
    ("ladybugdb", LINK, "no space left"),
    ("kuzudb", NODE_AND_LINK, "no space left"),
    ("kuzudb", NODE_AND_LINK, "Binder exception: no such property"),
])
def test_lost_rows_are_counted(monkeypatch, backend, query, error):
    def execute(self, query, parameters):
        rows = parameters.get("batch", [{"path": parameters.get("row_path")}])
        if len(rows) == 1 and rows[0]["path"] == "/r/b":
            raise RuntimeError(error)

    monkeypatch.setattr(EmbeddedSessionWrapper, "_execute_bound", execute)
    session = EmbeddedSessionWrapper(SimpleNamespace(execute=None), backend_id=backend)
    session.run(query, batch=[{"path": f"/r/{name}"} for name in "abc"])
    assert session.lost_rows == 1


@pytest.mark.parametrize("backend", ["kuzudb", "ladybugdb"])
def test_a_file_that_loses_a_row_fails_after_all_its_queries(backend):
    class Session:
        def __init__(self, lost_rows):
            self.lost_rows, self.runs = lost_rows, 0

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def run(self, query, **parameters):
            self.runs += 1

    file = {"path": "/r/a.go", "lang": "go", "functions": [{"name": "f", "line_number": 1, "end_line": 2, "args": ["x"]}]}
    whole, short = Session(0), Session(1)
    for session in (whole, short):
        driver = SimpleNamespace(session=lambda session=session: session, get_backend_type=lambda: backend)
        with pytest.raises(RuntimeError, match="1 rows of a.go") if session.lost_rows else nullcontext():
            GraphWriter(driver).add_file_to_graph(file, "r", {}, "/r")
    assert whole.runs == short.runs > 1
