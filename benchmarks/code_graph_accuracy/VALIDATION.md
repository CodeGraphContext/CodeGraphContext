# Validation on 10 December 2026

Compared CGC `5b60067366cc0e398e8ca0eaac65b5f927fcbff5` with this patch,
using benchmark `a16d98c482b810741e82ebc9a7665a467ae26d55`, its published
handwritten truth, and its unchanged scorer. Both builds used the corrected
adapter in this directory. These scores therefore supersede comparisons made
with the original adapter.

| Repository | Pinned commit | F1 before | F1 after | CLI exit before → after |
| --- | --- | ---: | ---: | --- |
| Requests | `611c6162cbc4ac2020a2f91c7cfa4f3abf9bbb60` | 60.91% | 92.44% | 0 → 0 |
| Gin | `0f09c3a9b4626d9fe9979cf4d0521d6ae32ab646` | 62.68% | 62.68% | 0 → 0 |
| Spring Petclinic | `500158f732419217507c7656904b8e6aa1bcc0d6` | 84.06% | 84.06% | 1 → 0 |

Requests now recovers 220 of 241 reference import relationships (147 symbol,
73 file). There are still 21 missing reference imports and 10 extra symbol
imports. False calls decrease from 63 to 12, with a recall tradeoff: matched
reference calls decrease from 228 to 224. An actual CodeFinder query confirms
that `HTTPDigestAuth.build_digest_header` no longer reports dictionary `.get()`
as `requests.api.get()`, and `HTTPAdapter.close` no longer reports dictionary
`.values()` as the unrelated `requests.cookies.values()`.

The runs used Python 3.12.16, Tree-sitter language pack 1.20.0, Kuzu 0.11.3,
`ENABLE_INHERIT_RESOLVE=true`, and a 1024 MiB embedded buffer pool. Serialized
single-run indexing times were Requests 16.943 → 15.585 s, Gin 23.659 →
26.345 s, and Spring Petclinic 20.298 → 19.749 s. These are observations,
not evidence of a general speed improvement. Full counts are in
`results_2026-12-10.json`.

Targeted checks cover scoped/aliased/re-exported Python imports, ambiguous and
external targets, receiver precision, exact module bindings, watcher refresh,
pipeline and SCIP integration, exporter recursion/file calls/class ownership,
and Spring Data fresh/legacy schema migration. The import refresh and bundle
round-trip test passes on Kuzu, Ladybug, and Relate, with an assertion that the
selected backend matches the requested one. FalkorDB Lite cannot start in this
environment; its factory falls back to Kuzu. That case is explicitly skipped,
not counted as a FalkorDB pass. Existing FalkorDB migration and multi-project
tests also fail on the unmodified baseline because its native server cannot start.

Resolved imports for languages other than Python, remaining missing Python
imports, and Go call recall remain follow-up work.
