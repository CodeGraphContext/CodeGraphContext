"""Exact BINDS endpoint/property parity for shared databases (#752).

Every project write and final read use separate processes, as CLI invocations
do. This also keeps Kuzu and Ladybug native libraries out of one interpreter.
The fixture exercises every declared BINDS pair and same-named decoys, rather
than accepting an exit code or repository count as evidence of correct edges.
"""

import importlib.util
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest


PAIRS = (("Interface", "Class"), ("Class", "Class"), ("Interface", "Interface"))
BACKENDS = {"kuzudb": "kuzu", "ladybugdb": "ladybug", "falkordb": "redislite"}


def _expected_edges(projects):
    return sorted([
        [source, f"{project}-{i}-source", target, f"{project}-{i}-target",
         10 + i, "Provides" if i == 1 else "Binds", "EXTRACTED"]
        for project in projects
        for i, (source, target) in enumerate(PAIRS)
    ])


def _worker(backend, db_path, project, output):
    from codegraphcontext.tools.indexing.persistence.writer import GraphWriter

    module, name = {
        "kuzudb": ("database_kuzu", "KuzuDBManager"),
        "ladybugdb": ("database_ladybug", "LadybugDBManager"),
        "falkordb": ("database_falkordb", "FalkorDBManager"),
    }[backend]
    manager_type = getattr(importlib.import_module(f"codegraphcontext.core.{module}"), name)
    manager = manager_type(db_path=db_path)
    assert manager.get_backend_type() == backend
    driver = manager.get_driver()
    try:
        if project == "broken":
            # A real schema failure must escape the writer even when none of
            # the candidate endpoint nodes match. It is not a harmless no-op.
            with driver.session() as session:
                session.run("ALTER TABLE BINDS DROP confidence_label")
            with pytest.raises(RuntimeError, match="confidence_label"):
                GraphWriter(driver, manager).write_binds_links([{
                    "source_name": "Service", "source_path": "/repo/Types.kt",
                    "target_name": "ServiceImpl", "target_path": "/repo/Types.kt",
                }])
        elif project != "read":
            path = f"/repos/{project}/Types.kt"
            with driver.session() as session:
                # Each project repeats identical type names, under its own path.
                # The extra Class named Source0 tests the first matching pair
                # rule: it must not also gain the Interface's BINDS edge.
                nodes = [
                    (label, f"{project}-{i}-{side}", f"{side.title()}{i}", 1 + i * 2 + offset)
                    for i, pair in enumerate(PAIRS)
                    for offset, (side, label) in enumerate(zip(("source", "target"), pair))
                ]
                nodes.append(("Class", f"{project}-decoy", "Source0", 90))
                for label, uid, name, line in nodes:
                    session.run(
                        f"MERGE (n:{label} {{uid: $uid}}) "
                        "SET n.name = $name, n.path = $path, n.line_number = $line",
                        uid=uid, name=name, path=path, line=line,
                    )
            rows = [{
                "source_name": f"Source{i}", "source_path": path,
                "target_name": f"Target{i}", "target_path": path,
                "line_number": 10 + i,
                "provider": "Provides" if i == 1 else "Binds",
                "confidence_label": "EXTRACTED",
            } for i in range(len(PAIRS))]
            # An unresolved endpoint is a normal no-match, not a binder error.
            rows.append({**rows[0], "target_name": "Missing"})
            GraphWriter(driver, manager).write_binds_links(rows)
        else:
            edges = []
            with driver.session() as session:
                for source, target in PAIRS:
                    records = session.run(
                        f"MATCH (a:{source})-[r:BINDS]->(b:{target}) "
                        "RETURN a.uid AS source, b.uid AS target, "
                        "r.line_number AS line, r.provider AS provider, "
                        "r.confidence_label AS confidence"
                    ).data()
                    edges.extend([
                        source, row["source"], target, row["target"],
                        row["line"], row["provider"], row["confidence"],
                    ] for row in records)
                total = session.run("MATCH ()-[r:BINDS]->() RETURN count(r) AS n").single()["n"]
            # Also catch edges under an unexpected pair instead of omitting them
            # from the label-specific snapshot.
            assert total == len(edges)
            Path(output).write_text(json.dumps(sorted(edges)), encoding="utf-8")
    finally:
        if backend == "falkordb":
            manager.close_driver(teardown=True)
        else:
            manager.close_driver()


@pytest.mark.integration
@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("projects", [("alpha", "beta"), ("beta", "alpha")])
def test_shared_database_preserves_exact_binds_edges(backend, projects):
    if importlib.util.find_spec(BACKENDS[backend]) is None:
        pytest.skip(f"{BACKENDS[backend]} is not installed")

    # A short path keeps FalkorDB's Unix socket below the platform limit.
    with tempfile.TemporaryDirectory(prefix="cgc-binds-") as work:
        output = Path(work) / "edges.json"
        env = {
            **os.environ,
            "CGC_RUNTIME_DB_TYPE": backend,
            "CGC_EMBEDDED_BUFFER_POOL_MB": "256",
        }
        written = set()
        for project in (*projects, *reversed(projects)):
            written.add(project)
            for operation in (project, "read"):
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), backend,
                     str(Path(work) / "graph.db"), operation, str(output)],
                    env=env, capture_output=True, text=True, timeout=60,
                )
                assert result.returncode == 0, result.stdout + result.stderr
            assert json.loads(output.read_text(encoding="utf-8")) == _expected_edges(written)


@pytest.mark.integration
@pytest.mark.parametrize("backend", ("kuzudb", "ladybugdb"))
def test_native_binds_schema_failure_is_visible(backend, tmp_path):
    if importlib.util.find_spec(BACKENDS[backend]) is None:
        pytest.skip(f"{BACKENDS[backend]} is not installed")
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), backend,
         str(tmp_path / "graph.db"), "broken", str(tmp_path / "unused.json")],
        env={**os.environ, "CGC_EMBEDDED_BUFFER_POOL_MB": "256"},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    _worker(*sys.argv[1:])
