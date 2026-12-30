"""Tests for exact results_total on cut one-hop relationship pages (Issue #1924)."""
import asyncio
import json
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.core.read_timeout import ReadQueryTimeout
from codegraphcontext.server import MCPServer
from codegraphcontext.tools.code_finder import CodeFinder
from codegraphcontext.tools.handlers import analysis_handlers

kuzu = pytest.importorskip("kuzu")


class _CountingSession:
    def __init__(self, inner, log):
        self._inner = inner
        self._log = log

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, *args):
        return self._inner.__exit__(*args)

    def run(self, query, *args, **kwargs):
        self._log.append(query)
        return self._inner.run(query, *args, **kwargs)


class _CountingDriver:
    def __init__(self, inner):
        self._inner = inner
        self.queries = []

    def session(self):
        return _CountingSession(self._inner.session(), self.queries)


class _Adapter:
    def __init__(self, driver):
        self._driver = driver

    def get_driver(self, graph_name=None):
        return self._driver

    def get_backend_type(self) -> str:
        return "kuzudb"


def _mcp_server(finder: CodeFinder) -> MCPServer:
    srv = MCPServer.__new__(MCPServer)
    srv.code_finder = finder
    srv.db_manager = finder.db_manager
    srv.disabled_tools = set()
    srv._context_note_pending = False
    srv.discovered_child_contexts = []
    return srv


@pytest.fixture(scope="module")
def one_hop_graph(tmp_path_factory):
    """Embedded KuzuDB graph with >20 matches for all 7 one-hop query types.

    Also places 3 extra rows in a second repository (/other) so repo_path scoping
    is verified on both the row query and the companion count query.
    """
    tmp_path = tmp_path_factory.mktemp("one_hop_results_total")
    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    repo_a = (tmp_path / "repo_a").resolve().as_posix()
    repo_b = (tmp_path / "repo_b").resolve().as_posix()

    try:
        with driver.session() as s:
            s.run("CREATE (:Repository {name: 'repo_a', path: $p, is_dependency: false})", p=repo_a)
            s.run("CREATE (:Repository {name: 'repo_b', path: $p, is_dependency: false})", p=repo_b)
            s.run("CREATE (:Module {name: 'json', full_import_name: 'json'})")
            s.run("CREATE (:Module {name: 'json.decoder', full_import_name: 'json.decoder'})")

            hub_path = f"{repo_a}/hub.py"
            other_hub_path = f"{repo_b}/hub.py"
            pipe_path = f"{repo_a}/pipeline.py"
            s.run(
                "CREATE (:Function {uid: $u, name: 'dispatch', path: $p, line_number: 1, is_dependency: false})",
                u=f"dispatch:{hub_path}:1", p=hub_path,
            )
            s.run(
                "CREATE (:Function {uid: $u, name: 'dispatch', path: $p, line_number: 1, is_dependency: false})",
                u=f"dispatch:{other_hub_path}:1", p=other_hub_path,
            )
            s.run(
                "CREATE (:Function {uid: $u, name: 'orchestrate', path: $p, line_number: 1, is_dependency: false})",
                u=f"orchestrate:{pipe_path}:1", p=pipe_path,
            )

            # 25 rows in repo_a + 3 rows in repo_b = 28 total
            for idx in range(28):
                base = repo_a if idx < 25 else repo_b
                repo_name = "repo_a" if idx < 25 else "repo_b"
                fpath = f"{base}/mod_{idx:02d}.py"
                s.run(
                    "CREATE (:File {name: $n, path: $p, relative_path: $n, is_dependency: false})",
                    n=f"mod_{idx:02d}.py", p=fpath,
                )
                # Leave last 2 files in repo_a unlinked from Repository to exercise OPTIONAL MATCH NULL repo
                if idx not in (23, 24):
                    s.run(
                        "MATCH (r:Repository {name: $r}), (f:File {path: $p}) CREATE (r)-[:CONTAINS]->(f)",
                        r=repo_name, p=fpath,
                    )
                s.run(
                    "MATCH (f:File {path: $p}), (m:Module {name: 'json'}) CREATE (f)-[:IMPORTS {alias: NULL}]->(m)",
                    p=fpath,
                )
                # Add second matching module import on first file so importer count must deduplicate per file
                if idx == 0:
                    s.run(
                        "MATCH (f:File {path: $p}), (m:Module {name: 'json.decoder'}) "
                        "CREATE (f)-[:IMPORTS {alias: 'jd'}]->(m)",
                        p=fpath,
                    )

                fn_uid = f"fn_{idx:02d}:{fpath}:10"
                s.run(
                    "CREATE (:Function {uid: $u, name: $n, path: $p, line_number: 10, "
                    "is_dependency: false, decorators: $dec, arg_types: $at})",
                    u=fn_uid, n=f"fn_{idx:02d}", p=fpath,
                    dec=["@cached"],
                    at=["payload"] if idx >= 20 else [],
                )
                s.run(
                    "MATCH (f:File {path: $p}), (fn:Function {uid: $u}) CREATE (f)-[:CONTAINS]->(fn)",
                    p=fpath, u=fn_uid,
                )

                # Callers of dispatch (in hub_path for repo_a, other_hub_path for repo_b)
                target_uid = f"dispatch:{hub_path}:1" if idx < 25 else f"dispatch:{other_hub_path}:1"
                s.run(
                    "MATCH (a:Function {uid: $u}), (b:Function {uid: $t}) "
                    "CREATE (a)-[:CALLS {line_number: 12, args: ['x'], args_key: 'x'}]->(b)",
                    u=fn_uid, t=target_uid,
                )
                # Duplicate HEURISTIC_CALLS edge with identical grouping key for idx == 0
                if idx == 0:
                    s.run(
                        "MATCH (a:Function {uid: $u}), (b:Function {uid: $t}) "
                        "CREATE (a)-[:HEURISTIC_CALLS {line_number: 12, args: ['x'], args_key: 'x'}]->(b)",
                        u=fn_uid, t=target_uid,
                    )

                # Callees of orchestrate
                s.run(
                    "MATCH (a:Function {uid: $o}), (b:Function {uid: $u}) "
                    "CREATE (a)-[:CALLS {line_number: $l, args: ['y'], args_key: 'y', full_call_name: $n}]->(b)",
                    o=f"orchestrate:{pipe_path}:1", u=fn_uid, l=idx + 2, n=f"fn_{idx:02d}",
                )

                # Parameter 'payload' for first 20 functions (remaining 8 match via arg_types above)
                if idx < 20:
                    par_uid = f"payload:{fpath}:10"
                    s.run(
                        "CREATE (:Parameter {uid: $u, name: 'payload', path: $p, function_line_number: 10})",
                        u=par_uid, p=fpath,
                    )
                    s.run(
                        "MATCH (fn:Function {uid: $fn}), (par:Parameter {uid: $par}) "
                        "CREATE (fn)-[:HAS_PARAMETER]->(par)",
                        fn=fn_uid, par=par_uid,
                    )

                # Variable 'threshold' bound in each file
                var_uid = f"threshold:{fpath}:15"
                s.run(
                    "CREATE (:Variable {uid: $u, name: 'threshold', path: $p, line_number: 15, "
                    "value: '1', context: 'assign', is_dependency: false})",
                    u=var_uid, p=fpath,
                )
                s.run(
                    "MATCH (f:File {path: $p}), (v:Variable {uid: $v}) CREATE (f)-[:CONTAINS]->(v)",
                    p=fpath, v=var_uid,
                )

                # Class with method 'render'
                cls_uid = f"Shape_{idx:02d}:{fpath}:20"
                m_uid = f"render:{fpath}:21"
                s.run(
                    "CREATE (:Class {uid: $u, name: $n, path: $p, line_number: 20, is_dependency: false})",
                    u=cls_uid, n=f"Shape_{idx:02d}", p=fpath,
                )
                s.run(
                    "MATCH (f:File {path: $p}), (c:Class {uid: $c}) CREATE (f)-[:CONTAINS]->(c)",
                    p=fpath, c=cls_uid,
                )
                s.run(
                    "CREATE (:Function {uid: $u, name: 'render', path: $p, line_number: 21, is_dependency: false})",
                    u=m_uid, p=fpath,
                )
                s.run(
                    "MATCH (c:Class {uid: $c}), (m:Function {uid: $m}) CREATE (c)-[:CONTAINS]->(m)",
                    c=cls_uid, m=m_uid,
                )

        counting = _CountingDriver(driver)
        finder = CodeFinder(_Adapter(counting))
        yield finder, counting, repo_a, hub_path, pipe_path
    finally:
        manager.close_driver()


@pytest.mark.parametrize(
    "query_type,target",
    [
        ("find_callers", "dispatch"),
        ("find_callees", "orchestrate"),
        ("find_importers", "json"),
        ("find_functions_by_argument", "payload"),
        ("find_functions_by_decorator", "@cached"),
        ("who_modifies", "threshold"),
        ("modifies", "threshold"),
        ("mutations", "threshold"),
        ("changes", "threshold"),
        ("variable_usage", "threshold"),
        ("overrides", "render"),
        ("implementations", "render"),
        ("polymorphism", "render"),
    ],
)
def test_cut_one_hop_pages_report_exact_results_total_and_uncut_skip_count(
    one_hop_graph, monkeypatch, query_type, target
):
    finder, counting, repo_a, _hub, _pipe = one_hop_graph
    monkeypatch.setenv("TOOL_RESULT_LIMITS", "{}")
    srv = _mcp_server(finder)

    # Importer lookup also checks for locally resolved JS/TS modules.
    discovery_queries = int(query_type == "find_importers")
    # 1. Cut page (default limit 20 < 28 total): row query and exact count
    counting.queries.clear()
    cut = asyncio.run(
        srv.handle_tool_call(
            "analyze_code_relationships",
            {"query_type": query_type, "target": target},
        )
    )
    payload = json.loads(json.dumps(cut))
    assert payload["success"] is True
    assert payload["truncated"] is True
    assert payload["result_limit"] == 20
    assert payload["results_total"] == 28
    assert payload["results"]["results_total"] == 28
    assert len(payload["results"]["results"]) == 20
    assert len(counting.queries) == 2 + discovery_queries

    # 2. Scoped by repo_path (cut: limit 10 < 25 in repo_a): results_total matches scoped count 25
    counting.queries.clear()
    scoped_cut = asyncio.run(
        srv.handle_tool_call(
            "analyze_code_relationships",
            {"query_type": query_type, "target": target, "repo_path": repo_a, "result_limit": 10},
        )
    )
    assert scoped_cut["truncated"] is True
    assert scoped_cut["result_limit"] == 10
    assert scoped_cut["results_total"] == 25
    assert scoped_cut["results"]["results_total"] == 25
    assert len(scoped_cut["results"]["results"]) == 10
    rel_queries = [q for q in counting.queries if "MATCH (r:Repository)" not in q]
    assert len(rel_queries) == 2 + discovery_queries
    assert sum("RETURN count(*) AS total" in q for q in rel_queries) == 1

    # 3. Exact fit (limit == 28): uncut, NO count query, NO results_total
    counting.queries.clear()
    exact_fit = asyncio.run(
        srv.handle_tool_call(
            "analyze_code_relationships",
            {"query_type": query_type, "target": target, "result_limit": 28},
        )
    )
    assert exact_fit["truncated"] is False
    assert exact_fit["result_limit"] == 28
    assert len(exact_fit["results"]["results"]) == 28
    assert "results_total" not in exact_fit
    assert "results_total" not in exact_fit["results"]
    assert len(counting.queries) == 1 + discovery_queries
    assert sum("RETURN count(*) AS total" in q for q in counting.queries) == 0

    # 4. Larger limit (limit 50 > 28): uncut, NO count query, NO results_total
    counting.queries.clear()
    uncut = asyncio.run(
        srv.handle_tool_call(
            "analyze_code_relationships",
            {"query_type": query_type, "target": target, "result_limit": 50},
        )
    )
    assert uncut["truncated"] is False
    assert len(uncut["results"]["results"]) == 28
    assert "results_total" not in uncut
    assert "results_total" not in uncut["results"]
    assert len(counting.queries) == 1 + discovery_queries
    assert sum("RETURN count(*) AS total" in q for q in counting.queries) == 0


def test_context_scoped_count_and_clamped_ceiling_preserve_exact_total(one_hop_graph, monkeypatch):
    finder, counting, _repo_a, hub_path, pipe_path = one_hop_graph
    monkeypatch.setenv(
        "TOOL_RESULT_LIMITS",
        json.dumps({"find_callers": 10, "find_callers_max": 12, "find_callees": 10, "find_callees_max": 12}),
    )
    srv = _mcp_server(finder)

    # find_callers with context=hub_path matches only the 25 callers of repo_a/hub.py's dispatch
    counting.queries.clear()
    callers = asyncio.run(
        srv.handle_tool_call(
            "analyze_code_relationships",
            {"query_type": "find_callers", "target": "dispatch", "context": hub_path, "result_limit": 50},
        )
    )
    assert callers["truncated"] is True
    assert callers["result_limit"] == 12
    assert callers["result_limit_requested"] == 50
    assert callers["results_total"] == 25
    assert callers["results"]["results_total"] == 25
    assert len(callers["results"]["results"]) == 12
    assert len(counting.queries) == 2

    # find_callees with context=pipe_path matches all 28 callees of pipeline.py's orchestrate
    counting.queries.clear()
    callees = asyncio.run(
        srv.handle_tool_call(
            "analyze_code_relationships",
            {"query_type": "find_callees", "target": "orchestrate", "context": pipe_path, "result_limit": 50},
        )
    )
    assert callees["truncated"] is True
    assert callees["result_limit"] == 12
    assert callees["result_limit_requested"] == 50
    assert callees["results_total"] == 28
    assert callees["results"]["results_total"] == 28
    assert len(callees["results"]["results"]) == 12
    assert len(counting.queries) == 2


def test_count_query_timeout_preserves_page(monkeypatch):
    monkeypatch.setenv("TOOL_RESULT_LIMITS", "{}")
    session = MagicMock()
    session.__enter__.return_value = session
    session.__exit__.return_value = False

    first_res = MagicMock()
    first_res.data.return_value = [
        {"caller_function": f"c{i}", "target_file_path": "a.py"} for i in range(6)
    ]
    session.run.side_effect = [first_res, ReadQueryTimeout("find_callers", 1.0)]

    driver = MagicMock()
    driver.session.return_value = session
    db_mgr = MagicMock()
    db_mgr.get_driver.return_value = driver
    finder = CodeFinder(db_mgr)

    resp = analysis_handlers.analyze_code_relationships(
        finder, query_type="find_callers", target="dispatch", result_limit=5
    )
    assert resp["success"] is True
    assert resp["truncated"] is True
    assert len(resp["results"]["results"]) == 5
    assert resp["results_total"] == 6
    assert resp["results_total_is_lower_bound"] is True
    assert resp["results"]["results_total_is_lower_bound"] is True
    assert "Exact count unavailable" in resp["results_total_notice"]

    # A timeout before the page is read must still surface as an error.
    session.run.side_effect = ReadQueryTimeout("find_callers", 1.0)
    timed_out = analysis_handlers.analyze_code_relationships(
        finder, query_type="find_callers", target="dispatch", result_limit=5
    )
    assert timed_out.get("timed_out") is True
    assert "error" in timed_out
