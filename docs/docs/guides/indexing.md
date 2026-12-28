# Indexing Source Code

Indexing extracts syntactic structures and links semantic relationships within a codebase to populate the graph database. CodeGraphContext (CGC) supports multiple scan strategies.

---

## 1. Local Workspace Indexing

To index the repository directory you are currently working in, navigate to the folder and run:

```bash
cd /path/to/project
cgc index
```

### Ingestion Scopes
By default, the `index` command scans all supported source files in the current working directory. You can narrow the scope by specifying a target subdirectory or file:

```bash
# Index only the core module folder
cgc index ./src/core

# Index a single file
cgc index ./src/main.py
```

### Preview file selection

Run `cgc index . --dry-run` or `cgc i . --dry-run --context my-project` to list selected files and skipped paths before indexing. The preview applies the normal discovery filters, lists canonical targets for selected symlinks, and flags potentially sensitive names such as `.env`, private keys, logs and database files. A warning does not exclude a file. Review the list and edit `.cgcignore` as needed. The preview can take longer than ordinary discovery because it also lists entries in ignored directories.

The preview returns before opening a graph, registering a repository, creating local context or ignore files, or starting parsers. This also applies with `--force`. A remote database can receive paths, symbol names and, when enabled, source text during a real index. Choose an embedded database if those data must remain local.

### Overwriting the Index
The CLI can skip an already-indexed repository when its indexed file count satisfies discovery. Re-running `index` is not a guarantee that changed file contents were refreshed. Use `cgc update .` (a rebuild), a running watcher, or explicitly delete and rebuild the repository index with `--force`:

```bash
cgc index --force
```

---

## 2. Ingesting Third-Party Packages

To trace references to external dependencies (e.g., standard library classes or package functions), you can manually add installed Python libraries to your active code graph.

Use the `add-package` command:

```bash
# Ingest requests library
cgc add-package requests python
```

The command resolves the package's installation path on your system, parses its definitions, and appends the nodes to your active context.

---

## 3. SCIP and `.cgcignore`

When `SCIP_INDEXER=true`, external SCIP tools run on eligible source files. SCIP ingestion **respects `.cgcignore`** the same way Tree-sitter indexing does—ignored paths are not passed to SCIP indexers.

C and C++ SCIP requires a `compile_commands.json` in the project (or under `build/` / `cmake-build-*/`). Without it, CGC logs a warning and falls back to Tree-sitter for those files.

---

## 4. Real-Time Directory Watchers

For active development, run a foreground filesystem watcher to capture file writes and incrementally sync the graph.

```bash
# Start watching the active workspace
cgc watch
```

```mermaid
sequenceDiagram
    participant User
    participant Watch as cgc watch
    participant FileSystem
    participant ParsingQueue

    User->>Watch: Start watch command
    Watch->>FileSystem: Monitor directory

    FileSystem-->>Watch: File changed
    Watch->>ParsingQueue: Queue file for parsing

    FileSystem-->>Watch: Another change
    Watch->>ParsingQueue: Queue updated file
```

`cgc watch` runs in the foreground. Press **Ctrl+C in its terminal** to stop monitoring and close the embedded database cleanly. Separate CLI processes cannot manage its watcher: `cgc watching` and `cgc unwatch` currently return an unsupported-operation error.

For watchers owned by the MCP server, call `list_watched_paths` or `unwatch_directory` through that same running server.

On startup, each watcher can **reconcile** the graph with disk: files present on disk but missing from the graph are indexed, and graph entries for deleted files are removed before live monitoring begins.

This is **off by default** — pass `--sync-on-start` to enable it. Without it, changes made while the watcher was not running are not picked up for an already-indexed repository.

---

## 5. Ingest Filters (`.cgcignore`)

To prevent compiling bloated indices or parsing build artifacts, define ignore rules in a `.cgcignore` file in the root of your repository or context directory.

### Glob Pattern Rules:

- Lines starting with `#` are treated as comments.
- Directories should terminate with a trailing slash `/`.
- Supports wildcards (`*`) and recursive matches (`**/`).

### Typical `.cgcignore` Configuration:
```text
# Exclude build and compiled outputs
build/
dist/
*.egg-info/
__pycache__/
*.pyc

# Exclude dependency libraries
node_modules/
.venv/
venv/
env/

# Exclude IDE configurations
.git/
.vscode/
.idea/
.project
```
