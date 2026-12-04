# Relate embedded backend

Relate is an optional in-process Cypher database. Install its driver and select
it explicitly:

```bash
pip install 'codegraphcontext[relate]'
cgc --database relate --db-path ./code-graph index ./src
cgc --database relate --db-path ./code-graph analyze callers my_function
```

For a source checkout use `pip install -e '.[relate]'`. This integration uses
`relate-db>=1.5.0,<1.6`; the Python import is `relate`. Upstream publishes native
wheels for Linux and macOS on x86-64/ARM64 and Windows on x86-64. An unsupported
platform should use another supported CGC backend.

## Configuration and storage

```bash
cgc config db relate
cgc context create local-relate --database relate
```

The default store is a persistent directory at
`~/.codegraphcontext/global/db/relate`. Named and local contexts have their own
`db/relate` directories. `RELATE_PATH` configures the global path;
`--db-path` / `CGC_RUNTIME_DB_PATH` overrides it for an invocation. Relate is
explicitly selected and is not added to the automatic fallback chain.

CGC uses a directory store because it permits another process to open a
read-only snapshot beside the writer. Do not point Relate at an existing store
created by another backend. Relate has fixed namespaces: use CGC contexts for
separate graphs rather than a non-default `graph_name`.

## CLI, MCP and concurrency

The normal indexing, analysis, watching, MCP tools and `.cgc` bundles use the
same Relate adapter. Configure the selected MCP process with
`CGC_RUNTIME_DB_TYPE=relate` and optionally `CGC_RUNTIME_DB_PATH`.

One connection-owning worker executes database work on its own thread; parser
workers remain parallel. Managed indexing transactions run atomically and roll
back on failure. Native values are detached before returning to callers.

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

## Small runnable example

The [change-impact example](https://github.com/CodeGraphContext/CodeGraphContext/tree/main/examples/relate_impact)
traces an order request through shared pricing logic and verifies persistence
after reopening the database.
