# Documentation Audit and Update Plan

Reviewed on **5 December 2026**, package version **0.6.13**. The original review used **`b5334ea5407be4f7356bf99485b953c5cc7afc70`**; the Relate follow-up uses the implementation from [PR #1972](https://github.com/CodeGraphContext/CodeGraphContext/pull/1972), merged into `main` as **`13453cc2065d3e1da03cbbdf904331ae66fa637f`**, following the Windows/Relate integration **`2efc56e63978ab85652974aa1a2db79d19115870`**.

Scope: README, published documentation navigation, website setup/features/cookbook/resource links, and maintained repository guides, including Relate setup and the platform/Python default matrix. The draft is based on the merged implementation, so its Windows and Python 3.10/3.11 documentation matches the code. Runtime backend selection and parser behavior are unchanged by this documentation diff.

## Changes and acceptance evidence

| Priority | Finding | Implemented change | Acceptance evidence |
| --- | --- | --- | --- |
| P0 | README repeated setup flows, omitted newer languages, and mixed unconditional defaults with platform fallbacks. | One quickstart; all current Python parser keys; seven backend identifiers with conditional availability. | Language/extension table checked against `GraphBuilder.parsers`; README/backend list checked against configuration validators. |
| P0 | Relate integration and its new Python defaults overlapped this draft. | Relate setup, paths, migration, ownership, and matching default matrices in README, guides, and website. Generated configuration reference evaluates the source policy across platforms/Python groups. | Strict build and focused defaults/packaging/catalog checks; new contexts and saved selections are distinguished. |
| P0 | Some CLI examples used incorrect option placement, watcher lifecycle, substring/regex descriptions, or outdated aliases. | Correct root-option placement; foreground watcher guidance; `update`, diagrams, simulation, bundle commands, and shortcuts. | Installed help inspected; 14 CLI smoke checks on a real isolated Kuzu store. |
| P0 | MCP setup used a fixed obsolete tool count and mixed incompatible client schemas. | Runtime discovery and generated schemas; local launch, uvx, Cursor/Claude-style and VS Code editor-managed examples; current vendor references. | Cookbook inputs validated against the source registry; setup/README regression tests pass. |
| P0 | Bundle guide included fabricated download examples and labeled implemented operations as future work. | Current inspect/verify/diff/merge/sign/encrypt/migrate workflows; actual registry discovery; documented `--wait` limitation. | Real export, inspection, verification, self-diff, import, and imported-symbol query passed. |
| P0 | Graph-model properties and datasource edges differed from storage. | Absolute paths, `line_number`, `lang`, `cyclomatic_complexity`, positional identity, File → Module imports, Spring properties, `HAS_COLUMN`, and scoped datasource mapping. | Schema contracts and writers reviewed; stored-property/import queries passed. |
| P1 | Website linked to missing `/cli/` and `docs/docs/cookbook.md` destinations. | Current CLI reference URL; published cookbook generated from the same JSON examples as the website. | Offline checker resolves website documentation links into the built site and validates all 12 examples. |
| P1 | Website claimed native code completion, fixed AI accuracy, instantaneous indexing, and universal browser-only processing. | Replace competitor ratings with actual CLI/MCP workflows; explain browser/server indexing and optional provider/tunnel data flows. | Website production build and 16 summary-provider tests pass; source data flows reviewed. |
| P1 | Docker examples named a nonexistent `cgc` Compose service, omitted persistence, or assumed profiles changed backend selection. | Use `codegraphcontext`, persistent mounts, explicit network host/backend choices, and explicit MCP/viewer commands. | Checked against Compose, Dockerfile, entrypoint, and publish workflow. Docker services were not started. |
| P1 | Maintenance guide referenced a missing deployment tree and the old documentation host path. | Actual source/deployment map, generated pages, local ports, validation commands, and publishing workflow. | Clean documentation build succeeds with only MkDocs Material and jsonschema installed. |
| P1 | Historical design/roadmap inventories and translations appeared to describe current behavior. | Preserve historical files with clear notices; replace published roadmap inventory with current entry points and bounded future work; point translations to current English docs. | History remains in Git; current guides are the stated behavior contract. Translation bodies were not fully retranslated. |
| P2 | Manual references could drift again after code changes. | Generated defaults/catalog/cookbook, offline registry/link/schema checker, and read-only PR documentation workflow. | Strict build, checker, generator tests, and Python lint pass. |

## Public reference audit

The GitHub README, website, documentation homepage, and published documentation navigation pages were opened in the browser. Source Markdown and relevant implementation files were read locally. A separate HTTP audit covered **101 unique URLs** extracted from the original README, published Markdown, and static website references: 89 returned a successful response; the remainder were reviewed individually.

| Reference | Result and handling |
| --- | --- |
| `https://codegraphcontext.github.io/cli/` | 404; changed to `/reference/cli/`. |
| GitHub `docs/docs/cookbook.md` link | 404; replaced with the published `/cookbook/` destination and a generated cookbook page. It becomes live through the normal documentation deployment. |
| `https://codegraphcontext.vercel.app/` | Reachable deployment alias; new public links use the verified `https://cgc.codes/` domain. |
| Glama link to an old source-file snapshot | Replaced with the verified current CodeGraphContext listing. |
| Playbooks listing / MCPHunt link | Original destinations returned 404 / 402; removed those recognition cards. |
| MCPServers listing | Original path returned 404; current listing was found through search. Direct HTTP access to that current page returned 403, so reachability is not claimed. |
| Discord | Standardized the README and website on the invite whose API returned 200. |
| LinkedIn, Medium, X, and star-history assets | Access-limited responses were not treated as proof that the source had disappeared. Optional README chart embedding was removed during consolidation. |
| GitHub stargazer destination | Direct audit returned 404; the stars badge now opens the verified repository page. |
| Placeholder repository/API roots | Example URLs and service-root responses do not establish a broken user-facing page. |

The canonical website, explorer, contributing and privacy routes, Glama listing, Discord invite API, and current Cursor/VS Code/OpenCode reference destinations were checked separately. External service availability is not asserted by the offline CI checker.

## Original refresh validation

The following evidence was collected before the Relate follow-up. Follow-up checks are recorded separately below.

| Check | Result |
| --- | --- |
| Strict MkDocs build | Passed, including an isolated environment containing only documentation dependencies. |
| Offline documentation checker | Passed: 43 documents, 1,880 references, 12 schema-valid examples, 27 parser keys, six backends. |
| Documentation generator and pipx/setup regression tests | 21 passed. |
| HTTP/MCP transport tests | 11 passed after installing the environment's missing `socksio` dependency. The original three transport failures also reproduced on the untouched baseline. |
| Real CLI smoke workflow | 14 passed: index, search, callers, callees, chain, stored properties, import metadata, bundle export/inspect/verify/diff/import, diagram, imported query. |
| Website production build | Passed. Existing dependency/chunk warnings remain. |
| Website summary-provider tests | 16 passed. |
| TypeScript full check | Reports the same five diagnostics as the untouched baseline: `DemoSection.tsx`, `PRReviewer.tsx`, and `parser.worker.ts`. These files are unchanged. |
| Python lint and diff whitespace | Passed. |
| Complete `fast` unit/integration run | Started and progressed into integration tests; stalled at `test_analyze_complexity_ci.py::test_json_output_is_pure_and_parseable`. No full-suite pass is claimed. The README regression found earlier in that run was corrected and its suite rerun successfully. |
| Local browser preview | Browser loopback returned an authentication response rather than the local preview. Public-page review and local build/link validation were completed; no rendered-preview pass is claimed. |

## Relate follow-up validation

Run on Linux with Python **3.11.18** against the combined documentation branch:

| Check | Result |
| --- | --- |
| Strict MkDocs build | Passed in the working environment and in a separate environment with only MkDocs Material/jsonschema, without installing CGC or native drivers. |
| Offline documentation checker | Passed: 44 documents, 1,981 references, 12 schema-valid cookbook examples, 27 parser keys, seven backends. |
| Catalog, default-selection, packaging and Relate adapter tests | 64 passed. The policy/packaging tests simulate Windows, Linux and macOS across Python 3.10–3.14; this is not a native execution claim for every platform. |
| README/pipx/setup regression tests | 18 passed. |
| Real Relate application checks | 2 passed: fresh CLI indexing/reopen/query with no database override or saved configuration, and stable indexed caller/call-chain results. |
| Website production build and summary-provider tests | Build passed; all 16 tests passed. Existing dependency/chunk warnings remain. |
| Full TypeScript check | The same five existing diagnostics remain in unchanged `DemoSection.tsx`, `PRReviewer.tsx`, and `parser.worker.ts`; no new diagnostics. |
| Python lint and whitespace | Passed for the documentation generator/checker/tests and staged diff. |

The broader fast suite was not rerun for this documentation follow-up. The original run's limitation above still applies.

## Publishing and follow-up

### Browser review on 6 December 2026

All 28 pages in the currently published documentation navigation were opened in
the browser, together with the PR's rendered README and the public website.
Every documentation page had its expected heading; no broken page images or
missing same-page anchors were found in the reference-page checks. This was a
review of the currently deployed `main` documentation, not a claim that the
unmerged refresh had already reached either public host.

The review found and corrected a remaining six-backend claim in prerequisites,
two CLI backend lists missing `relate`, and three lists that rendered as
paragraphs because of missing blank lines. The HTTP ownership guidance now
explicitly permits Relate read-only snapshots alongside its writer. The offline
registry check now covers the CLI guide as well as README and the backend guide.
Strict MkDocs, the 44-document/1,981-reference checker, lint and whitespace checks
passed after these corrections.

The existing PR checks passed, including documentation, database parity and the
Relate OS/Python matrix. The Vercel branch-preview link leads to a normal sign-in
page; no rendered branch-website pass is claimed without that authentication.
The public website and docs still show the older content until merge/deployment.

The source changes are prepared for review on a documentation branch. The existing `main` workflows publish the technical documentation; the website's configured hosting integration publishes its frontend. A branch or successful local build does not update the live sites.

PR #1972 is merged, so this draft targets `main` without a pending implementation dependency. After merge, verify the new cookbook/defaults/Relate pages, navigation/search, setup links, platform/Python matrices, and website privacy/setup copy on the public hosts.
