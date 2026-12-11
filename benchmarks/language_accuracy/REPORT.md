# CodeGraphContext: all-language audit

11 December 2026 · [Draft PR #2000](https://github.com/CodeGraphContext/CodeGraphContext/pull/2000)

Completed a bounded native audit of **34 public repositories across all 27 grammar entries**. Confirmed defects have fixes and regression tests. This is not a claim that an arbitrary project has a perfect graph.

## Evidence and scope

- **3,061 eligible tracked files**, exactly matching the independent inventory, with no missing parent directories or extra File nodes under the documented policy.
- **118,293 nodes and 215,442 relationships** inspected as exported native graph data; no parser-to-storage declaration losses in the checked buckets and no parse exceptions.
- **76/76 source-reviewed assertions**, **27/27 native semantic/update controls**, and **1,338/1,338 parser audit cases** pass.
- Python AST independently confirms **9,774 named class/function/async-function declarations** in Requests, HTTPX and aiohttp.
- Whole-repository indexing uses real Kuzu; focused query/import/bundle checks also use Ladybug and Relate. Optional SCIP indexing is not covered. Maven/Gradle/MyBatis have project/control evidence, not a complete XML/Groovy language parser.
- Raw graph counts and successful indexing establish coverage/consistency, not universal semantic accuracy. Most languages have source-reviewed samples and explicit controls rather than full compiler truth.

## Fixed

- File discovery: C++ .cc/.cxx/.C and header variants, Kotlin .kts, Perl .t/.psgi and HTML .htm now participate in discovery, pre-scan and language filtering.
- Ignore rules: child wildcards no longer match an empty child and prune a parent before an allowlisted source file can be reached (both * and ** forms).
- Ownership: C++ inline struct/union methods and TypeScript/Go interface signatures keep their declaring type.
- Callable extraction: JS/TS private methods, generators, named callbacks, object function properties, overload and ambient signatures are retained.
- Call resolution: callee AST expressions are separate from argument text; unknown receiver members cannot become bare local namesakes in JS/TS/Go. Go uses scoped receiver/parameter bindings and exact local module identities.
- ES imports: aliases, re-exports and namespace calls follow repository-local export bindings and lexical shadows; external modules are not replaced by global namesakes.
- Import graph: verified local ES/CommonJS file dependencies and explicit C/C++, Ruby, Dart, Solidity, HTML/CSS and SFC file dependencies are persisted. This does not implement every language module system.
- Reliability: native query API negatives/positives, target deletion, import refresh and bundle restoration are checked on Kuzu, Ladybug and Relate.

## Original benchmark

Unchanged published answer keys and scoring code; corrected CGC exporter retained. Overall F1 includes the relations present in each key.

| Project | Before this pass | Final raw F1 | Final TP / FP / FN |
|---|---:|---:|---:|
| requests | 92.44% | 92.44% | 477 / 23 / 55 |
| gin | 62.68% | 77.07% | 1546 / 107 / 813 |
| spring-petclinic | 99.24% | 99.24% | 325 / 1 / 4 |

Gin gains **429 valid reference call pairs**, but **813 remain missing** and 107 graph pairs differ from its key. Requests still misses 55 total reference relationships. The Java key retains previously reviewed generic-heritage/overload modeling differences; its near-perfect score is not general Java proof. No unsupported features were removed from the keys to raise scores.

## Independent compiler cross-checks

| Project | Declarations matched before → after | Local call pairs matched before → after |
|---|---:|---:|
| p-limit | 37/47 → 47/47 | 18/20 → 19/20 |
| p-queue | 143/179 → 179/179 | 20/153 → 86/153 |
| zustand | 250/554 → 554/554 | 53/168 → 73/168 |
| express | 167/282 → 280/282 | 22/32 → 22/32 |
| chi | 497/533 → 533/533 | 20/81 → 62/81 |

cJSON: GCC emits 113 checked definitions and 165 direct local call pairs; all are represented. This is one C configuration, not all preprocessor variants or indirect callbacks.

The TypeScript compiler runs retain 162–3,516 diagnostics because subject dependencies/build products were not installed; only compiler-resolved local subsets are cross-checked. Targets can include type signatures when no implementation is available. Extra graph pairs are not automatically false positives: some are callbacks or different attribution. Chi type-checks with zero diagnostics. The pinned Gin source requires Go 1.26, so Go 1.25.5 was used for Chi and Gin was scored against the published key.

Express has two naming mismatches: `contentType` and `renderFile` bodies are stored under their assigned bindings `type` and `exports`. Callable alias/navigation support remains a concrete task. Compiler naming normalizes assigned variable/object function bindings consistently for both before/after results.

## Per-language outcomes and next work

Every row has a passing native control and a real source checkout. “Checked” does not mean all possible relations have independent truth.

| Grammar | Projects | Fixed/checked | Remaining work | Validation depth |
|---|---|---|---|---|
| Python | requests, httpx, aiohttp | Existing import/receiver fixes retained; async declarations checked independently. | Dynamic imports/re-exports and receiver/return-value inference still leave benchmark mismatches. | Python AST + source checks |
| JavaScript | express, p-limit | Named callbacks, generators, object function properties, scoped ES imports, receiver negatives. | CommonJS callable exports/aliases and callback flow remain incomplete. | TypeScript compiler cross-check |
| TypeScript | p-queue, zustand | Private methods, overload/ambient signatures, interface ownership, object callables and ES bindings. | Class-field/return types, type-only contracts, tsconfig aliases and higher-order calls need stronger resolution. | TypeScript compiler cross-check |
| TSX | zustand | TypeScript extraction and calls tested on real JSX sources. | Template/component references, generated exports and callback flow are not fully modeled. | TypeScript compiler cross-check |
| Go | chi, gin | Lexical receiver/parameter types, scoped package functions, interface methods; fewer namesake guesses. | Fields/chains, returned receivers, callbacks and resolved package import edges remain incomplete. | Go compiler + published Gin key |
| C++ | spdlog | Struct method ownership, common suffix discovery, quoted local includes and allowlisted example files. | Preprocessor/build variants, templates and overloads require compilation-database/compiler validation. | Source checks + native controls |
| C | cJSON, jsmn | Quoted local includes now have file dependencies. | Include search paths, conditional builds and indirect function pointers need additional configuration. | GCC: 113 definitions, 165 call pairs |
| Rust | itoa, bytes | Native indexing, ownership and direct-call controls verified. | Crate/module/use resolution, macros and trait dispatch need compiler-backed work. | Source checks + native controls |
| Java | jsoup, jpetstore | Earlier scoped Java fixes retained; Maven/MyBatis relationships exercised on new projects. | Classpath/source-set selection, framework generation, reflection and dynamic dispatch prevent a universal guarantee. | Source/native checks + published Java key |
| C# | Scrutor | Declarations, ownership, calls and updates checked. | Assembly/namespace imports, extension overloads, generated code and typed dispatch need Roslyn validation. | Source checks + native controls |
| Ruby | rake | Literal require_relative file dependencies added. | Load paths, autoload, mixins and metaprogramming remain incompletely resolved. | Source checks + native controls |
| PHP | FastRoute | Declarations, type ownership, calls and updates checked. | Composer/PSR-4 bindings, namespace aliases and dynamic dispatch need an exact resolver. | Source checks + native controls |
| Kotlin | kotlinx-cli | Kotlin scripts are discovered and pre-scanned as Kotlin. | Module/classpath-aware imports, extension/scope-function dispatch and generated declarations need compiler validation. | Source checks + native controls |
| Scala | sourcecode | Object ownership, declarations, direct calls and updates checked. | Separate platform/Scala-version source sets; model imports, givens/implicits and macros. | Source checks + native controls |
| Swift | swift-log | Struct ownership, declarations, direct calls and updates checked. | SPM/conditional compilation, protocol/extension dispatch and macros need compiler data. | Source checks + native controls |
| Haskell | parsec | Module declarations and a real parser call checked. | Qualified imports/exports, type-class dispatch and generated definitions need GHC-backed checks. | Source checks + native controls |
| Dart | path | Relative file imports added; class ownership verified. | Package maps, parts/conditional exports and typed extension/member calls need Analyzer data. | Source checks + native controls |
| Perl | Plack | 176 additional application/test files admitted through .t/.psgi support. | Package/@INC bindings, export aliases and dynamic method targets remain approximate. | Source checks + native controls |
| Lua | lume | Real recursive/module-table calls and updates checked. | Resolve literal requires against package paths and model module/table/metatable bindings. | Source checks + native controls |
| Elixir | jason | Module/function declarations and real local calls checked. | Alias/import/use, arity-aware module dispatch and macro expansion need stronger binding. | Source checks + native controls |
| Emacs Lisp | s.el | Real defun calls and updates checked. | Provide/require/autoload and defalias bindings need resolution; macros/dynamic binding remain uncertain. | Source checks + native controls |
| Solidity | solmate | Literal/remapped local imports now connect files. | Validate inheritance/overload/library dispatch and remapping/build variants with solc build-info. | Source checks + native controls |
| HTML | html5-boilerplate | Eligible files and literal local resource dependencies checked. | Inline/event scripts, generated assets and DOM/template bindings require separate validation. | Source/import controls; no executable-call claim |
| CSS | normalize.css | Local stylesheet dependencies now connect files. | Selectors are not executable functions; preprocessing/bundler-generated relationships are outside this pass. | Source/import controls; no executable-call claim |
| Vue | vue-realworld | Real components indexed; relative file/symbol dependencies retained. | Bundler aliases, generated component exports, template references and script call binding remain incomplete. | Source checks + SFC native controls |
| Svelte | svelte-template | Script declarations/calls and component file dependencies checked. | Runes, reactive/template references and generated exports need Svelte compiler validation. | Source checks + SFC native controls |
| HCL | terraform-aws-vpc | Resources/variables and updates checked; function-call graph is not applicable. | Add resolved module/stack edges and expression references between resources, inputs and locals. | Source/declarative controls |

## What to fix next

1. **P1: exact module/package import graphs** for Go, Rust, C#, PHP, Kotlin, Scala, Swift, Haskell, Perl, Lua, Elixir and Lisp. Most still retain raw Module imports without resolved local file/symbol targets. Go qualified function calls are improved, but that is not a persisted package dependency model.
2. **P1: typed field/chained/returned receivers and callback flow**, using compiler-backed regression corpora. The published Gin and TypeScript cross-check misses provide concrete starting cases. Resolve real bindings; do not restore name-only guesses to inflate recall.
3. **P1: CommonJS callable exports, aliases and source-set/build variants.** Preserve alias identity and avoid merging mutually exclusive platform/version definitions. Type aliases and generated declarations also need an explicit persistence/resolution contract.
4. **P2: SFC/template/generated and declarative dependency relations.** Vue/Svelte generated exports, HTML assets, and HCL module/resource references need language-specific endpoints.
5. **P2: truthful persisted edge metrics.** Index summaries can count candidate rows rather than unique persisted calls. This report uses native graph counts, not the candidate-row summary.

## Reliability, limitations and test status

- Edit/move controls compare current nodes and edges with a fresh build. They do not independently prove every edge is correct.
- Grammar recovery is retained in the evidence. It is common in preprocessor-heavy C++/C, build variants and fragments; it is not silently counted as a successful semantic parse or automatically labeled a CGC exception.
- Symlinks follow CGC’s canonical file identity. Ignore rules exclude generated/vendor/config directories according to policy; excluded formats are not counted as supported source languages.
- Timing values are single runs under changing host load. No performance speedup or language ranking is claimed.
- An initial Jsoup process was killed; a controlled rerun completed around 2 GB peak RSS. Its original kill cause is unconfirmed. Repeated temporary databases also exhausted workspace/RAM-backed temp storage; closed database copies were removed and affected work rerun. Those interrupted runs are not counted as passes.

Broad regression status: **3,663 passed; 6 failed; 11 skipped**.

The disk-backed suite temp directory was inside the host Git worktree. Two tests explicitly assuming a non-Git temp directory failed there; both policy test modules subsequently passed outside Git (**37 passed**). Four native FalkorDB checks fail because the engine does not start (factory fallback is explicitly refused); they are retained as limitations rather than reported as backend passes. See the exact failed IDs in the results JSON.

```text
tests/unit/core/test_cgcignore_core.py::test_find_cgcignore_does_not_escape_non_git_root
tests/unit/core/test_cgcignore_gitignore.py::test_gitignore_outside_a_git_worktree_is_not_picked_up
tests/integration/test_backend_migration_native.py::test_migrates_graph_both_directions_without_loading_natives_in_parent[falkordb-ladybugdb]
tests/integration/test_backend_migration_native.py::test_migrates_graph_both_directions_without_loading_natives_in_parent[ladybugdb-falkordb]
tests/integration/test_multi_project_binds_parity.py::test_shared_database_preserves_exact_binds_edges[projects0-falkordb]
tests/integration/test_multi_project_binds_parity.py::test_shared_database_preserves_exact_binds_edges[projects1-falkordb]
```


## Reproduction and provenance

Use [README.md](README.md), [corpus.lock.json](corpus.lock.json) and [results/summary.json](results/summary.json). Source fix commit: `3ead0f234df2172b456ea4c9f973f87c0c413cc0`, tree `a9a6c5e868164d41813256d89e80b12aa8638c32`. Draft PR stacks on the earlier Java/import/schema/watcher changes in #1998. No merge or release is claimed.

The evidence archive contains complete compressed node records and relationship endpoints/types, parser facts, compiler outputs, assertions, lifecycle results and logs. Project code is publicly pinned by the lock file and was not executed.
