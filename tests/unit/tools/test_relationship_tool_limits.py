"""Unit tests for relationship query tool limits and truncation flags (Issue #1542)."""
import json
from pathlib import Path
import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.handlers import analysis_handlers

kuzu = pytest.importorskip("kuzu")


class _KuzuDBAdapter:
    def __init__(self, driver):
        self._driver = driver

    def get_driver(self, graph_name=None):
        return self._driver

    def get_backend_type(self) -> str:
        return "kuzudb"


def test_find_callers_truncation(tmp_path, monkeypatch):
    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            session.run(
                "CREATE (:Function {uid: 'target:lib.py:1', name: 'target_fn', path: 'lib.py', "
                "line_number: 1, is_dependency: false})"
            )
            for i in range(25):
                caller_name = f"caller_{i}"
                session.run(
                    "CREATE (:Function {uid: $uid, name: $name, path: 'app.py', "
                    "line_number: $line, is_dependency: false})",
                    uid=f"{caller_name}:app.py:{i+10}",
                    name=caller_name,
                    line=i + 10,
                )
                session.run(
                    "MATCH (a:Function {name: $caller}), (b:Function {name: 'target_fn'}) "
                    "CREATE (a)-[:CALLS {line_number: $line}]->(b)",
                    caller=caller_name,
                    line=i + 10,
                )

        finder = CodeFinder(_KuzuDBAdapter(driver))

        # Default limit 20
        res = finder.analyze_code_relationships("find_callers", "target_fn")
        assert len(res["results"]) == 20
        assert res["truncated"] is True
        assert res["result_limit"] == 20
        assert res["summary"] == "Found 20 call-site matches for 'target_fn' (truncated — more exist)"

        # Handler forwarding
        handler_res = analysis_handlers.analyze_code_relationships(finder, query_type="find_callers", target="target_fn")
        assert handler_res["truncated"] is True
        assert handler_res["result_limit"] == 20

        # Custom config limit 50 via TOOL_RESULT_LIMITS
        monkeypatch.setenv("TOOL_RESULT_LIMITS", json.dumps({"find_callers": 50}))
        res_custom = finder.analyze_code_relationships("find_callers", "target_fn")
        assert len(res_custom["results"]) == 25
        assert res_custom["truncated"] is False
        assert res_custom["result_limit"] == 50
        assert "(truncated" not in res_custom["summary"]

        exact = finder.analyze_code_relationships("find_callers", "target_fn", result_limit=25)
        assert exact["results"] == res_custom["results"]
        assert exact["truncated"] is False
        assert exact["result_limit"] == 25

        monkeypatch.setenv("TOOL_RESULT_LIMITS", '{"find_callers": 24, "find_callers_max": 5}')
        clamped = finder.analyze_code_relationships("find_callers", "target_fn", result_limit=80)
        assert clamped["results"] == res_custom["results"][:24]
        assert clamped["result_limit"] == 24
        assert clamped["result_limit_requested"] == 80
        assert clamped["truncated"] is True
    finally:
        manager.close_driver()


def test_find_callees_truncation(tmp_path):
    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            session.run(
                "CREATE (:Function {uid: 'caller:app.py:1', name: 'caller_fn', path: 'app.py', "
                "line_number: 1, is_dependency: false})"
            )
            for i in range(30):
                callee_name = f"callee_{i}"
                session.run(
                    "CREATE (:Function {uid: $uid, name: $name, path: 'lib.py', "
                    "line_number: $line, is_dependency: false})",
                    uid=f"{callee_name}:lib.py:{i+10}",
                    name=callee_name,
                    line=i + 10,
                )
                session.run(
                    "MATCH (a:Function {name: 'caller_fn'}), (b:Function {name: $callee}) "
                    "CREATE (a)-[:CALLS {line_number: $line}]->(b)",
                    callee=callee_name,
                    line=i + 10,
                )

        finder = CodeFinder(_KuzuDBAdapter(driver))
        res = finder.analyze_code_relationships("find_callees", "caller_fn")
        assert len(res["results"]) == 20
        assert res["truncated"] is True
        assert res["result_limit"] == 20
        assert "(truncated — more exist)" in res["summary"]
    finally:
        manager.close_driver()


def test_find_importers_truncation(tmp_path):
    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            session.run("CREATE (:Module {name: 'mod_a', full_import_name: 'mod_a'})")
            for i in range(25):
                file_path = f"src/file_{i}.py"
                session.run(
                    "CREATE (:File {name: $name, path: $path, relative_path: $path, is_dependency: false})",
                    name=f"file_{i}.py",
                    path=file_path,
                )
                session.run(
                    "MATCH (f:File {path: $path}), (m:Module {name: 'mod_a'}) "
                    "CREATE (f)-[:IMPORTS {alias: NULL}]->(m)",
                    path=file_path,
                )

        finder = CodeFinder(_KuzuDBAdapter(driver))
        res = finder.analyze_code_relationships("find_importers", "mod_a")
        assert len(res["results"]) == 20
        assert res["truncated"] is True
        assert res["result_limit"] == 20
        assert "(truncated — more exist)" in res["summary"]
    finally:
        manager.close_driver()


def test_regression_untruncated_results(tmp_path):
    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    try:
        with driver.session() as session:
            session.run(
                "CREATE (:Function {uid: 'target:lib.py:1', name: 'target_fn', path: 'lib.py', "
                "line_number: 1, is_dependency: false})"
            )
            for i in range(5):
                caller_name = f"caller_{i}"
                session.run(
                    "CREATE (:Function {uid: $uid, name: $name, path: 'app.py', "
                    "line_number: $line, is_dependency: false})",
                    uid=f"{caller_name}:app.py:{i+10}",
                    name=caller_name,
                    line=i + 10,
                )
                session.run(
                    "MATCH (a:Function {name: $caller}), (b:Function {name: 'target_fn'}) "
                    "CREATE (a)-[:CALLS {line_number: $line}]->(b)",
                    caller=caller_name,
                    line=i + 10,
                )

        finder = CodeFinder(_KuzuDBAdapter(driver))
        res = finder.analyze_code_relationships("find_callers", "target_fn")
        assert len(res["results"]) == 5
        assert res["truncated"] is False
        assert res["result_limit"] == 20
        assert "(truncated" not in res["summary"]
    finally:
        manager.close_driver()


@pytest.fixture(params=["kuzudb", "generic"])
def module_graph(request, tmp_path):
    """60 files import 'json'; the first also imports 'rare' and 60 other modules.

    "generic" runs the query every non-Kuzu backend gets, on the same embedded database.
    """
    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    adapter = _KuzuDBAdapter(driver)
    adapter.get_backend_type = lambda: request.param
    modules = ["json", "rare"] + [f"other{i:02}" for i in range(60)]
    files = [f"f{i:02}.py" for i in range(60)]
    imports = [(path, "json", 1) for path in files]
    imports += [(files[0], name, line) for line, name in enumerate(modules[1:], start=2)]
    try:
        with driver.session() as session:
            session.run("UNWIND $names AS n CREATE (:Module {name: n, full_import_name: n})", names=modules)
            session.run(
                "UNWIND $paths AS p CREATE (:File {name: p, path: p, relative_path: p, is_dependency: false})",
                paths=files,
            )
            session.run(
                "UNWIND $rows AS row MATCH (f:File {path: row.p}), (m:Module {name: row.m}) "
                "CREATE (f)-[:IMPORTS {line_number: row.n}]->(m)",
                rows=[{"p": path, "m": name, "n": line} for path, name, line in imports],
            )
        yield CodeFinder(adapter)
    finally:
        manager.close_driver()


@pytest.mark.parametrize("query_type", ["module_deps", "module_dependencies", "module_usage"])
def test_module_deps_reports_cut_lists(module_graph, query_type):
    response = analysis_handlers.analyze_code_relationships(module_graph, query_type=query_type, target="json")
    assert (response["truncated"], response["result_limit"]) == (True, 50)
    answer = response["results"]
    assert [row["importer_file_path"] for row in answer["results"]["importers"]] == [f"f{i:02}.py" for i in range(50)]
    assert len(answer["results"]["imports"]) == 50
    assert answer["summary"] == (
        "Showing the first 50 imports of module 'json' (importers and imports truncated — more exist)"
    )


def test_module_deps_names_the_only_cut_list(module_graph):
    answer = module_graph.analyze_code_relationships("module_deps", "rare")
    assert answer["truncated"] is True
    assert answer["results"]["importers_truncated"] is False
    assert answer["results"]["imports_truncated"] is True
    assert answer["summary"] == "Module 'rare' is imported by 1 files (imports truncated — more exist)"


def test_module_deps_honours_configured_limit(module_graph, monkeypatch):
    def ask(limit):
        monkeypatch.setenv("TOOL_RESULT_LIMITS", json.dumps({"module_deps": limit}))
        return module_graph.analyze_code_relationships("module_deps", "json")

    full, small = ask(61), ask(10)
    assert (len(full["results"]["importers"]), len(full["results"]["imports"])) == (60, 61)
    assert full["truncated"] is False  # exactly at the limit is not a cut
    assert full["summary"] == "Module 'json' is imported by 60 files"
    assert small["truncated"] is True
    for key in ("importers", "imports"):
        assert small["results"][key] == full["results"][key][:10]
