# src/codegraphcontext/tools/repository_map.py
"""Graph-ranked, token-budgeted repository map (#1976).

A repository map is one compact call that answers: which files and symbols
matter in this indexed repository, how are they related, what is the slice
around a focus target, and how much of that fits in a fixed context budget.

Pipeline (all reads, all bounded):

1. Resolve the indexed ``Repository`` from an explicit path, a repository
   name, or the current directory.
2. List ``File`` nodes under it.
3. Resolve an optional focus (symbol, ``path::Name``, file, or directory).
4. Aggregate cross-file ``CALLS`` / ``HEURISTIC_CALLS`` / ``INHERITS`` /
   ``IMPLEMENTS`` edges into a weighted file graph.
5. Rank with a hybrid of PageRank (personalized at the focus when supplied)
   and weighted in-degree.
6. Read symbols and symbol-level edges for the top candidate files only.
7. Select whole records greedily against a hard token budget and return
   deterministic, repository-relative structured output.

Design rationale and the competitive comparison live in
``docs/REPOSITORY_MAP_DESIGN.md``. The public entry point is
:func:`build_repository_map`; ranking and budget selection are pure functions
so they can be tested on synthetic graphs without a database.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..core.read_timeout import read_driver

TOOL_NAME = "get_repository_map"

# ── tunables ──────────────────────────────────────────────────────────────────

DEFAULT_BUDGET = 4000
MIN_BUDGET = 256
MAX_BUDGET = 200_000
DEFAULT_MAX_FILES = 20
MAX_FILES_CAP = 200
DEFAULT_MAX_SYMBOLS = 8
MAX_SYMBOLS_CAP = 50
DEFAULT_MAX_RELATIONSHIPS = 30
MAX_RELATIONSHIPS_CAP = 500

#: The estimator is model-independent: it segments text the way BPE
#: tokenizers tend to (identifier subwords, punctuation, non-ASCII code points)
#: and is provably no lower than ``ceil(chars / 4)`` for ASCII text. It is an
#: estimate, not an exact model token count.
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|\s+|[^\sA-Za-z0-9_]+")
_SUBWORD_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[A-Za-z]+|[0-9]+")

DAMPING = 0.85
#: Iteration cap for power iteration. The cap is a safety bound, not the
#: expected stopping point: iteration stops as soon as the L1 residual is below
#: PAGERANK_TOLERANCE. 200 iterations at damping 0.85 reduce the residual by
#: roughly 0.85**200, enough for long chains and disconnected components.
PAGERANK_ITERATIONS = 200
PAGERANK_TOLERANCE = 1e-10

FILE_SCAN_LIMIT = 20_000
GROUPED_EDGE_LIMIT = 100_000
SYMBOL_SCAN_LIMIT = 10_000
DETAIL_EDGE_LIMIT = 2_000
FOCUS_MATCH_LIMIT = 200
FOCUS_SEED_LIMIT = 64
MAX_DEPENDENCIES_PER_FILE = 6
MAX_ARGS_PER_SYMBOL = 6

#: Relationship types that carry repository-internal structure, with the
#: weight used for ranking. CONTAINS is excluded on purpose: it would make a
#: file with many definitions a hub without adding cross-file information.
RELATIONSHIP_WEIGHTS: Dict[str, float] = {
    "CALLS": 1.0,
    "HEURISTIC_CALLS": 0.5,
    "INHERITS": 1.0,
    "IMPLEMENTS": 0.8,
}

#: Labels that represent code symbols (as opposed to files, directories,
#: modules, parameters or datasource entities) in the graph.
SYMBOL_LABELS = frozenset({
    "Function", "Class", "Interface", "Trait", "Struct", "Enum", "Record",
    "Union", "Macro", "Mixin", "Extension", "Object",
})

#: Structural prior for a symbol with no incoming/outgoing edges. Types that
#: define APIs rank above leaf functions.
SYMBOL_TYPE_PRIOR: Dict[str, float] = {
    "Class": 1.0, "Interface": 1.0, "Trait": 1.0, "Struct": 0.9,
    "Enum": 0.9, "Record": 0.9, "Union": 0.8, "Object": 0.8,
    "Mixin": 0.8, "Extension": 0.8, "Macro": 0.6, "Function": 0.7,
}


class RepositoryMapError(Exception):
    """A user-actionable failure; serialized by the MCP/CLI adapters."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        return {"error": self.message, "code": self.code, **self.details}


# ── serialization / budgeting ────────────────────────────────────────────────

def serialize_map(payload: Mapping[str, Any]) -> str:
    """Canonical compact JSON for a map payload (stable ordering)."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def _identifier_tokens(identifier: str) -> int:
    """Approximate BPE cost of one identifier, deterministically.

    snake_case is split on ``_`` (each separator costs one token, as the
    underscore usually survives as part of a token), camelCase/PascalCase and
    digit runs are split into subwords, and each subword costs at least one
    token at roughly four ASCII characters per token. This is intentionally
    pessimistic: it never returns less than one token per identifier part.
    """
    parts = [part for part in identifier.split("_") if part]
    if not parts:
        return 1
    total = max(0, len(parts) - 1)  # underscore separators
    for part in parts:
        for chunk in _SUBWORD_RE.findall(part):
            length = len(chunk)
            if chunk.isdigit():
                total += max(1, math.ceil(length / 3))
            else:
                total += max(1, math.ceil(length / 4))
    return max(1, total)


def estimate_tokens(text: str) -> int:
    """Deterministic, model-independent token estimate.

    The estimate is a cautious upper-ish approximation, not an exact count:
    it is always at least ``ceil(len(text) / 4)`` and at least a
    word/punctuation tokenization, but a real BPE tokenizer can still differ
    (rare subwords, emoji grapheme clusters, CJK). Callers must treat it as an
    estimate; the budget is a ceiling on this estimate, not on an exact model
    token count.
    """
    if not text:
        return 1
    total = 0
    for match in _TOKEN_RE.finditer(text):
        token = match.group(0)
        first = token[0]
        if first.isascii() and (first.isalpha() or first == "_"):
            total += _identifier_tokens(token)
        elif first.isascii() and first.isdigit():
            total += max(1, math.ceil(len(token) / 3))
        elif first.isspace():
            total += max(1, math.ceil(len(token) / 4))
        else:
            # Punctuation/symbols get one token each; non-ASCII code points also
            # get one each (CJK and emoji are frequently more, never less).
            total += len(token)
    return max(1, total)


def payload_tokens(payload: Mapping[str, Any]) -> int:
    return estimate_tokens(serialize_map(payload))


def _validate_budget(budget: Any) -> int:
    if isinstance(budget, float) and budget.is_integer():
        budget = int(budget)
    if isinstance(budget, bool) or not isinstance(budget, int):
        raise RepositoryMapError("invalid_budget", "budget must be an integer number of tokens")
    if budget < MIN_BUDGET:
        raise RepositoryMapError(
            "invalid_budget",
            f"budget {budget} is too small; the minimum is {MIN_BUDGET} tokens",
            minimum=MIN_BUDGET,
        )
    if budget > MAX_BUDGET:
        raise RepositoryMapError(
            "invalid_budget",
            f"budget {budget} exceeds the maximum of {MAX_BUDGET} tokens",
            maximum=MAX_BUDGET,
        )
    return budget


def _bounded_int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, parsed))


# ── pure ranking ─────────────────────────────────────────────────────────────

@dataclass
class FileRanking:
    scores: Dict[str, float]
    pagerank: Dict[str, float]
    personalized: Optional[Dict[str, float]]
    in_degree: Dict[str, float]
    out_degree: Dict[str, float]
    algorithm: str
    converged: bool = True
    iterations: int = 0
    iteration_cap: int = PAGERANK_ITERATIONS


def _normalize(values: Mapping[str, float]) -> Dict[str, float]:
    peak = max(values.values(), default=0.0)
    if peak <= 0:
        return {key: 0.0 for key in values}
    return {key: value / peak for key, value in values.items()}


def _normalize_distribution(values: Mapping[str, float]) -> Dict[str, float]:
    total = sum(values.values())
    if total <= 0:
        n = max(1, len(values))
        return {key: 1.0 / n for key in values}
    return {key: value / total for key, value in values.items()}


@dataclass
class PageRankResult:
    ranks: Dict[str, float]
    converged: bool
    iterations: int


def pagerank_detailed(
    nodes: Sequence[str],
    edges: Iterable[Tuple[str, str, float]],
    personalization: Optional[Mapping[str, float]] = None,
    damping: float = DAMPING,
    iterations: int = PAGERANK_ITERATIONS,
    tolerance: float = PAGERANK_TOLERANCE,
) -> PageRankResult:
    """Deterministic weighted PageRank with dangling-mass redistribution.

    ``edges`` are ``(source, target, weight)``; parallel edges are summed.
    Iteration stops when the L1 residual is below *tolerance* or the safety cap
    *iterations* is reached. Iteration order is sorted, so the result is
    reproducible for equal input regardless of dict/set insertion order.
    """
    ordered = sorted(set(nodes))
    if not ordered:
        return PageRankResult(ranks={}, converged=True, iterations=0)
    if personalization:
        base = _normalize_distribution({node: max(0.0, float(personalization.get(node, 0.0))) for node in ordered})
    else:
        base = {node: 1.0 / len(ordered) for node in ordered}

    out_edges: Dict[str, Dict[str, float]] = {node: {} for node in ordered}
    for src, dst, weight in edges:
        if src not in out_edges or dst not in out_edges or weight <= 0:
            continue
        out_edges[src][dst] = out_edges[src].get(dst, 0.0) + float(weight)
    out_weight = {node: sum(targets.values()) for node, targets in out_edges.items()}
    # Precompute sorted transition lists once: sorting inside every iteration
    # made the walk re-sort the same adjacency 100+ times.
    transitions = {
        node: [(dst, weight / out_weight[node]) for dst, weight in sorted(out_edges[node].items())]
        for node in ordered
        if out_weight[node] > 0
    }
    dangling_nodes = [node for node in ordered if out_weight[node] <= 0]

    rank = dict(base)
    converged = False
    iterations_run = 0
    for _ in range(max(1, iterations)):
        iterations_run += 1
        dangling = sum(rank[node] for node in dangling_nodes)
        updated = {node: (1.0 - damping) * base[node] for node in ordered}
        for src in ordered:
            targets = transitions.get(src)
            if not targets:
                continue
            share = damping * rank[src]
            for dst, probability in targets:
                updated[dst] += share * probability
        dangling_share = damping * dangling
        for node in ordered:
            updated[node] += dangling_share * base[node]
        delta = sum(abs(updated[node] - rank[node]) for node in ordered)
        rank = updated
        if delta < tolerance:
            converged = True
            break
    return PageRankResult(ranks=rank, converged=converged, iterations=iterations_run)


def pagerank(
    nodes: Sequence[str],
    edges: Iterable[Tuple[str, str, float]],
    personalization: Optional[Mapping[str, float]] = None,
    damping: float = DAMPING,
    iterations: int = PAGERANK_ITERATIONS,
    tolerance: float = PAGERANK_TOLERANCE,
) -> Dict[str, float]:
    """The rank vector from :func:`pagerank_detailed` (convenience wrapper)."""
    return pagerank_detailed(
        nodes,
        edges,
        personalization=personalization,
        damping=damping,
        iterations=iterations,
        tolerance=tolerance,
    ).ranks


def rank_repository_files(
    files: Sequence[str],
    edges: Iterable[Tuple[str, str, float]],
    focus_files: Optional[Sequence[str]] = None,
) -> FileRanking:
    """Hybrid ranking: 75% PageRank (personalized on focus) + 25% in-degree.

    Without a focus, PageRank is the global walk. With a focus, relevance is a
    60/40 blend of personalized PageRank on the forward graph (callees,
    implementations) and on the reversed graph (callers, implementors), so a
    focus surfaces both what it depends on and what depends on it. Both
    components are max-normalized before blending; the final score is again in
    [0, 1].
    """
    nodes = sorted(set(files))
    node_set = set(nodes)
    edge_list = [(src, dst, float(weight)) for src, dst, weight in edges
                 if src in node_set and dst in node_set and weight > 0]
    in_degree: Dict[str, float] = {node: 0.0 for node in nodes}
    out_degree: Dict[str, float] = {node: 0.0 for node in nodes}
    for src, dst, weight in edge_list:
        in_degree[dst] += weight
        out_degree[src] += weight

    forward_global = pagerank_detailed(nodes, edge_list)
    personalized: Optional[Dict[str, float]] = None
    seeds = [seed for seed in dict.fromkeys(focus_files or []) if seed in node_set]
    converged = forward_global.converged
    iterations = forward_global.iterations
    if seeds:
        # 5% uniform floor keeps the surrounding architecture visible instead
        # of collapsing the map onto the seed.
        personalization = {node: 0.05 / max(1, len(nodes)) for node in nodes}
        for seed in seeds:
            personalization[seed] += 1.0 / len(seeds)
        forward = pagerank_detailed(nodes, edge_list, personalization=personalization)
        reverse_edges = [(dst, src, weight) for src, dst, weight in edge_list]
        reverse = pagerank_detailed(nodes, reverse_edges, personalization=personalization)
        forward_norm = _normalize(forward.ranks)
        reverse_norm = _normalize(reverse.ranks)
        personalized = _normalize({
            node: 0.60 * forward_norm[node] + 0.40 * reverse_norm[node]
            for node in nodes
        })
        converged = forward.converged and reverse.converged
        # Every walk that ran contributes; report the slowest one.
        iterations = max(forward_global.iterations, forward.iterations, reverse.iterations)

    pr_component = _normalize(personalized if personalized is not None else forward_global.ranks)
    degree_component = _normalize(in_degree)
    scores = {
        node: 0.75 * pr_component[node] + 0.25 * degree_component[node]
        for node in nodes
    }
    algorithm = "blended-personalized-pagerank+weighted-indegree" if seeds else "pagerank+weighted-indegree"
    return FileRanking(
        scores=scores,
        pagerank=forward_global.ranks,
        personalized=personalized,
        in_degree=in_degree,
        out_degree=out_degree,
        algorithm=algorithm,
        converged=converged,
        iterations=iterations,
        iteration_cap=PAGERANK_ITERATIONS,
    )


@dataclass(frozen=True)
class SymbolInfo:
    path: str
    name: str
    kind: str
    line: int
    args: Tuple[str, ...] = ()
    complexity: Optional[int] = None

    @property
    def key(self) -> Tuple[str, str, int]:
        return (self.path, self.name, self.line)


@dataclass
class SymbolScore:
    symbol: SymbolInfo
    score: float
    in_weight: float
    out_weight: float
    why: str


def score_symbols(
    symbols: Sequence[SymbolInfo],
    edges: Iterable[Tuple[str, str, str, str, str, int]],
    file_scores: Mapping[str, float],
    focus_keys: Iterable[Tuple[str, str]] = (),
) -> Dict[Tuple[str, str, int], SymbolScore]:
    """Score symbols from aggregated symbol-level edges.

    ``edges`` are ``(from_path, from_name, to_path, to_name, rel_type, count)``.
    Incoming weight dominates (an API others call matters more than a caller),
    with outgoing weight and a type prior as secondary signals. A file-level
    source (a ``File`` node calling a function) contributes incoming weight to
    the callee but is not itself a symbol.

    The result is deterministic: equal-name symbols in one file resolve to the
    lowest line, and ties break by path, line, name.
    """
    by_path_name: Dict[Tuple[str, str], List[SymbolInfo]] = {}
    for symbol in sorted(symbols, key=lambda s: (s.path, s.line, s.name, s.kind)):
        by_path_name.setdefault((symbol.path, symbol.name), []).append(symbol)

    focus = set(focus_keys)
    in_weight: Dict[Tuple[str, str, int], float] = {s.key: 0.0 for s in symbols}
    out_weight: Dict[Tuple[str, str, int], float] = {s.key: 0.0 for s in symbols}

    def resolve(path: str, name: str) -> Optional[SymbolInfo]:
        matches = by_path_name.get((path, name)) or []
        return matches[0] if matches else None

    for from_path, from_name, to_path, to_name, rel, count, *_rest in edges:
        weight = RELATIONSHIP_WEIGHTS.get(rel, 0.5) * max(1, int(count))
        target = resolve(to_path, to_name)
        source = resolve(from_path, from_name)
        if target is not None:
            in_weight[target.key] += weight
        if source is not None:
            out_weight[source.key] += weight

    in_norm = _normalize(in_weight)
    out_norm = _normalize(out_weight)
    scores: Dict[Tuple[str, str, int], SymbolScore] = {}
    for symbol in symbols:
        prior = SYMBOL_TYPE_PRIOR.get(symbol.kind, 0.5)
        raw = 0.55 * in_norm[symbol.key] + 0.30 * out_norm[symbol.key] + 0.15 * prior
        raw += 0.10 * file_scores.get(symbol.path, 0.0)
        is_focus = (symbol.path, symbol.name) in focus
        if is_focus:
            raw += 0.50
        if is_focus:
            why = "focus"
        elif in_norm[symbol.key] >= 0.66:
            why = "fan-in"
        elif out_norm[symbol.key] >= 0.66:
            why = "fan-out"
        else:
            why = "structural"
        scores[symbol.key] = SymbolScore(
            symbol=symbol,
            score=raw,
            in_weight=in_weight[symbol.key],
            out_weight=out_weight[symbol.key],
            why=why,
        )
    return scores


# ── budget selection ────────────────────────────────────────────────────────

def _finalize_payload(
    payload: Dict[str, Any],
    budget: int,
    considered_files: int,
    considered_symbols: int,
    considered_relationships: int,
) -> Dict[str, Any]:
    """Set accounting fields and evict lowest-ranked records until it fits.

    The budget is a hard ceiling on the *estimated* size of the serialized
    payload. Records are evicted whole; JSON is never truncated mid-value.
    """
    for _ in range(256):
        selected_symbols = sum(len(entry.get("symbols", [])) for entry in payload["files"])
        omitted = {
            "files": max(0, considered_files - len(payload["files"])),
            "symbols": max(0, considered_symbols - selected_symbols),
            "relationships": max(0, considered_relationships - len(payload["relationships"])),
        }
        payload["truncated"] = any(value > 0 for value in omitted.values())
        payload["omitted"] = omitted
        # Writing the estimate changes the serialized length, so iterate to a
        # fixed point: the declared number must describe the payload that
        # contains it.
        estimate = payload_tokens(payload)
        if payload.get("estimated_tokens") != estimate:
            payload["estimated_tokens"] = estimate
            continue
        if estimate <= budget:
            return payload
        if payload["relationships"]:
            payload["relationships"].pop()
            continue
        if payload["files"]:
            removed = payload["files"].pop()
            # A relationship must never outlive its endpoint.
            endpoint_prefix = str(removed.get("path", "")) + "::"
            payload["relationships"] = [
                rel for rel in payload["relationships"]
                if not str(rel.get("from", "")).startswith(endpoint_prefix)
                and not str(rel.get("to", "")).startswith(endpoint_prefix)
            ]
            continue
        # Only the header remains and it still does not fit.
        break
    raise RepositoryMapError(
        "invalid_budget",
        "budget is too small for the repository header; increase it",
        minimum=payload_tokens(payload),
        budget=budget,
    )


def select_budgeted_records(
    base_payload: Mapping[str, Any],
    file_records: Sequence[Dict[str, Any]],
    relationship_records: Sequence[Dict[str, Any]],
    budget: int,
    max_files: int = DEFAULT_MAX_FILES,
    max_relationships: int = DEFAULT_MAX_RELATIONSHIPS,
    considered_symbols: int = 0,
    considered_relationships: Optional[int] = None,
    considered_files: Optional[int] = None,
) -> Dict[str, Any]:
    """Greedy whole-record selection under a hard token budget.

    Files are added in the caller's rank order while the re-serialized payload
    fits with a reserve for relationships; relationships are then added one by
    one. A final eviction pass in :func:`_finalize_payload` guarantees the
    returned payload never exceeds *budget* under :func:`estimate_tokens`.
    """
    budget = _validate_budget(budget)
    payload = copy.deepcopy(dict(base_payload))
    payload["files"] = []
    payload["relationships"] = []
    payload["estimated_tokens"] = 0
    payload["truncated"] = False
    payload["omitted"] = {"files": 0, "symbols": 0, "relationships": 0}

    reserve = max(64, budget // 10)
    current_tokens = payload_tokens(payload)
    rejections = 0
    for record in file_records:
        if len(payload["files"]) >= max_files:
            break
        # Cheap pre-check: serializing one record is far cheaper than
        # re-serializing the whole payload, and a record that cannot fit even
        # in the remaining budget never will.
        record_cost = estimate_tokens(serialize_map(record)) + 1
        if payload["files"] and current_tokens + record_cost > budget - reserve:
            rejections += 1
            if rejections >= max_files:
                break
            continue
        payload["files"].append(record)
        new_tokens = payload_tokens(payload)
        if new_tokens > budget - reserve and len(payload["files"]) > 1:
            payload["files"].pop()
            rejections += 1
        elif new_tokens > budget:
            payload["files"].pop()
            rejections += 1
        else:
            current_tokens = new_tokens
            rejections = 0
            continue
        # The budget is full and this lower-ranked record did not fit. Do not
        # re-serialize the whole payload for every remaining file: after a
        # bounded number of misses, stop probing. (A 5,000-file graph used to
        # trigger ~5,000 full serializations here.)
        if rejections >= max_files:
            break

    selected_symbols = {
        (entry["path"], symbol["name"], symbol.get("line", 0))
        for entry in payload["files"]
        for symbol in entry.get("symbols", [])
    }
    selected_files = {entry["path"] for entry in payload["files"]}
    for record in relationship_records:
        if len(payload["relationships"]) >= max_relationships:
            break
        source_path = record.get("_source_path")
        target_path = record.get("_target_path")
        target_key = (target_path, record.get("_target_name"), record.get("_target_line", 0))
        source_ok = source_path in selected_files or (
            (source_path, record.get("_source_name"), record.get("_source_line", 0)) in selected_symbols
        )
        if not source_ok or target_key not in selected_symbols:
            continue
        clean = {key: value for key, value in record.items() if not key.startswith("_")}
        relationship_cost = estimate_tokens(serialize_map(clean)) + 2
        if current_tokens + relationship_cost > budget:
            continue
        payload["relationships"].append(clean)
        new_tokens = payload_tokens(payload)
        if new_tokens > budget:
            payload["relationships"].pop()
            continue
        current_tokens = new_tokens

    return _finalize_payload(
        payload,
        budget,
        considered_files=(len(file_records) if considered_files is None else considered_files),
        considered_symbols=considered_symbols,
        considered_relationships=(
            len(relationship_records) if considered_relationships is None else considered_relationships
        ),
    )


# ── path and focus resolution ───────────────────────────────────────────────

def _norm_key(path: str) -> str:
    # normcase first (it lowercases and, on Windows, turns "/" into "\\"),
    # then normalize the separator back to "/" for storage-style paths.
    return os.path.normcase(str(path)).replace("\\", "/").rstrip("/")


def _same_path(left: str, right: str) -> bool:
    return _norm_key(left) == _norm_key(right)


def _is_within(path: str, root: str) -> bool:
    child, parent = _norm_key(path), _norm_key(root)
    return child == parent or child.startswith(parent + "/")


def _relative(path: str, root: str) -> str:
    if _same_path(path, root):
        return "."
    if _is_within(path, root):
        return path[len(root.rstrip("/")) + 1:]
    return path


def _resolve_repository_path(rows: Sequence[Mapping[str, Any]], repo_path: Optional[str], cwd: Path) -> str:
    indexed = sorted({str(row["path"]).rstrip("/") for row in rows if row.get("path")})
    if not indexed:
        raise RepositoryMapError(
            "repository_not_indexed",
            "No repository is indexed in this database. Run `cgc index <path>` first.",
        )

    raw = (repo_path or "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = cwd / candidate
        target = candidate.resolve().as_posix()
        exact = [path for path in indexed if _same_path(path, target)]
        if exact:
            return max(exact, key=len)
        containing = [path for path in indexed if _is_within(target, path)]
        if containing:
            return max(containing, key=len)
        # A bare repository name is what list_indexed_repositories shows users.
        # The stored Repository.name can differ from the directory basename
        # (for example when the API's repo_name alias was used), so match both.
        raw_key = raw.rstrip("/").lower()
        by_name = sorted({
            str(row["path"]).rstrip("/")
            for row in rows
            if row.get("path")
            and (
                Path(str(row["path"])).name.lower() == raw_key
                or str(row.get("name") or "").lower() == raw_key
            )
        })
        if len(by_name) == 1:
            return by_name[0]
        if len(by_name) > 1:
            raise RepositoryMapError(
                "repository_ambiguous",
                f"Several indexed repositories match {raw!r}; pass a full path.",
                candidates=by_name[:10],
            )
        raise RepositoryMapError(
            "repository_not_indexed",
            f"No indexed repository matches {raw!r}. Use `cgc list` to see indexed repositories.",
            indexed_repositories=len(indexed),
        )

    cwd_posix = cwd.resolve().as_posix()
    containing = [path for path in indexed if _is_within(cwd_posix, path)]
    if containing:
        return max(containing, key=len)
    if len(indexed) == 1:
        return indexed[0]
    raise RepositoryMapError(
        "repository_ambiguous",
        "Several repositories are indexed and none contains the current directory; pass repo_path.",
        candidates=indexed[:10],
    )


@dataclass
class FocusInfo:
    input: str
    kind: str
    target: str
    files: List[str] = field(default_factory=list)
    symbol_keys: List[Tuple[str, str]] = field(default_factory=list)
    match_count: int = 0
    truncated: bool = False

    def to_payload(self, root: str) -> Dict[str, Any]:
        result: Dict[str, Any] = {"input": self.input, "kind": self.kind, "target": self.target}
        if self.match_count > 1:
            result["matches"] = self.match_count
        if self.truncated:
            result["truncated"] = True
        return result


def _files_under(files: Sequence[str], directory: str) -> List[str]:
    return [path for path in files if _is_within(path, directory) and not _same_path(path, directory)]


def _focus_scope(files: Sequence[str], root: str, path_part: str) -> Tuple[Optional[List[str]], str]:
    """Files matched by a focus path (exact file first, then directory)."""
    if not path_part:
        return None, ""
    candidate = Path(path_part).expanduser()
    if not candidate.is_absolute():
        candidate = Path(root) / candidate
    scoped_path = candidate.resolve().as_posix()
    exact = [path for path in files if _same_path(path, scoped_path)]
    if exact:
        return exact, scoped_path
    under = _files_under(files, scoped_path)
    return (under or None), scoped_path


def resolve_focus_from_rows(
    focus: str,
    files: Sequence[str],
    symbol_rows: Sequence[Mapping[str, Any]],
    root: str,
) -> FocusInfo:
    """Resolve a focus string against the file list and symbol lookup rows.

    Precedence: exact file, then directory prefix, then symbol name (optionally
    scoped by ``path::Name``). Ambiguous unqualified symbol names raise
    :class:`RepositoryMapError` with bounded candidates instead of guessing.
    """
    raw = focus.strip()
    if not raw:
        raise RepositoryMapError("focus_not_found", "focus must not be empty")
    path_part, separator, name_part = raw.partition("::")
    path_part = path_part.strip()
    name_part = name_part.strip()

    scope_files: Optional[List[str]] = None
    scoped_path = ""
    if path_part:
        scope_files, scoped_path = _focus_scope(files, root, path_part)

    if scope_files is not None and not name_part:
        kind = "file" if len(scope_files) == 1 and _same_path(scope_files[0], scoped_path) else "directory"
        truncated = len(scope_files) > FOCUS_SEED_LIMIT
        seeds = scope_files[:FOCUS_SEED_LIMIT]
        return FocusInfo(
            input=raw,
            kind=kind,
            target=_relative(scope_files[0], root) if kind == "file" else _relative(scoped_path, root),
            files=seeds,
            match_count=len(scope_files),
            truncated=truncated,
        )

    name = name_part or raw
    rows = [
        row for row in symbol_rows
        if str(row.get("name") or "") == name
        and str(row.get("kind") or "") in SYMBOL_LABELS
        and row.get("path")
    ]
    if scope_files is not None:
        rows = [row for row in rows if any(_is_within(str(row["path"]), path) for path in scope_files)]
    if not rows:
        raise RepositoryMapError(
            "focus_not_found",
            f"Focus target {name!r} was not found"
            + (f" under {path_part!r}" if separator and path_part else "")
            + ". Pass a symbol name, `path::Name`, a file, or a directory.",
        )

    distinct: Dict[Tuple[str, str], Mapping[str, Any]] = {}
    for row in sorted(rows, key=lambda r: (str(r.get("path")), int(r.get("line") or 0), str(r.get("name")))):
        distinct.setdefault((str(row["path"]), str(row["name"])), row)
    if len(distinct) > 1 and not separator:
        candidates = [
            {"name": key[1], "path": _relative(key[0], root), "type": str(row.get("kind") or ""),
             "line": int(row.get("line") or 0)}
            for key, row in sorted(distinct.items())[:10]
        ]
        raise RepositoryMapError(
            "focus_ambiguous",
            f"Focus target {name!r} matches {len(distinct)} symbols. "
            "Disambiguate with `path::Name` or pass one of the candidate paths.",
            candidates=candidates,
        )

    seeds = sorted({key[0] for key in distinct})
    truncated = len(seeds) > FOCUS_SEED_LIMIT
    seeds = seeds[:FOCUS_SEED_LIMIT]
    first = sorted(distinct)[0]
    return FocusInfo(
        input=raw,
        kind="symbol",
        target=f"{_relative(first[0], root)}::{first[1]}",
        files=seeds,
        symbol_keys=sorted({(key[0], key[1]) for key in distinct}),
        match_count=len(distinct),
        truncated=truncated,
    )


# ── database-backed readers ────────────────────────────────────────────────

def _rows(session: Any, query: str, **parameters: Any) -> List[Dict[str, Any]]:
    return [dict(record) for record in session.run(query, **parameters)]


def _repository_rows(session: Any) -> List[Dict[str, Any]]:
    return _rows(session, "MATCH (r:Repository) RETURN r.path AS path, r.name AS name ORDER BY path")


def _file_rows(session: Any, prefix: str, limit: int = FILE_SCAN_LIMIT) -> Tuple[List[str], bool]:
    rows = _rows(
        session,
        "MATCH (f:File) WHERE f.path STARTS WITH $prefix "
        "RETURN f.path AS path ORDER BY path LIMIT $limit",
        prefix=prefix,
        limit=limit,
    )
    paths = [str(row["path"]) for row in rows if row.get("path")]
    return paths, len(paths) >= limit


def _focus_symbol_rows(session: Any, prefix: str, name: str, limit: int = FOCUS_MATCH_LIMIT) -> List[Dict[str, Any]]:
    rows = _rows(
        session,
        """
        MATCH (n)
        WHERE n.path STARTS WITH $prefix AND n.name = $name
        RETURN labels(n)[0] AS kind, n.name AS name, n.path AS path, n.line_number AS line
        ORDER BY path, line, name
        LIMIT $limit
        """,
        prefix=prefix,
        name=name,
        limit=limit,
    )
    if rows:
        return rows
    # Case-insensitive fallback: users type symbol names loosely.
    return _rows(
        session,
        """
        MATCH (n)
        WHERE n.path STARTS WITH $prefix AND toLower(n.name) = $name
        RETURN labels(n)[0] AS kind, n.name AS name, n.path AS path, n.line_number AS line
        ORDER BY path, line, name
        LIMIT $limit
        """,
        prefix=prefix,
        name=name.lower(),
        limit=limit,
    )


def _aggregate_file_edges(session: Any, prefix: str) -> Tuple[List[Tuple[str, str, str, int]], List[str], List[str]]:
    """One grouped query per relationship type.

    Returns ``(rows, warnings, capped_types)``. ``capped_types`` is non-empty
    when a query hit GROUPED_EDGE_LIMIT, which means the file graph is partial:
    rows are cut by the query's deterministic ``ORDER BY src, dst``, not by
    importance.
    """
    collected: List[Tuple[str, str, str, int]] = []
    warnings: List[str] = []
    capped_types: List[str] = []
    for relationship in RELATIONSHIP_WEIGHTS:
        rows = _rows(
            session,
            f"""
            MATCH (a)-[rel:{relationship}]->(b)
            WHERE a.path STARTS WITH $prefix AND b.path STARTS WITH $prefix
            RETURN a.path AS src, b.path AS dst, count(*) AS edge_count
            ORDER BY src, dst
            LIMIT $limit
            """,
            prefix=prefix,
            limit=GROUPED_EDGE_LIMIT,
        )
        if len(rows) >= GROUPED_EDGE_LIMIT:
            capped_types.append(relationship)
            warnings.append(
                f"{relationship} file graph hit the {GROUPED_EDGE_LIMIT}-row cap; "
                "the graph is PARTIAL and edges were omitted by query order "
                "(src, dst), not by rank."
            )
        for row in rows:
            if row.get("src") and row.get("dst"):
                try:
                    count = int(row.get("edge_count") or 0)
                except (TypeError, ValueError):
                    count = 0
                if count > 0:
                    collected.append((str(row["src"]), str(row["dst"]), relationship, count))
    return collected, warnings, capped_types


def _symbol_rows(session: Any, paths: Sequence[str], limit: int = SYMBOL_SCAN_LIMIT) -> Tuple[List[SymbolInfo], bool]:
    if not paths:
        return [], False
    rows = _rows(
        session,
        """
        MATCH (f:File)-[:CONTAINS*1..6]->(n)
        WHERE f.path IN $paths
        RETURN labels(n)[0] AS kind, n.name AS name, n.path AS path,
               n.line_number AS line, n.args AS args,
               n.cyclomatic_complexity AS complexity
        ORDER BY path, line, name
        LIMIT $limit
        """,
        paths=list(paths),
        limit=limit,
    )
    symbols: Dict[Tuple[str, str, int], SymbolInfo] = {}
    for row in rows:
        kind = str(row.get("kind") or "")
        path = str(row.get("path") or "")
        name = str(row.get("name") or "")
        if kind not in SYMBOL_LABELS or not path or not name:
            continue
        try:
            line = int(row.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        raw_args = row.get("args") or []
        if isinstance(raw_args, str):
            args: Tuple[str, ...] = (raw_args,) if raw_args else ()
        else:
            args = tuple(str(arg) for arg in list(raw_args)[:MAX_ARGS_PER_SYMBOL])
        try:
            complexity = int(row["complexity"]) if row.get("complexity") is not None else None
        except (TypeError, ValueError):
            complexity = None
        info = SymbolInfo(path=path, name=name, kind=kind, line=line, args=args, complexity=complexity)
        symbols.setdefault(info.key, info)
    return list(symbols.values()), len(rows) >= limit


def _detail_edge_rows(session: Any, paths: Sequence[str]) -> Tuple[List[Tuple[str, str, str, str, str, int, str]], bool]:
    if not paths:
        return [], False
    collected: List[Tuple[str, str, str, str, str, int, str]] = []
    truncated = False
    for relationship in RELATIONSHIP_WEIGHTS:
        line_expr = "r.line_number AS rel_line," if relationship in {"CALLS", "HEURISTIC_CALLS"} else ""
        # confidence_label exists on CALLS/HEURISTIC_CALLS in every schema
        # generation; ask for it only there so an older INHERITS table without
        # the column cannot fail the whole map on a strongly typed backend.
        confidence_expr = "r.confidence_label AS confidence" if relationship in {"CALLS", "HEURISTIC_CALLS"} else "'' AS confidence"
        rows = _rows(
            session,
            f"""
            MATCH (a)-[r:{relationship}]->(b)
            WHERE a.path IN $paths AND b.path IN $paths
            RETURN a.name AS from_name, a.path AS from_path,
                   b.name AS to_name, b.path AS to_path,
                   {line_expr} {confidence_expr}
            ORDER BY from_path, from_name, to_path, to_name
            LIMIT $limit
            """,
            paths=list(paths),
            limit=DETAIL_EDGE_LIMIT,
        )
        truncated = truncated or len(rows) >= DETAIL_EDGE_LIMIT
        for row in rows:
            from_path, to_path = str(row.get("from_path") or ""), str(row.get("to_path") or "")
            from_name, to_name = str(row.get("from_name") or ""), str(row.get("to_name") or "")
            if not from_path or not to_path:
                continue
            collected.append((from_path, from_name, to_path, to_name, relationship, 1,
                              str(row.get("confidence") or "")))
    return collected, truncated


# ── record construction ────────────────────────────────────────────────────

def _quartile_threshold(values: Sequence[float]) -> float:
    positive = sorted(value for value in values if value > 0)
    if not positive:
        return 0.0
    index = max(0, int(len(positive) * 0.75) - 1)
    return positive[index]


def _file_reasons(
    path: str,
    score: float,
    in_degree: float,
    focus_files: set,
    focus_neighbors: set,
    score_cut: float,
    degree_cut: float,
    has_edges: bool,
) -> List[str]:
    reasons: List[str] = []
    if path in focus_files:
        reasons.append("focus")
    elif path in focus_neighbors:
        reasons.append("focus-neighbor")
    if in_degree >= degree_cut and in_degree > 0:
        reasons.append("high-fan-in")
    if score >= score_cut and score > 0:
        reasons.append("central")
    if not has_edges:
        reasons.append("structural-fallback")
    return reasons[:3]


def _file_dependencies(
    path: str,
    edges_by_source: Mapping[str, Mapping[str, Mapping[str, int]]],
    root: str,
) -> List[Dict[str, Any]]:
    targets = edges_by_source.get(path) or {}
    ranked = sorted(
        targets.items(),
        key=lambda item: (-sum(RELATIONSHIP_WEIGHTS.get(rel, 0.5) * count for rel, count in item[1].items()), item[0]),
    )
    result: List[Dict[str, Any]] = []
    for target, counts in ranked[:MAX_DEPENDENCIES_PER_FILE]:
        result.append({
            "path": _relative(target, root),
            "edges": {rel: counts[rel] for rel in sorted(counts)},
        })
    return result


def _build_file_record(
    path: str,
    root: str,
    rank: int,
    score: float,
    reasons: Sequence[str],
    symbol_scores: Mapping[Tuple[str, str, int], SymbolScore],
    max_symbols: int,
    focus_keys: set,
    dependencies: Sequence[Dict[str, Any]],
    symbol_peak: float = 1.0,
) -> Tuple[Dict[str, Any], List[Tuple[str, str, int]]]:
    candidates = sorted(
        (entry for entry in symbol_scores.values() if entry.symbol.path == path),
        key=lambda entry: (-entry.score, entry.symbol.line, entry.symbol.name),
    )
    if max_symbols < 0:
        max_symbols = 0
    selected = candidates[:max_symbols]
    focus_entries = [entry for entry in candidates if (entry.symbol.path, entry.symbol.name) in focus_keys]
    if focus_entries and focus_entries[0] not in selected and max_symbols > 0:
        selected = selected[: max_symbols - 1] + [focus_entries[0]]
        selected.sort(key=lambda entry: (-entry.score, entry.symbol.line, entry.symbol.name))

    peak = symbol_peak if symbol_peak > 0 else 1.0
    symbols_payload: List[Dict[str, Any]] = []
    for entry in selected:
        item: Dict[str, Any] = {
            "name": entry.symbol.name,
            "type": entry.symbol.kind,
            "line": entry.symbol.line,
            "score": round(entry.score / peak, 4),
            "in": round(entry.in_weight, 2),
            "out": round(entry.out_weight, 2),
        }
        if entry.symbol.args:
            item["args"] = list(entry.symbol.args)
        if entry.why:
            item["why"] = entry.why
        symbols_payload.append(item)

    record: Dict[str, Any] = {
        "path": _relative(path, root),
        "score": round(score, 4),
        "rank": rank,
        "reasons": list(reasons),
        "symbols": symbols_payload,
    }
    if dependencies:
        record["depends_on"] = list(dependencies)
    return record, [entry.symbol.key for entry in selected]


def _relationship_records(
    edges: Sequence[Tuple[str, str, str, str, str, int]],
    root: str,
    symbol_lookup: Mapping[Tuple[str, str], int],
    selected_symbols: set,
    selected_files: set,
) -> List[Dict[str, Any]]:
    aggregated: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for from_path, from_name, to_path, to_name, rel, count, confidence in edges:
        source_is_symbol = (from_path, from_name) in symbol_lookup
        target_is_symbol = (to_path, to_name) in symbol_lookup
        if not target_is_symbol:
            continue
        if not source_is_symbol and from_path not in selected_files:
            continue
        target_line = symbol_lookup[(to_path, to_name)]
        source_line = symbol_lookup.get((from_path, from_name), 0)
        target_key = (to_path, to_name, target_line)
        if target_key not in selected_symbols:
            continue
        if source_is_symbol and (from_path, from_name, source_line) not in selected_symbols:
            continue
        source_label = f"{_relative(from_path, root)}::{from_name}" if source_is_symbol else f"{_relative(from_path, root)}::<file>"
        target_label = f"{_relative(to_path, root)}::{to_name}"
        key = (source_label, target_label, rel)
        entry = aggregated.setdefault(
            key,
            {"from": source_label, "to": target_label, "type": rel, "count": 0,
             "_confidence_counts": {}},
        )
        entry["count"] += max(1, int(count))
        if confidence:
            entry["_confidence_counts"][confidence] = entry["_confidence_counts"].get(confidence, 0) + 1
        entry["_source_path"] = _relative(from_path, root)
        entry["_source_name"] = from_name
        entry["_source_line"] = source_line
        entry["_target_path"] = _relative(to_path, root)
        entry["_target_name"] = to_name
        entry["_target_line"] = target_line
    records = sorted(aggregated.values(), key=lambda item: (-item["count"], item["from"], item["to"], item["type"]))
    for record in records:
        record["count"] = int(record["count"])
        counts = record.pop("_confidence_counts", {})
        if counts:
            non_default = {label: n for label, n in counts.items() if label != "EXTRACTED"}
            pool = non_default or counts
            best = sorted(pool.items(), key=lambda item: (-item[1], item[0]))[0][0]
            if best != "EXTRACTED":
                record["confidence"] = best
    return records


# ── public entry point ─────────────────────────────────────────────────────

def render_repository_map_text(payload: Mapping[str, Any]) -> str:
    """Human-readable rendering of a map payload (the CLI ``--format text``)."""
    lines: List[str] = []
    repository = payload.get("repository", "")
    lines.append(f"Repository map: {repository}")
    focus = payload.get("focus")
    focus_text = ""
    if isinstance(focus, Mapping):
        focus_text = f" | focus {focus.get('target', focus.get('input', ''))}"
    lines.append(
        f"Budget {payload.get('budget')} | estimated {payload.get('estimated_tokens')} tokens"
        f" | truncated {'yes' if payload.get('truncated') else 'no'}{focus_text}"
    )
    ranking = payload.get("ranking") or {}
    if ranking:
        lines.append(
            f"Ranking: {ranking.get('algorithm')} (files {ranking.get('files_considered')}, "
            f"symbols {ranking.get('symbols_considered')}, edges {ranking.get('edges_considered')})"
        )
    for entry in payload.get("files") or []:
        reasons = ", ".join(entry.get("reasons") or [])
        suffix = f"  [{reasons}]" if reasons else ""
        lines.append(f"\n{entry.get('rank'):>3}. {entry.get('path')}  score={entry.get('score')}{suffix}")
        for symbol in entry.get("symbols") or []:
            args = symbol.get("args") or []
            arg_text = f"({', '.join(args)})" if args else ""
            lines.append(
                f"     {symbol.get('type')} {symbol.get('name')}:{symbol.get('line')}{arg_text}"
                f"  score={symbol.get('score')} in={symbol.get('in')} out={symbol.get('out')}"
                + (f" [{symbol.get('why')}]" if symbol.get("why") else "")
            )
        for dependency in entry.get("depends_on") or []:
            edges = ", ".join(f"{rel}:{count}" for rel, count in (dependency.get("edges") or {}).items())
            lines.append(f"     depends on {dependency.get('path')} ({edges})")
    relationships = payload.get("relationships") or []
    if relationships:
        lines.append("\nRelationships:")
        for relationship in relationships:
            lines.append(
                f"  {relationship.get('from')} -> {relationship.get('to')} "
                f"({relationship.get('type')} x{relationship.get('count', 1)})"
            )
    for warning in payload.get("warnings") or []:
        lines.append(f"\n! {warning}")
    return "\n".join(lines).rstrip() + "\n"


def build_repository_map(
    db_manager: Any,
    repo_path: Optional[str] = None,
    budget: int = DEFAULT_BUDGET,
    focus: Optional[str] = None,
    graph_name: Optional[str] = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_symbols: int = DEFAULT_MAX_SYMBOLS,
    max_relationships: int = DEFAULT_MAX_RELATIONSHIPS,
    cwd: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a graph-ranked, token-budgeted map of an indexed repository.

    Read-only. Every graph statement goes through
    :func:`codegraphcontext.core.read_timeout.read_driver`, so the tool's
    configured ceiling applies and :class:`ReadQueryTimeout` propagates to the
    caller (the MCP server turns it into the uniform timeout error).
    """
    budget = _validate_budget(budget)
    max_files = _bounded_int(max_files, DEFAULT_MAX_FILES, 1, MAX_FILES_CAP)
    max_symbols = _bounded_int(max_symbols, DEFAULT_MAX_SYMBOLS, 0, MAX_SYMBOLS_CAP)
    max_relationships = _bounded_int(max_relationships, DEFAULT_MAX_RELATIONSHIPS, 0, MAX_RELATIONSHIPS_CAP)
    focus = focus.strip() if isinstance(focus, str) and focus.strip() else None
    cwd_path = Path(cwd or Path.cwd())

    warnings: List[str] = []
    with read_driver(db_manager, graph_name, tool=TOOL_NAME).session() as session:
        repo_root = _resolve_repository_path(_repository_rows(session), repo_path, cwd_path)
        prefix = repo_root.rstrip("/") + "/"

        files, files_truncated = _file_rows(session, prefix)
        if not files:
            raise RepositoryMapError(
                "empty_graph",
                f"Repository {repo_root!r} is indexed but contains no File nodes. "
                "The index may be incomplete; re-run `cgc index`.",
            )
        if files_truncated:
            warnings.append(f"File list truncated at {FILE_SCAN_LIMIT}; the map covers the first paths only.")

        focus_info: Optional[FocusInfo] = None
        if focus:
            path_part, _, name_part = focus.partition("::")
            scope, _scoped_path = _focus_scope(files, repo_root, path_part.strip())
            # A path-only focus is answered from the file list; only pay for a
            # symbol lookup when the caller named a symbol or the path missed.
            if scope is not None and not name_part.strip():
                symbol_rows: List[Dict[str, Any]] = []
            else:
                symbol_rows = _focus_symbol_rows(session, prefix, name_part.strip() or focus)
            focus_info = resolve_focus_from_rows(focus, files, symbol_rows, repo_root)

        raw_edges, edge_warnings, capped_edge_types = _aggregate_file_edges(session, prefix)
        warnings.extend(edge_warnings)
        has_edges = bool(raw_edges)
        if not has_edges:
            warnings.append(
                "No CALLS/HEURISTIC_CALLS/INHERITS/IMPLEMENTS edges were found; "
                "ranking falls back to structure and path order."
            )

        ranking = rank_repository_files(
            files,
            [(src, dst, RELATIONSHIP_WEIGHTS.get(rel, 0.5) * count) for src, dst, rel, count in raw_edges],
            focus_info.files if focus_info else None,
        )
        ranked_files = sorted(files, key=lambda path: (-ranking.scores.get(path, 0.0), path))

        candidate_paths = ranked_files[: min(len(ranked_files), max_files * 2)]
        symbols, symbols_truncated = _symbol_rows(session, candidate_paths)
        if symbols_truncated:
            warnings.append(f"Symbol list truncated at {SYMBOL_SCAN_LIMIT}; some symbols are omitted.")
        detail_edges, detail_truncated = _detail_edge_rows(session, candidate_paths)
        if detail_truncated:
            warnings.append(f"Relationship list truncated at {DETAIL_EDGE_LIMIT} rows per type.")

    # ── all database work is done; build the payload in memory ──
    focus_keys = {(path, name) for path, name in (focus_info.symbol_keys if focus_info else [])}
    focus_files = set(focus_info.files) if focus_info else set()
    focus_neighbors: set = set()
    if focus_files:
        for src, dst, _rel, _count in raw_edges:
            if src in focus_files and dst not in focus_files:
                focus_neighbors.add(dst)
            elif dst in focus_files and src not in focus_files:
                focus_neighbors.add(src)

    edges_by_source: Dict[str, Dict[str, Dict[str, int]]] = {}
    for src, dst, rel, count in raw_edges:
        edges_by_source.setdefault(src, {}).setdefault(dst, {})[rel] = count

    score_cut = _quartile_threshold([ranking.scores.get(path, 0.0) for path in files])
    degree_cut = _quartile_threshold([ranking.in_degree.get(path, 0.0) for path in files])

    symbol_scores = score_symbols(
        symbols,
        detail_edges,
        ranking.scores,
        focus_keys=focus_keys,
    )
    # One peak for the whole fetched symbol set: symbol scores stay comparable
    # across files instead of every file's best symbol being 1.0.
    symbol_peak = max((entry.score for entry in symbol_scores.values()), default=0.0) or 1.0

    base_payload: Dict[str, Any] = {
        "repository": repo_root,
        "budget": budget,
        "estimated_tokens": 0,
        "truncated": False,
        "focus": focus_info.to_payload(repo_root) if focus_info else None,
        "ranking": {
            "algorithm": ranking.algorithm,
            "damping": DAMPING,
            "iterations": ranking.iterations,
            "iteration_cap": ranking.iteration_cap,
            "converged": ranking.converged,
            "files_considered": len(files),
            "symbols_considered": len(symbols),
            "edges_considered": len(raw_edges),
            **({"graph_partial": True, "capped_relationships": capped_edge_types} if capped_edge_types else {}),
        },
        "files": [],
        "relationships": [],
        "omitted": {"files": 0, "symbols": 0, "relationships": 0},
        "warnings": warnings[:5],
    }

    file_records: List[Dict[str, Any]] = []
    selected_keys_by_file: Dict[str, List[Tuple[str, str, int]]] = {}
    for index, path in enumerate(ranked_files[: max_files * 2], start=1):
        record, selected_keys = _build_file_record(
            path=path,
            root=repo_root,
            rank=index,
            score=ranking.scores.get(path, 0.0),
            reasons=_file_reasons(
                path,
                ranking.scores.get(path, 0.0),
                ranking.in_degree.get(path, 0.0),
                focus_files,
                focus_neighbors,
                score_cut,
                degree_cut,
                has_edges,
            ),
            symbol_scores=symbol_scores,
            max_symbols=max_symbols,
            focus_keys=focus_keys,
            dependencies=_file_dependencies(path, edges_by_source, repo_root),
            symbol_peak=symbol_peak,
        )
        file_records.append(record)
        selected_keys_by_file[path] = selected_keys

    # Rank relationships against the symbols that can actually be selected:
    # build them after a provisional selection so endpoints are consistent.
    provisional = select_budgeted_records(
        base_payload,
        file_records,
        [],
        budget,
        max_files=max_files,
        max_relationships=0,
        considered_symbols=len(symbols),
        considered_relationships=0,
    )
    selected_files = {entry["path"] for entry in provisional["files"]}
    selected_symbols = {
        key for path, keys in selected_keys_by_file.items() if _relative(path, repo_root) in selected_files
        for key in keys
    }
    symbol_lookup: Dict[Tuple[str, str], int] = {}
    for symbol in sorted(symbols, key=lambda s: (s.path, s.line, s.name)):
        symbol_lookup.setdefault((symbol.path, symbol.name), symbol.line)
    relationship_records = _relationship_records(
        detail_edges,
        repo_root,
        symbol_lookup,
        selected_symbols,
        {path for path in ranked_files if _relative(path, repo_root) in selected_files},
    )

    payload = select_budgeted_records(
        base_payload,
        file_records,
        relationship_records,
        budget,
        max_files=max_files,
        max_relationships=max_relationships,
        considered_symbols=len(symbols),
        considered_relationships=len(relationship_records),
        considered_files=len(ranked_files),
    )
    return payload
