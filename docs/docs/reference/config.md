# Configuration Reference

CodeGraphContext (CGC) is configured using environment variables, local configuration files, and the CLI. The [generated defaults catalog](config-defaults.md) lists every declared `cgc config` setting and its enumerated values for this documentation build. This guide explains behavior and runtime-only controls.

---

## Important defaults (read this first)

These three points are the most common sources of confusion in older docs and issue reports:

### Default database backend

Fresh installations and new contexts use the platform/Python policy in `core/backend_defaults.py`:

| Platform | Python 3.10 / 3.11 | Python 3.12+ |
| --- | --- | --- |
| Windows | `relate` | `relate` |
| Linux | `relate` | `falkordb` (Lite) |
| macOS | `relate` | `falkordb` (Lite) |

Relate is included in a standard install wherever it is the default. Linux/macOS with Python 3.12+ can opt in with `pip install 'codegraphcontext[relate]'`. Saved backend selections and existing contexts retain their engine; changing the default does not migrate data.

An explicit `CGC_RUNTIME_DB_TYPE` override takes precedence over `DEFAULT_DATABASE` (`cgc config db`). Without either, CGC considers:

1. FalkorDB Remote when `FALKORDB_HOST` is configured.
2. Relate on Windows or Python 3.10/3.11. A Relate installation/store failure is reported without silently selecting another engine.
3. On Linux/macOS with Python 3.12+: usable FalkorDB Lite, available KuzuDB, available LadybugDB, configured Neo4j, then configured Nornic.

Python/platform dependency markers affect which drivers exist. In particular, CGC excludes Kuzu on macOS/Windows with Python 3.14+, so Ladybug can become the embedded fallback there. Some explicitly requested backends can also fall back when unavailable. Check diagnostics for the engine actually selected. See [Database Backends](../concepts/backends.md).

### Neo4j username key

Use **`NEO4J_USERNAME`**, not `NEO4J_USER`. The latter is not a valid `cgc config set` key.

```bash
cgc config set NEO4J_USERNAME neo4j
```

### Project-local `.env` files

Repository `.codegraphcontext/.env` and `.env` files are loaded **only in per-repo context mode** (or when `CGC_LOAD_PROJECT_ENV=1`). In **global** or **named** mode, `~/.codegraphcontext/.env` wins so cloned repos cannot override your credentials. Set `CGC_IGNORE_PROJECT_ENV=1` to force-skip project env.

Project files are resolved in the **current working directory only**; parent directories are never searched. Run CGC from the project root, or put the shared setting in your global configuration. `CGC_LOAD_PROJECT_ENV=1` enables local loading without expanding this boundary.

See [Project-Local Environment Files](#project-local-environment-files) below for the full precedence table.

---

## The `cgc config` CLI Utility

Use the `config` command group to inspect and modify settings from your terminal.

### 1. Inspect Effective Settings
Prints the merged configuration values (resolving defaults, global `.env`, and local workspaces):

```bash
cgc config show
```

### 2. Set Configuration Values
Persists key-value settings to the global environment configuration file:

```bash
# Set default database engine
cgc config set DEFAULT_DATABASE falkordb

# Change file size threshold (in MB)
cgc config set MAX_FILE_SIZE_MB 25
```

`DEFAULT_DATABASE` is the supported configuration key for selecting the database backend. `DEFAULT_BACKEND` is not a valid `cgc config` key.

### 3. Database Selection Shortcut
Quickly updates the `DEFAULT_DATABASE` key:

```bash
cgc config db falkordb
```

Valid database backend identifiers: `relate`, `kuzudb`, `ladybugdb`, `falkordb` (Lite/embedded), `falkordb-remote`, `neo4j`, and `nornic`.

### 4. Reset to Defaults
Restores all keys to factory configurations:

```bash
cgc config reset
```

---

## Configuration Variable Reference

### Destructive Operation Safety

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`ALLOW_DB_DELETION`** | `false` | Enables destructive database operations, including `cgc clean` and `cgc delete` (`cgc rm`). |

`cgc clean` and `cgc delete` exit with an error while this setting is `false`. Enable it explicitly before running either command:

```bash
cgc config set ALLOW_DB_DELETION true
```

After the operation, restore the safety guard:

```bash
cgc config set ALLOW_DB_DELETION false
```

### Core Engine Settings

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`DEFAULT_DATABASE`** | Windows or Python 3.10/3.11: `relate`; Linux/macOS with Python 3.12+: `falkordb` | Active database engine. Options: `relate`, `kuzudb`, `ladybugdb`, `falkordb`, `falkordb-remote`, `neo4j`, `nornic`. Saved choices take precedence. |
| **`ENABLE_AUTO_WATCH`** | `false` | Starts a foreground watcher after successful CLI indexing; the terminal remains occupied until Ctrl+C. |
| **`PARALLEL_WORKERS`** | `4` | Max thread pool size for parsing code files concurrently. Shared by full indexing and the file watcher. Values above 32 are clamped. An empty or invalid value falls back to 10 for a full index and 4 for the watcher. |
| **`CACHE_ENABLED`** | `true` | Compatibility setting; current indexing does not consume this flag. Watcher parse reuse is in memory; persistent parsing cache is tracked in [#1288](https://github.com/CodeGraphContext/CodeGraphContext/issues/1288). |

### Indexing Scope Configurations

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`MAX_FILE_SIZE_MB`** | `10` | Skips source files exceeding this size limit (in Megabytes). |
| **`MAX_DEPTH`** | `unlimited` | Limits indexing and watch to a depth relative to each root, including indexed dependencies. `1` includes only files in the root directory. `2` also includes files in its immediate subdirectories. Blank, non-numeric and non-positive values leave the depth unlimited. |
| **`IGNORE_TEST_FILES`** | `false` | When `true`, indexing and watch skip files under `test/`, `tests/`, or `__tests__/` within the index root, and filenames such as `test_app.py`, `app_test.go`, `app.test.ts`, and `app.spec.ts`. Matching is case-insensitive. |
| **`IGNORE_HIDDEN_FILES`** | `false` | When `true`, indexing and watch skip dotfiles (including `.gitignore` and `.env`) and dot-directories such as `.github/` below the index root. The root itself may have a leading dot. Ignore rules still apply in both modes. |
| **`INDEX_VARIABLES`** | `true` | Extracts variable assignments into the graph. Set to `false` for smaller graph database sizes. |
| **`INDEX_SOURCE`** | `true` | Stores raw source snippets in node attributes. Set to `false` for a lighter graph. |
| **`SKIP_EXTERNAL_RESOLUTION`** | `false` | Skips looking up external Java dependencies. |

**Upgrading with a saved configuration**

Earlier versions could save `IGNORE_HIDDEN_FILES=true` without applying it. To keep indexing dotfiles on upgrade, run `cgc config set IGNORE_HIDDEN_FILES false` before your next index or watch sync. Projects with no saved value keep their previous behavior.

### Optional SCIP Indexer Configurations

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`SCIP_INDEXER`** | `false` | When `true`, enables SCIP-based symbol resolution. |
| **`SCIP_LANGUAGES`** | `python,typescript,javascript,go,rust,java,dart,cpp,c,csharp` | List of target languages to process via SCIP. |
| **`SCIP_LOCAL_INDEXER_TIMEOUT_SECONDS`** | `300` | Timeout for the local SCIP indexer subprocess. Raise it for large repositories whose indexer runs longer than 5 minutes. Values `<= 0` or non-numeric fall back to `300`. |

---

## Database Connection Configurations

### Neo4j Connection Properties
Required when `DEFAULT_DATABASE` is set to `neo4j`.

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`NEO4J_URI`** | None (required) | Server connection URI. |
| **`NEO4J_USERNAME`** | `neo4j` | Database user name. |
| **`NEO4J_PASSWORD`** | None | Database connection password. |
| **`NEO4J_DATABASE`** | None (server default) | Logical database partition name. |

### Nornic Connection Properties
Required when `DEFAULT_DATABASE` is set to `nornic`.

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`NORNIC_URI`** | None (required) | Server connection URI (supports `nornic://` and `bolt://` schemes). |
| **`NORNIC_USERNAME`** | `nornic` | Database user name. |
| **`NORNIC_PASSWORD`** | None | Database connection password. |
| **`NORNIC_DATABASE`** | None | Logical database partition name. |

### FalkorDB Remote Connection Properties
Required when `DEFAULT_DATABASE` is set to `falkordb-remote`.

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`FALKORDB_HOST`** | None (required to select remote) | Remote host address. |
| **`FALKORDB_PORT`** | `6379` | TCP Port. |
| **`FALKORDB_PASSWORD`** | None | Authentication password. |
| **`FALKORDB_SSL`** | `false` | Enables SSL/TLS connection socket. |
| **`FALKORDB_GRAPH_NAME`** | `codegraph` | Target graph namespace. |

### Embedded Database Directories (Relate / KuzuDB / LadybugDB / FalkorDB Lite)
Local embedded database instances are stored on disk. Use the settings below to redirect them:

| Config Key | Default | Description |
| :--- | :--- | :--- |
| **`RELATE_PATH`** | `~/.codegraphcontext/global/db/relate/` | Persistent Relate directory. Named/local contexts use their own `db/relate` directory. |
| **`KUZUDB_PATH`** | `~/.codegraphcontext/global/db/kuzudb/` | Root storage directory for KuzuDB files. |
| **`LADYBUGDB_PATH`** | `~/.codegraphcontext/global/db/ladybugdb/` | Root storage directory for LadybugDB files. |
| **`FALKORDB_PATH`** | `~/.codegraphcontext/global/db/falkordb/` | Storage path for FalkorDB Lite database. |
| **`CGC_EMBEDDED_BUFFER_POOL_MB`** | `4096` | Max buffer pool size in MiB for LadybugDB/Kuzu. Set `0` to use the library default (~80% of system RAM). |

---

## Project-Local Environment Files

Repository-level env files are **not** loaded in every mode:

| File | When it applies |
| :--- | :--- |
| `~/.codegraphcontext/.env` | Always (global defaults) |
| `<repo>/.codegraphcontext/.env` | **Per-repo mode only** (or when `CGC_LOAD_PROJECT_ENV=1`) |
| `<repo>/.env` | **Per-repo mode only** (current working directory only) |

In **global** or **named** context mode, a checked-in `.codegraphcontext/.env` inside a clone does **not** override your user config—this prevents accidental hijacking when indexing third-party repos.

Override flags:

- `CGC_IGNORE_PROJECT_ENV=1` — never load project-local env.
- `CGC_LOAD_PROJECT_ENV=1` — always load project-local env (even outside per-repo mode).

---

## Settings Precedence Levels

CGC resolves configuration keys in the following hierarchical priority (highest level overrides lower levels):

1. **CLI flag parameters** — e.g. `cgc --database neo4j index .`. Root database/path options precede the command; command-specific `--context` follows it.
2. **Runtime environment variables** — shell/CI exports and `CGC_RUNTIME_DB_TYPE`. Named/per-repo context backend choices are also resolved before ordinary file defaults; see [contexts](../guides/contexts.md).
3. **Project-local env** — `.codegraphcontext/.env` / `.env` (per-repo mode only; see above).
4. **User global settings** — `~/.codegraphcontext/.env` (including values from `cgc config set`).
5. **System defaults** — hardcoded fallbacks in the package.


## Response budgets and read timeouts

| Setting | Default | Behavior |
| --- | --- | --- |
| `MAX_TOOL_RESPONSE_TOKENS` | `0` | Approximate response budget, using four characters per token; `0` disables it. |
| `MAX_PROMPT_CHARS` | `0` | Serialized character budget. The stricter nonzero response budget wins. |
| `FIND_CODE_MAX_CHARS` | `24000` | Character budget for serialized MCP `find_code` text. Set to `0` to disable only this limit. |
| `TOOL_RESULT_LIMITS` | `{}` | JSON map of per-tool result-count limits and ceilings for supported relationship queries. Missing entries use tool defaults. Two special keys cap every list in every tool response: `response_list` (default `100`) for envelope and row lists, and `nested_list` (default `20`) for lists inside rows. Each named list that gets cut gains a `<key>_total` sibling holding its full length, and the response gets `truncated: true`. A tool, query type or per-call `result_limit` above `response_list` keeps its limit for its row list. `execute_cypher_query` results are not rewritten, because their row shape comes from the query. |
| `TOOL_QUERY_TIMEOUTS` | `{}` | JSON map of per-statement read ceilings in seconds, enforced for Neo4j/Nornic/Relate. `0` disables an applicable ceiling. |

MCP clients can set `result_limit` to a positive integer for `find_callers`,
`find_callees`, `find_importers`, `find_functions_by_argument`,
`find_functions_by_decorator`, `who_modifies`, and `overrides` queries in
`analyze_code_relationships`. Aliases share the canonical query's settings.
The default row limit is 20 and the default ceiling for an override is 100.
Set `TOOL_RESULT_LIMITS={"find_callers": 30, "find_callers_max": 80}` to change
both for callers. The effective ceiling is at least as high as the configured
default. When a request exceeds the ceiling, the response reports the original
`result_limit_requested` and the applied `result_limit`. When a one-hop page is
truncated, the response also reports the exact `results_total` from a companion
count query over the same scoped relation (no extra query runs when the page is
complete). If that optional count fails, the page is preserved and
`results_total_is_lower_bound` is true, indicating that `results_total` is
a confirmed minimum rather than an exact count. The serialized response budget
still applies.

`module_deps` queries take no per-call `result_limit`. Their `importers` and
`imports` lists are each cut at `TOOL_RESULT_LIMITS={"module_deps": N}` (default
50). The response sets `truncated` when either list was cut, and
`importers_truncated` / `imports_truncated` in its `results` name the list.

`find_dead_code` also accepts a positive integer `result_limit` (default 50,
default ceiling 200). Configure it with `TOOL_RESULT_LIMITS={"find_dead_code":
50, "find_dead_code_max": 200}`. The effective ceiling is never below the
configured default, and clamped calls report `result_limit_requested` and
`result_limit_notice`.

`find_code` returns up to 15 ranked matches and 20 matches per source by
default. The `find_code` configuration entry caps each source and can also
lower the ranked limit. Pass a positive integer `result_limit` to set the
same maximum for all lists in a single search. The default override ceiling
is 50, adjustable with `find_code_max` in `TOOL_RESULT_LIMITS`. The ceiling
cannot be lower than the configured default. A search may return large
source strings, so the serialized response budget still applies.

Check `truncated` before treating a search as complete. The search fetches
one extra row per source to detect cuts. A `true` value for
`total_matches_is_lower_bound` or `<key>_total_is_lower_bound` marks the
corresponding count as a lower bound across the matching rows. A symbol
can match more than one source.

`find_code` puts complete ranked matches in `results.ranked_results`. In the
per-source lists, a match already present there is represented by
`{"ranked_results_index": 0}` for the first ranked match, and so on. Resolve
these zero-based indexes against `ranked_results` to read the full rows.
Other matches remain objects. If `FIND_CODE_MAX_CHARS` is the binding limit,
large JSON responses keep the match locations and shorten source and docstring
fields first. A shortened field has a `source_total_chars` or
`docstring_total_chars` count, and the response includes `truncated` and a notice.
If the metadata alone is too large, the output uses the usual bounded preview.
A stricter global budget still takes precedence. These settings limit serialized
text, not the amount of data fetched from the database.

Read-timeout resolution uses a tool-specific configured value, then a built-in tool ceiling where defined, then the configured `default`, then the general built-in ceiling. Output limits constrain serialized responses, not native query memory. See [operating notes](mcp-operating-notes.md#memory-response-limits-and-ownership).

## Runtime environment controls

These settings are read from the process environment; they are not all accepted by `cgc config set`:

| Variable | Purpose |
| --- | --- |
| `CGC_RUNTIME_DB_TYPE`, `CGC_RUNTIME_DB_PATH` | Per-invocation backend/path overrides used by CLI root options |
| `CGC_EMBEDDED_BUFFER_POOL_MB` | Native Kuzu/Ladybug buffer pool in MiB; default `4096`, `0` delegates to the library |
| `CGC_WATCH_POLLING` | Use polling for filesystem watching (`1`/`true`), as an alternative to `--poll` |
| `CGC_ALLOWED_ROOTS` | Additional allowed filesystem roots; colon-separated on Unix, semicolon-separated on Windows |
| `CGC_OUTPUT_FORMAT` | `json` (default) or optional `gcf` for stdio tool responses |
| `CGC_MCP_ALLOWED_HOSTS`, `CGC_MCP_ALLOWED_ORIGINS` | HTTP MCP transport Host/Origin checks; see [HTTP API](api.md) |
| `CGC_BUNDLE_SIGN_KEY`, `CGC_BUNDLE_VERIFY_KEY`, `CGC_BUNDLE_PASSWORD` | Bundle signing, verification, and encryption; see [bundles](../guides/bundles.md) |

LLM provider keys are also environment settings. Browser BYOK settings and the local Python visualizer have separate provider configuration; see [visualization](../guides/visualization.md) and [playground](../guides/playground.md).
