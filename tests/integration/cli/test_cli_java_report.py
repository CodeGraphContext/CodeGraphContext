"""Regression for repository scope in the Java report (#889)."""

import asyncio

import pytest
from typer.testing import CliRunner

import codegraphcontext.cli.main as cli
from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.report_generator import generate_report
from codegraphcontext.utils.tree_sitter_manager import get_tree_sitter_manager

pytest.importorskip("kuzu")

_SOURCE = """
package store;
@RestController
@RequestMapping("/api")
class NAMEController {
    @Autowired NAMEService service;
    @GetMapping("/NAME")
    public String listNAME() { return service.getNAME(); }
}
@Service
class NAMEService {
    @Transactional
    public String getNAME() { return ""; }
}
"""


async def _index_shops(manager, root):
    jobs = JobManager()
    builder = GraphBuilder(manager, jobs, asyncio.get_running_loop())
    for dirname, name in (("shop", "Order"), ("shop-legacy", "Legacy")):
        repo = root / dirname
        repo.mkdir()
        (repo / f"{name}Controller.java").write_text(_SOURCE.replace("NAME", name), encoding="utf-8")
        job_id = jobs.create_job(str(repo), is_dependency=False)
        await builder.build_graph_from_path_async(repo, job_id=job_id)


def _add_module_dependencies(manager, root):
    with manager.get_driver().session() as session:
        for artifact, dirname in (("api", "shop"), ("core", "shop"), ("legacy", "shop-legacy")):
            session.run(
                "CREATE (:MavenModule {uid: $artifact, artifact_id: $artifact, "
                "version: '1', repo_path: $root})",
                artifact=artifact, root=(root / dirname).as_posix(),
            )
        for dep in ("core", "legacy"):
            session.run(
                "MATCH (m:MavenModule {artifact_id: 'api'}), (dep:MavenModule {artifact_id: $dep}) "
                "CREATE (m)-[:MODULE_DEPENDS_ON]->(dep)",
                dep=dep,
            )


@pytest.mark.integration
def test_spring_report_scopes_matching_prefixes_and_dependency_targets(tmp_path, monkeypatch):
    if not get_tree_sitter_manager().is_language_available("java"):
        pytest.skip("Java grammar unavailable")
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
    for flag in ("SCIP_INDEXER", "ENABLE_INHERIT_RESOLVE", "ENABLE_VECTOR_RESOLVE"):
        monkeypatch.setenv(flag, "false")
    for attr in ("_instance", "_db", "_pool"):
        monkeypatch.setattr(KuzuDBManager, attr, None)
    manager = KuzuDBManager(db_path=str(tmp_path / "db"))
    try:
        root = tmp_path.resolve()
        asyncio.run(_index_shops(manager, root))
        _add_module_dependencies(manager, root)
        repo = root / "shop"
        report = generate_report(manager, include_java=True, repo_path=repo.as_posix() + "/")
        assert "| GET | /api/Order | listOrder |" in report
        assert "| SERVICE | 1 |" in report
        assert "| getOrder | shop/OrderController.java |" in report
        assert "| OrderController | shop/OrderController.java | 1 |" in report
        assert "| api | 1 | 1 |" in report
        assert "| core | 1 | 0 |" in report
        assert "legacy" not in report.lower()
        assert "Spring HTTP Endpoints" not in generate_report(manager, repo_path=repo.as_posix())

        monkeypatch.setattr(cli, "_load_credentials", lambda: None)
        monkeypatch.setattr(cli, "_initialize_services", lambda _: (manager, None, None, None))
        output = root / "report.md"
        result = CliRunner().invoke(cli.app, [
            "report", "--spring", "--repo", str(root / "shop-legacy"), "-o", str(output),
        ])
        assert result.exit_code == 0, result.output
        other = output.read_text(encoding="utf-8")
        assert "| GET | /api/Legacy | listLegacy |" in other
        assert "OrderController" not in other
        assert "| legacy | 1 | 0 |" in other
    finally:
        manager.close_driver()
