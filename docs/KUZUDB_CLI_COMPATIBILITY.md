# KuzuDB CLI Compatibility Matrix

This document tracks canonical CLI command compatibility against the embedded **KuzuDB** backend (`--db kuzudb`), distinguishing **real embedded-backend execution** from **mocked CLI routing** (`tests/integration/cli/test_cli_commands.py`).

Tracking issue: [#786](https://github.com/CodeGraphContext/CodeGraphContext/issues/786).

## Status Legend

- **Verified (Real KuzuDB)**: Exercised end-to-end against a real `KuzuDBManager` database via CLI (`CliRunner` or subprocess).
- **Mocked Routing Only**: Argument parsing and command dispatch are covered in `tests/integration/cli/test_cli_commands.py` with stubbed services (`cli_test_stubs`), pending real KuzuDB execution in follow-up PRs.
- **Out of Scope**: Backend-specific administration commands for other databases or empty command groups.

## Command Family Matrix

| Family | Commands | Status | Test Coverage & Notes |
| :--- | :--- | :--- | :--- |
| `analyze` (call graph) | `calls`, `callers`, `chain` | **Verified (Real KuzuDB)** | `tests/integration/cli/test_cli_kuzudb_call_graph.py` — tests `--file`, `--from-file`, `--to-file` scope, relative/absolute paths, exit codes (`0` on match/empty, `1` on invalid `--db`). Fixed relative/absolute path normalization in `CodeFinder.find_function_call_chain`. |
| `analyze` (other) | `deps`, `tree`, `complexity`, `dead-code`, `overrides`, `variable`, `kotlin-call-audit` | **Verified (Real KuzuDB)** | `tests/integration/cli/test_cli_kuzudb_analyze.py` — tests `--file`, `--no-external`, `--exclude`, `--repo-path`, `--format json`, `--fail-on-violations` / `--fail-on-ambiguity` exit codes (`0`/`1`/`2`), and relative/absolute path normalization in `find_class_hierarchy`, `find_variable_usage_scope`, `get_cyclomatic_complexity`, and `find_most_complex_functions_in_file`. |
| `find` | `name`, `pattern`, `type`, `variable`, `content`, `decorator`, `argument` | **Verified (Real KuzuDB)** | `tests/integration/cli/test_cli_kuzudb_find.py` (plus `tests/e2e/test_user_journeys.py` for `find name`) — tests `--type`, `--no-fuzzy`, `--case-sensitive`, `--limit`, `--file` relative/absolute scoping, content fallback, empty results (`0`), invalid `--type` (`1`), and relative/absolute `--file` normalization in `CodeFinder.find_functions_by_decorator` and `CodeFinder.find_functions_by_argument`. |
| `root` (E2E lifecycle) | `index`, `list`, `delete` | **Verified (Real KuzuDB)** | `tests/e2e/test_user_journeys.py` — subprocess end-to-end indexing, listing, and deletion. |
| `root` (query & lifecycle CLI) | `query`, `cypher`, `stats`, `clean`, `diagram`, `report`, `list`, `ls`, `export`, `load` | **Verified (Real KuzuDB)** | `tests/integration/cli/test_cli_kuzudb_root.py` & `tests/integration/cli/test_cli_kuzudb_bundle.py` — tests read-only Cypher `query`/`cypher`, write/syntax guards (`1`), global & scoped `stats`, Mermaid/DOT `diagram`, scoped `report`, `ALLOW_DB_DELETION` `clean`, `list`/`ls`, and `export`/`load` shortcuts. |
| `root` (DB-free CLI) | `doctor`, `version`, `help` | **Verified (CLI / No DB)** | `tests/integration/cli/test_cli_commands.py` — local diagnostics/CLI metadata; do not execute graph queries. |
| `root` (MCP-only CLI stubs) | `unwatch`, `watching` | **Unsupported on CLI (Exits `1`)** | `tests/integration/cli/test_cli_kuzudb_root.py` — documented `[MCP only]` commands; exit `1` with clear message directing users to MCP / foreground `cgc watch`. |
| `root` (other) | `update`, `visualize`, `add-package`, `watch`, `setup-scip`, `i`, `rm`, `v`, `w`, `m` | **Mocked Routing Only** | Covered in `test_all_canonical_cli_commands_run_with_kuzudb` (interactive browser/foreground watcher/parser-download or alias commands). |
| `config` | `show`, `set`, `reset`, `db` | **Verified (Config)** | `tests/integration/cli/test_cli_commands.py` — `cgc config db kuzudb` and validation of invalid backends. |
| `context` | `list`, `create`, `delete`, `mode`, `default` | **Verified (Config)** | `tests/integration/cli/test_cli_commands.py` & `tests/integration/test_context_repo_registration.py`. |
| `bundle` | `export`, `import`, `load`, `verify`, `inspect`, `diff`, `merge` | **Verified (Real KuzuDB)** | `tests/integration/cli/test_cli_kuzudb_bundle.py` — tests `--repo` scoped & signed/encrypted `export`, `verify`, `inspect --json`, `import` (duplicate/non-interactive `--clear` guards + `--clear --yes`), `load`, `diff --json`, and identical/conflicting `merge`. (`bundle migrate` is covered in `tests/unit/cli/test_bundle_migration.py`.) |
| `mcp`, `prompt`, `hook`, `registry`, `api`, `datasource` | All subcommands | **Mocked Routing Only (Non-Query / External)** | Covered in `test_all_canonical_cli_commands_run_with_kuzudb` (server/HTTP/git-hook/config/external-DB commands). |
| `neo4j` | `setup` (and root alias `n`) | **Out of Scope** | Neo4j-specific administration command; explicitly excluded from KuzuDB support claims. |
| `simulate` | *(empty Typer group)* | **Out of Scope** | No registered subcommands in `src/codegraphcontext/cli/main.py`. |
