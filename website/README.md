# CodeGraphContext Website

Source for [cgc.codes](https://cgc.codes/), including the landing page, graph playground, bundle registry, contributing page, and PR viewer. The technical documentation is a separate MkDocs site at [codegraphcontext.github.io](https://codegraphcontext.github.io/).

## Development and build

Use a Node/npm environment compatible with the lockfile; the current Docker build uses Node 20.

```bash
cd website
npm ci
npm run dev
# Default development URL: http://localhost:8080
npm run build
npm run test:summary
npm run test:site
npm run test:pr
npm run test:api
```

Vite emits `dist/`. `scripts/sync_viz_dist.sh` at the repository root copies a built website into the Python package's visualization assets when preparing that bundle. See [updating docs and website](../docs/UPDATING_DOCS.md) for checks and deployment behavior.

## PR Reviewer

Open [PR Reviewer](https://cgc.codes/pr-reviewer) and paste a public GitHub PR URL. Try [Requests #1385](https://cgc.codes/pr-reviewer/psf/requests/pull/1385?live=1). In **Blast radius → Linked tests**, select the mixed-case URL test and follow its path through the unchanged `Session.send` to `Session.get_adapter`. Click a step to open the source. **Files** retains the changed file list, patches and import hints. **Load latest** runs live analysis for saved examples.

The landing page uses the saved Requests #1385 diff at `01993d21` to conserve GitHub API requests. Live links to that example use the same labeled fallback only when GitHub rate-limits the request. In both cases CGC downloads the matching source and computes the graph and findings in the browser. Other PRs always load their own data.

**Overview** starts with a source-backed explanation, a suggested reading order and review prompts. Choose a changed function to see its before and after lines. Select a path in **Blast radius** to compare the original and current call chains when both are available. New helpers can extend a previously shorter chain. Each revision is traced independently.

**Tests** lists edited test functions first, with examples and assertions from the source where available. **Call path** and **Inferred path** both require a continuous chain in the index. **Likely related** uses shared identifiers and test assertions when a call chain is unavailable. **Unresolved** means the evidence is insufficient. Existing reachable tests and deleted tests are listed separately. These counts describe static evidence only.

Try [Flask](https://cgc.codes/pr-reviewer/pallets/flask/pull/6096?live=1) for Python fixtures, [Gin](https://cgc.codes/pr-reviewer/gin-gonic/gin/pull/5030?live=1) for embedded Go types, [Ky](https://cgc.codes/pr-reviewer/sindresorhus/ky/pull/867?live=1) for a TypeScript factory and [Click](https://cgc.codes/pr-reviewer/pallets/click/pull/3884?live=1&view=tests) for indirect test evidence.

**Reading the evidence.** The syntax tree separates standalone comment changes from executable edits. A comment can still change lint or documentation output. In mixed PRs, the overview also calls out changed CI workflows and Gherkin steps. Rust trait methods are compared by receiver and trait. Overloads use available parameter types and generic arity. Ambiguous dispatch may remain unresolved.

A test can reach a changed implementation through a helper. An edit confined to that helper does not count as a test path into production. Inferred paths include supported callback registrations, overloads and dynamic dispatch. A path to a function cannot prove the caller took the edited branch. Questions based only on the diff appear separately from graph findings.

**Inputs on linked paths** highlights arguments, flags, mocks and options from the test source. A matching input is a review lead. The branch may still be skipped. The headline counts only tests with paths at the PR head. Earlier paths remain available for comparison. TypeScript references and compiler expectations appear separately from runtime calls. Simple local aliases from a root tsconfig are supported outside nested projects.

When an archive lacks a test suite or indicates excluded tests, the reviewer checks GitHub's tree at the same commit. It can fetch up to 16 additional related test files within the existing request and byte limits. A partial report shows how many were recovered. Namespace analysis assumes literal C++ defaults and does not run a preprocessor. Move detection uses unambiguous source matches and preserves uncertainty about replacement calls.

**Findings** appears when CGC finds a relevant change with a static call path. Each item names a potential regression, suggests a test or asks a review question. Click a node to open the call site, or choose **Inspect in blast radius** to see the surrounding callers. Try the [mixed-case URL test](https://cgc.codes/pr-reviewer/psf/requests/pull/1385?live=1&finding=url-test-97tuq6).

The rules look for changes such as comparison boundaries, new exits, removed functions, altered URL handling, new dependencies and simple Python signatures with an added required argument. CGC shows up to two items per category. A suggested test is a scenario to check. The graph cannot establish that a bug exists or that a test is missing. An empty result does not imply a safe change.

**Blast radius** uses CGC's in-browser Tree-sitter worker. CGC downloads code at the PR head SHA, restores original versions from validated reverse patches or the GitHub merge base, and links functions in each revision independently. It maps edit lines to the innermost functions and follows incoming calls up to eight hops. **Call changes** compares caller–callee pairs. **Explore call graph** opens the head impact graph in the interactive viewer.

- Dashed edges represent inferred calls. A linked test has a static path to a changed production function. CGC does not execute a PR or measure runtime coverage. Reflection, dynamic dispatch, generated code, unsupported languages and external callers can leave paths unresolved.
- Browser analysis supports Python, JavaScript, TypeScript, Java, C, C++, C#, Go, Rust, Ruby, PHP, Kotlin and Swift. It normally excludes build and dependency directories. A diff without supported functions still has a file view.
- GitHub can rate-limit requests and exposes at most 3,000 changed files. The browser uses up to 1,200 source files, 384 KiB per file and an 8 MiB source budget for the head. Large or unavailable archives use a smaller selection of up to 72 source files, prioritizing edits and related code. CGC requests missing changed files, including tests excluded from GitHub archives, at the same PR head commit within the indexing limits. Review the partial analysis notice for exclusions. Results are cached in memory by repository, PR and revision.
- **Share report** copies Markdown or a link and exports a 2400 × 1350 PNG. Select one finding or the overview for the PNG and link. Markdown includes the evidence path for each finding. Live links follow the latest PR and flag stale findings. The PNG records the analyzed commit. Sharing never posts to GitHub.

### Add a report to a repository

Open a public pull request in the viewer and choose **Share report**. Paste the copied Markdown into the PR description or attach the PNG. To link directly to a live report, use `https://cgc.codes/pr-reviewer/OWNER/REPO/pull/NUMBER?live=1` with your repository and pull request number. No app installation or write access is needed to view the report.

## Content and indexing modes

- `src/pages/Index.tsx`: landing page composition.
- `src/components/InstallationSection.tsx`, `FeaturesSection.tsx`, `Footer.tsx`: setup, capabilities, and resource links.
- `src/data/language-support.ts`: the language support matrix. `npm run test:site` compares it with the Python registry, SCIP configuration and browser file filters.
- `src/data/mcp-examples.json`: cookbook examples shared with the generated documentation. Validate against the Python registry with `python scripts/check_documentation.py` after building MkDocs from the repository root.
- `src/lib/parser.worker.ts`: browser/WASM extraction. File-intake filters and grammars differ from the Python engine.
- `api/`: hosted serverless services, including public repository bundle requests; these are separate from `cgc api start`.
- `src/data/popular-repos.json`: repositories in the registry's Popular tab, which the [weekly indexing job](../docs/ON_DEMAND_BUNDLES.md#weekly-indexing-of-popular-repositories) keeps up to date.
- `server/`: code shared by the `api/` endpoints. Keep it out of `api/`, where Vercel deploys every source file as its own function (the Hobby plan allows 12).

See the [playground guide](../docs/docs/guides/playground.md) for capability and data-flow differences. Development registry cards are sample data, not proof of public artifact availability.

## Optional AI providers

In **AI Knowledge Explorer → BYOK Settings**, choose a provider. `LLM_PROVIDERS` in `src/lib/summary-engine.ts` defines the options, defaults and required fields.

| Provider | Key | Model | Base URL |
| --- | --- | --- | --- |
| Gemini, Mistral | Required | Built-in default | Fixed |
| Anthropic | Required | Optional | Fixed |
| Requesty | Required | Optional `vendor/model` ID | Optional, for example `https://router.eu.requesty.ai/v1` |
| Ollama | None | Required, already pulled | Optional, default `http://localhost:11434` |
| OpenAI-compatible | Optional | Required | Required, including any `/v1` path |

Browsers call these endpoints directly, so the server must allow cross-origin requests from the site. Ollama rejects them from cgc.codes unless you start it with `OLLAMA_ORIGINS=https://cgc.codes ollama serve`. Its requests ask for a context large enough for the graph and report an error if the model cannot fit it. A large graph can therefore need a lot of memory. The Python visualizer reaches Ollama through LiteLLM instead and has [its own settings](../docs/docs/guides/visualization.md).

The chosen configuration/key is stored in browser local storage. AI requests send graph context directly to the provider or endpoint. Changing providers clears the key, model and URL fields. Heuristic summaries do not require a provider. `npm run test:summary` uses mocked requests and needs no API key.

## Hosted service configuration

The on-demand trigger (`/api/trigger-bundle`) requires the host's `GITHUB_TOKEN` and dispatches the repository configured by `GITHUB_REPOSITORY` (default: `CodeGraphContext/CodeGraphContext`). Deployment configuration also controls the registry, Supabase features, and newsletter availability.

Optional trigger controls:

| Variable | Purpose / default |
| --- | --- |
| `BUNDLE_TRIGGER_API_KEY` | Require `x-bundle-trigger-key` when set |
| `BUNDLE_TRIGGER_ALLOWED_ORIGINS` | Comma-separated allowed origins, for example `https://cgc.codes` |
| `BUNDLE_TRIGGER_RATE_LIMIT_MAX` | `10` requests per IP per window |
| `BUNDLE_TRIGGER_RATE_LIMIT_WINDOW_MS` | `900000` (15 minutes) |
| `BUNDLE_TRIGGER_REPO_COOLDOWN_MS` | `300000` (5 minutes) |
| `BUNDLE_TRIGGER_ACTIVE_JOB_TTL_MS` | `2700000` (45 minutes) |

Do not commit private service credentials. Browser parsing, remote repository/proxy fetching, hosted indexing, optional AI calls, realtime tunnels, and newsletter/analytics have different data flows; the privacy page must reflect the features actually enabled.
