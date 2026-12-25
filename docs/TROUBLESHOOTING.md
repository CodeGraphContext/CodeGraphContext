# Troubleshooting & FAQ

Every entry here comes from a real reported issue. Links point at the fix or
the deeper discussion.

## Indexing

### `cgc index .` says "already indexed … Skipping" — how do I re-index?
Use `cgc index . --force`. The skip guard compares the graph's file count
against what discovery expects; a complete graph is skipped to save time.

### It keeps saying "only N of M files indexed. Continuing." on every run
Fixed in 0.6.8 (#1673): every discovered file now gets at least a minimal
File node, so the census converges. If you still see it, the message now
lists the missing files — that list is exactly what to include in a bug
report.

Once after an upgrade the message is right: a version that reads more file
types, such as `.cc` and `.cxx`, finds the files the graph lacks and adds them.
Links that the earlier version drew stay beside the new ones; `cgc index .
--force` builds the graph anew.

### Indexing finishes but reports nothing (SCIP)
Also 0.6.8: SCIP-driven runs (e.g. `scip-dotnet`) previously skipped the
summary table entirely. Upgrade; the execution summary now prints for both
pipelines.

### Index summary: where the time goes
The **Index phase timings** table after `cgc index` / `cgc update` splits the run into its phases
(seconds and % of the total), so a slow index points at its phase: `parse` (CPU, concurrent),
`write_nodes` / `write_imports` (per-file graph writes; IMPORTS edges on their own), `calls_resolve`
/ `calls_write`, `inheritance`, the framework passes and, when enabled, the resolution passes. MCP
clients get the same numbers from `check_job_status` (`job.result.index_summary.phase_seconds`).

Earlier versions printed only "Serialization seconds": that was everything **after parsing**
(writes, inheritance, CALLS, framework passes), not serialization — do not read an old
number as encoding cost. The summary dict still carries it as `post_parse_seconds` (and as the
deprecated `serialization_seconds`, same value, removed in a later release).

### A file git ignores is being indexed / isn't being indexed
Since 0.6.9 (#1680), ignore patterns layer as **defaults → .gitignore →
.cgcignore**, last match wins. So `.cgcignore` always has the final say:
re-include a git-ignored path with a `!pattern` line, or exclude extra paths
that git tracks.

### `class_hierarchy` shows no children for an imported Python base
A Python class whose base is imported from another file of the repository
(`from app.database import Base; class User(Base)`, `from .base import Job`, an
aliased `Base as DBBase`, a package `__init__.py` that re-exports the base, a
`from m import *`) used to get an `ExternalClass` parent, so `class_hierarchy`
listed no children for the in-repo class; a dotted base (`models.Model`) could
reach an unrelated class whose path contained `models`; and a builtin base
(`Exception`) a same-named class of the repository. The base now resolves through
the file's imports — to the module's file, following package re-exports,
module-level re-imports and `*` imports — or stays external when the module is
not in the repository. Re-index (`cgc index . --force`) to move the INHERITS /
METACLASS edges of an older graph.

A base is deliberately an `ExternalClass` (never a guess) when the repository
module the import names does not define it, and when the class's own file
defines the name in two module-level `class` statements — version-conditional
alternatives such as `if sys.version_info >= (3, 8): class _Base … else: class
_Base …`, or a `try` / `except ImportError` fallback.

### .NET: generated files pollute the graph
`obj/` is in the default ignore list since 0.6.1 (#1585). `bin/` is NOT
ignored by default (some projects keep real scripts there) — add it to your
`.cgcignore` for .NET solutions.

## Databases

### MyBatis operations are parsed but READS/WRITES edges are missing
Re-index the repository with `cgc index . --force` after upgrading. XML mapper
namespaces now resolve to unique Java declarations in the indexed repository,
and the writer matches each method by its source path rather than relying on
`class_context`. Related ORM table writes use the schema's `fqn` primary key.
Unknown or ambiguous namespaces are skipped with a warning; index an individual
module if several modules declare the same fully qualified mapper name.

### "Could not set lock on file" when running CLI commands
Another CGC process (a Gateway, an MCP server, a watcher) already has the
embedded database open — KùzuDB/LadybugDB are single-process. `cgc list` and
`cgc stats` can automatically read through a matching local gateway on macOS
and Linux; see [gateway read discovery](INTEGRATION_GUIDE.md#local-cli-reads-while-the-gateway-owns-an-embedded-database)
for supported startup modes and matching context/key configuration. Other
commands still require the running process's interface, or stopping it first
(#1683). This is not a
configuration problem; `cgc doctor` won't help.

### LadybugDB: "Buffer manager exception: unable to allocate memory" (or a crash)
The native pool or total process memory may be insufficient for the workload.
CGC currently constrains Ladybug to `>=0.19,<0.20` and defaults
`CGC_EMBEDDED_BUFFER_POOL_MB` to `4096` MiB. Set `0` only to delegate
to the library default. The pool is not a total RSS cap; recursive queries can
allocate more memory. Record the actual engine, pool, graph shape, and query.
See [memory and ownership notes](docs/reference/mcp-operating-notes.md#memory-response-limits-and-ownership).

### Which backend am I actually using?
`cgc config show` prints the resolved backend and its source. FalkorDB is
the default where its native library loads; environments where it cannot
load fall back to KùzuDB — the startup line names the backend in use.

### The visualizer shows nodes but no edges
Fixed in 0.6.9 (#1689) for FalkorDB. If you see this on another backend,
file an issue with the backend name — edge classification is
backend-specific.

## Named contexts

### `cgc context list` shows "Repos Linked: 0" but queries work
Fixed in 0.6.10 (#1317): repo registration used to be skipped when the graph
was already populated, permanently desyncing `config.yaml`. On current
versions, simply run `cgc index . --context <name>` once — even if it
skips, the repo is registered.

## MCP / tools

### `ENABLE_VECTOR_RESOLVE=true` but nothing uses embeddings
Since 0.6.3 (#1597) this states its reason loudly: config-set warns at the
moment you enable it, and the index summary prints an always-visible
"embeddings were NOT generated: …" line when no embedding backend is
installed. `pip install fastembed` (or `sentence-transformers`) and re-index.

### Embedding generation is slow or runs out of memory
Tune the local embedding settings (see `.env.example`):

| Setting | Values | Default |
|---|---|---|
| `CGC_EMBEDDING_BATCH_SIZE` | positive integer, max `8192` | `256` |
| `CGC_EMBEDDING_DEVICE` | `auto`, `cpu`, `cuda`, `cuda:N` | `auto` |
| `CGC_EMBEDDING_PRECISION` | `float32`, `float16` | `float32` |

- `auto` preserves the backend's own device choice, so existing CPU-only
  installs behave exactly as before.
- `CGC_EMBEDDING_DEVICE=cuda` fails with a clear error when CUDA is not
  available instead of silently falling back. Use `auto` or `cpu` to opt out.
- `float16` is only applied to sentence-transformers on CUDA. On CPU the value
  is ignored with a warning and `float32` is kept. fastembed ignores this
  setting and uses its packed model precision.
- If a CUDA out-of-memory error occurs during indexing, the pipeline halves the
  batch size, clears the CUDA cache, and retries that batch.

Optional GPU installs (not part of the base dependencies):

```bash
# fastembed's ONNX CUDA execution provider (fastembed>=0.4 for device selection)
pip install fastembed-gpu

# or sentence-transformers with a CUDA-enabled PyTorch build
pip install sentence-transformers
# install torch from https://pytorch.org for your CUDA version
```

Verify device selection with `torch.cuda.is_available()` for
sentence-transformers, or
`onnxruntime.get_available_providers()` (expect `CUDAExecutionProvider`) for
fastembed.

### `find_functions_by_argument` returns nothing for a type name
Fixed in 0.6.9 (#1685): it now matches argument *types* (`OrderFilter`) as
well as parameter names. Re-index once so `arg_types` is populated on the
embedded backends.

## Development / testing

### The parser tests pass locally but disagree with CI
Check `tree-sitter-language-pack` against the pyproject pin — a stale venv
silently tests a different grammar and can invert parser results (#1625).
The suite fails loudly on the mismatch since 0.6.1
(`tests/unit/test_environment_pins.py`); recreate the venv with
`pip install -e .[dev]`.

### The setup wizard broke my VS Code settings.json
Fixed in 0.6.9 (#1677): JSONC (comments, trailing commas) is now parsed,
the previous file is backed up as `settings.json.cgc-backup` before any
rewrite, and an unparseable file is left untouched.

### Gemini CLI reports `Unrecognized key(s) in object: 'tools', 'disabled', 'alwaysAllow'`
Up to 0.6.16, `cgc mcp setup` added those keys to every client's entry. Gemini
CLI refuses to start on them, and Antigravity then loads no MCP servers.
Upgrade CGC and run `cgc mcp setup` again: it rewrites the entry with accepted
keys only. To fix it by hand, delete the three keys from the
`CodeGraphContext` entry.

### `cgc mcp setup` succeeded but the client does not list CodeGraphContext
Up to 0.6.16 the wizard wrote files that some clients never read, for example
`~/.openai/mcp_settings.json` for Codex and `settings.json` for Cursor and
VS Code. Upgrade and run it again; the current destinations are listed in
`docs/docs/getting-started/mcp-setup.md`. You can then delete the old
`CodeGraphContext` entries, which may contain database credentials.

## CI integration

### Failing the build on complexity
```
cgc index .
cgc analyze complexity --threshold 10 --format json --fail-on-violations
```
Exit code 1 when any function exceeds the threshold; stdout carries only the
JSON document. Full recipe: `docs/CI_INTEGRATION.md`.

## Still stuck?

Ladybug 0.19 can reuse a narrow integer binding for a later list-of-struct
parameter. CGC prepares multi-row numeric bindings afresh so source line numbers
and graph identities retain their original values. If an older index contains
wrapped or negative line numbers, rebuild it with `cgc index --force` after
upgrading; repairing containment edges alone cannot recover corrupted identities.

Open an issue with: your `cgc --version`, the backend line from startup, the
exact command, and the full output. The Discord invite in the README is the
fastest route for questions that aren't bugs.

### Failed background indexing jobs

`check_job_status` and `list_jobs` include additive `error_type` and `traceback`
fields for indexing exceptions. The existing `errors[0]` message is preserved.
Tracebacks are capped at 32,768 characters; oversized values start with a
truncation marker and retain the final frames. Jobs presumed stalled have no
exception traceback. These diagnostics are held in memory and disappear after
job cleanup or a server restart. Review tracebacks before sharing them: exception
messages and source lines may contain repository information.

### Parser initialization failures

Failure to initialize a supported source parser is an indexing error, rather
than an unsupported file. A failure during the import pre-scan fails the job
with the original grammar or cache error included. A per-file initialization
failure contributes to failed_files and the job's error list. Dependency
loading no longer downloads Python's grammar when another language is requested.
Check the grammar cache ownership and network access before reinstalling packages.

### Gateway health stalls during indexing

Indexing runs discovery, parser initialization, import pre-scans, graph writes
and resolution in workers so the serving event loop can answer `/health` and
job-status requests. SCIP's blocking CLI and augmentation phases also run in a
worker. Writes remain sequential within each indexing job.

On a cold cache, language-pack 1.20's `get_language` can hold Python's interpreter
lock during network I/O. CGC uses `prefetch` before loading each requested
grammar; that download path releases the lock. A pre-scan initialization failure
fails the job before per-file parsing, with the original error included.

For offline deployment, populate the cache at build time using the same pinned
language-pack version and supported platform, for example:

```bash
python -c 'from tree_sitter_language_pack import prefetch; prefetch(["python", "typescript"])'
```

Choose the languages your deployment uses and make the resulting cache available
to the runtime user. A missing grammar can still wait for the downloader's
network timeout, but the serving loop remains available. Cancelling a worker
cannot interrupt an in-flight native/subprocess call or roll back graph writes;
SCIP stops subsequent phases when that call returns. Transactional cancellation
is tracked separately in #829.
