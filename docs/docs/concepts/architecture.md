# System Architecture

CGC translates source code into a persistent property graph, then exposes the same graph to terminal users and AI clients. The Python ingestion engine, hosted website, and browser parser are separate components.

```mermaid
flowchart TD
    source["Source files"] --> ingest["Tree-sitter or SCIP ingestion"]
    ingest --> writer["Graph writers and reference resolution"]
    writer --> store["Selected graph backend"]
    store --> cli["CLI queries and reports"]
    store --> mcp["MCP tools"]
    store --> viz["Local visualization server"]
    mcp --> stdio["Local stdio clients"]
    mcp --> http["HTTP gateway clients"]
```

## Ingestion

`tools/graph_builder.py` coordinates discovery, parsing, and linking. Its implementation is split across `tools/indexing/`:

- **Discovery** applies default exclusions, ignore files, and scope settings.
- **Tree-sitter parsers** extract syntax declarations and call/import evidence through language modules.
- **SCIP integration** invokes external indexers for eligible languages, then supplements their symbol data with structural information.
- **Persistence and resolution** write entities, imports, inheritance, calls, and supported framework/build/datasource relationships.
- **Job management** tracks asynchronous MCP/HTTP indexing in memory. CLI indexing waits for completion. Job records do not survive a server restart.

Writes happen in batches and phases. A failed or cancelled job can leave committed graph data; indexing is not a single transaction for the entire repository. See [how ingestion works](how-it-works.md) and the [graph model](graph-model.md).

## Storage

The backend factory in `core/__init__.py` chooses a database manager. Adapters expose compatible manager, driver, and session methods used by the writers and query engine.

| Local engines | Server connections |
| --- | --- |
| FalkorDB Lite (`falkordb`) | FalkorDB Remote (`falkordb-remote`) |
| KuzuDB (`kuzudb`) | Neo4j (`neo4j`) |
| LadybugDB (`ladybugdb`) | Nornic DB (`nornic`) |
| Relate (`relate`) | — |

Relate, LadybugDB and KuzuDB are native graph engines queried with Cypher. Relate is the default on Windows and Python 3.10/3.11; Linux/macOS with Python 3.12+ default to FalkorDB Lite, managed through a local worker. Server adapters use configured network connections. Query dialects, native dependencies, and ownership constraints differ; a shared interface does not establish full feature parity. See [Database Backends](backends.md) and the [Relate guide](../guides/relate.md).

[Contexts](../guides/contexts.md) select the workspace, backend, storage path, and context ignore file. Repository filters select data inside a store; they do not open another database.

## Interfaces

| Component | Entry point | Responsibility |
| --- | --- | --- |
| CLI | `cgc` / `codegraphcontext` | Indexing, searches, analysis, reports, bundles, and configuration |
| MCP server | `cgc mcp start` | Stdio protocol for a client-owned local process |
| HTTP gateway | `cgc api start` | REST tool bridge and MCP Streamable HTTP; deprecated SSE transport remains available |
| Local viewer | `cgc visualize` | Separate FastAPI server with graph endpoints and packaged React assets |
| Hosted website | [cgc.codes](https://cgc.codes/) | Landing pages, browser playground, registry, and hosted bundle requests |

MCP and REST reuse the Python tool schemas and handlers. The [catalog](../reference/mcp-catalog.md) is generated from the registry on each documentation build. The local viewer and HTTP gateway are separate processes and do not automatically share an embedded database connection. Supported `list`/`stats` CLI reads can delegate to a matching local gateway; general write delegation is not provided.

## Website parsing and hosted generation

The website's browser worker uses `web-tree-sitter` WASM grammars and its own graph construction. It does not run the Python resolver or external SCIP toolchain. Its grammar set and file-intake filters differ from the Python parser registry.

Hosted server indexing submits a public repository to the bundle-generation service. That workflow runs Python indexing and publishes a downloadable `.cgc` artifact. Browser parsing, server indexing, and loading a precomputed bundle have different execution and data flows. See [Website Playground](../guides/playground.md).
