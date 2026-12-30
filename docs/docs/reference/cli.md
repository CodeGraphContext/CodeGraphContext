# CLI Command Reference

The `cgc` command-line interface is the entry point for indexing code, running graph queries, managing contexts, and administering database backends.

Run `cgc --help` or `cgc help` for the live command tree on your installed version.

---

## Global Options

Root options precede the command, for example `cgc --database ladybugdb --db-path /data/cgc index .`. Command-specific options follow the subcommand. `--context` is a command option on commands that support it, not a root option.

| Option | Shorthand | Description |
| :--- | :--- | :--- |
| `--database` | `--db`, `-db` | Override the active backend for this invocation (`relate`, `neo4j`, `falkordb`, `falkordb-remote`, `kuzudb`, `nornic`, `ladybugdb`). |
| `--db-path` | `--path` | Override the on-disk storage directory for embedded engines. |
| `--visual` | `--viz`, `-V` | Open results in the interactive graph visualization UI. |
| `--version` | `-v` | Print package version and exit. |
| `--help` | `-h` | Show help and exit. |

Use `cgc version` (or `cgc --version`) to print your installed package version. This may differ from the documentation source version shown in the header.

---

## Core Index & Lifecycle

The `clean`, `delete`, and `rm` commands are disabled by default because they remove data. Before using them, enable `ALLOW_DB_DELETION` as described in [Destructive Operation Safety](config.md#destructive-operation-safety).

Run `cgc delete` (or `cgc rm`) in an interactive terminal to search the indexed repository names and paths, select one, and confirm its deletion. Escape, Ctrl-C, or EOF cancels without deleting. Selection uses the stored graph path, so moved or missing repositories can still be removed. Scripts must supply an explicit path or `--all`; `--yes` without a path does not select a target. Existing explicit-path and `--all` confirmations are unchanged.

| Command | Usage | Notes |
| :--- | :--- | :--- |
| **`index`** | `cgc index [PATH] [--force] [--summarize]` | Shortcut: `cgc i`. Can skip a complete existing index by file count; `--force` deletes and rebuilds it. `--summarize` adds a Python-file count/line summary; `--no-progress` disables live rendering. |
| **`update`** | `cgc update [PATH] [--quiet]` | Rebuilds an existing repository index; used by installed Git hooks. |
| **`clean`** | `cgc clean` | Purges orphaned nodes and dangling relationships. |
| **`stats`** | `cgc stats [PATH]` | Repository and node counts for the active context. |
| **`delete`** | `cgc delete [repo_path]` | Shortcut: `cgc rm`. Removes one indexed repository; omit the path in a terminal to select by name and full indexed path. |
| **`list`** | `cgc list` | Shortcut: `cgc ls`. Lists indexed repositories. |
| **`add-package`** | `cgc add-package <name> <language>` | Indexes an installed third-party package as a dependency graph. |

#### Index summary

A full index (`cgc index`, `cgc update`, `cgc add-package`) ends with the **CGC Index Execution
Summary** (files, function / class nodes, CALLS edges, **Index seconds (total)**) followed by an
**Index phase timings** table: one row per phase that ran, in pipeline order, with its seconds and
share of the total — `discover`, `pre_scan`, `parse` (concurrent wall time), `write_nodes`,
`write_imports`, `inheritance`, `type_links`, `decorated_by`, `calls_resolve`, `calls_write`,
`framework_links` and the opt-in resolution passes when enabled (`embeddings`,
`inherit_reresolve`); a SCIP run reports `scip_index`, `supplement` and `scip_calls`
instead of `parse`. Phases are exclusive: `write_imports` is not part of `write_nodes`, and the rows
never add up to more than the total (the remainder is untimed bookkeeping between phases).

The former "Serialization seconds" row is gone: it measured everything after parsing (writes,
inheritance, CALLS, framework passes), not serialization. The summary dict keeps that
window as `post_parse_seconds`; `serialization_seconds` is a deprecated alias of it, to be removed
in a later release.

---

## Search (`find`)

```bash
cgc find <subcommand> [args] [options]
```

| Subcommand | Description |
| :--- | :--- |
| `find name <symbol>` | Search by symbol name. Options: `--type function\|class\|file\|module`, `--fuzzy` / `--no-fuzzy`. |
| `find pattern <text>` | Substring matching of indexed names; `--case-sensitive` enables case-sensitive matching. |
| `find type <node_type>` | List nodes of a given label (e.g. `Function`, `Class`). |
| `find content <text>` | Full-text / substring search in source and docstrings. Neo4j uses Lucene; embedded backends use portable substring matching. |
| `find decorator <name>` | Functions with a given decorator. |
| `find argument <name-or-type>` | Functions declaring a parameter with the given name or type. |
| `find variable <name>` | Variable references and assignments. |

---

## Analysis (`analyze`)

```bash
cgc analyze <subcommand> [args] [options]
```

| Subcommand | Description |
| :--- | :--- |
| `analyze callers <function>` | Direct callers of a function. |
| `analyze calls <function>` | Direct callees of a function. |
| `analyze chain <source> <target>` | Call paths between two symbols; depth and result limits apply. |
| `analyze deps <module>` | Module import dependencies. For a local JS/TS file, pass its name or path; `tsconfig.json` path aliases are not resolved. |
| `analyze tree <class>` | Class inheritance tree. |
| `analyze complexity [function-or-file]` | Stored complexity scores; `--threshold`, `--format text\|json\|csv`, and `--fail-on-violations` support CI gates. |
| `analyze dead-code` | Functions without indexed callers, as candidates for review (with optional filters). |
| `analyze overrides <function>` | Implementations of a function across classes. |
| `analyze variable <name>` | Stored variable bindings and containing scopes; not general dataflow or write-site analysis. |
| `analyze kotlin-call-audit` | Kotlin-specific call resolution audit. |
| `analyze hotspots` | Rank functions, classes or files by distinct neighbors in the resolved call graph. |

Run `cgc analyze hotspots --repo-path . --group function --limit 10` in an indexed
project. Use `--group class` for calls between class methods, or `--group file`
for calls between files. Both functions must be under the selected directory.
The command counts only function-to-function `CALLS` edges. Recursion, repeated
calls and reverse calls do not add neighbors. Class grouping drops calls with
a missing class on either end.

Degree counts distinct neighbors. Centrality divides degree by the number of
other groups participating in at least one cross-group call. The result describes
connectivity. It cannot predict runtime frequency or defect risk. Above 50,000
call rows, narrow the path to a subdirectory to get a complete ranking.

---

## Querying & Reports

#### `query`
Execute a read-only Cypher query.

```bash
cgc query "MATCH (f:Function) RETURN f.name LIMIT 10"
cgc query "MATCH (n)-[r]->(m) RETURN n,r,m LIMIT 50" --visual
```

`cgc cypher` still works as a hidden alias but prints a deprecation warning—prefer `cgc query`.

#### `report`
Generate `CGC_REPORT.md` with god-node, complexity, and coupling metrics.

```bash
cgc report --repo /path/to/project --output CGC_REPORT.md
cgc report --java
```

#### `visualize`
Launch the React force-directed graph UI (shortcut: `cgc v`).

```bash
cgc visualize [--repo PATH] [--host 127.0.0.1] [--port 8000]
```

---

## Context Workspaces (`context`)

Manage isolation modes and named workspaces. See [Configuration Contexts](../guides/contexts.md).

```bash
cgc context list
cgc context mode <global|per-repo|named>
cgc context create <name> [--database kuzudb] [--db-path /path]
cgc context delete <name>
cgc context default <name>
```

---

## Configuration (`config`)

```bash
cgc config show
cgc config set <KEY> <VALUE>
cgc config db <backend>
cgc config reset
```

Valid backends: `relate`, `kuzudb`, `ladybugdb`, `falkordb`, `falkordb-remote`, `neo4j`, `nornic`. See [Configuration Reference](config.md).

---

## MCP & Neo4j Setup

```bash
cgc mcp setup          # Interactive IDE wizard (shortcut: cgc m)
cgc mcp start          # Start stdio MCP server
cgc mcp tools          # List registered MCP tools

cgc neo4j setup        # Neo4j connection wizard (shortcut: cgc n)
```

---

## Portable Bundles (`bundle`)

```bash
cgc bundle export <output.cgc> [--repo PATH] [--no-stats] [--context NAME]
cgc bundle import <file.cgc> [--clear] [--yes|-y] [--context NAME]
cgc bundle load <name> [--clear] [--yes|-y]
cgc bundle inspect <file.cgc> [--json]
cgc bundle verify <file.cgc>
cgc bundle diff <before.cgc> <after.cgc> [--json]
cgc bundle merge <first.cgc> <second.cgc> --output combined.cgc
cgc bundle migrate <checkpoint.cgc> --from BACKEND --to BACKEND \
  [--source-path PATH] [--target-path PATH] [--source-python PATH]

# Shortcuts
cgc export my-project.cgc --repo /path/to/project
cgc load numpy
```

Export supports `--sign-key`, `--encrypt-password`, and `--exclude-labels`. Inspect, verify, and import accept matching password/verification options. See the [bundle guide](../guides/bundles.md).

Use `--yes` / `-y` with `--clear` to skip the destructive-import confirmation (required in CI/non-interactive shells).

`bundle migrate` copies the entire indexed graph into an empty target and retains
the export checkpoint. Embedded endpoints require explicit paths. Use
`--source-python` to export with a Python executable that has CGC and the source
driver installed. The target uses the interpreter running CGC. See
[Migrate Between Backends](../guides/migrate-between-backends.md) for preparation,
verification, and recovery.

#### `registry`
Browse and download pre-indexed bundles.

```bash
cgc registry list [--verbose] [--unique]
cgc registry search <query>
cgc registry download <name> [--output DIR] [--load]
cgc registry request <github_url>
```

---

## Real-Time Watchers

```bash
cgc watch [PATH] [--sync-on-start] [--poll]   # Shortcut: cgc w
# Press Ctrl+C in this terminal to stop.
```

`cgc watch` runs in the foreground. `cgc unwatch` and `cgc watching` cannot reach another process's watcher and currently exit with an unsupported-operation error. For MCP-owned watchers, use `unwatch_directory` and `list_watched_paths` on the same running server.

Use `--poll` (or `CGC_WATCH_POLLING=1`) for Docker bind mounts/network filesystems without native events. With `--sync-on-start`, watchers reconcile the graph with the filesystem (add missing files, remove deleted paths) before monitoring changes. This is off by default.

---

## Git Hooks (`hook`)

Keep the graph in sync on commit:

```bash
cgc hook install [PATH] [--force]
cgc hook uninstall [PATH]
cgc hook status [PATH]
```

---

## HTTP API Gateway (`api`)

```bash
cgc api start --host 127.0.0.1 --port 8080
# Defaults: --host 0.0.0.0, --port 8000; --reload is for development.
```

Exposes REST endpoints under `/api/v1` and a liveness probe at `GET /health`. See [HTTP API Reference](api.md).

---

## External Datasources (`datasource`)

```bash
cgc datasource mysql
cgc datasource cassandra
cgc datasource redis
```

---

## SCIP Setup

```bash
cgc setup-scip
```

Installs or verifies external SCIP indexers when `SCIP_INDEXER=true`. C/C++ require `compile_commands.json`; see the README SCIP section.

---

## System Diagnostics

```bash
cgc doctor
```

Checks configuration, database connectivity, Tree-sitter parsers, dependencies, and file permissions.

---

## Command Shortcuts

| Shortcut | Full command |
| :--- | :--- |
| `cgc i` | `cgc index` |
| `cgc ls` | `cgc list` |
| `cgc rm` | `cgc delete` |
| `cgc v` | `cgc visualize` |
| `cgc w` | `cgc watch` |
| `cgc m` | `cgc mcp setup` |
| `cgc n` | `cgc neo4j setup` |
| `cgc export` | `cgc bundle export` |
| `cgc load` | `cgc bundle load` |


## Diagram export

```bash
cgc diagram . --format mermaid --level file --output architecture.mmd
cgc diagram . --format dot --level call --limit 100 --output calls.dot
```

File-level diagrams show File → Module import relationships. Call-level diagrams use stored function calls. The edge limit is reported when output is truncated.

## Architectural simulation

```bash
cgc simulate metrics /path/to/project
cgc simulate run changes.json /path/to/project
cgc simulate compare changes.json /path/to/project
cgc simulate timeline /path/to/project --commits 10
```

Simulations operate on in-memory graph copies and implementation-defined metrics. Inspect mutation match/change counts; timeline analysis requires Git history. Run `cgc simulate <subcommand> --help` for configuration details.

## Custom prompt files

Use `cgc prompt add --help`, `cgc prompt list`, and `cgc prompt remove --help` to manage custom LLM prompt files. These settings are separate from MCP tool schemas and client configuration.
