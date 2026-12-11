"""Ranking correctness for the repository map (#1976).

These tests use synthetic graphs only: no database, no indexing.
"""

from __future__ import annotations

import math
from itertools import permutations

from codegraphcontext.tools.repository_map import (
    SymbolInfo,
    pagerank,
    pagerank_detailed,
    rank_repository_files,
    score_symbols,
)


def _approx(left: float, right: float, tolerance: float = 1e-9) -> bool:
    return abs(left - right) <= tolerance


def test_pagerank_star_puts_the_hub_first():
    edges = [(f"leaf{i}", "hub", 1.0) for i in range(10)]
    nodes = ["hub"] + [f"leaf{i}" for i in range(10)]
    ranked = pagerank(nodes, edges)
    assert max(ranked, key=ranked.get) == "hub"
    assert ranked["hub"] > ranked["leaf0"]


def test_pagerank_is_a_distribution_and_sums_to_one():
    ranked = pagerank(["a", "b", "c", "d"], [("a", "b", 2.0), ("b", "c", 1.0)])
    assert _approx(sum(ranked.values()), 1.0)
    assert all(value >= 0 for value in ranked.values())


def test_pagerank_cycle_is_uniform():
    ranked = pagerank(["a", "b", "c"], [("a", "b", 1.0), ("b", "c", 1.0), ("c", "a", 1.0)])
    for value in ranked.values():
        assert _approx(value, 1 / 3)


def test_pagerank_is_independent_of_edge_order():
    edges = [("a", "b", 3.0), ("b", "c", 1.0), ("a", "c", 0.5), ("c", "a", 2.0)]
    baseline = pagerank(["a", "b", "c"], edges)
    for permuted in list(permutations(edges))[:6]:
        assert pagerank(["a", "b", "c"], list(permuted)) == baseline


def test_pagerank_handles_a_dangling_node_without_losing_mass():
    ranked = pagerank(["a", "b"], [("a", "b", 1.0)])
    assert _approx(sum(ranked.values()), 1.0)
    assert ranked["b"] > 0


def test_pagerank_empty_graph():
    assert pagerank([], []) == {}


def test_weighted_edge_direction_matters():
    ranked = pagerank(["a", "b"], [("a", "b", 5.0)])
    assert ranked["b"] > ranked["a"]


def test_hybrid_ranking_rewards_in_degree():
    files = ["hub", "leaf0", "leaf1", "island"]
    edges = [("leaf0", "hub", 1.0), ("leaf1", "hub", 1.0)]
    ranking = rank_repository_files(files, edges)
    assert ranking.scores["hub"] > ranking.scores["island"]
    assert ranking.in_degree["hub"] == 2.0
    assert ranking.algorithm == "pagerank+weighted-indegree"


def test_focus_personalizes_the_walk():
    files = ["hub", "leaf0", "leaf1", "unrelated"]
    edges = [("leaf0", "hub", 1.0), ("leaf1", "hub", 1.0)]
    baseline = rank_repository_files(files, edges)
    focused = rank_repository_files(files, edges, focus_files=["leaf0"])
    assert focused.scores["leaf0"] > baseline.scores["leaf0"]
    assert focused.scores["hub"] > focused.scores["unrelated"]
    assert focused.algorithm == "blended-personalized-pagerank+weighted-indegree"
    assert focused.personalized is not None
    assert focused.converged is True


def test_focus_surfaces_callers_and_callees_above_unrelated_files():
    """Forward-only PPR gave callers ~0.007 while callees got ~0.45.

    The blended walk must keep both directions meaningful. Values are compared
    relatively, not pinned to exact floats.
    """
    files = ["a", "b", "seed", "c", "d", "x", "y", "unrelated"]
    edges = [
        ("a", "seed", 1.0), ("b", "seed", 1.0),   # direct callers
        ("seed", "c", 1.0), ("seed", "d", 1.0),   # direct callees
        ("seed", "x", 1.0), ("x", "y", 1.0),      # two-hop callee chain
    ]
    ranking = rank_repository_files(files, edges, focus_files=["seed"])
    scores = ranking.scores

    assert max(files, key=scores.get) == "seed"
    for caller in ("a", "b"):
        assert scores[caller] > scores["unrelated"] * 5
        assert scores[caller] > 0.05  # meaningful share, not teleport noise
    for callee in ("c", "d", "x"):
        assert scores[callee] > scores["unrelated"] * 5
    # Relevance decays along the callee chain.
    assert scores["seed"] > scores["x"] > scores["y"]
    # Both directions are represented; neither is reduced to noise.
    assert min(scores["a"], scores["b"], scores["c"], scores["d"]) > scores["unrelated"]

    repeated = rank_repository_files(list(reversed(files)), list(reversed(edges)), focus_files=["seed"])
    assert repeated.scores == ranking.scores


def test_pagerank_converges_on_a_three_node_chain():
    result = pagerank_detailed(["a", "b", "c"], [("a", "b", 1.0), ("b", "c", 1.0)])
    assert result.converged is True
    assert result.ranks["a"] < result.ranks["b"] < result.ranks["c"]
    assert _approx(sum(result.ranks.values()), 1.0)


def test_pagerank_converges_on_a_fifty_node_chain_without_plateaus():
    nodes = [f"n{i}" for i in range(50)]
    edges = [(f"n{i}", f"n{i + 1}", 1.0) for i in range(49)]
    result = pagerank_detailed(nodes, edges)
    assert result.converged is True
    assert result.iterations > 30, "the old fixed cap was not enough for this chain"
    values = [result.ranks[node] for node in nodes]
    assert len({round(value, 12) for value in values}) == 50, "30 iterations left n30..n49 tied"
    assert all(values[i] < values[i + 1] for i in range(49))


def test_ranking_reports_actual_iterations_not_the_cap():
    nodes = [f"n{i}" for i in range(50)]
    edges = [(f"n{i}", f"n{i + 1}", 1.0) for i in range(49)]
    ranking = rank_repository_files(nodes, edges)
    direct = pagerank_detailed(nodes, edges)
    assert ranking.iterations == direct.iterations
    assert ranking.iteration_cap == 200
    assert ranking.converged is True
    assert ranking.iterations < ranking.iteration_cap


def test_focused_ranking_iterations_are_bounded_and_reported():
    files = ["a", "b", "seed", "c", "d", "x", "y", "unrelated"]
    edges = [("a", "seed", 1.0), ("b", "seed", 1.0), ("seed", "c", 1.0),
             ("seed", "d", 1.0), ("seed", "x", 1.0), ("x", "y", 1.0)]
    ranking = rank_repository_files(files, edges, focus_files=["seed"])
    assert ranking.converged is True
    assert 0 < ranking.iterations <= ranking.iteration_cap
    assert ranking.iterations < ranking.iteration_cap


def test_pagerank_converges_on_a_long_chain():
    nodes = [f"n{i}" for i in range(300)]
    edges = [(f"n{i}", f"n{i + 1}", 1.0) for i in range(299)]
    result = pagerank_detailed(nodes, edges)
    assert result.converged is True
    assert result.iterations < 200
    assert _approx(sum(result.ranks.values()), 1.0)


def test_pagerank_converges_on_disconnected_components():
    nodes = ["a", "b", "c", "x", "y", "z"]
    edges = [("a", "b", 1.0), ("b", "c", 1.0), ("x", "y", 1.0), ("y", "z", 1.0)]
    result = pagerank_detailed(nodes, edges)
    assert result.converged is True
    assert _approx(sum(result.ranks.values()), 1.0)
    assert result.ranks["c"] > result.ranks["a"]
    assert result.ranks["z"] > result.ranks["x"]


def test_pagerank_single_dangling_node():
    result = pagerank_detailed(["q"], [])
    assert result.ranks == {"q": 1.0}
    assert result.converged is True


def test_ranking_is_deterministic_for_input_order():
    files = ["b", "a", "c"]
    edges = [("a", "b", 2.0), ("b", "c", 1.0)]
    first = rank_repository_files(files, edges, focus_files=["b"])
    second = rank_repository_files(list(reversed(files)), list(reversed(edges)), focus_files=["b"])
    assert first.scores == second.scores
    assert first.pagerank == second.pagerank
    assert first.personalized == second.personalized


def _symbols():
    return [
        SymbolInfo(path="/repo/a.py", name="alpha", kind="Function", line=10),
        SymbolInfo(path="/repo/b.py", name="Beta", kind="Class", line=5),
        SymbolInfo(path="/repo/c.py", name="gamma", kind="Function", line=7),
    ]


def test_symbol_scores_follow_incoming_edges():
    symbols = _symbols()
    edges = [
        ("/repo/a.py", "alpha", "/repo/b.py", "Beta", "CALLS", 3),
        ("/repo/c.py", "gamma", "/repo/b.py", "Beta", "CALLS", 1),
    ]
    scores = score_symbols(symbols, edges, {"/repo/a.py": 0.5, "/repo/b.py": 0.9, "/repo/c.py": 0.1})
    beta = scores[("/repo/b.py", "Beta", 5)]
    alpha = scores[("/repo/a.py", "alpha", 10)]
    assert beta.in_weight == 4.0
    assert beta.score > alpha.score


def test_symbol_scores_count_outgoing_without_inflating_incoming():
    symbols = _symbols()
    edges = [("/repo/a.py", "alpha", "/repo/b.py", "Beta", "CALLS", 2)]
    scores = score_symbols(symbols, edges, {})
    assert scores[("/repo/a.py", "alpha", 10)].out_weight == 2.0
    assert scores[("/repo/a.py", "alpha", 10)].in_weight == 0.0
    assert scores[("/repo/b.py", "Beta", 5)].in_weight == 2.0


def test_symbol_focus_is_explicit_in_the_reason():
    symbols = _symbols()
    scores = score_symbols(symbols, [], {"/repo/b.py": 1.0}, focus_keys={("/repo/b.py", "Beta")})
    beta = scores[("/repo/b.py", "Beta", 5)]
    assert beta.why == "focus"
    assert beta.score > scores[("/repo/c.py", "gamma", 7)].score


def test_symbol_type_prior_breaks_ties_between_unreferenced_symbols():
    symbols = [
        SymbolInfo(path="/repo/a.py", name="helper", kind="Function", line=1),
        SymbolInfo(path="/repo/a.py", name="Service", kind="Class", line=2),
    ]
    scores = score_symbols(symbols, [], {})
    assert scores[("/repo/a.py", "Service", 2)].score > scores[("/repo/a.py", "helper", 1)].score


def test_symbol_scores_are_deterministic():
    symbols = list(reversed(_symbols()))
    edges = [("/repo/a.py", "alpha", "/repo/b.py", "Beta", "CALLS", 1)]
    first = {key: value.score for key, value in score_symbols(symbols, edges, {}).items()}
    second = {key: value.score for key, value in score_symbols(list(reversed(symbols)), list(reversed(edges)), {}).items()}
    assert first == second
    assert all(not math.isnan(value) for value in first.values())
