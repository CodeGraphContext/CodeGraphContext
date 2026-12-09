# Repository map

`cgc map` (MCP: `get_repository_map`) returns a compact, graph-ranked,
token-budgeted overview of an indexed repository. It is designed to replace
several exploratory agent calls (search, callers, callees, stats) with one
bounded payload.

The map is built from the existing code graph. It does not re-parse source and
does not call an embedding model or an LLM.

## Quick start

```bash
cgc index .
cgc map .
cgc map . --budget 4000
cgc map . --focus AuthService
cgc map . --focus src/auth/service.py --budget 2000 --format text
```

Index the repository first; the map reads the stored graph.

## CLI

```
cgc map [PATH] [--budget N] [--focus TARGET] [--format json|text]
        [--max-files N] [--max-symbols N] [--max-relationships N]
        [--context NAME]
```

| Option | Default | Meaning |
| :--- | :--- | :--- |
| `PATH` | current directory | Repository root, indexed name, or any path inside an indexed repository. The MCP default is the server workspace cwd. |
| `--budget`, `-b` | `4000` | Hard ceiling for the estimated tokens of the serialized map (256–200000). |
| `--focus`, `-f` | none | Symbol name, `path::Name`, file path, or directory. |
| `--format`, `-F` | `text` | `text` for a terminal outline, `json` for agents/scripts. |
| `--max-files` | `20` | Maximum file entries. |
| `--max-symbols` | `8` | Maximum symbols per file entry. |
| `--max-relationships` | `30` | Maximum cross-file symbol relationships. |

## MCP

```json
{
  "name": "get_repository_map",
  "arguments": {
    "repo_path": "/path/to/repo",
    "budget": 4000,
    "focus": "AuthService"
  }
}
```

Optional arguments are `max_files`, `max_symbols`, `max_relationships` and
`graph_name`. The full schema is in the generated MCP catalog.

## Output

```json
{
  "repository": "/path/to/repo",
  "budget": 4000,
  "estimated_tokens": 2874,
  "truncated": true,
  "focus": {"input": "AuthService", "kind": "symbol", "target": "src/auth/service.py::AuthService"},
  "ranking": {
    "algorithm": "blended-personalized-pagerank+weighted-indegree",
    "damping": 0.85,
    "iterations": 146,
    "iteration_cap": 200,
    "converged": true,
    "files_considered": 214,
    "symbols_considered": 96,
    "edges_considered": 388
  },
  "files": [
    {
      "path": "src/auth/service.py",
      "score": 0.9132,
      "rank": 1,
      "reasons": ["focus", "high-fan-in"],
      "symbols": [
        {"name": "AuthService", "type": "Class", "line": 12, "score": 1.0, "in": 8, "out": 2, "why": "focus"},
        {"name": "authenticate", "type": "Function", "line": 40, "args": ["user"], "score": 0.77, "in": 5, "out": 1, "why": "fan-in"}
      ],
      "depends_on": [
        {"path": "src/db/session.py", "edges": {"CALLS": 3}}
      ]
    }
  ],
  "relationships": [
    {"from": "src/api/routes.py::login", "to": "src/auth/service.py::authenticate", "type": "CALLS", "count": 3, "confidence": "INFERRED"}
  ],
  "omitted": {"files": 190, "symbols": 61, "relationships": 24},
  "warnings": []
}
```

- Paths are repository-relative; the absolute root appears once.
- `score` is normalized to 0–1, not a probability. File scores use the hybrid
  formula below. Symbol scores share one peak across the fetched symbol set, so
  they are comparable between files; the map's best symbol has score 1.0.
- `in` / `out` are weighted CALLS/INHERITS/IMPLEMENTS counts from the fetched
  detail edges of the top `2 × max_files` candidate files (`HEURISTIC_CALLS`
  counts half). They are local relationship counts, **not repository-wide
  degrees**; `depends_on` is the full-graph file-level view.
- `reasons` / `why` explain selection: `focus`, `focus-neighbor`, `central`,
  `high-fan-in`, `structural-fallback`, `fan-in`, `fan-out`.
- `confidence` is omitted when it is the default `EXTRACTED`.
- `truncated` reports omissions caused by the token budget. A graph scan that
  hit an internal cap is reported separately: `ranking.graph_partial` is true
  and `warnings` says which relationship type was cut. A sparse graph is not
  `truncated`; it returns a warning but a complete (if uninformative) map.
- Ordering is deterministic: score descending, then path, line and name.

## Ranking

The file graph uses `CALLS`, `HEURISTIC_CALLS`, `INHERITS` and `IMPLEMENTS`
edges. Edge weights are 1.0, 0.5, 1.0 and 0.8. `CONTAINS` is excluded because it
would reward file size rather than cross-file importance; `IMPORTS` is excluded
because it targets global `Module` nodes.

Without a focus:

```
score = 0.75 * normalized(PageRank) + 0.25 * normalized(weighted in-degree)
```

With a focus, two personalized walks are blended 60/40: forward PageRank
(callees, implementations) and PageRank on the reversed graph (callers,
implementors). Each walk is max-normalized, the blend is re-normalized, and the
5% uniform floor keeps the surrounding architecture visible. This surfaces both
what the focus depends on and what depends on it. Power iteration stops on an
L1 residual below 1e-10 (damping 0.85, safety cap 200). `ranking.iterations`
reports the slowest walk actually executed, `ranking.iteration_cap` is the
safety cap, and `ranking.converged` reports whether the residual target was
reached. Symbol scores combine incoming edge weight, outgoing weight and a
symbol-type prior.

Identical repository snapshots, parameters and backend contents produce a
byte-identical payload: sorted traversal, fixed tie-breaks, stable key order and
a fixed-point estimate. That makes the map suitable as a stable prompt-cache
prefix, but cache reuse also requires the client to keep the map at a stable
position and the snapshot and parameters unchanged. The budget alone does not
guarantee cache reuse, and the estimate is not an exact BPE count.

## Focus resolution

1. Exact file path.
2. Directory prefix (module).
3. Symbol name, optionally scoped as `path::Name`.

An unqualified name that exists in several files returns a `focus_ambiguous`
error with candidates; pass `path::Name` or a file path. A path-only focus does
not run a symbol lookup.

## Token budget

The estimate is a deterministic, model-independent approximation over compact
JSON. It segments identifiers into snake_case/camelCase subwords, charges
punctuation and non-ASCII code points individually, and is always at least
`ceil(characters / 4)`. It is not an exact BPE token count: a real tokenizer can
still differ, especially for rare subwords, CJK and emoji. Selection is
record-level: a file entry is added only when the whole re-serialized payload
still fits; relationships are added one at a time. JSON is never cut mid-value.
The declared `estimated_tokens` is iterated to a fixed point, so it always
describes the payload that contains it.

If the budget cannot hold any file entry, the map returns the header with
`"truncated": true`, omission counts and a warning. A budget below 256, or one
too small even for the header, returns an `invalid_budget` error instead of
silently exceeding the limit.

## Errors

| Code | Meaning |
| :--- | :--- |
| `repository_not_indexed` | No repository matches; index it or pass the right path/name. |
| `repository_ambiguous` | Several repositories match; pass a full path. |
| `empty_graph` | The repository exists but has no files; re-index. |
| `focus_not_found` | The focus did not resolve. |
| `focus_ambiguous` | Several symbols share the name; use `path::Name`. |
| `invalid_budget` | Budget is not an integer in range, or is too small for the header. |
| `query_failed` | The backend rejected a query (the error names the backend). |

A read timeout is reported with the standard timeout error and the
`TOOL_QUERY_TIMEOUTS` guidance.

## Backends and scale

The queries use portable Cypher on the shared CGC subset (`MATCH`, `WHERE`,
`count`, `ORDER BY`, `LIMIT`, path filters, relationship-type patterns). No
APOC, GDS or write operations are used. Reads go through the same timeout
abstraction as the other tools; `get_repository_map` has a 300-second built-in
ceiling.

Reads are bounded: 20,000 files, 100,000 grouped edges per relationship type,
and capped symbol/detail scans. If a grouped-edge query hits its cap,
`ranking.graph_partial` is true and the warning states that the graph is
partial and that edges were cut by query order, not by rank. Symbol detail is
fetched for the top `2 × max_files` ranked files; file-level `depends_on` still
uses every aggregated edge in the repository.

## Limitations

- External imports are not ranked (their targets are global `Module` nodes).
- The token estimate is approximate and model-independent; it is not an exact
  tokenizer count.
- Plain PageRank still concentrates mass at sink nodes; the in-degree component
  and the file cap limit but do not remove that bias.
- Symbol signatures are limited to argument names; docstrings are omitted to
  save budget.
- Symbols that share `(path, name, line)` collapse to one map entry;
  `occurrence_index` is not part of the map key.
- There is no cross-call cache or incremental map in this version; the graph
  itself is already incremental.
