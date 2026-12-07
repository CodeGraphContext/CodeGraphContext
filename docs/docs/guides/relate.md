# Relate embedded backend

> **Source install only:** PyPI 0.6.13 does not include the Relate extra or
> dependency. Until 0.6.14 is published and its wheel passes a clean install,
> use the source installation below. The default policy on this page describes
> the merged source, not the 0.6.13 wheel.

Relate is an in-process Cypher database and CGC's default on Windows and Python
3.10/3.11. A standard installation includes its driver in those environments.
On Linux/macOS with Python 3.12+, install the extra to select it instead of the
default FalkorDB Lite.

| Platform | Python 3.10 / 3.11 | Python 3.12+ |
| --- | --- | --- |
| Windows | Relate (included) | Relate (included) |
| Linux | Relate (included) | FalkorDB Lite; Relate via extra |
| macOS | Relate (included) | FalkorDB Lite; Relate via extra |

To explicitly select a persistent Relate graph:

```bash
python -m pip install 'codegraphcontext[relate] @ git+https://github.com/CodeGraphContext/CodeGraphContext.git@7dc8e6abd8ccf583aafb506dc08c84660abfdba6'
cgc --database relate --db-path ./code-graph index ./src
cgc --database relate --db-path ./code-graph analyze callers my_function
```

For a source checkout use `pip install -e '.[relate]'`. This integration uses
`relate-db>=1.5.0,<1.6`; the Python import is `relate`. Upstream publishes native
wheels for Linux x86-64/ARM64, macOS ARM64 and Windows x86-64. An unsupported
platform should use another supported CGC backend.

## Configuration and storage

```bash
cgc config db relate
cgc context create local-relate --database relate
```

The default store is a persistent directory at
`~/.codegraphcontext/global/db/relate`. Named and local contexts have their own
`db/relate` directories. `RELATE_PATH` configures the global path;
`--db-path` / `CGC_RUNTIME_DB_PATH` overrides it for an invocation. Explicit saved
choices take precedence over the platform/Python default. An explicitly selected
KuzuDB context keeps using KuzuDB; changing defaults does not migrate its data.
Relate does not silently fall back to a different engine if its native library
or store cannot be opened.

CGC uses a directory store because it permits another process to open a
read-only snapshot beside the writer. Do not point Relate at an existing store
created by another backend. Relate has fixed namespaces: use CGC contexts for
separate graphs rather than a non-default `graph_name`.

## CLI, MCP and concurrency

The normal indexing, analysis, watching, MCP tools and `.cgc` bundles use the
same Relate adapter. Configure the selected MCP process with
`CGC_RUNTIME_DB_TYPE=relate` and optionally `CGC_RUNTIME_DB_PATH`.

One connection-owning worker executes database work on its own thread; parser
workers remain parallel. Each managed indexing transaction runs atomically and
rolls back on failure; a full repository index can span multiple transactions.
Native values are detached before returning to callers.

A persistent Relate store allows one writer. Pure-read CLI commands open a
native read-only snapshot, so they can run beside a watcher or MCP writer.
Existing local gateway discovery also supports Relate. A snapshot reflects the
committed state when that CLI process opened it; start another command to read
later commits. Stop the other writer before running a competing index/update.

Read tools use Relate's native statement timeout and CGC's `TOOL_QUERY_TIMEOUTS`
configuration. A rejected or timed-out statement is surfaced as an error rather
than empty query results. Native full-text/vector acceleration is not enabled
by this adapter; existing portable search and embedding paths remain available.

The graph and indexes must fit in memory even though the store persists on disk.
This backend is intended for local code context, not distributed write workloads.

## Moving an existing graph

Select a new backend without reusing another engine's directory. To preserve an
indexed graph, stop its writers and use the normal migration command:

```bash
cgc bundle migrate ./checkpoint.cgc --from kuzudb --source-path ./old-kuzu --to relate --target-path ./new-relate
```

The source stays intact and the `.cgc` export is retained. The target must be empty.

## Small runnable example

The [change-impact example](https://github.com/CodeGraphContext/CodeGraphContext/tree/main/examples/relate_impact)
traces an order request through shared pricing logic and verifies persistence
after reopening the database.
