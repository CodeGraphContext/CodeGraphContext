"""The nodes of many files are written with the queries of one, in an order that suits all of them."""

import time
from graphlib import CycleError
from types import SimpleNamespace

import pytest

from codegraphcontext.core.database_embedded_kuzu import EmbeddedSessionWrapper
from codegraphcontext.tools.indexing.persistence.file_batches import Recorder, write_recorded
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.indexing.pipeline import _batches

ROWS = "\n    UNWIND $batch AS row\n    MATCH (n:{} {{path: $file_path}}) SET n += row"


class Session:
    def __init__(self):
        self.runs = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def run(self, query, **parameters):
        self.runs.append((query, parameters))


def _record(*queries):
    recorder = Recorder()
    for query, parameters in queries:
        recorder.run(query, **parameters)
    return recorder


def test_a_query_runs_once_and_each_row_has_its_file():
    query = "\n    UNWIND $batch AS row\n    MATCH (n {path: $file_path}) SET n.x = row.x"
    session = Session()
    write_recorded(session, [_record((query, {"batch": [{"x": f}, {"x": 2}], "file_path": f})) for f in "ab"], {})
    [(query, parameters)] = session.runs
    assert query.split() == "UNWIND $batch AS row MATCH (n {path: row.file_path}) SET n.x = row.x".split()
    assert parameters == {"batch": [
        {"x": "a", "file_path": "a"}, {"x": 2, "file_path": "a"}, {"x": "b", "file_path": "b"}, {"x": 2, "file_path": "b"},
    ]}


def test_what_becomes_a_property_gets_no_other_key():
    session = Session()
    write_recorded(session, [_record((ROWS.format("A"), {"batch": [{"x": 1}], "file_path": "a"}))], {})
    [(query, parameters)] = session.runs
    assert "{path: row.path}" in query and parameters == {"batch": [{"x": 1, "path": "a"}]}


def test_rows_with_other_lists_are_written_apart():
    go = {"args": ["x"], "decorators": []}, {"args": [], "decorators": [], "docstring": "d"}
    files = [("a.go", list(go)), ("a.css", [{"type": "tag"}]), ("b.go", [go[1]])]
    session = Session()
    write_recorded(session, [_record((ROWS.format("A"), {"batch": b, "file_path": f})) for f, b in files], {})
    assert [[row["path"] for row in p["batch"]] for _, p in session.runs] == [["a.go", "a.go", "b.go"], ["a.css"]]


def test_rows_without_a_key_that_others_have_are_written_apart():
    files = [("a.go", [{"end_line": 2, "doc": None}]), ("a.css", [{"doc": "d"}]), ("b.go", [{"end_line": 3, "doc": "d"}])]
    session = Session()
    write_recorded(session, [_record((ROWS.format("A"), {"batch": b, "file_path": f})) for f, b in files], {})
    assert [[row["path"] for row in p["batch"]] for _, p in session.runs] == [["a.go", "b.go"], ["a.css"]]


def test_a_batch_that_loses_a_row_fails():
    session = Session()
    session.lost_rows = 1
    with pytest.raises(RuntimeError, match="1 rows were not written"):
        write_recorded(session, [_record(("MERGE (n {path: $path})", {"path": path})) for path in "ab"], {})


def test_a_directory_kuzu_cannot_write_fails_the_batch(tmp_path, monkeypatch):
    pytest.importorskip("kuzu")
    from codegraphcontext.core.database_kuzu import KuzuDBManager

    manager = KuzuDBManager(str(tmp_path / "db"))
    execute = EmbeddedSessionWrapper._execute_bound

    def failing(self, query, parameters):
        if "Directory" in query and "/r/b" in parameters.values():
            raise RuntimeError("no space left")
        return execute(self, query, parameters)

    files = [_file(f"/r/{name}/{name}.go") for name in "abc"]
    try:
        writer = GraphWriter(manager.get_driver())
        writer.add_files_to_graph(files, "r", {}, "/r")
        monkeypatch.setattr(EmbeddedSessionWrapper, "_execute_bound", failing)
        with pytest.raises(RuntimeError, match="1 rows were not written"):
            writer.add_files_to_graph(files, "r", {}, "/r")
    finally:
        manager.close_driver()


def test_a_query_only_one_file_has_keeps_its_place():
    first = _record(("NODE", {}), ("LINK", {}))
    second = _record(("NODE", {}), ("PARAMETER", {}), ("LINK", {}))
    session = Session()
    write_recorded(session, [first, second], {})
    assert [query.split("\n")[1] for query, _ in session.runs] == ["NODE", "PARAMETER", "LINK"]


def test_a_directory_is_written_before_the_one_inside_it():
    query = "MATCH (p {path: $parent}) MERGE (d {path: $path}) MERGE (p)-[:CONTAINS]->(d)"
    levels = [(query, {"parent": "/r", "path": "/r/a"}), (query, {"parent": "/r/a", "path": "/r/a/b"})]
    session = Session()
    write_recorded(session, [_record(*levels), _record(*levels)], {})
    assert [[row["path"] for row in p["batch"]] for _, p in session.runs] == [["/r/a"], ["/r/a/b"]]


def test_files_that_disagree_about_the_order_write_nothing():
    session = Session()
    with pytest.raises(CycleError):
        write_recorded(session, [_record(("A", {}), ("B", {})), _record(("B", {}), ("A", {}))], {})
    assert not session.runs


def _file(path, module_lang=None):
    function = {"name": "f", "line_number": 1, "end_line": 2, "args": ["x"], "lang": "go"}
    imported = {"name": "fmt", "full_import_name": "fmt", "line_number": 1, "lang": module_lang}
    return {"path": path, "lang": "go", "functions": [function], "imports": [imported]}


def test_the_writer_runs_as_many_queries_for_many_files_as_for_one():
    counts = []
    for number in (1, 20):
        session = Session()
        driver = SimpleNamespace(session=lambda session=session: session, get_backend_type=lambda: "falkordb")
        files = [_file(f"/r/src/f{i}.go") for i in range(number)]
        GraphWriter(driver).add_files_to_graph(files, "r", {}, "/r")
        counts.append(len(session.runs))
        modules = [p["batch"] for q, p in session.runs if "MERGE (m:Module" in q]
        assert [len(rows) for rows in modules] == [1]  # one node of `fmt` for all
    assert counts[0] == counts[1]


@pytest.mark.parametrize("backend, transactions", [("neo4j", 1), ("nornic", 1), ("relate", 1), ("falkordb", 0)])
def test_a_batch_is_one_transaction_where_the_database_has_them(backend, transactions):
    class Transactions(Session):
        count = 0

        def execute_write(self, work):
            self.count += 1
            return work(self)

    session = Transactions()
    driver = SimpleNamespace(session=lambda: session, get_backend_type=lambda: backend)
    GraphWriter(driver).add_files_to_graph([_file("/r/a.go"), _file("/r/b.go")], "r", {}, "/r")
    assert session.runs and session.count == transactions


def test_the_imports_are_still_timed_as_their_own_phase():
    from codegraphcontext.tools.indexing.phase_timings import PhaseTimings, recording

    class Slow(Session):
        def run(self, query, **parameters):
            super().run(query, **parameters)
            if "IMPORTS" in query:
                time.sleep(0.05)

    session = Slow()
    driver = SimpleNamespace(session=lambda: session, get_backend_type=lambda: "falkordb")
    timings = PhaseTimings()
    with recording(timings), timings.phase("write_nodes"):
        GraphWriter(driver).add_files_to_graph([_file("/r/a.go"), _file("/r/b.go")], "r", {}, "/r")
    assert timings.seconds("write_imports") >= 0.05


def test_a_file_that_declares_a_module_is_written_alone():
    files = [{"path": str(i), "functions": [{}] * 3, "function_calls": [{}] * 99} for i in range(5)]
    files[2]["modules"] = [{"name": "Shared"}]
    assert [[f["path"] for f in batch] for batch in _batches(files, 8)] == [["0", "1"], ["2"], ["3", "4"]]
    assert [len(batch) for batch in _batches([{"path": "a"}] * 5, 2)] == [2, 2, 1]  # a file is a row itself
