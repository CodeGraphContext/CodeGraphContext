"""Native engines stay in subprocesses, including test setup and verification."""

import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from functools import lru_cache

import pytest

from codegraphcontext.core.backend_migration import DatabaseLocation, MigrationError, migrate_graph


pytestmark = pytest.mark.integration


@lru_cache(maxsize=1)
def _ladybug_native_unavailable_reason():
    # Installed Windows wheels can lack their native DLL. Probe in a child so
    # Kuzu and Ladybug never share the parent interpreter's native namespace.
    result = subprocess.run(
        [sys.executable, "-c", "import json; from codegraphcontext.core import ladybugdb_unavailable_reason; "
         "print(json.dumps(ladybugdb_unavailable_reason()))"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    return json.loads(result.stdout.strip())


def _database_script(backend, path, code):
    env = os.environ.copy()
    env["CGC_RUNTIME_DB_TYPE"] = backend
    env["CGC_EMBEDDED_BUFFER_POOL_MB"] = "256"
    script = "\n".join([
        "from codegraphcontext.core import get_database_manager",
        "import json",
        f"manager = get_database_manager(db_path={str(path)!r})",
        "try:",
        "    with manager.get_driver().session() as session:",
        *["        " + line for line in code.splitlines()],
        "finally:",
        "    manager.close_driver()",
    ])
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr + result.stdout
    return result.stdout


def _seed(backend, path):
    _database_script(backend, path, "\n".join([
        "session.run(\"MERGE (r:Repository {path: '/migration/project'}) SET r.name = 'project'\")",
        "session.run(\"MERGE (f:File {path: '/migration/project/main.py'}) SET f.name = 'main.py'\")",
        "session.run(\"MATCH (r:Repository), (f:File) MERGE (r)-[:CONTAINS]->(f)\")",
        "session.run(\"MERGE (f:Function {uid: 'caller'}) "
        "SET f.name = 'caller', f.path = '/migration/project/main.py', f.line_number = 1\")",
        "session.run(\"MERGE (f:Function {uid: 'callee'}) "
        "SET f.name = 'callee', f.path = '/migration/project/main.py', f.line_number = 5\")",
        "session.run(\"MATCH (a:Function {name: 'caller'}), (b:Function {name: 'callee'}) "
        "MERGE (a)-[r:CALLS]->(b) SET r.line_number = 3\")",
    ]))


def _snapshot(backend, path):
    output = _database_script(backend, path, "\n".join([
        "nodes = session.run('MATCH (n) RETURN count(n) AS count').single()['count']",
        "edges = session.run('MATCH ()-[r]->() RETURN count(r) AS count').single()['count']",
        "calls = session.run('MATCH (a:Function)-[r:CALLS]->(b:Function) "
        "RETURN a.name AS caller, b.name AS callee, r.line_number AS line').data()",
        "repos = session.run('MATCH (r:Repository) RETURN r.path AS path, r.name AS name').data()",
        "print('SNAPSHOT:' + json.dumps({'nodes': nodes, 'edges': edges, 'calls': calls, 'repos': repos}))",
    ]))
    snapshot = next(line for line in output.splitlines() if line.startswith("SNAPSHOT:"))
    return json.loads(snapshot.removeprefix("SNAPSHOT:"))


@pytest.mark.parametrize("source_backend,target_backend", [
    ("kuzudb", "ladybugdb"),
    ("ladybugdb", "kuzudb"),
    ("falkordb", "ladybugdb"),
    ("ladybugdb", "falkordb"),
    ("relate", "kuzudb"),
    ("kuzudb", "relate"),
    ("relate", "ladybugdb"),
    ("ladybugdb", "relate"),
])
def test_migrates_graph_both_directions_without_loading_natives_in_parent(
    tmp_path, monkeypatch, source_backend, target_backend
):
    drivers = {"kuzudb": "kuzu", "ladybugdb": "ladybug", "falkordb": "redislite", "relate": "relate"}
    for driver in {drivers[source_backend], drivers[target_backend]}:
        if importlib.util.find_spec(driver) is None:
            pytest.skip(f"{driver} is not installed")
    if "ladybugdb" in (source_backend, target_backend):
        reason = _ladybug_native_unavailable_reason()
        if reason:
            pytest.skip(reason)
    monkeypatch.setenv("CGC_EMBEDDED_BUFFER_POOL_MB", "256")
    source, target = tmp_path / "source", tmp_path / "target"
    _seed(source_backend, source)
    before = _snapshot(source_backend, source)
    assert before["nodes"] == 4
    assert before["edges"] == 2
    checkpoint = tmp_path / "graph.cgc"
    natives_before = {driver for driver in ("kuzu", "ladybug") if driver in sys.modules}

    migrate_graph(DatabaseLocation(source_backend, source), DatabaseLocation(target_backend, target), checkpoint)

    assert _snapshot(target_backend, target) == before
    assert _snapshot(source_backend, source) == before
    with zipfile.ZipFile(checkpoint) as bundle:
        assert len(bundle.read("nodes.jsonl").splitlines()) == 4
        assert len(bundle.read("edges.jsonl").splitlines()) == 2
    assert {driver for driver in ("kuzu", "ladybug") if driver in sys.modules} == natives_before


def test_populated_target_refused_before_export(tmp_path, monkeypatch):
    if importlib.util.find_spec("ladybug") is None:
        pytest.skip("ladybug is not installed")
    reason = _ladybug_native_unavailable_reason()
    if reason:
        pytest.skip(reason)
    monkeypatch.setenv("CGC_EMBEDDED_BUFFER_POOL_MB", "256")
    source, target = tmp_path / "source", tmp_path / "target"
    _seed("ladybugdb", source)
    _seed("ladybugdb", target)
    before = _snapshot("ladybugdb", target)
    checkpoint = tmp_path / "graph.cgc"
    with pytest.raises(MigrationError, match="empty target") as error:
        migrate_graph(DatabaseLocation("ladybugdb", source), DatabaseLocation("ladybugdb", target), checkpoint)
    assert "partial import" not in str(error.value)
    assert not checkpoint.exists()
    assert _snapshot("ladybugdb", target) == before


def test_target_populated_during_export_is_preserved(tmp_path, monkeypatch):
    """The initial empty check is not a lock on the destination."""
    if importlib.util.find_spec("kuzu") is None:
        pytest.skip("kuzu is not installed")
    from codegraphcontext.core import backend_migration

    monkeypatch.setenv("CGC_EMBEDDED_BUFFER_POOL_MB", "256")
    source, target = tmp_path / "source", tmp_path / "target"
    checkpoint = tmp_path / "graph.cgc"
    _seed("kuzudb", source)
    run_stage = backend_migration._run_stage
    stages = []

    def run(stage, location, bundle, python):
        stages.append(stage)
        run_stage(stage, location, bundle, python)
        if stage == "export":
            _database_script("kuzudb", target, "session.run(\"CREATE (:Repository {path: '/other'})\")")

    monkeypatch.setattr(backend_migration, "_run_stage", run)
    with pytest.raises(MigrationError, match="confirmed empty"):
        migrate_graph(DatabaseLocation("kuzudb", source), DatabaseLocation("kuzudb", target), checkpoint)
    assert stages == ["precheck", "export", "import"]
    with zipfile.ZipFile(checkpoint) as bundle:
        assert len(bundle.read("nodes.jsonl").splitlines()) == 4
    snapshot = _snapshot("kuzudb", target)
    assert snapshot["nodes"] == 1
    assert snapshot["repos"][0]["path"] == "/other"
