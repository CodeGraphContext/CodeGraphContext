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

### Overwriting the Index
`cgc index` and `cgc update` compare the content of the files with what the graph was written from. If nothing changed, they leave the graph as it is. If a file was changed, added or deleted, or if the settings, the project files (such as `go.mod`, `tsconfig.json` with those it extends, or `pom.xml`, also above the directory that is indexed) or the installed version of CGC differ, they delete the index of the repository and rebuild it. They also do so after an index that was interrupted or could not read every file, after updates by `cgc watch`, after a change of a repository above or inside this one that has the same files, and once for an index written by an earlier version. If two of them index one repository at the same time, only the last one to begin goes on; the other one stops with a message. To rebuild it in any case:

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

If another version of CGC, or one with other settings, wrote the graph, if its index was interrupted, or if [KuzuDB lost links of it](../reference/troubleshooting.md#embedded-store-locks-and-memory), the watcher first indexes the repository again: otherwise the files you edit would be linked by other rules than the rest. `list_indexed_repositories` marks such a repository as `outdated` or as `unfinished: interrupted`. `unfinished: running` means that another process writes it now: the watcher leaves that to it. A process on another machine always counts as running, as CGC cannot ask whether it still exists; `cgc index --force` settles it.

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
