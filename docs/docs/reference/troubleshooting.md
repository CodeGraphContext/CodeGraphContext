# Troubleshooting

Start with `cgc version`, the actual backend, the failing command/tool arguments, and its complete error. The [repository troubleshooting FAQ](https://github.com/CodeGraphContext/CodeGraphContext/blob/main/docs/TROUBLESHOOTING.md) records issue-specific fixes.

## Installation and backend selection

- **`cgc` is not found:** check the active environment and scripts directory. Use `command -v cgc` on Unix or `where cgc` in Windows Command Prompt. An IDE may need the absolute executable path.
- **Native driver missing:** reinstall CGC with its declared dependency constraints. Kuzu is excluded on macOS/Windows with Python 3.14+; use a supported environment or available LadybugDB rather than assuming a local C++ build is required.
- **FalkorDB Lite unavailable:** it requires Unix and Python 3.12+. A requested engine can fall back to KuzuDB, LadybugDB, or configured servers. Inspect startup diagnostics and `cgc doctor`.
- **Relate default or native driver missing:** Relate is included and selected on Windows and Python 3.10/3.11. On Linux/macOS with Python 3.12+, install `pip install 'codegraphcontext[relate]'` before explicitly selecting it. If the native library or store fails to open, CGC reports the error without changing engines. Check the [Relate guide](../guides/relate.md) for wheel availability and `RELATE_PATH`. Existing saved KuzuDB contexts keep their backend; use [bundle migration](../guides/migrate-between-backends.md) to move their data.
- **No backend available:** check installed drivers, compatible native libraries, and configured server credentials. See [backend setup](../concepts/backends.md).
- **Connection refused or authentication failed:** confirm the selected server is running and its URI, port, user, password, and TLS settings match. Use `NEO4J_USERNAME`, not `NEO4J_USER`.

## Embedded-store locks and memory

A running MCP server, gateway, or watcher can own the database. Stop the writer cleanly before opening a competing writer, or query through its interface. Pure-read Relate commands can open a snapshot beside its single writer; Kuzu/Ladybug stores require one owning process. Supported POSIX `list`/`stats` commands can delegate to a matching local gateway; other commands do not gain general write delegation.

A process that is killed while it writes can leave a LadybugDB that does not open. A command then says that the database is damaged and, in a terminal, offers to recover it; `cgc doctor --recover` does it without a question. A copy of the files goes to `<database>.damaged-<date>` beside them, and the engine reads its log up to the damage. If that does not help, the database is opened without its log, and only if that fails too it is started empty. The command lists the projects the database still has: run `cgc index` in the one that was interrupted and in each that is missing. KuzuDB reads its log up to the damage by itself. Delete the copy when you no longer need it.

KuzuDB 0.11 has a defect: when it deletes the last links of a table, it may also drop links of the other repositories in that database. So an index of one of several repositories, or its deletion, can damage the rest. CGC cannot prevent it, but it keeps the number of links with each index. If a repository has fewer, `cgc index` rebuilds it and says why, `cgc watch` rebuilds it before it starts to monitor, and `list_indexed_repositories` marks it as `outdated`, with the number of `lost_links`. To avoid it, give each repository a context of its own (`cgc context create`) or use another backend.

`CGC_EMBEDDED_BUFFER_POOL_MB` defaults to `4096` MiB for Kuzu/Ladybug. It controls the native buffer pool, not total process memory. For memory failures, record the engine version, pool, repository shape, and failing query; bound traversal depth and avoid assuming an output limit bounds native memory. See [operating notes](mcp-operating-notes.md#memory-response-limits-and-ownership).

## Indexing and watchers

- **“Already indexed … Skipping”:** no file has changed since the repository was indexed. Use `cgc index . --force` to rebuild the index anyway. A repository inside another one shares its files with it, so if you index both in turn, each run rebuilds the index.
- **Missing files or slow indexing:** inspect discovery exclusions, `.gitignore`, `.cgcignore`, `MAX_FILE_SIZE_MB`, hidden/test settings, and the reported phase timings.
- **No watcher updates:** run it in the foreground, allow for debounce, and check the watched path and ignore rules. Use `--sync-on-start` for changes made while stopped and `--poll` for Docker/network mounts without native events. A separate `cgc unwatch` process cannot stop it; press Ctrl+C in its terminal.
- **SCIP setup failures:** verify the external language indexer and build configuration. C/C++ require `compile_commands.json`; `cgc setup-scip` reports availability and installation hints.
- **First-use grammar download fails:** prepare the versioned grammar cache while online; see [offline work](mcp-operating-notes.md#first-use-grammars-and-offline-work).

## MCP and HTTP

A stdio client should launch `cgc mcp start`. Check its command path, configuration schema, working directory, and tool list. Poll asynchronous indexing jobs before querying. The [MCP setup guide](../getting-started/mcp-setup.md) distinguishes client configuration formats.

For HTTP, start `cgc api start --host 127.0.0.1 --port 8080` and check `/health`. Liveness is separate from database readiness. A configured `CGC_API_KEY` requires a matching Bearer or `X-API-Key` header; MCP browser Origin/Host rejection has separate allowlist settings. See [HTTP API](api.md).

## Logs and reproductions

```bash
cgc config set ENABLE_APP_LOGS DEBUG
cgc config set DEBUG_LOGS true
```

`LOG_FILE_PATH` defaults to `~/.codegraphcontext/logs/cgc.log`; `DEBUG_LOG_PATH` defaults to `~/mcp_debug.log`. There is no universal `logs/mcp.log` path. Inspect effective settings with `cgc config show` and [all declared defaults](config-defaults.md).

Include a small source fixture, expected/actual rows, package commit/version, Python, parser-pack version, actual backend, pool setting, and transport when reporting a defect. A successful empty result does not demonstrate that the expected relationship was found.
