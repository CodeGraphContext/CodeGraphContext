# How Ingestion Works

CGC discovers source files, extracts declarations, writes nodes, and resolves relationships. The CLI runs indexing to completion; MCP and HTTP indexing requests return a job ID that must be polled.

```mermaid
flowchart TD
    discover["Discover and filter files"] --> choose{"SCIP enabled and eligible?"}
    choose -->|No| parse["Tree-sitter extraction"]
    choose -->|Yes| scip["External SCIP indexer and structural supplement"]
    parse --> write["Write nodes and imports"]
    scip --> write
    write --> link["Resolve inheritance, calls, and framework links"]
    link --> summary["Execution summary and phase timings"]
```

## Discovery and parsing

`cgc index [PATH]` accepts a directory or file. Discovery applies default directory exclusions, `.gitignore`, `.cgcignore`, file-size limits, and enabled scope settings. The [indexing guide](../guides/indexing.md) explains the controls.

Tree-sitter builds syntax trees. Language modules in `tools/languages/` use queries and tree traversal to extract functions, types, imports, variables, annotations, and call sites. The [supported language list](../contributing_languages.md#supported-languages-and-formats) follows the Python parser registry. Each language has different extraction and resolution coverage.

The result of parsing a file is kept in `~/.codegraphcontext/cache/parse`, one entry per path, and used again while the content of the file, `INDEX_SOURCE`, and the installed version are the same, also by `cgc index --force`. The entries hold what the parsers extract, such as the values of variables and, with `INDEX_SOURCE=true`, source text. They are readable only by the user, and nothing is kept with `REDACT_SECRETS=true` (a full index then deletes what was kept before), with `CACHE_ENABLED=false`, or by a standalone binary. A full index drops the entries of deleted files and, above 1 GB, those of any repository that were used the longest ago. `cgc index --no-cache` neither uses nor keeps entries, `--clear-cache` first deletes those of the repository. The directory may be deleted at any time. Lua and Solidity files are always parsed, because their parsers read other files too.

`SCIP_INDEXER=true` enables external compiler-backed indexers for eligible languages listed in `SCIP_LANGUAGES`. CGC invokes those tools and combines SCIP references with structural extraction. The language toolchain and project configuration must be available. Missing C/C++ compilation databases trigger the documented Tree-sitter fallback. Run `cgc setup-scip` to inspect indexer availability and installation hints.

## Persistence and linking

CGC writes declarations before resolving their relationships. Import, inheritance, call-resolution, and framework passes then connect the available entities. JavaScript and TypeScript imports follow relative paths, `paths` and `baseUrl` of the nearest `tsconfig.json` or `jsconfig.json`, the entry a directory's `package.json` names, and, for a package of the same repository that the importing one depends on, its name and `exports`; a call of an imported function goes through the modules that only re-export it, also a call through a namespace, `import * as api` and `api.load()`, or through an export that stands for one. A function imported from a package outside the repository, `describe` of `vitest`, is not linked to one of the same name inside. A Go call links to the function or method its operand's type declares, including promoted methods, generic types and closures; see [Go calls](graph-model.md#go-calls) for what is left out and for calls between Go and C. Wails v2 and v3 bindings and string-dispatched RPC calls between Go programs are linked to the Go methods they reach. A Go import path is looked up by the module path of the nearest `go.mod` and by its `replace` directives with a local directory, which has to be a part of the indexed repository. Writes are batched according to the backend; a complete index is not one atomic transaction across the entire graph.

One query writes the declarations and imports of many files, some 5,000 rows at a time. If such a batch fails, its files are written one by one, so a file that cannot be written does not stop the others. A file that declares modules, as in Ruby or Elixir, is written alone, because a module can be declared in several files.

Resolved names and locations are static evidence. Dynamic dispatch, missing dependencies, generated source, or ambiguous names can leave missing or inferred edges. SCIP can improve eligible reference resolution, but does not make every relationship exact. See the [graph model](graph-model.md) for actual stored property names.

Full indexing reports counts and phase timings. `cgc index --force` deletes the existing repository index and rebuilds it; use it when an explicit full rebuild is intended. Without it, `index` and `update` rebuild only an index that is out of date: each `File` node holds the hash of its content, and the `Repository` node one hash over all files, the settings, and the installed version. `CACHE_ENABLED=false` makes it parse every file again.

## Keeping a graph current

```bash
cgc update /path/to/project
cgc watch /path/to/project --sync-on-start
```

The watcher uses `watchdog`, debounces events, and reprocesses affected files and relationships. It monitors creation, modification, deletion, and moves. When `go.mod`, `tsconfig*.json`, `jsconfig*.json` (or a config they extend), `package.json`, or `wails.json` changes what an import path or the name of a generated model means, the watcher resolves the relationships of every file again. `--sync-on-start` reconciles an already-indexed repository before monitoring; it is off by default. An index that another version of CGC wrote is rebuilt first in any case. An unindexed repository receives an initial scan.

`cgc watch` owns its process and runs in the foreground. Press **Ctrl+C in that terminal** to stop. MCP watchers are managed through `watch_directory`, `list_watched_paths`, and `unwatch_directory` on the owning server. On Docker bind mounts or network filesystems, use `cgc watch --poll` when native filesystem events are unavailable.

Do not open the same embedded store from independent watcher, CLI, and gateway owners. See [process ownership](../reference/mcp-operating-notes.md#memory-response-limits-and-ownership).

## Querying the result

```bash
cgc analyze callers calculate_total
cgc query "MATCH (f:Function) RETURN f.name, f.path, f.line_number LIMIT 10"
```

CLI and MCP queries share the stored graph. Results reflect the last completed indexing work and the current repository scope. Query cost depends on the graph, backend, depth, and result size; no fixed latency follows from using a graph database.
