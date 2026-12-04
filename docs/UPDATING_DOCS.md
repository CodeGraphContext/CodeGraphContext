# Updating the Documentation

CGC has two public web properties, both sourced from this repository:

| Surface | Source | Public URL |
| --- | --- | --- |
| Technical documentation | `docs/docs/`, `docs/mkdocs.yml`, `docs/custom_theme/` | https://codegraphcontext.github.io/ |
| Website and playground | `website/` (React, Vite, TypeScript) | https://cgc.codes/ |
| Package/project overview | `README.md` | GitHub and PyPI |

Use the root documentation URL. The old `/CodeGraphContext/` deployment is not the current canonical location. `codegraphcontext.vercel.app` is a deployment alias; new public links should use `https://cgc.codes/`.

## Sources of truth

| Content | Verify against |
| --- | --- |
| Package/Python/dependency versions | `pyproject.toml` |
| Commands, options, aliases | `cli/main.py`, `cli/simulator.py`, and installed `cgc ... --help` |
| Backend selection | `core/__init__.py`, CLI service initialization, and context resolution |
| Defaults and enumerated config values | `cli/config_manager.py` |
| Languages and extensions | `tools/graph_builder.py`, `tools/tree_sitter_parser.py`, `utils/tree_sitter_manager.py` |
| Stored graph labels/properties | `tools/indexing/schema_contract.py`, `core/embedded_schema.py`, persistence writers |
| MCP input schemas | `tool_definitions.py` |
| Website cookbook examples | `website/src/data/mcp-examples.json` |
| Browser capabilities | `website/src/lib/parser.worker.ts` and each intake path, separately from Python |
| Compose services and image tags | `docker-compose.yml`, entrypoint, and Docker publish workflow |

Do not infer capabilities from a successful empty response, an installed driver name, a future milestone, or an older engineering report. Record actual backend/platform evidence for performance claims.

## Build and validate

From the repository root in an activated Python environment:

```bash
pip install mkdocs-material jsonschema
mkdocs build --strict --clean -f docs/mkdocs.yml
python scripts/check_documentation.py
```

The pre-build hook generates these ignored Markdown files:

- `docs/docs/reference/mcp-catalog.md`: every registered tool and full input schema.
- `docs/docs/reference/config-defaults.md`: every declared setting/default and enumerated validator.
- `docs/docs/cookbook.md`: the same reviewed examples used by the website.

Edit the source registry/example data, not those generated files. The documentation header version comes from `pyproject.toml`; the website hero/footer use the published PyPI version. They can legitimately differ. `cgc version` reports the installed package.

The offline checker validates rendered page links and anchors, maintained README/guide references, website links into the documentation/repository, cookbook arguments against tool schemas, and the language/backend lists. It does not assert that external services are currently reachable or that an example is semantically correct on every backend. Recheck changed external destinations separately and distinguish confirmed missing pages from access-limited responses.

Preview documentation with:

```bash
mkdocs serve -f docs/mkdocs.yml
# http://127.0.0.1:8000
```

Add new pages under `docs/docs/` and include them in `docs/mkdocs.yml`. Use relative Markdown links within that tree, and the canonical public URL when linking from the website. Repository deployment material lives in files such as `docs/DOCKER.md` and `k8s/README.md`; there is no `docs/docs/deployment/` tree.

## Website validation

```bash
cd website
npm ci
npm run dev
# Default development port: 8080 (see vite.config.ts)
npm run build
npm run test:summary
```

The landing-page entry is `src/pages/Index.tsx`; features, installation, cookbook, and footer content live in their named components. The cookbook imports the shared JSON examples. Do not describe browser parsing, hosted server indexing, and the local Python viewer as one implementation.

See [website configuration](../website/README.md) for hosted APIs and optional AI providers. Run relevant frontend checks when changing executable examples or components.

## Deployment and review

[Documentation checks](../.github/workflows/docs-check.yml) build and validate proposed changes on pull requests. The existing [root deployment workflow](../.github/workflows/deploy-root-docs.yml) builds on `main` and publishes `docs/site/` to the separate `CodeGraphContext/codegraphcontext.github.io` repository using its configured deployment key.

Website publishing is handled by the configured hosting integration. A local build or open pull request does not update either live site. Review source changes and check deployment results after merge; do not use `mkdocs gh-deploy` for the root-docs workflow.

Historical design reports and translated READMEs are labeled as such. Preserve their context and direct readers to current guides instead of silently treating an old inventory as the current API contract.
