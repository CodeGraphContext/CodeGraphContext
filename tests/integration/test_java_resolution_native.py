"""Native graph and bundle checks for Java lexical receivers and imports."""
import asyncio
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


def worker(root, backend):
    from codegraphcontext.core import get_database_manager
    from codegraphcontext.core.cgc_bundle import CGCBundle
    from codegraphcontext.core.jobs import JobManager
    from codegraphcontext.core.watcher import RepositoryEventHandler
    from codegraphcontext.tools.graph_builder import GraphBuilder
    repo = root / "repo"
    shutil.copytree(Path(__file__).parents[1]/"fixtures/java_resolution", repo)
    manager = get_database_manager(db_path=str(root/"graph.db"))
    if manager.get_backend_type() != backend:
        manager.close_driver()
        if backend == "falkordb":
            return 77
        raise AssertionError("Unexpected backend fallback")
    try:
        async def index():
            jobs = JobManager()
            builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
            await builder.build_graph_from_path_async(repo, job_id=jobs.create_job(str(repo), is_dependency=False))
            return builder
        builder = asyncio.run(index())
        def snapshot():
            with manager.get_driver().session() as session:
                return session.run('MATCH (a)-[r:CALLS]->(b) RETURN a.name AS caller, b.name AS target, '
                                   'b.path AS target_path, b.line_number AS target_line').data()
        before = snapshot()
        positive = [("plainField", "Repo.java", "load"), ("explicitField", "Repo.java", "load"),
                    ("implicitInherited", "Base.java", "getId"), ("explicitInherited", "Base.java", "getId"),
                    ("parameter", "Base.java", "getName"), ("local", "Base.java", "getName"),
                    ("loop", "Base.java", "getName"), ("boxing", "Base.java", "setId"),
                    ("boxedVariable", "Base.java", "setId"), ("invokePrint", "Printer.java", "print"),
                    ("firstScope", "Alpha.java", "ping"), ("secondScope", "Beta.java", "ping"),
                    ("anonymous", "Pet.java", "mark"), ("choose", "Owner.java", "getPet"),
                    ("chooseLiteral", "Owner.java", "getPet"), ("initialized", "Empty.java", "Empty")]
        for caller, target_file, target in positive:
            assert any(r['caller']==caller and r['target']==target and r['target_path'].endswith('/'+target_file)
                       for r in before), (caller, target, before)
        assert not any(r['caller']=='toString' and r['target']=='toString' for r in before)
        assert not any(r['caller']=='firstScope' and r['target_path'].endswith('/Beta.java') and r['target']=='ping' for r in before)
        assert [r['target_line'] for r in before if r['caller']=='choose' and r['target']=='getPet']==[4]
        assert [r['target_line'] for r in before if r['caller']=='chooseLiteral' and r['target']=='getPet']==[3]
        with manager.get_driver().session() as session:
            assert session.run('MATCH (:File)-[:IMPORTS_SYMBOL]->(c:Class {name: "Pet"}) RETURN count(c) AS n').single()['n']==1
            assert session.run('MATCH (:Class {name:"Controls"})-[:CONTAINS]->(:Variable {name:"initialized"}) '
                               'RETURN count(*) AS n').single()['n']==1
            scopes = session.run('MATCH (c:Class)-[:CONTAINS]->(f:Function {name:"same"})-[:CALLS]->(t:Function {name:"ping"}) '
                                 'RETURN c.name AS owner, t.path AS path').data()
            assert {(r['owner'],Path(r['path']).name) for r in scopes}=={('SameA','Alpha.java'),('SameB','Beta.java')}, scopes
            fields = session.run('MATCH (c:Class)-[:CONTAINS]->(v:Variable {name:"initialized"})-[:CALLS]->(:Class {name:"Empty"}) '
                                 'RETURN c.name AS owner').data()
            assert sorted(r['owner'] for r in fields)==['Controls','SameA','SameB'], fields
        handler = RepositoryEventHandler(builder, repo, perform_initial_scan=False)
        handler._handle_modification(str(repo/'audit/Controls.java'))
        assert sorted(map(str,snapshot()))==sorted(map(str,before))
        old = repo/'audit/Pet.java'
        moved = old.with_name('MovedPet.java')
        old.rename(moved)
        handler._handle_removal(str(old))
        handler._handle_modification(str(moved))
        after = snapshot()
        expected = [dict(row, target_path=row['target_path'].replace('/Pet.java','/MovedPet.java')) for row in before]
        assert sorted(map(str,after))==sorted(map(str,expected))
        with manager.get_driver().session() as session:
            imports = session.run('MATCH (:File)-[:IMPORTS_SYMBOL]->(c:Class {name:"Pet"}) '
                                  'RETURN c.path AS path').data()
            assert imports==[dict(path=moved.resolve().as_posix())], imports
        before = after
        handler.cancel_timers()
        bundle = root/'java.cgc'
        ok, message = CGCBundle(manager).export_to_bundle(bundle)
        assert ok, message
        manager.close_driver()
        manager = get_database_manager(db_path=str(root/'restored.db'))
        assert manager.get_backend_type()==backend
        ok, message = CGCBundle(manager).import_from_bundle(bundle)
        assert ok, message
        assert sorted(map(str,snapshot()))==sorted(map(str,before))
    finally:
        manager.close_driver()
    return 0


@pytest.mark.integration
@pytest.mark.parametrize("backend,module", [("kuzudb","kuzu"), ("ladybugdb","ladybug"),
                                           ("relate","relate"), ("falkordb","redislite")])
def test_java_scoped_graph_roundtrip(tmp_path, backend, module):
    if importlib.util.find_spec(module) is None:
        pytest.skip(f"{module} unavailable")
    env = {**os.environ, "CGC_RUNTIME_DB_TYPE":backend, "CGC_EMBEDDED_BUFFER_POOL_MB":"256",
           "SCIP_INDEXER":"false", "ENABLE_VECTOR_RESOLVE":"false", "ENABLE_INHERIT_RESOLVE":"true",
           "PYTHONPATH":str(Path(__file__).parents[2]/"src")}
    result = subprocess.run([sys.executable, __file__, str(tmp_path), backend], env=env,
                            capture_output=True, text=True, timeout=150)
    if result.returncode==77:
        pytest.skip("FalkorDB unavailable; factory fell back to another backend")
    assert result.returncode==0, result.stdout+result.stderr


if __name__=="__main__":
    sys.exit(worker(Path(sys.argv[1]), sys.argv[2]))
