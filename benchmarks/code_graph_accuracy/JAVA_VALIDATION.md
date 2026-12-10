# Java resolution validation — 11 December 2026

On Spring Petclinic `500158f732419217507c7656904b8e6aa1bcc0d6`, this patch
raises the unchanged published benchmark's F1 from **84.06% to 99.24%**.
Both runs use the corrected adapter in this directory and benchmark
`a16d98c482b810741e82ebc9a7665a467ae26d55` with its published key/scorer.
The baseline is CGC `9269a4f1e539385399d90a71b9053e81153a1ddc`.

| Relationship | Matched before | Matched after | Missing after | Extra after |
| --- | ---: | ---: | ---: | ---: |
| Calls | 232 | 293 | 0 | 1 |
| Symbol imports | 0 | 24 | 0 | 0 |
| Heritage | 8 | 8 | 4 | 0 |
| Total | 240 | 325 | 4 | 1 |

All 85 genuine missing pairs identified in the audit are recovered. The
incorrect external fluent-call binding to `Owner.toString()` is removed.
The remaining four missing heritage expectations treat generic type arguments
as parents (`JpaRepository<Owner, Integer>` does not inherit `Owner`). The
remaining extra call is valid: `Owner.getPet(String)` calls a different
`getPet` overload. The benchmark loses signatures and drops equal-looking
endpoints. These five reference/projection issues remain visible in the raw
score; neither the key nor its scoring functions were changed.

The patch retains lexical bindings and Java parameter/return types, including
generic arguments. It resolves qualified fields, explicit inherited receivers,
overloads, primitive/wrapper invocation conversions, varargs, initializer
receivers and field-owned constructor calls. Java methods named `print` no
longer encounter the Python builtin filter. Explicit Java imports gain derived
file/symbol targets; unknown external or ambiguous targets are not guessed.
Older partial parser payloads retain the legacy resolver path. Interface
dispatch expansion retains actual package, repository and signature scope.

Reindex existing repositories with `cgc index /path/to/repo --force` to backfill
the derived relationships and rebuild call targets.

## Validation

- All 19 audit controls pass in the native graph checks. Extra unit coverage
  exercises static/wildcard imports, external namesakes, repository/package
  collisions, widening before boxing, generic return inference, nested classes,
  multiline external chains, varargs, same-line source identities and interface
  dispatch signatures.
- Native graph, unchanged save, moved import target, and bundle round-trip
  checks pass on Kuzu, Ladybug and Relate. The FalkorDB case is explicitly
  skipped when its factory falls back; that fallback is never counted as a pass.
- The watcher framework patch retains `Owner → MAPS_TO → owners` on unchanged
  saves. Its isolated native tests cover mapping changes, repeated saves and
  entity deletion with unchanged repository consumers on all three engines.
- Full-size Petclinic method rename, class/file rename and test deletion have
  zero Java node/edge drift against fresh builds, including ORM relationships.
- Requests retains F1 **92.44%** and Gin retains **62.68%**, with exactly the
  same true/false-positive and false-negative counts as the previous patch.
- The combined fast run completed with **3618 passed, 11 skipped, 7 failed**.
  The seven failures are the baseline three HTTP/SSE cases and four unavailable
  FalkorDB migration/multi-project cases. An earlier legacy Java payload
  regression was fixed and its full cross-language module passes. Later
  source-identity refinements were covered by focused native/parser/writer
  reruns, including same-line variables and methods; the combined run is a
  checkpoint rather than a claim that every test ran after the final edit.
  The final writer regressions passed 45 cases (2 optional skips), and the
  scoped/native/cross-language checks passed 50 cases (1 FalkorDB skip).

The experiments use Python 3.12.16, language pack 1.20.0, Kuzu 0.11.3,
1024 MiB buffer pool, inheritance post-processing on, vector resolution and
SCIP indexing off. Indexing observations vary across shared-host runs; this
patch makes no general speedup claim. Correctness builds ranged around
28–44 seconds during concurrent testing versus the audit baseline's 19–21
seconds; mutation reference builds ranged around 19–23 seconds. A final isolated build after the test suite
completed took **22.350 seconds**, with 887.53 MiB peak process-tree RSS. Extra
semantic work and graph writes have a cost; controlled performance follow-up
remains useful.

This is a repository-local static resolver rather than a complete Java compiler.
Unsupported or ambiguous expressions remain unresolved and produce diagnostics.
Native backends were tested on Linux; CI supplies additional platform coverage.
Full counts and mutation outcomes are in `java_results_2026-12-11.json`.
