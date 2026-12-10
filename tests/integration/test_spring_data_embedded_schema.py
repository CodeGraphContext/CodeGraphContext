"""Spring Data edges work in new stores and migrate existing embedded stores."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb", "kuzu"), ("ladybugdb", "ladybug")])
@pytest.mark.parametrize("legacy", [False, True])
def test_spring_data_relationship_provenance(tmp_path, backend, module, legacy):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} is not installed")
    script = '''
import importlib, sys
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.embedded_schema import NODE_TABLES
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter

path, module, legacy = sys.argv[1:]
if legacy == 'True':
    engine = importlib.import_module(module)
    db = engine.Database(path, buffer_pool_size=128 * 1024**2)
    conn = engine.Connection(db)
    for label, schema in NODE_TABLES:
        if label in ('Function', 'DbTable'):
            conn.execute(f'CREATE NODE TABLE `{label}`({schema})')
    for rel in ('READS', 'WRITES'):
        conn.execute(f'CREATE REL TABLE {rel}(FROM Function TO DbTable, line_number INT64)')
    conn.close()
    db.close()

manager = get_database_manager(db_path=path)
try:
    driver = manager.get_driver()
    with driver.session() as session:
        for name, line in [('findByName', 3), ('deleteByName', 4)]:
            session.run('MERGE (f:Function {uid: $uid}) SET f.name = $name, f.path = $path, f.line_number = $line, f.occurrence_index = 0',
                        uid=name, name=name, path='/repo/OwnerRepository.java', line=line)
        session.run("MERGE (c:Class {uid: 'Owner'}) SET c.name = 'Owner', c.path = '/repo/Owner.java', c.line_number = 1, c.occurrence_index = 0")
        session.run("MERGE (t:DbTable {fqn: 'app.owners'}) SET t.name = 'owners'")
        session.run("MATCH (c:Class {name: 'Owner'}), (t:DbTable {name: 'owners'}) MERGE (c)-[:MAPS_TO]->(t)")
    records = [dict(kind='spring_data_method', method_name=name, method_path='/repo/OwnerRepository.java',
                    entity_class='Owner', operation=op, line_number=line)
               for name, op, line in [('findByName', 'READS', 3), ('deleteByName', 'WRITES', 4)]]
    writer = GraphWriter(driver, manager)
    writer.write_spring_data_repo_links(records)
    writer.write_spring_data_repo_links(records)
    with driver.session() as session:
        for rel in ('READS', 'WRITES'):
            rows = session.run(f'MATCH (f:Function)-[r:{rel}]->(t:DbTable) '
                               'RETURN r.source AS source, r.line_number AS line, t.name AS table_name').data()
            assert rows == [dict(source='spring_data', line=3 if rel == 'READS' else 4, table_name='owners')], rows
finally:
    manager.close_driver()
'''
    env = {**os.environ, "CGC_RUNTIME_DB_TYPE": backend, "CGC_EMBEDDED_BUFFER_POOL_MB": "128",
           "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path / "graph.db"), module, str(legacy)],
                            env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
