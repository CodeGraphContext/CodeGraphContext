"""Engine behaviour of the repository map on a scripted graph (#1976).

A fake driver routes each Cypher statement to canned rows. This exercises the
real query shapes, ranking and payload assembly without a database.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from codegraphcontext.core.read_timeout import ReadQueryTimeout
from codegraphcontext.tools.repository_map import (
    RepositoryMapError,
    build_repository_map,
    serialize_map,
)


ROOT = (Path(tempfile.gettempdir()).resolve() / "cgc_repository_map_fixture").as_posix()


def _p(rel: str) -> str:
    return f"{ROOT}/{rel}"


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)


class _Session:
    def __init__(self, rows_for, log, timeout=False):
        self._rows_for = rows_for
        self._log = log
        self._timeout = timeout

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, query, **params):
        self._log.append((query, params))
        if self._timeout:
            raise ReadQueryTimeout("get_repository_map", 300)
        return _Result(self._rows_for(query, params))


class _Driver:
    def __init__(self, session):
        self._session = session

    def session(self, *args, **kwargs):
        return self._session


class _Manager:
    def __init__(self, rows_for, backend="neo4j", timeout=False):
        self.log = []
        self._session = _Session(rows_for, self.log, timeout=timeout)
        self._backend = backend

    def get_backend_type(self):
        return self._backend

    def get_driver(self, graph_name=None):
        return _Driver(self._session)


def _default_rows(query, params):
    if "MATCH (r:Repository) RETURN" in query:
        return [{"path": ROOT, "name": "repo"}]
    if "MATCH (f:File) WHERE f.path STARTS WITH $prefix" in query:
        return [{"path": _p("src/a.py")}, {"path": _p("src/b.py")}, {"path": _p("src/c.py")}]
    if "MATCH (n)" in query and "n.name = $name" in query:
        name = params.get("name")
        rows = {
            "Beta": [{"kind": "Class", "name": "Beta", "path": _p("src/b.py"), "line": 5}],
            "alpha": [{"kind": "Function", "name": "alpha", "path": _p("src/a.py"), "line": 10}],
        }
        return rows.get(name, [])
    if "MATCH (a)-[rel:" in query:
        relationship = query.split("[rel:")[1].split("]")[0]
        rows = {
            "CALLS": [
                {"src": _p("src/a.py"), "dst": _p("src/b.py"), "edge_count": 3},
                {"src": _p("src/b.py"), "dst": _p("src/c.py"), "edge_count": 2},
            ],
            "INHERITS": [{"src": _p("src/c.py"), "dst": _p("src/b.py"), "edge_count": 1}],
        }
        return rows.get(relationship, [])
    if "MATCH (f:File)-[:CONTAINS*" in query:
        return [
            {"kind": "Function", "name": "alpha", "path": _p("src/a.py"), "line": 10,
             "args": ["x"], "complexity": 1},
            {"kind": "Class", "name": "Beta", "path": _p("src/b.py"), "line": 5,
             "args": None, "complexity": None},
            {"kind": "Function", "name": "gamma", "path": _p("src/c.py"), "line": 7,
             "args": [], "complexity": 3},
        ]
    if "MATCH (a)-[r:" in query:
        relationship = query.split("[r:")[1].split("]")[0]
        rows = {
            "CALLS": [
                {"from_name": "alpha", "from_path": _p("src/a.py"), "to_name": "Beta",
                 "to_path": _p("src/b.py"), "rel_line": 20, "confidence": "EXTRACTED"},
                {"from_name": "gamma", "from_path": _p("src/c.py"), "to_name": "Beta",
                 "to_path": _p("src/b.py"), "rel_line": 8, "confidence": "INFERRED"},
            ],
            "INHERITS": [
                {"from_name": "gamma", "from_path": _p("src/c.py"), "to_name": "Beta",
                 "to_path": _p("src/b.py"), "confidence": ""},
            ],
        }
        return rows.get(relationship, [])
    return []


def _build(**kwargs):
    manager = _Manager(_default_rows)
    return build_repository_map(manager, **kwargs), manager


def test_map_has_structured_ranked_output():
    payload, _ = _build(budget=4000)
    assert payload["repository"] == ROOT
    assert payload["budget"] == 4000
    assert payload["estimated_tokens"] > 0
    assert payload["files"]
    assert payload["files"][0]["path"] == "src/b.py"
    assert payload["files"][0]["rank"] == 1
    assert payload["ranking"]["files_considered"] == 3
    assert payload["ranking"]["edges_considered"] == 3
    assert payload["truncated"] is False


def test_payload_never_exceeds_the_budget():
    for budget in (256, 400, 800, 2000):
        payload, _ = _build(budget=budget)
        assert len(serialize_map(payload)) / 4 <= budget + 1
        assert payload["estimated_tokens"] <= budget


def test_relationships_reference_selected_symbols():
    payload, _ = _build(budget=4000, max_relationships=10)
    for relationship in payload["relationships"]:
        assert "::" in relationship["from"] and "::" in relationship["to"]
        assert relationship["type"] in {"CALLS", "HEURISTIC_CALLS", "INHERITS", "IMPLEMENTS"}
    assert any("Beta" in rel["to"] for rel in payload["relationships"])
    assert any(rel["confidence"] == "INFERRED" for rel in payload["relationships"] if "confidence" in rel)


def test_focus_resolves_and_prioritizes_the_target_file():
    payload, manager = _build(focus="Beta", budget=4000)
    assert payload["focus"]["kind"] == "symbol"
    assert payload["focus"]["target"] == "src/b.py::Beta"
    beta_file = next(entry for entry in payload["files"] if entry["path"] == "src/b.py")
    assert "focus" in beta_file["reasons"]
    assert any(symbol["name"] == "Beta" for symbol in beta_file["symbols"])
    assert any("n.name = $name" in query for query, _ in manager.log)


def test_directory_focus_does_not_pay_for_a_symbol_lookup():
    payload, manager = _build(focus="src", budget=4000)
    assert payload["focus"]["kind"] == "directory"
    assert payload["focus"]["target"] == "src"
    assert not any("n.name = $name" in query for query, _ in manager.log)


def test_qualified_focus_is_scoped_to_the_file():
    def rows_for(query, params):
        if "MATCH (n)" in query and "n.name = $name" in query:
            return [
                {"kind": "Function", "name": "alpha", "path": _p("src/a.py"), "line": 10},
                {"kind": "Function", "name": "alpha", "path": _p("src/b.py"), "line": 30},
            ]
        return _default_rows(query, params)

    manager = _Manager(rows_for)
    payload = build_repository_map(manager, focus="src/a.py::alpha", budget=4000)
    assert payload["focus"]["target"] == "src/a.py::alpha"


def test_ambiguous_focus_is_an_explicit_error_with_candidates():
    def rows_for(query, params):
        if "MATCH (n)" in query and "n.name = $name" in query:
            return [
                {"kind": "Class", "name": "Dup", "path": _p("src/a.py"), "line": 1},
                {"kind": "Class", "name": "Dup", "path": _p("src/b.py"), "line": 2},
            ]
        return _default_rows(query, params)

    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(_Manager(rows_for), focus="Dup", budget=4000)
    assert error.value.code == "focus_ambiguous"
    assert len(error.value.details["candidates"]) == 2


def test_missing_focus_is_an_explicit_error():
    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(_Manager(_default_rows), focus="NoSuchSymbol", budget=4000)
    assert error.value.code == "focus_not_found"
    assert "under" not in error.value.message


def test_missing_qualified_focus_reports_the_supplied_scope():
    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(_Manager(_default_rows), focus="src/a.py::NoSuchSymbol", budget=4000)
    assert error.value.code == "focus_not_found"
    assert "under" in error.value.message
    assert "src/a.py" in error.value.message


def test_repository_not_indexed():
    manager = _Manager(lambda query, params: [])
    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(manager)
    assert error.value.code == "repository_not_indexed"


def test_empty_repository_is_reported():
    def rows_for(query, params):
        if "MATCH (r:Repository) RETURN" in query:
            return [{"path": ROOT, "name": "repo"}]
        return []

    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(_Manager(rows_for))
    assert error.value.code == "empty_graph"
    assert ROOT in error.value.message


def test_invalid_budget_is_rejected_before_querying():
    for budget in (0, 10, 255, -1, "4000", 1.5, True):
        manager = _Manager(_default_rows)
        with pytest.raises(RepositoryMapError) as error:
            build_repository_map(manager, budget=budget)
        assert error.value.code == "invalid_budget"
        assert manager.log == []


def test_integral_float_budget_is_accepted():
    payload, _ = _build(budget=4000.0)
    assert payload["budget"] == 4000


def test_sparse_graph_still_returns_a_map_with_a_warning():
    def rows_for(query, params):
        if "MATCH (a)-[rel:" in query or "MATCH (a)-[r:" in query:
            return []
        return _default_rows(query, params)

    payload = build_repository_map(_Manager(rows_for), budget=2000)
    assert payload["files"]
    assert payload["warnings"]
    assert any("fell back" in warning or "No CALLS" in warning for warning in payload["warnings"])
    assert all("structural-fallback" in entry["reasons"] for entry in payload["files"])


def test_read_timeout_propagates():
    manager = _Manager(_default_rows, timeout=True)
    with pytest.raises(ReadQueryTimeout):
        build_repository_map(manager)


def test_queries_are_read_only_and_portable():
    _, manager = _build(budget=4000, focus="Beta")
    assert manager.log
    for query, _params in manager.log:
        upper = query.upper()
        for write in ("CREATE ", "MERGE ", "SET ", "DELETE ", "REMOVE ", "DROP ", "APOC.", "GDS."):
            assert write not in upper, f"{write.strip()} in query: {query[:120]}"
        assert "LOAD CSV" not in upper


def test_result_is_deterministic():
    first, _ = _build(budget=1500, focus="Beta")
    second, _ = _build(budget=1500, focus="Beta")
    assert serialize_map(first) == serialize_map(second)
    assert json.loads(serialize_map(first)) == first


_DETERMINISM_SCRIPT = r"""
from codegraphcontext.tools.repository_map import (
    rank_repository_files,
    select_budgeted_records,
    serialize_map,
)

files = [f"pkg/mod_{i:03d}/file_{i:03d}.py" for i in range(40)]
edges = [(files[i], files[(i * 7 + 3) % 40], 1.0) for i in range(40)]
edges += [(files[i], files[(i * 11 + 5) % 40], 0.5) for i in range(0, 40, 3)]
ranking = rank_repository_files(files, edges, focus_files=[files[5]])
ranked = sorted(files, key=lambda path: (-ranking.scores[path], path))
records = [
    {
        "path": path,
        "score": round(ranking.scores[path], 4),
        "rank": index + 1,
        "reasons": ["central"],
        "symbols": [
            {"name": f"symbol_{index}_{n}", "type": "Function", "line": n + 1,
             "score": 1.0, "in": n, "out": index % 3, "why": "fan-in"}
            for n in range(4)
        ],
        "depends_on": [{"path": ranked[(index + 1) % len(ranked)], "edges": {"CALLS": 2}}],
    }
    for index, path in enumerate(ranked)
]
base = {
    "repository": "/determinism/repo",
    "budget": 1200,
    "estimated_tokens": 0,
    "truncated": False,
    "focus": None,
    "ranking": {"algorithm": ranking.algorithm, "files_considered": len(files)},
    "files": [],
    "relationships": [],
    "warnings": [],
}
print(serialize_map(select_budgeted_records(base, records, [], 1200, max_files=10)))
"""


def test_output_is_byte_identical_across_processes_and_hash_seeds():
    """Prompt-cache reuse needs byte stability, not just equal dicts.

    Two fresh interpreters with different hash seeds must serialize the same
    ranked, budgeted map identically.
    """
    source_root = Path(__file__).resolve().parents[3] / "src"
    outputs = []
    for seed in ("0", "12345"):
        env = {
            **os.environ,
            "PYTHONHASHSEED": seed,
            "PYTHONPATH": str(source_root) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        }
        completed = subprocess.run(
            [sys.executable, "-c", _DETERMINISM_SCRIPT],
            capture_output=True,
            text=True,
            env=env,
        )
        assert completed.returncode == 0, completed.stderr
        outputs.append(completed.stdout.strip())
    assert outputs[0] == outputs[1]
    assert json.loads(outputs[0])["estimated_tokens"] <= 1200


def test_max_symbols_zero_keeps_files_but_drops_symbols():
    payload, _ = _build(budget=4000, max_symbols=0)
    assert payload["files"]
    assert all(entry["symbols"] == [] for entry in payload["files"])


def test_backend_name_is_not_part_of_the_output_contract():
    manager = _Manager(_default_rows, backend="kuzudb")
    payload = build_repository_map(manager, budget=2000)
    assert "backend" not in payload
    assert payload["files"]


def test_repository_can_be_selected_by_indexed_alias():
    def rows_for(query, params):
        if "MATCH (r:Repository) RETURN" in query:
            return [{"path": ROOT, "name": "my-alias"}]
        return _default_rows(query, params)

    for alias in ("my-alias", "MY-ALIAS"):
        payload = build_repository_map(_Manager(rows_for), repo_path=alias, budget=2000)
        assert payload["repository"] == ROOT


def test_duplicate_repository_aliases_are_ambiguous():
    def rows_for(query, params):
        if "MATCH (r:Repository) RETURN" in query:
            return [{"path": ROOT, "name": "dup"}, {"path": ROOT + "-2", "name": "dup"}]
        return []

    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(_Manager(rows_for), repo_path="dup", budget=2000)
    assert error.value.code == "repository_ambiguous"
    assert len(error.value.details["candidates"]) == 2


def test_duplicate_directory_basenames_are_ambiguous():
    first = ROOT + "/one/checkout"
    second = ROOT + "/two/checkout"

    def rows_for(query, params):
        if "MATCH (r:Repository) RETURN" in query:
            return [{"path": first, "name": "first"}, {"path": second, "name": "second"}]
        return []

    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(_Manager(rows_for), repo_path="checkout", budget=2000)
    assert error.value.code == "repository_ambiguous"


def test_exact_repository_path_wins_over_a_matching_alias():
    def rows_for(query, params):
        if "MATCH (r:Repository) RETURN" in query:
            return [{"path": ROOT, "name": "shared"}, {"path": ROOT + "-2", "name": "shared"}]
        return _default_rows(query, params)

    payload = build_repository_map(_Manager(rows_for), repo_path=ROOT, budget=2000)
    assert payload["repository"] == ROOT


def test_missing_repository_is_reported():
    def rows_for(query, params):
        if "MATCH (r:Repository) RETURN" in query:
            return [{"path": ROOT, "name": "known"}]
        return []

    with pytest.raises(RepositoryMapError) as error:
        build_repository_map(_Manager(rows_for), repo_path="unknown", budget=2000)
    assert error.value.code == "repository_not_indexed"


def test_file_dependencies_use_the_full_graph_not_the_candidate_window(monkeypatch):
    """max_files=1 limits the candidate window to 2 files, but a selected
    file's outgoing dependencies must still include files beyond it."""
    def rows_for(query, params):
        if "MATCH (a)-[rel:CALLS]" in query:
            return [
                {"src": _p("src/b.py"), "dst": _p("src/a.py"), "edge_count": 1},
                {"src": _p("src/c.py"), "dst": _p("src/a.py"), "edge_count": 1},
                {"src": _p("src/a.py"), "dst": _p("src/b.py"), "edge_count": 1},
                {"src": _p("src/a.py"), "dst": _p("src/c.py"), "edge_count": 1},
            ]
        if "MATCH (a)-[rel:" in query or "MATCH (a)-[r:" in query:
            return []
        return _default_rows(query, params)

    payload = build_repository_map(_Manager(rows_for), budget=4000, max_files=1)
    assert payload["files"][0]["path"] == "src/a.py"
    dependency_paths = {entry["path"] for entry in payload["files"][0]["depends_on"]}
    assert {"src/b.py", "src/c.py"} <= dependency_paths


def test_edge_scan_cap_is_reported_as_partial(monkeypatch):
    import codegraphcontext.tools.repository_map as module

    monkeypatch.setattr(module, "GROUPED_EDGE_LIMIT", 2)
    payload = build_repository_map(_Manager(_default_rows), budget=4000)
    assert payload["ranking"]["graph_partial"] is True
    assert payload["ranking"]["capped_relationships"] == ["CALLS"]
    assert any("PARTIAL" in warning for warning in payload["warnings"])


def test_symbol_scores_are_normalized_globally():
    payload = build_repository_map(_Manager(_default_rows), budget=4000)
    scores = [symbol["score"] for entry in payload["files"] for symbol in entry["symbols"]]
    assert scores and max(scores) == 1.0
    assert len(set(scores)) > 1, "per-file normalization would make every file's best symbol 1.0"


def test_ranking_metadata_reports_convergence():
    payload = build_repository_map(_Manager(_default_rows), budget=4000)
    ranking = payload["ranking"]
    assert ranking["converged"] is True
    assert 0 < ranking["iterations"] < ranking["iteration_cap"]
    assert ranking["iteration_cap"] == 200
