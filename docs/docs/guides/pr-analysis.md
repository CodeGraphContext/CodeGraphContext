# Offline pull request analysis

Build a PR report from two actual CGC graph bundles. The adapter reuses CGC's
indexer, bundle format and existing `website/src/lib/pr-insights.ts` engine.
It adds revision verification, changed-symbol attribution, bounded reverse-call
traversal and 40 evidence-labelled analyses. It never inserts synthetic callers.

This is a local report generator. It does not install a bot, post comments,
publish graphs, approve merges or execute a repository's code. Run tests
separately and optionally attach their results with `--evidence`.

## Prepare immutable snapshots

Use an installed CGC checkout and Node 22.18+ or Node 24. Fetch the PR head and
find its merge base. The commands below use PR 1985 as an example:

```bash
git fetch origin main pull/1985/head:refs/heads/pr-1985
git merge-base origin/main pr-1985
```

Record that SHA as BASE and `git rev-parse pr-1985` as HEAD. Create detached
worktrees at those commits. Index each worktree with the **same trusted CGC
installation**, backend, ignore rules and parser version. Keep the two databases
isolated. For example, replace every placeholder below with an absolute path or
the recorded SHA:

```bash
git worktree add --detach /tmp/cgc-base BASE_SHA
git worktree add --detach /tmp/cgc-head HEAD_SHA

CGC_IGNORE_PROJECT_ENV=1 CGC_RUNTIME_DB_TYPE=kuzudb \
  CGC_RUNTIME_DB_PATH=/tmp/cgc-base-db SCIP_INDEXER=false \
  cgc index /tmp/cgc-base --no-progress
CGC_IGNORE_PROJECT_ENV=1 CGC_RUNTIME_DB_TYPE=kuzudb \
  CGC_RUNTIME_DB_PATH=/tmp/cgc-base-db \
  cgc bundle export /tmp/base.cgc --repo /tmp/cgc-base --no-stats

CGC_IGNORE_PROJECT_ENV=1 CGC_RUNTIME_DB_TYPE=kuzudb \
  CGC_RUNTIME_DB_PATH=/tmp/cgc-head-db SCIP_INDEXER=false \
  cgc index /tmp/cgc-head --no-progress
CGC_IGNORE_PROJECT_ENV=1 CGC_RUNTIME_DB_TYPE=kuzudb \
  CGC_RUNTIME_DB_PATH=/tmp/cgc-head-db \
  cgc bundle export /tmp/head.cgc --repo /tmp/cgc-head --no-stats
```

Use any supported backend in place of `kuzudb`. A backend fallback must be
recorded, because cross-backend extraction differences can look like PR changes.
Review index logs: unresolved calls, ignored files and parse errors reduce
coverage even when indexing exits successfully. Do not change worktree contents
during indexing. Do not run untrusted package hooks or SCIP executables as part
of an unprivileged PR analysis job.

## Generate the report

From the trusted CGC checkout:

```bash
python scripts/analyze_pr.py \
  --repo /path/to/CodeGraphContext \
  --base BASE_SHA --head HEAD_SHA \
  --base-bundle /tmp/base.cgc --head-bundle /tmp/head.cgc \
  --pr-url https://github.com/CodeGraphContext/CodeGraphContext/pull/1985 \
  --depth 3 --output /tmp/pr-1985-report
```

The output directory must be empty. The generator writes:

- `report.html`: standalone, searchable report and interactive impact map;
- `report.md`: complete analysis table and changed-symbol list;
- `analysis.json`: machine-readable evidence and original insight-engine output;
- `pr-graph.json`: graph data in the existing PR viewer's shape.

The HTML has no external scripts or network requests. It shows up to 120 matching
symbols at a time and states that display bound. Search and scope filters change
the visible subset. The JSON retains the complete computed impact subgraph.

`pr-graph.json` can be staged by a deployment pipeline at
`website/public/pr-data/OWNER__REPO__NUMBER.json`, which is the existing viewer's
prebuilt-data convention. Do not use the browser fallback for authoritative
analysis: it constructs approximate dependencies and synthetic example context.
The adapter does not modify that fallback or deploy the generated data.

## Analyses

The 40 checks cover revision/bundle provenance; files, churn and languages;
graph sizes; added, removed and edited symbols; Python signatures; complexity;
direct and transitive callers; impact bounds; affected files and test symbols;
changed tests; relationship/import/inheritance deltas; lost-caller candidates;
call-edge provenance; endpoint integrity; pairing ambiguity; changed-file index
coverage; configuration, docs, dependencies, CI and persistence surfaces; added
process/network/credential indicators; runtime-test evidence; and configured
architectural rules.

Evidence labels are intentional. File-name and added-text indicators are review
prompts, not vulnerabilities. Static test callers are not coverage. No observed
signature change is not a compatibility guarantee. Original heuristic risk
scores are retained for comparison and never grant merge approval.

## Attach runtime and manual evidence

Add `--evidence /path/to/evidence.json` to include a JSON object containing test
commands, JUnit counts, CI links, index diagnostics and reproduced review findings.
These are displayed separately as supplied evidence, not inferred by the graph.
Only include data appropriate for the report's audience. The adapter does not
verify the identity or integrity of independently supplied evidence.

## Limits

Impact combines BASE and HEAD call edges so deleted relationships remain visible.
Traversal stops at the configured depth (default 3, maximum 8) or 10,000 visited
nodes and discloses truncation. `HEURISTIC_CALLS` remains distinguishable from
`CALLS`; either can miss dynamic behavior. Python AST comparison ignores pure
formatting and shifted lines. Other languages use indexed spans, and accurate
signature adapters remain future work. Class and nested-function containers can
overlap changed methods. Same-name same-scope duplicate symbols are paired by
source order and explicitly reported as ambiguous.

Python source scopes refine identities at exact indexed spans, including classes
nested inside functions whose parser context may be flattened. Parameter
identities use their owning function rather than backend export order. Reports
with no named callable/class changes explicitly require file-level review:
an empty symbol graph does not establish low behavioral risk. Recognized
configuration surfaces include deployment settings such as `vercel.json`.

The bundle's recorded Repository commit must match the requested immutable SHA.
That checks provenance consistency, not an authenticated signature: use bundles
from a trusted indexing job. Bundle SHA-256 hashes are recorded for reproducibility.

Before making this a PR bot, connect trusted snapshot artifacts to the viewer,
handle fork PRs with isolated analysis and separate comment-writing permissions,
and establish authenticated hosting for private graphs. An Actions artifact is
not itself a permanent browser-viewable graph URL.
