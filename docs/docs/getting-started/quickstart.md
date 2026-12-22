# Quickstart Guide

This guide describes how to index a local repository and run your first code structure analysis queries.

With no configured backend, Windows and Python 3.10/3.11 use Relate; Linux/macOS
with Python 3.12+ use FalkorDB Lite. Saved backend choices and existing contexts
keep their engine. See the [installation matrix](installation.md#2-database-driver-setup)
or [Relate setup](../guides/relate.md) before choosing a different backend.

---

## 1. Index the Repository

Navigate to the root directory of the codebase you want to index. Run the `index` command to scan the codebase and populate the code graph.

```bash
cd /path/to/your/repository
cgc index
```

An already-indexed repository can be skipped when its discovered file count is satisfied. Use `cgc update .` to rebuild it after changes, or keep a watcher running. `cgc index . --force` explicitly deletes and rebuilds the repository index.

CGC scans your files, respects your `.gitignore` and `.cgcignore` configurations, runs Tree-sitter parsers to extract code elements, and links relationships.

---

## 2. Inspect Ingestion Statistics

Verify the indexed code structure by viewing database statistics:

```bash
cgc stats
```

The command returns metrics showing:

- Total number of files parsed
- Count of code nodes (functions, classes, modules)
- Count of resolved relationships (Containment, Invocations, Imports, Variables)

---

## 3. Query Symbol Relationships

Query the ingested graph relationships from the terminal. For example, to identify all callers of a function named `handle_request`:

```bash
cgc analyze callers handle_request
```

To see what other functions `handle_request` calls:

```bash
cgc analyze calls handle_request
```

Both commands accept `--limit`, for example `cgc analyze callers handle_request --limit 50`. The configured per-query ceiling still applies; the CLI reports when a request is capped or results are truncated. See [result-limit configuration](../reference/config.md) for details.

To find a call chain/path between two functions (e.g., from `main` to `save_record`):

```bash
cgc analyze chain main save_record
```

---

## 4. Enable Real-Time Watchers

To keep your code graph updated as you write code, start a directory watcher in the foreground. The watcher monitors file writes and incrementally updates the graph database.

```bash
cgc watch
```

Press **Ctrl+C in the terminal running `cgc watch`** to stop it. The separate `cgc unwatch` and `cgc watching` CLI commands are unsupported. For watchers owned by a running MCP server, use its `unwatch_directory` and `list_watched_paths` tools.

---

## Next Steps

- **[MCP Server Setup](mcp-setup.md)**: Connect CodeGraphContext to your AI assistant.
- **[Indexing Guide](../guides/indexing.md)**: Learn about ignore files and deep scans.
- **[CLI Reference](../reference/cli.md)**: Full command reference manual.
