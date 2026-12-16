# Developer Onboarding and Code Tour

The repository contains the Python CLI/server, a React website and graph viewer, documentation, and tests. Start with an editable install from the [contributing guide](../contributing.md).

## Source map

| Path | Responsibility |
| --- | --- |
| `src/codegraphcontext/__main__.py` | Python module entry point |
| `src/codegraphcontext/cli/main.py` | Typer command registration; `cgc` and `codegraphcontext` entry points |
| `src/codegraphcontext/cli/cli_helpers.py` | Service initialization and shared CLI operations |
| `src/codegraphcontext/cli/config_manager.py` | Settings, contexts, storage paths, and workspace mappings |
| `src/codegraphcontext/core/__init__.py` | Backend selection and fallback |
| `src/codegraphcontext/core/database*.py` | Relate, Neo4j (`database.py`), FalkorDB Lite/remote, KuzuDB, LadybugDB, and Nornic adapters |
| `src/codegraphcontext/core/backend_defaults.py` | Shared platform/Python policy for new installations and contexts |
| `src/codegraphcontext/core/embedded_schema.py` | Shared embedded graph schema |
| `src/codegraphcontext/tools/graph_builder.py` | Graph-builder entry point and file-extension registry |
| `src/codegraphcontext/tools/tree_sitter_parser.py` | Language-parser dispatch |
| `src/codegraphcontext/tools/languages/` | Language queries and extraction implementations |
| `src/codegraphcontext/tools/indexing/` | Discovery, parsing, resolution, persistence, schema, and phase timings |
| `src/codegraphcontext/tools/scip_indexer.py` | External SCIP integration |
| `src/codegraphcontext/tools/code_finder.py` | Graph search and relationship analysis |
| `src/codegraphcontext/server.py` | MCP server lifecycle, dispatch, contexts, jobs, and watchers |
| `src/codegraphcontext/tool_definitions.py` | Authoritative MCP input schemas |
| `src/codegraphcontext/tools/handlers/` | MCP tool-handler implementations |
| `src/codegraphcontext/core/watcher.py` | Filesystem monitoring and incremental updates |
| `src/codegraphcontext/core/cgc_bundle.py` | Bundle serialization, verification, encryption, and import |
| `src/codegraphcontext/api/` | HTTP gateway, REST bridge, MCP HTTP/SSE transports, and authentication |
| `src/codegraphcontext/viz/server.py` | Separate local visualization server |
| `website/src/` | React landing pages, playground, viewer, and browser parsing |
| `website/api/` | Hosted serverless handlers, including bundle-generation services |
| `docs/docs/`, `docs/mkdocs.yml` | Published documentation content and navigation |
| `docs/hooks/mcp_catalog.py` | Build-time tool catalog and source-version generation |
| `tests/unit/`, `tests/integration/`, `tests/e2e/`, `tests/fixtures/` | Focused logic tests, backend/parser integration, workflows, and source fixtures |
| `scripts/` | Build, parser-audit, and maintenance helpers |
| `k8s/` | Deployment templates; review and configure before use |

The database adapters implement a compatible manager/driver/session surface; they do not all inherit from one common driver base class. Query dialects and native behavior still differ.

## Extension workflows

For a new language, extend the file-extension registry, parser dispatch, grammar manager, extraction module, fixtures, and regression coverage. Language query strings generally live inside the language module; there is no `parser_factory.py` or shared `queries/<language>/tags.scm` directory. Follow [Adding Language Support](../contributing_languages.md).

For an MCP tool, add its input schema to `tool_definitions.py`, implement a handler, and register dispatch in `server.py`. The [generated catalog](../reference/mcp-catalog.md) is rebuilt from that registry; verify the tool through the running transport as well as unit tests.

For database changes, check the backend's session wrapper, the shared graph contract, the persistence writers, and relevant `CodeFinder` queries. Run KuzuDB and LadybugDB native checks in separate processes. See [testing instructions](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/docs/TESTING.md).

## Website versus Python indexing

`website/src/lib/parser.worker.ts` implements a separate WASM extraction path. Its grammar set and resolution are narrower than the Python engine. Hosted bundle generation uses the backend workflow; the website's serverless API is not the same service as `cgc api start`. See the [playground guide](playground.md).
