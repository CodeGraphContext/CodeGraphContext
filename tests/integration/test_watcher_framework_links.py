"""Entity saves retain ORM mappings and refresh unchanged repository consumers."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb","kuzu"),("ladybugdb","ladybug"),("relate","relate")])
def test_orm_refresh_after_save_mapping_change_and_delete(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} unavailable")
    script = '''
import asyncio,sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.tools.graph_builder import GraphBuilder
root=Path(sys.argv[1]); repo=root/'repo';repo.mkdir()
owner=repo/'Owner.java'
template='import jakarta.persistence.Entity; import jakarta.persistence.Table; @Entity @Table(name="%s") class Owner {}'
owner.write_text(template % 'owners')
(repo/'Owners.java').write_text('import org.springframework.data.jpa.repository.JpaRepository; interface Owners extends JpaRepository<Owner,Integer> { Owner findByName(String name); }')
manager=get_database_manager(db_path=str(root/'graph.db'))
assert manager.get_backend_type()==sys.argv[2]
try:
    async def index():
        jobs=JobManager();builder=GraphBuilder(manager,jobs,asyncio.get_running_loop())
        await builder.build_graph_from_path_async(repo,job_id=jobs.create_job(str(repo),is_dependency=False))
        return builder
    builder=asyncio.run(index())
    def snapshot():
        with manager.get_driver().session() as s:
            maps=s.run('MATCH (:Class {name:"Owner"})-[:MAPS_TO]->(t:DbTable) RETURN t.name AS name').data()
            reads=s.run('MATCH (:Function {name:"findByName"})-[r:READS]->(t:DbTable) WHERE r.source="spring_data" RETURN t.name AS name').data()
        return maps,reads
    expected=([{'name':'owners'}],[{'name':'owners'}])
    assert snapshot()==expected,snapshot()
    handler=RepositoryEventHandler(builder,repo,perform_initial_scan=False)
    handler._handle_modification(str(owner))
    assert snapshot()==expected,snapshot()
    owner.write_text(template % 'new_owners')
    handler._handle_modification(str(owner))
    assert snapshot()==([{'name':'new_owners'}],[{'name':'new_owners'}]),snapshot()
    handler._handle_modification(str(owner))
    assert snapshot()==([{'name':'new_owners'}],[{'name':'new_owners'}]),snapshot()
    owner.unlink();handler._handle_removal(str(owner))
    assert snapshot()==([],[]),snapshot()
    handler.cancel_timers()
finally:
    manager.close_driver()
'''
    env={**os.environ,"CGC_RUNTIME_DB_TYPE":backend,"CGC_EMBEDDED_BUFFER_POOL_MB":"256",
         "SCIP_INDEXER":"false","ENABLE_INHERIT_RESOLVE":"false","ENABLE_VECTOR_RESOLVE":"false",
         "PYTHONPATH":str(Path(__file__).parents[2]/"src")}
    result=subprocess.run([sys.executable,"-c",script,str(tmp_path),backend],env=env,capture_output=True,text=True,timeout=150)
    assert result.returncode==0,result.stdout+result.stderr
