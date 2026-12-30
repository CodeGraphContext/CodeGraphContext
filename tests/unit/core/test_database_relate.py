"""Real-engine contract tests for the Relate backend."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import subprocess
import sys

import pytest

from codegraphcontext.core.database_relate import RelateDBManager, RelateUnavailableError
from codegraphcontext.core.read_timeout import ReadQueryTimeout
from codegraphcontext.tools.indexing.persistence.utils import execute_write_operation
from codegraphcontext.tools.indexing.schema import create_graph_schema, _DDLRunner
from codegraphcontext.utils import graph_shapes


@pytest.fixture
def manager(tmp_path):
    pytest.importorskip("relate")
    manager = RelateDBManager(tmp_path / "graph")
    yield manager
    manager.close_driver()


def test_parameters_records_and_query_errors(manager):
    with manager.get_driver().session() as session:
        result = session.run(
            "UNWIND $rows AS row RETURN row.name AS name, row.n AS n ORDER BY n",
            rows=[{"name": "O'Reilly $literal", "n": 2}, {"name": "first", "n": 1}],
        )
        assert result.keys() == ["name", "n"]
        assert result.single()[0] == "first"
        assert result.data()[1].data() == {"name": "O'Reilly $literal", "n": 2}
        assert result.consume().query_type == "r"
        assert session.run("MATCH (n:Absent) RETURN n").single() is None
        with pytest.raises(Exception, match="syntax|parse"):
            session.run("this is not Cypher")


def test_schema_constraints_reject_duplicates_and_keep_occurrences(manager, monkeypatch):
    failures = []
    original = _DDLRunner.run

    def record(runner, *args, **kwargs):
        result = original(runner, *args, **kwargs)
        failures[:] = runner.failures
        return result

    monkeypatch.setattr(_DDLRunner, "run", record)
    create_graph_schema(manager.get_driver(), manager)
    assert failures == []
    with manager.get_driver().session() as session:
        assert len(session.run("SHOW CONSTRAINTS").data()) == 16
        session.run("UNWIND [0,1] AS i CREATE (:Function {name:'same',path:'f.py',line_number:1,occurrence_index:i})")
        with pytest.raises(Exception, match="constraint|unique|duplicate"):
            session.run("CREATE (:Function {name:'same',path:'f.py',line_number:1,occurrence_index:0})")
        assert session.run("MATCH (n:Function) RETURN count(n) AS n").single()["n"] == 2


def test_graph_values_have_consistent_endpoint_ids(manager):
    with manager.get_driver().session() as session:
        row = session.run(
            "CREATE p=(a:Function {name:'a'})-[r:CALLS {line_number:3}]->(b:Function {name:'b'}) "
            "RETURN a,r,b,p, collect(a) AS nested"
        ).single()
    assert graph_shapes.is_node(row["a"])
    assert graph_shapes.is_relationship(row["r"])
    assert row["r"].start_node.element_id == row["a"].element_id
    assert row["r"].end_node.element_id == row["b"].element_id
    assert row["r"]["line_number"] == 3
    assert row["p"].nodes[1]["name"] == "b"
    assert row["nested"][0].labels == {"Function"}
    assert json.loads(json.dumps(row.data()))["p"]["nodes"][1]["name"] == "b"


def test_writer_callback_rolls_back_all_statements(manager):
    def fail(tx):
        tx.run("CREATE (:Probe {name:'first'})")
        tx.run("CREATE (:Probe {name:'second'})")
        raise RuntimeError("deliberate rollback")

    with pytest.raises(RuntimeError, match="deliberate rollback"):
        execute_write_operation(manager.get_driver(), "relate", fail)
    with manager.get_driver().session() as session:
        assert session.run("MATCH (n:Probe) RETURN count(n) AS n").single()["n"] == 0
        session.execute_write(lambda tx: tx.run("CREATE (:Probe {name:'committed'})").consume())
        assert session.run("MATCH (n:Probe) RETURN n.name AS name").single()["name"] == "committed"


def test_portable_embedding_pipeline_and_vector_resolution(manager, monkeypatch):
    from codegraphcontext.tools.indexing import embeddings
    from codegraphcontext.tools.indexing.vector_resolver import VectorResolver

    class Embedder:
        dim = 2

        def embed_batch(self, texts, batch_size=None):
            return [[1.0, 0.0] if "preferred" in text else [0.0, 1.0] for text in texts]

    monkeypatch.setattr(embeddings, "_get_embedder", lambda *args, **kwargs: Embedder())
    with manager.get_driver().session() as session:
        session.run(
            "UNWIND $rows AS row CREATE (:Function {name:'target', path:row.path, "
            "line_number:1, docstring:row.doc})",
            rows=[{"path": "/repo/preferred.py", "doc": "preferred"}, {"path": "/repo/other.py", "doc": "other"}],
        )
    pipeline = embeddings.EmbeddingPipeline(manager.get_driver())
    pipeline.run("/repo")
    assert pipeline._fetch_unembedded("/repo") == []
    resolver = VectorResolver(manager.get_driver())
    assert resolver.resolve("target", "preferred", ["/repo/other.py", "/repo/preferred.py"], "/repo") == "/repo/preferred.py"
    assert pipeline.invalidate_for_file("/repo/preferred.py") == 1
    assert len(pipeline._fetch_unembedded("/repo")) == 1


def test_parallel_callers_use_one_owner_and_atomic_transactions(manager):
    driver = manager.get_driver()

    def write(number):
        with driver.session() as session:

            def transaction(tx):
                tx.run("CREATE (:Probe {n:$n})", n=number)
                return tx.run("MATCH (p:Probe) RETURN count(p) AS n").single()["n"]

            return session.execute_write(transaction)

    with ThreadPoolExecutor(max_workers=8) as workers:
        counts = list(workers.map(write, range(24)))
    assert sorted(counts) == list(range(1, 25))


def test_fresh_readonly_process_sees_commits_while_writer_runs(manager):
    with manager.get_driver().session() as session:
        session.run("CREATE (:Probe {name:'persisted'})")
    code = (
        "import sys; from codegraphcontext.core.database_relate import RelateDBManager; "
        "m=RelateDBManager(sys.argv[1],read_only=True); "
        "s=m.get_driver().session(); print(s.run('MATCH (p:Probe) RETURN p.name AS n').single()['n']); "
        "m.close_driver()"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, manager.db_path], capture_output=True, text=True, timeout=30, check=True
    )
    assert result.stdout.strip() == "persisted"
    other = RelateDBManager(manager.db_path)
    try:
        with pytest.raises(RelateUnavailableError, match="one writer"):
            other.get_driver()
    finally:
        other.close_driver()


def test_reopen_persistence_context_isolation_and_idempotent_close(manager, tmp_path):
    with manager.get_driver().session() as session:
        session.run("CREATE (:Probe {name:'survives'})")
    manager.close_driver()
    manager.close_driver()
    with manager.get_driver().session() as session:
        assert session.run("MATCH (p:Probe) RETURN p.name AS n").single()["n"] == "survives"
    other = RelateDBManager(tmp_path / "other-context")
    try:
        with other.get_driver().session() as session:
            assert session.run("MATCH (p:Probe) RETURN count(p) AS n").single()["n"] == 0
    finally:
        other.close_driver()


def test_read_only_driver_refuses_writes_and_missing_store(manager, tmp_path):
    with manager.get_read_driver().session() as session:
        with pytest.raises(ValueError, match="read-only|Read-only"):
            session.run("CREATE (:Probe)")
        with pytest.raises(ValueError, match="read-only"):
            session.execute_write(lambda tx: None)
    path = tmp_path / "absent" / "graph"
    missing = RelateDBManager(path, read_only=True)
    try:
        with pytest.raises(RelateUnavailableError):
            missing.get_driver()
        assert not path.exists()
    finally:
        missing.close_driver()


def test_native_timeout_is_reported_and_connection_remains_usable(manager):
    with manager.get_read_driver(timeout_s=0.000001, tool="find_all_callers").session() as session:
        with pytest.raises(ReadQueryTimeout):
            session.run("UNWIND range(1,1000000) AS n RETURN sum(n) AS total")
    with manager.get_driver().session() as session:
        assert session.run("RETURN 42 AS answer").single()["answer"] == 42


def test_explicit_factory_never_falls_back_and_reports_missing_package(tmp_path, monkeypatch):
    import codegraphcontext.core.database_relate as module
    from codegraphcontext.core import get_database_manager

    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "relate")
    manager = get_database_manager(str(tmp_path / "graph"))
    assert isinstance(manager, RelateDBManager)

    def missing(_):
        raise ImportError("not installed")

    monkeypatch.setattr(module, "import_module", missing)
    with pytest.raises(RelateUnavailableError, match=r"codegraphcontext\[relate\]"):
        manager.get_driver()
    assert not Path(manager.db_path).exists()


def test_named_graph_is_not_silently_ignored(manager):
    with pytest.raises(ValueError, match="context"):
        manager.get_driver("another-graph")


def test_decorator_search_ignores_the_at_sign_and_arguments(manager):
    from codegraphcontext.tools.code_finder import CodeFinder

    with manager.get_driver().session() as session:
        session.run(
            "UNWIND $rows AS row CREATE (:Function {name: row.name, path: 'a.py', "
            "line_number: row.line, decorators: row.decorators, is_dependency: false})",
            rows=[
                {"name": "users", "line": 1, "decorators": ['@app.route("/users")']},
                {"name": "plain", "line": 2, "decorators": ["@staticmethod"]},
                {"name": "similar", "line": 3, "decorators": ["@staticmethods"]},
                {"name": "undecorated", "line": 4, "decorators": []},
            ],
        )
    finder = CodeFinder(manager)

    def names(term):
        return [row["function_name"] for row in finder.find_functions_by_decorator(term)]

    assert names("app.route") == ["users"]
    assert names("@staticmethod") == ["plain"]
    assert names("missing") == []
