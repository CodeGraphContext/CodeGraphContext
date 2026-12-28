# Continuous integration

Every pull request gets a `ci-gate` result. The plan reads a NUL-delimited Git diff against the merge base, counts renames as removal plus addition, and selects the union of affected suites. A missing diff, unknown file, shared configuration or change to the workflow machinery selects full verification. A failed plan, missing check, cancellation or unexpected skip fails the gate. A PR never publishes an image, site, package or release.

| Change | Checks in addition to the plan and CodeQL |
| --- | --- |
| README or documentation | Strict MkDocs, link and registry validation, plus a Python 3.10 wheel smoke test for the root README |
| Website | Node 24 tests, TypeScript, production build, mobile Chromium checks, documentation references and local container smoke |
| VS Code | Clean install, compile, Node and package tests. Packaging and MCP bridge changes also exercise the bundled Windows CLI and compare the VSIX bytes. |
| Python | Ruff for changed files and Python 3.12 unit and integration tests. Runtime changes add Linux end-to-end and a container smoke test. |
| Indexing and graph backends | Database parity with required engines, query and graph comparisons, minimum and default Python Relate jobs |
| Native engines and watchers | Apple silicon tests and platform-specific checks |
| Nightly, manual full run and version tags | Full Python, operating system, Intel and Apple silicon, ten Relate combinations, binaries and container architectures. Parser audits have their own nightly schedule. |

## Run locally

- Run `python -m unittest discover scripts/ci -v` to exercise suite selection and the gate.
- Use `bash tests/run_tests.sh fast` for the Python unit and integration suites.
- In `website/`, run `npm ci`, `node --test tests/*.test.mjs`, `node_modules/.bin/tsc --noEmit -p tsconfig.app.json` and `npm run build`. The browser smoke script expects Playwright and its Chromium headless shell.
- In `extensions/vscode/`, run `npm ci`, `npm run compile` and `node --test out/testing/*.test.js`.
- Use `mkdocs build --strict --clean -f docs/mkdocs.yml` and `python scripts/check_documentation.py` for documentation.

## Optional services

Apply the `code-graph` label to request a downloadable PR graph. Its workflow summary links the bundle. Remove the label to cancel outstanding graph work. The website dispatches the separate on-demand workflow on main. Only the publishing job receives registry credentials. Configure the registry with an existing manifest before accepting requests.

Project 3 uses label names as Status options. Configure the scoped `ROUTE_ISSUES_PAT` for the metadata-only mapper. Use project auto-add rules for routine membership. The mapper handles just the nine labels that require a Status update.

Vercel preview builds skip a known unchanged website tree. Missing history falls back to building. Set `CGC_FORCE_PREVIEW=1` to request a preview explicitly. Vercel can still require authorization before evaluating its build command. Docker Hub login and bundle notification email are optional. Without their respective credentials, images go to GHCR and bundles remain available in the registry.

## Rollout and release

After this workflow reaches main and its PR result is visible, add `ci-gate` from GitHub Actions to the main ruleset alongside the independent approval. Keep the code-scanning findings policy separate from the two analysis jobs. A successful analysis means the scanner ran. It can still report alerts. Leave optional previews, graph requests, label routing and deployment jobs out of required PR checks.

Use a manual CI run to exercise the full matrix without publishing. Check the plan and gate summaries before retrying failures. The latter reports wait and execution times separately and warns about waits over 20 minutes. Retry only the failed jobs for an unassigned runner once capacity returns. Investigate failed assertions and deployment errors before any retry. Never replay a release to recover a test job.

Only trusted main pushes with relevant inputs deploy a verified site or publish images. Version tags build and smoke-test every release binary before the GitHub release and multi-architecture image publication. Tag the same main commit as the package version bump. The PyPI workflow has its own stable-version policy and protected environment. Manual PyPI dispatch defaults to a dry run. Disable dry run only for a requested publication.
