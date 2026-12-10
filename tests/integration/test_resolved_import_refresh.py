"""Full index and watcher mutations persist fresh import targets on real engines."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug"),
                                          ("relate", "relate"), ("falkordb", "redislite")])
def test_import_targets_refresh_for_unchanged_importers(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")
    script = '''
import asyncio, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.core.cgc_bundle import CGCBundle
from codegraphcontext.tools.graph_builder import GraphBuilder

root = Path(sys.argv[1]); repo = root / 'repo'; repo.mkdir()
(repo/'lib.py').write_text('def helper(): return 1\\n')
(repo/'barrel.py').write_text('from lib import helper\\n')
(repo/'use.py').write_text('from barrel import helper as h\\ndef run(): return h()\\n')
manager = get_database_manager(db_path=str(root/'graph.db'))
actual = manager.get_backend_type()
if actual != sys.argv[2]:
    manager.close_driver()
    if sys.argv[2] == 'falkordb':
        print('FalkorDB unavailable: factory fell back to ' + actual)
        sys.exit(77)
    raise AssertionError('Requested ' + sys.argv[2] + ', selected ' + actual)
try:
    async def index():
        builder = GraphBuilder(manager, JobManager(), asyncio.get_running_loop())
        await builder.build_graph_from_path_async(repo)
        return builder
    builder = asyncio.run(index())
    def symbols():
        with manager.get_driver().session() as session:
            return session.run('MATCH (f:File)-[:IMPORTS_SYMBOL]->(t:Function) '
                               'RETURN f.path AS importer, t.path AS target, t.name AS name').data()
    def files():
        with manager.get_driver().session() as session:
            return session.run('MATCH (f:File)-[:IMPORTS_FROM]->(t:File) '
                               'RETURN f.path AS importer, t.path AS target').data()
    assert any(r['importer']==str(repo/'use.py') and r['target']==str(repo/'lib.py') for r in symbols()), symbols()
    assert any(r['importer']==str(repo/'use.py') and r['target']==str(repo/'barrel.py') for r in files()), files()
    handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
    # Move the implementation and change only the barrel. The importer's source stays identical.
    (repo/'lib.py').rename(repo/'moved.py')
    (repo/'barrel.py').write_text('from moved import helper\\n')
    handler._handle_removal(str(repo/'lib.py'))
    handler._handle_modification(str(repo/'moved.py'))
    handler._handle_modification(str(repo/'barrel.py'))
    assert any(r['importer']==str(repo/'use.py') and r['target']==str(repo/'moved.py') for r in symbols()), symbols()
    assert not any(r['target']==str(repo/'lib.py') for r in symbols()+files())
    # A later definition removal must remove the old edge even with the same import statement.
    (repo/'moved.py').write_text('OTHER = 1\\n')
    handler._handle_modification(str(repo/'moved.py'))
    assert not symbols(), symbols()
    # Repeating an event must not multiply the remaining file edges.
    before = files()
    handler._handle_modification(str(repo/'moved.py'))
    assert sorted((r['importer'],r['target']) for r in files()) == sorted((r['importer'],r['target']) for r in before)
    (repo/'moved.py').write_text('def helper(): return 2\\n')
    handler._handle_modification(str(repo/'moved.py'))
    expected_symbols = sorted((r['importer'],r['target'],r['name']) for r in symbols())
    assert expected_symbols
    bundle = root / 'imports.cgc'
    ok, message = CGCBundle(manager).export_to_bundle(bundle)
    assert ok, message
    manager.close_driver()
    manager = get_database_manager(db_path=str(root/'restored.db'))
    assert manager.get_backend_type() == sys.argv[2]
    ok, message = CGCBundle(manager).import_from_bundle(bundle)
    assert ok, message
    assert sorted((r['importer'],r['target'],r['name']) for r in symbols()) == expected_symbols
finally:
    manager.close_driver()
'''
    env = {**os.environ, "CGC_RUNTIME_DB_TYPE": backend, "CGC_EMBEDDED_BUFFER_POOL_MB": "256",
           "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
           "ENABLE_VECTOR_RESOLVE": "false", "ENABLE_INHERIT_RESOLVE": "false", "SCIP_INDEXER": "false"}
    # FalkorDB uses a Unix socket; keep its path below the platform limit.
    with tempfile.TemporaryDirectory(prefix="cgc-import-") as work:
        result = subprocess.run([sys.executable, "-c", script, work, backend], env=env,
                                capture_output=True, text=True, timeout=120)
    if result.returncode == 77:
        pytest.skip(result.stdout.strip())
    assert result.returncode == 0, result.stdout + result.stderr
