# Repository map design (#1976)

Status: implemented on `feat/1976-repository-map`.

## 1. Competitive research

Only publicly documented behaviour is listed. "Not documented" means the vendor
does not publish the mechanism; it is not a claim that the mechanism is absent.

| Capability | Product | Technical approach | Strength | Limitation | Opportunity for CGC |
| --- | --- | --- | --- | --- | --- |
| Repository outline | Aider | tree-sitter extracts definitions and references; a file/symbol multigraph is ranked with NetworkX PageRank, personalised by files in the chat; tags are added in rank order and binary-searched against the token budget | Proven open-source design; symbol-level output; deterministic once inputs are sorted | Ranking needs a full parse of the repository; no structured output contract; token estimate is model-tokenizer based | Reuse the graph-ranking idea, but rank the *already indexed* graph and return structured, explainable JSON |
| Repository outline | Continue (`@Repository Map`) | Documented as a list of files with top-level class/function/method signatures, optionally excluding signatures; can be scoped to a subfolder; explicitly inspired by Aider | Simple, cheap, configurable signature toggle | Public docs describe the output, not the ranking; no documented token-budget or focus algorithm | Make the budget and focus first-class, and expose why each item was selected |
| Codebase retrieval | Cursor | Custom embedding model trained on agent traces, combined with grep; Merkle-tree incremental indexing, content-addressed chunk embedding cache, index reuse between team members | Incremental indexing and measured retrieval gains | Embedding-heavy; proprietary model and index; no public ranking details | CGC already has a precise structural graph. Use it without requiring an embedding model |
| Context curation | Augment Code | Marketing describes semantic indexing of code and related artifacts, task-aware ranking and context compression | Task-aware framing; token-cost emphasis | Mechanism is proprietary; claims are vendor benchmarks | Task-aware ranking is reproducible with a personalised graph walk; keep the output explainable |
| Code search / intelligence | Sourcegraph | Zoekt trigram search for text; search-based navigation by default; precise navigation from uploaded SCIP indexes; gitserver as repository cache | Scales to monorepos; precise vs search-based distinction is explicit | Search index is not an architectural map; precise navigation requires build-time indexers | CGC's SCIP and tree-sitter data already model cross-file calls and inheritance; exploit that |
| Repository graph | Greptile | Documented as building "a complete graph of your codebase - every function, class, and dependency" for PR review | Whole-repository context for review | Graph details, ranking and retrieval are not public | Show the graph slice, not just prose, and make it budget-bounded |
| Codebase map | CodeSee | Public documentation was unreachable from this environment during research | Interactive map concept | Not verifiable here | CGC can emit a machine-readable map as well as a visual one |

Supporting open-source detail verified in Aider's `aider/repomap.py`: the graph is
`MultiDiGraph` with weighted reference edges, personalisation is seeded from chat
and mentioned files/identifiers, PageRank is distributed back over out-edges, and
the final map is chosen by binary search over ranked tags against a token count.
That is the closest public reference design. CGC differs by using the persisted
graph (no re-parse), weighting edge *types* rather than identifier references,
and returning a structured payload with budget accounting.

## 2. Architecture decisions

### 2.1 Two-stage, bounded graph read

1. Repository and file list (indexed `path` lookups).
2. Aggregated file-to-file edges for `CALLS`, `HEURISTIC_CALLS`, `INHERITS`,
   `IMPLEMENTS`. Grouping in the database keeps rows proportional to file pairs,
   not call sites.
3. For the top candidate files only: symbol metadata through
   `File-[:CONTAINS*]->symbol`, and symbol-level edges.

This is 4 + 4 bounded queries plus lookups, instead of loading the whole graph
into Python. All reads go through `core.read_timeout.read_driver`, so the
existing per-tool ceiling applies and `ReadQueryTimeout` propagates to the MCP
server's uniform timeout error.

### 2.2 Ranking: hybrid, not PageRank alone

Pure PageRank on a call graph rewards utility hubs and flattens leaf packages.
Pure in-degree ignores direction and transitive reach. The implementation uses:

```
final = 0.75 * normalized(PR) + 0.25 * normalized(weighted in-degree)
```

where `PR` is global PageRank without a focus. With a focus, `PR` is a 60/40
blend of personalized PageRank on the forward graph (callees, implementations)
and on the reversed graph (callers, implementors); each walk is max-normalized
before blending and the blend is re-normalized. Damping 0.85, residual
tolerance 1e-10, safety cap 200 iterations, dangling mass redistributed to the
personalization vector. Nodes and adjacency are iterated in sorted order, so
results are reproducible. `ranking.converged` reports whether the residual
target was reached.

Edge weights encode confidence: `CALLS` 1.0, `HEURISTIC_CALLS` 0.5,
`INHERITS` 1.0, `IMPLEMENTS` 0.8. `CONTAINS` is deliberately excluded: it would
make every file with many symbols a hub without adding cross-file information.
`IMPORTS`/`INCLUDES` are excluded because their targets are global `Module`
nodes, not repository files.

### 2.3 Task-aware relevance

Focus resolution accepts:

- a symbol name (`AuthService`),
- a qualified symbol (`src/auth/service.py::AuthService`),
- a file (`src/auth/service.py`),
- a directory/module prefix (`src/auth`).

Resolution precedence is exact file, then directory prefix, then symbol lookup
scoped to the path when `path::Name` was given. An unqualified name with matches
in several files is an explicit `focus_ambiguous` error with candidates instead
of a silent guess. Personalized PageRank propagates relevance through callers,
callees, inheritance and implementation edges. A 5% uniform floor keeps the
surrounding architecture visible instead of collapsing to the seed.

### 2.4 Token budget

- Deterministic, model-independent estimate. Identifiers are segmented into
  snake_case/camelCase subwords, punctuation and non-ASCII code points cost one
  each, and the result is provably no lower than `ceil(chars / 4)` for ASCII.
  It is an approximation, not an exact BPE count, and can still differ from a
  real tokenizer (rare subwords, CJK, emoji). The payload is compact JSON
  (`separators=(",", ":")`, `ensure_ascii=False`).
- Budget is validated to `[256, 200000]`. Below 256 an error is returned rather
  than a payload that cannot carry a repository path and one file.
- Selection is record-level: a file entry (symbols + dependencies) is added only
  if the *entire re-serialized payload* still fits, with a reserve for
  relationships. Relationships are added one at a time under the same check.
- If nothing but the header fits, the tool returns a valid header with
  `"truncated": true`, counts of what was omitted, and a warning. It never
  silently exceeds the budget. If even the minimal header cannot fit, the call
  fails with `invalid_budget` and the required minimum.
- `estimated_tokens` is iterated to a fixed point, so the declared number
  always describes the serialized payload that contains it; the final payload
  is re-checked and the lowest-ranked record is evicted until it fits.

### 2.5 Output

Stable key order, repository-relative paths (the absolute root appears once),
scores rounded to 4 decimals, and tie-breaks by path, line, then name. Each file
carries rank, score, selection reasons, symbols with type/line/score/in/out
counts, and aggregated outgoing dependencies. A bounded relationship list
preserves cross-file symbol edges with counts and confidence. Warnings report
truncation, sparse graphs, and missing backends capabilities.

### 2.6 Performance and scale

- File list capped at 20,000; grouped edges at 100,000 per type; symbols and
  detail edges are capped per call. A capped edge query sets
  `ranking.graph_partial` and a warning states that edges were cut by query
  order, not rank. Symbol detail is fetched for the top `2 * max_files` ranked
  files; file-level dependencies use the full aggregated graph.
- No writes, no schema changes, no APOC/GDS dependency: portable Cypher only,
  with `type()`/`labels()` already translated by the embedded-Kuzu adapter.
- No cross-call cache in v1. A cache keyed by `(repo_path, commit_hash)` is the
  obvious next step but risks stale maps under the watcher.
- Incremental recomputation is out of scope; the graph is already incremental,
  so a map is cheap relative to re-indexing.

## 3. Product differentiation (implemented)

1. **Focus-aware personalized ranking** rather than one global importance list.
2. **Explainable selection**: per-file reasons and per-symbol in/out counts.
3. **Relationship preservation** in the payload, not only a file list.
4. **Hard, transparent token budget** with truncation and omission accounting.
5. **Deterministic structured output** usable directly by MCP agents and the CLI.
6. **Portable across every CGC backend** by staying on the shared Cypher subset.

## 4. Known limitations

- `IMPORTS`/`INCLUDES` are not part of file ranking because they target global
  `Module` nodes; external dependencies are therefore not scored.
- The estimator is approximate by design (no tokenizer dependency); it is not
  an exact model-token count.
- Plain PageRank concentrates mass at sink nodes; the in-degree component and
  the file cap limit, but do not remove, that bias.
- Symbol signatures are limited to argument names; docstrings are omitted to
  save budget. Symbol `in`/`out` counts come from detail edges fetched for the
  top `2 * max_files` candidate files, not repository-wide degrees.
- Symbols sharing `(path, name, line)` collapse to one entry; `occurrence_index`
  is not part of the map key.
- Very large repositories can hit the internal scan caps; a capped file graph
  is reported as `ranking.graph_partial` rather than pretending the map is
  complete.
- Caching and incremental map updates are not implemented.
