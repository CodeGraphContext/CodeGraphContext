# src/codegraphcontext/tools/indexing/persistence/writer.py
"""All graph DB writes for indexing (single persistence entry point)."""

from __future__ import annotations

import json
import os
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from ....utils.debug_log import debug_log, info_logger, warning_logger
from ....utils.git_utils import get_repo_commit_hash
from ....utils.repo_path import repository_directory_prefix
from ..phase_timings import active_phase
from ..sanitize import sanitize_props as sanitize_props
from ..sanitize import sanitize_props_with_secrets
from ..sanitize import MAX_STR_LEN
from ..schema_contract import NODE_LABELS
from .file_batches import Recorder, write_recorded
from .utils import get_backend_type, execute_write_operation, execute_read_operation


def sort_import_rows_for_metadata(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Put the most descriptive import first when several rows share a module name."""

    def metadata_priority(row: Dict[str, Any]) -> Tuple[str, int, str, int]:
        name = str(row.get("name") or "")
        full_name = str(row.get("full_import_name") or "")
        stripped = full_name.strip()

        if stripped == "use super::*;":
            priority = 0
        elif stripped.startswith("pub use ") and not stripped.rstrip(";").endswith("::*"):
            priority = 1
        elif "{" in stripped and "}" in stripped:
            priority = 2
        elif stripped.startswith("pub use "):
            priority = 3
        else:
            priority = 4

        return (name, priority, full_name, int(row.get("line_number") or 0))

    return sorted(rows, key=metadata_priority)


#: Import records written with the specifier as the Module name. Routed on the
#: RECORD's language, so a Vue/Svelte script block's imports -- whose file lang is
#: "vue"/"svelte" -- are written like any JS/TS import.
JS_IMPORT_LANGS = frozenset({"javascript", "typescript", "tsx", "jsx"})

#: The one IMPORTS write, for every language: one edge per (line, imported name)
#: (``IMPORTS_MERGE_KEYS``). Every property set is the importer's own data
#: (``IMPORTS_PROPERTIES``). Module ``lang`` / ``full_import_name`` stay
#: first-writer-wins as before, and JS/TS rows leave them alone (``module_lang``
#: and ``full_import_name`` are null there), as the old JS/TS write did.
#:
#: Written as node-only then relationship-only batches (#1748):
#: ``IMPORTS_MODULE_QUERY`` then ``IMPORTS_EDGE_QUERY`` (via ``_run_node_then_rel``),
#: with the combined ``IMPORTS_MERGE_QUERY`` as the per-row fallback and
#: LadybugDB's path. The edge MERGE/SET and the Module MERGE/SET are each spelled
#: identically in the split query and the combined one
#: (tests/unit/tools/test_imports_contract.py pins that), so the two paths
#: cannot write different edges.
IMPORTS_MODULE_QUERY = """
    UNWIND $batch AS row
    MATCH (f:File {path: $file_path})
    MERGE (m:Module {name: row.name})
    SET m.lang = coalesce(m.lang, row.module_lang),
        m.full_import_name = coalesce(m.full_import_name, row.full_import_name)
"""
IMPORTS_EDGE_QUERY = """
    UNWIND $batch AS row
    MATCH (f:File {path: $file_path})
    MATCH (m:Module {name: row.name})
    MERGE (f)-[r:IMPORTS {line_number: row.line_number, imported_name: row.imported_name}]->(m)
    SET r.alias = row.alias,
        r.full_import_name = row.full_import_name,
        r.lang = row.lang
"""
IMPORTS_MERGE_QUERY = """
    UNWIND $batch AS row
    MATCH (f:File {path: $file_path})
    MERGE (m:Module {name: row.name})
    SET m.lang = coalesce(m.lang, row.module_lang),
        m.full_import_name = coalesce(m.full_import_name, row.full_import_name)
    MERGE (f)-[r:IMPORTS {line_number: row.line_number, imported_name: row.imported_name}]->(m)
    SET r.alias = row.alias,
        r.full_import_name = row.full_import_name,
        r.lang = row.lang
"""


def _indexable_module_name(value: Any) -> Optional[str]:
    """Avoid exceeding backend index limits without conflating long identities.

    The conservative limit is in UTF-8 bytes, not Unicode characters. Skipping
    an oversized identity is explicit; truncating two names to the same prefix
    would silently join unrelated modules.
    """
    if not value:
        return None
    name = str(value)
    size = len(name.encode('utf-8'))
    if size > MAX_STR_LEN:
        warning_logger(f'Skipping oversized module name ({size} UTF-8 bytes; limit {MAX_STR_LEN}).')
        return None
    return name


def build_module_inclusion_rows(inclusions: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for inclusion in inclusions:
        module = _indexable_module_name(inclusion.get('module'))
        if module is not None:
            rows.append(sanitize_props({'class_name': inclusion['class'], 'module_name': module}))
    return rows


def build_import_rows(imports: Iterable[Dict[str, Any]], file_lang: Optional[str]) -> List[Dict[str, Any]]:
    """The ``IMPORTS_MERGE_QUERY`` rows for a file's parsed import records (pure).

    JS/TS records (by their own ``lang``, else the file's): the Module is the
    specifier (``source``); ``imported_name`` the binding (``default``, ``*``,
    a name). Every other language keeps its established mapping: a Python
    from-import's Module is its ``source`` (the package), anything else the
    record's ``name`` (or ``source`` / ``full_import_name``). Rows are complete
    (every key present, alias never null) so embedded struct typing never
    depends on which keys a batch holds.
    """
    rows: List[Dict[str, Any]] = []
    reexports: List[Dict[str, Any]] = []
    for imp in imports or []:
        lang = imp.get("lang") or file_lang
        line = imp.get("line_number") or 0
        alias = imp.get("alias") or ""
        if lang in JS_IMPORT_LANGS:
            module_name = _indexable_module_name(imp.get("source"))
            if not module_name:
                continue
            target = reexports if imp.get("kind") in ("reexport", "dynamic", "type") else rows
            target.append({
                "name": module_name,
                "imported_name": imp.get("imported_name") or imp.get("name") or "*",
                "alias": alias,
                "line_number": line,
                "lang": lang,
                "module_lang": None,
                "full_import_name": None,
            })
            continue
        # Python from-imports keep `name` as the imported symbol (call
        # resolution) and stash the module in `source`.
        if lang == "python" and imp.get("source"):
            module_name = imp.get("source")
        else:
            module_name = imp.get("name") or imp.get("source") or imp.get("full_import_name")
        module_name = _indexable_module_name(module_name)
        if not module_name:
            continue
        full_import_name = imp.get("full_import_name") or imp.get("source") or module_name
        rows.append({
            "name": module_name,
            "imported_name": imp.get("imported_name") or imp.get("name") or module_name,
            "alias": alias,
            "line_number": line,
            "lang": lang,
            "module_lang": lang,
            "full_import_name": full_import_name,
        })
    if reexports:
        # One edge per (module, line, imported name). If a compact file imports
        # and re-exports the same name on one line, retain its local import alias.
        local_keys = {(r["name"], r["line_number"], r["imported_name"]) for r in rows}
        rows.extend(
            r for r in reexports
            if (r["name"], r["line_number"], r["imported_name"]) not in local_keys
        )
    return sort_import_rows_for_metadata([sanitize_props(row) for row in rows])


# Parameter, Module and ExternalClass used to be written as `UNWIND … MERGE (node) … MERGE (a)-[r]->(node)`. The
# embedded wrapper forces that shape (node MERGE plus a relationship, Kuzu #1605) onto a per-row loop, one query per
# row. These three writers instead run a node-only UNWIND with distinct node keys, then a relationship-only UNWIND,
# neither of which the guard touches. Each node phase keeps the old MATCH, so no node is created that the combined
# query would not have created.
def _module_node_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``IMPORTS_MODULE_QUERY`` rows, on the ``build_import_rows`` shape: one row per Module name holding, per field,
    the first non-null value in `rows` order -- what the sequential `SET m.x = coalesce(m.x, row.x)` of the combined
    query leaves on the node (``module_lang`` is the node's ``lang``; the edge's ``lang`` is the record's)."""
    nodes: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        n = nodes.setdefault(r["name"], {"name": r["name"], "module_lang": None, "full_import_name": None})
        for k in ("module_lang", "full_import_name"):
            if n[k] is None:
                n[k] = r.get(k)
    return list(nodes.values())


def _last_row_per_key(rows: List[Dict[str, Any]], key) -> List[Dict[str, Any]]:
    """Rows sharing a relationship MERGE key are one relationship. Row by row, its SET ends with the last row's
    values; one batched MERGE+SET keeps the first row's. Keep the last row per key."""
    last: Dict[Any, Dict[str, Any]] = {}
    for r in rows:
        last[key(r)] = r
    return list(last.values())


def _run_node_then_rel(session, node_query: str, node_rows, rel_query: str, rel_rows, combined_query: str,
                       combined_rows, *, split: bool = True, **params) -> None:
    """Node phase, then relationship phase. `node_rows` may be a callable reading them from the session. On any error
    the chunk is rerun through the old combined query, i.e. the wrapper's per-row path with its old skip / retry / drop
    semantics; every MERGE here is idempotent."""
    if isinstance(session, Recorder):
        # the callable asks which of the rows have their node: all, the same file wrote them just before
        rows = _last_row_per_key(rel_rows, lambda r: (r["arg_name"], r["line_number"])) if callable(node_rows) else node_rows
        session.run(node_query, batch=rows, **params)
        session.run(rel_query, batch=rel_rows, **params)
        return
    if not split:
        # Ladybug 0.19 can silently lose Parameter links on the split path.
        # Keep its established per-row query for a single file. What a Recorder takes is checked, see ladybug_batches.py.
        session.run(combined_query, batch=combined_rows, **params)
        return
    try:
        session.run(node_query, batch=node_rows(session) if callable(node_rows) else node_rows, **params)
        session.run(rel_query, batch=rel_rows, **params)
    except Exception:
        session.run(combined_query, batch=combined_rows, **params)


def _normalize_path(p) -> str:
    """Normalize a path to use forward slashes for cross-platform DB consistency.

    On Windows, Path.resolve() returns backslashes which breaks STARTS WITH
    queries in the graph DB. Always store and query with forward slashes.
    See: https://github.com/CodeGraphContext/CodeGraphContext/issues/1080
    """
    return Path(p).resolve().as_posix()


def _normalize_prefix(p) -> str:
    """Return a normalized path prefix ending with '/' for STARTS WITH queries."""
    return _normalize_path(p) + "/"


# These labels are deliberately global: one node per name, shared across files.
# They are keyed on `name` alone and must not take a per-file disambiguator.
_NAME_ONLY_MERGE_LABELS = {"Module", "DbTable", "ExternalClass"}

# Variable extractors emit one record per *mention* -- `$i = 0; $i < n; $i++`
# on one line yields three records for the same symbol. Splitting those with
# occurrence_index would mint duplicate nodes for a single variable, so records
# sharing a (name, line_number) key are coalesced (last write wins, matching
# the old SET-overwrite order) instead of disambiguated. Distinct same-name
# same-line *variables* would need two scopes on one line -- far rarer than
# repeated mentions, and merging them is exactly the pre-#1393 behaviour.
_COALESCE_SAME_KEY_LABELS = {"Variable"}

# Node types that mean "the enclosing declaration is a FUNCTION" across the
# tree-sitter grammars. The nested-function CONTAINS batch used to gate on the
# literal Python type 'function_definition', which only python.py emits — every
# other language that populated context_type (TS, and now JS) silently lost its
# nested-function containment edges (#1538).
_FUNCTION_CONTEXT_TYPES = {
    "function_definition",            # python, cpp, php
    "function_declaration",           # js/ts, go, kotlin, lua
    "function_expression",            # js/ts
    "arrow_function",                 # js/ts
    "generator_function",             # js/ts
    "generator_function_declaration", # js/ts
    "method_definition",              # js/ts
    "method_declaration",             # java, csharp, go
    "constructor_declaration",        # java
    "local_function_statement",       # csharp
    "func_literal",                   # go
    "function_item",                  # rust
    "method",                         # ruby
    "singleton_method",               # ruby
    "lambda_expression",              # cpp, java
}


# file_data key -> node label of the endpoints a SCIP CALLS edge can have.
_SCIP_CALL_LABELS = {
    "functions": "Function", "classes": "Class", "interfaces": "Interface", "traits": "Trait",
    "structs": "Struct", "enums": "Enum", "records": "Record", "unions": "Union",
    "mixins": "Mixin", "extensions": "Extension", "variables": "Variable",
}


def _coalesce_same_key_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Fold records sharing (name, line_number) into one, in write order."""
    merged: Dict[Tuple[str, Any], Dict[str, Any]] = {}
    order: List[Tuple[str, Any]] = []
    for item in items:
        key = (str(item.get("name", "")), item.get("line_number"))
        if key in merged:
            merged[key].update(item)
        else:
            merged[key] = dict(item)
            order.append(key)
    return [merged[k] for k in order]


def _assign_occurrence_indices(
    items: List[Dict[str, Any]],
) -> Tuple[List[int], List[Tuple[str, Any, int]]]:
    """Disambiguate symbols in one file that share a ``(name, line_number)`` key.

    ``(name, path, line_number)`` is not a unique identity for a symbol. Two
    distinct symbols sharing a name and a line silently merged onto a single
    node and the following ``SET n += row`` overwrote the first one's ``args``,
    ``class_context``, ``end_line`` and ``cyclomatic_complexity`` with the last
    one's. Two confirmed sources:

    * CSS -- every selector is emitted as a ``Function``, so a grouped rule such
      as ``tfoot th, tfoot td { }`` yields two ``tfoot`` records on one line.
    * Minified/bundled JS -- the file is a single line, so genuinely different
      functions all carry ``line_number: 1`` and collapse into one node whose
      ``class_context`` is whichever record happened to be written last.

    Returns ``(indices, collisions)`` where *indices* is a per-item ordinal
    parallel to *items* -- 0 for the first record of each key, and therefore 0
    for every symbol in the overwhelming majority of files that have no
    collision at all -- and *collisions* lists ``(name, line_number, count)``
    for the keys that genuinely repeated, so the caller can report them.

    The ordinal is stable for an unchanged file because parse order is
    deterministic, and edits cannot strand a stale node because
    ``update_file_in_graph`` deletes the file's elements before re-adding them.

    See https://github.com/CodeGraphContext/CodeGraphContext/issues/1393
    """
    seen: Dict[Tuple[str, Any], int] = {}
    indices: List[int] = []
    for item in items:
        key = (str(item.get("name", "")), item.get("line_number"))
        index = seen.get(key, 0)
        indices.append(index)
        seen[key] = index + 1
    collisions = [(name, line, count) for (name, line), count in seen.items() if count > 1]
    return indices, collisions


def _cypher_label(label: str, backend: str) -> str:
    """Format a node label for Cypher; Kùzu reserves some identifiers and needs backticks."""
    if backend in ("kuzudb", "ladybugdb") and label in ("Union", "Macro", "Property"):
        return f"`{label}`"
    return label


def _called_context_clause(called_label: str) -> str:
    """Match CALLS targets that store scope in context, class_context, or module_context.

    Resolution stores the resolved scope in `called_context`, but which node
    property carries that scope differs by parser: Python/JS use `context`,
    C++/PHP methods use `class_context`, and Rust functions carry ONLY
    `module_context` (#1510). Matching `context` alone filtered every
    correctly-resolved Rust module-scoped call out at write time.

    Variable is restricted to `context`: the Kùzu Variable table declares no
    class_context/module_context columns, and referencing a missing column
    binder-errors the whole batch on typed backends.
    """
    if called_label == "Function":
        return (
            'AND (row.called_context = "" OR row.called_context IS NULL '
            "OR called.context = row.called_context "
            "OR called.class_context = row.called_context "
            "OR called.module_context = row.called_context)"
        )
    if called_label == "Variable":
        return (
            'AND (row.called_context = "" OR row.called_context IS NULL '
            "OR called.context = row.called_context)"
        )
    return ""


def _is_binder_exception(e: Exception) -> bool:
    err_str = str(e).lower()
    return "binder" in err_str or "cannot find a valid label" in err_str



class GraphWriter:
    """Persists repository/file/symbol nodes and relationships via the Neo4j-like driver API."""

    def __init__(self, driver: Any, db_manager: Any = None):
        self._driver = driver
        self._db_manager = db_manager
        if db_manager is None:
            warning_logger(
                "[GraphWriter] db_manager not provided; "
                "backend detection will default to 'neo4j'"
            )

    @property
    def driver(self) -> Any:
        """The driver; for the threads of a full index one that lets only the last index to begin write."""
        from ..index_state import OWNERSHIP, OwnedDriver

        ownership = OWNERSHIP.get()
        return OwnedDriver(self._driver, ownership) if ownership and ownership.driver is self._driver else self._driver

    @driver.setter
    def driver(self, driver: Any) -> None:
        self._driver = driver

    def begin_run(self, path: Path, run: str, stop: Callable[[Exception], None]) -> None:
        """From here on, what this task and its threads write is that of the full index *run* of *path*. *stop* is told
        the error if another index takes over."""
        from ..index_state import OWNERSHIP, Ownership

        OWNERSHIP.set(Ownership(self._driver, path, run, stop))

    def _get_all_node_labels(self) -> list[str]:
        """Discover all node labels in the database, backend-aware.

        Neo4j / Nornic use ``CALL db.labels()``.
        KuzuDB / LadybugDB use ``MATCH (n) RETURN DISTINCT label(n)``
        (``SHOW TABLES`` is not supported in KuzuDB Python bindings ≤ 0.11).
        FalkorDB uses ``CALL db.labels()`` without YIELD.
        All backends fall back to :data:`schema_contract.NODE_LABELS`
        plus supplementary labels on failure.
        """
        # Prefer db_manager.get_backend_type(); fall back to driver, then neo4j
        backend = get_backend_type(self.driver, self._db_manager)

        if backend in ("kuzudb", "ladybugdb"):
            # NOTE: Full node scan required because SHOW TABLES is unavailable
            # in KuzuDB ≤ 0.11. Acceptable for delete_repository (low-frequency).
            try:
                backend = get_backend_type(self.driver, self._db_manager)
                def _work(session):
                    result = session.run(
                        "MATCH (n) RETURN DISTINCT label(n) AS lbl"
                    )
                    return sorted(
                        {record[0] for record in result if record[0] is not None}
                    )
                # `_work` used to fall off the end (returning None) when it
                # discovered no labels, and the caller iterates this result —
                # aborting delete_repository_from_graph with a TypeError
                # *after* it had already dropped every relationship, leaving a
                # half-deleted repository. Fall through to the canonical list.
                discovered = execute_read_operation(self.driver, backend, _work)
                if discovered:
                    return discovered
            except Exception as e:
                info_logger(
                    f"[DELETE] label discovery failed for {backend} "
                    f"({e}), using fallback list"
                )

        elif backend in ("neo4j", "nornic"):
            try:
                backend = get_backend_type(self.driver, self._db_manager)
                def _work(session):
                    label_records = session.run(
                        "CALL db.labels() YIELD label RETURN label"
                    )
                    return sorted({record["label"] for record in label_records})
                return execute_read_operation(self.driver, backend, _work)
            except Exception as e:
                info_logger(
                    f"[DELETE] CALL db.labels() failed for {backend} "
                    f"({e}), using fallback list"
                )

        elif backend in ("falkordb", "falkordb-remote"):
            try:
                backend = get_backend_type(self.driver, self._db_manager)
                def _work(session):
                    label_records = session.run("CALL db.labels()")
                    return sorted({record["label"] for record in label_records})
                return execute_read_operation(self.driver, backend, _work)
            except Exception as e:
                info_logger(
                    f"[DELETE] CALL db.labels() failed for {backend} "
                    f"({e}), using fallback list"
                )

        # Fallback: canonical NODE_LABELS from schema_contract + supplementary
        # labels that may exist in the graph from dynamic indexing paths.
        return sorted(NODE_LABELS | {
            "ExternalClass", "ExternalFunction",
            "EnumValue", "Namespace", "TypeAlias", "Decorator",
            "Method", "Endpoint", "OrmMapping", "Query",
            "SpringDataRepository", "Mixin", "Extension", "Object",
        })

    def forget_index_state(self, path, run: str = "", indexed_by: str = "", files: Iterable[str] = ()) -> None:
        """Empty `index_state` before the graph changes at *path*, a repository or a file.

        Repositories above it and inside it may be linked to the same nodes, then theirs is emptied too. *run* names the
        full index of *files* that begins: only the last one to begin can leave its state, see `IndexState.record`.
        *indexed_by* names the code and the settings if they write all nodes of the repository.
        """
        from ..index_state import OWNERSHIP

        stored_path, files = _normalize_path(path), list(files)
        if ownership := OWNERSHIP.get():
            ownership.files, ownership.indexed_by = files, indexed_by
        if run and Path(path).is_dir():
            self._take(stored_path, run, files)
        else:
            self._forget(stored_path, files, is_repository=bool(run))

    def _take(self, stored_path: str, run: str, files: Iterable[str] = (), spare: Optional[Sequence[str]] = None) -> None:
        """Gives the repository *stored_path* to *run*, after the full indexes under way that write nodes of it have
        stopped. *spare* tells that it is going to be deleted with all inside of it but for these."""
        from ..index_state import claim, running_around, stop_run

        others = set(self._sharing_repositories(stored_path, files, is_repository=True, all_inside=spare is not None))
        others.update(running_around(self._driver, stored_path))
        others -= {stored_path, *(spare or ())}
        for path in sorted(others):
            stop_run(self._driver, path)
        self._empty(others)
        claim(self._driver, stored_path, run)

    def finish_run(self, run: str) -> None:
        """The index *run* wrote what it could, but not a state that later ones can compare with."""

        def _work(session):
            session.run("MATCH (r:Repository) WHERE r.index_state = $run SET r.index_state = ''", run=run)

        execute_write_operation(self.driver, get_backend_type(self.driver, self._db_manager), _work)

    def interrupt_run(self, run: str) -> None:
        """The index *run* failed. Without this, other processes take it for one that runs while this one lives."""
        from ..index_state import FAILED

        def _work(session):
            session.run("MATCH (r:Repository) WHERE r.index_state = $run SET r.index_state = $failed", run=run, failed=FAILED)

        execute_write_operation(self.driver, get_backend_type(self.driver, self._db_manager), _work)

    def _sharing_repositories(
        self, stored_path: str, files: Iterable[str] = (), is_repository: bool = False, all_inside: bool = False
    ) -> Dict[str, Optional[str]]:
        """The repositories with nodes of *stored_path*, a file or a repository: itself, those above it and those inside
        of it, each with its `indexed_by`. One inside of another shares nothing with it if the index of the outer one
        does not cover it, a package in `node_modules` for example: that index leaves a `Directory` with its path.
        *files* are those that are going to be indexed. With *all_inside* those inside of it that share nothing as well."""
        changed = stored_path.rstrip("/") + "/"

        def _work(session):
            rows = list(session.run(
                "MATCH (r:Repository) WHERE $changed STARTS WITH (r.path + '/') OR r.path STARTS WITH $changed "
                "RETURN r.path AS path, r.indexed_by AS writer",
                changed=changed,
            ))
            inner = {row["path"].rstrip("/") for row in rows} | ({stored_path.rstrip("/")} if is_repository else set())
            directories = list(session.run(
                "MATCH (d:Directory) WHERE d.path IN $paths RETURN DISTINCT d.path AS path", paths=sorted(inner)
            )) if len(inner) > 1 else []
            return rows, inner - {row["path"] for row in directories}

        rows, apart = execute_read_operation(self.driver, get_backend_type(self.driver, self._db_manager), _work)
        covered = [str(file) for file in files] if apart else []
        apart = {path for path in apart if path + "/" == changed or not any(f.startswith(path + "/") for f in covered)}

        def is_shared(path: str) -> bool:
            if all_inside and path.startswith(changed):
                return True
            outer, lower = sorted((path.rstrip("/") + "/", changed), key=len)
            return not any(outer != p + "/" and p.startswith(outer) and lower.startswith(p + "/") for p in apart)

        return {row["path"]: row["writer"] for row in rows if is_shared(row["path"])}

    def _forget(self, stored_path: str, files: Iterable[str] = (), is_repository: bool = True) -> None:
        self._empty(self._sharing_repositories(stored_path, files, is_repository))

    def _empty(self, paths: Iterable[str]) -> None:
        paths = sorted(paths)

        def _work(session):
            session.run("MATCH (r:Repository) WHERE r.path IN $paths SET r.index_state = ''", paths=paths)

        if paths:
            execute_write_operation(self.driver, get_backend_type(self.driver, self._db_manager), _work)

    def has_files_of(self, repo_path: Path, files: Iterable[str] = ()) -> bool:
        """Whether the graph has files of the repository, those of others inside of it aside that an index of *files*
        does not cover."""
        return bool(self.get_repo_file_paths(repo_path, files))

    def is_written_by(self, repo_path: Path, writer: str, files: Iterable[str] = ()) -> bool:
        """Whether the graph has no files of the repository, or only those that *writer* wrote as a part of others."""
        if not self.has_files_of(repo_path, files):
            return True
        writers = self._sharing_repositories(_normalize_path(repo_path), files, is_repository=True).values()
        return bool(writers) and all(other == writer for other in writers)

    def repositories_inside(self, repo_path: Path) -> List[str]:
        """The paths of the other repositories in the directory of this one."""

        def _work(session):
            query = "MATCH (r:Repository) WHERE r.path STARTS WITH $prefix RETURN r.path AS path ORDER BY path"
            return [row["path"] for row in session.run(query, prefix=_normalize_prefix(repo_path))]

        return execute_read_operation(self.driver, get_backend_type(self.driver, self._db_manager), _work)

    def refresh_commit_hash(self, repo_path: Path) -> None:
        commit_hash = get_repo_commit_hash(repo_path.resolve())
        if not commit_hash:
            return

        def _work(session):
            session.run(
                "MATCH (r:Repository {path: $path}) SET r.commit_hash = $commit_hash",
                path=_normalize_path(repo_path), commit_hash=commit_hash,
            )

        execute_write_operation(self.driver, get_backend_type(self.driver, self._db_manager), _work)

    def add_repository_to_graph(
        self, repo_path: Path, is_dependency: bool = False, *, preserve_existing: bool = False
    ) -> None:
        from ..index_state import OWNERSHIP, claim

        ownership = None if preserve_existing else OWNERSHIP.get()
        is_whole = bool(ownership) and ownership.root == _normalize_path(repo_path)
        repo_name = repo_path.name
        # Use _normalize_path so the stored path always uses forward slashes,
        # making STARTS WITH queries work on Windows too.
        repo_path_str = _normalize_path(repo_path)

        commit_hash = get_repo_commit_hash(repo_path.resolve())
        indexed_at = datetime.now(timezone.utc).isoformat()

        backend = get_backend_type(self.driver, self._db_manager)
        # Keep the test for existing metadata inside the write query: MCP can
        # start background indexing concurrently with watch attachment. A
        # separate existence read could race with that index's repository write.
        assignments = ", ".join(
            f"r.{key} = coalesce(r.{key}, ${key})" if preserve_existing else f"r.{key} = ${key}"
            for key in ("name", "is_dependency", "indexed_at")
        )
        def _work(session):
            session.run(
                f"MERGE (r:Repository {{path: $path}}) SET {assignments}",
                path=repo_path_str,
                name=repo_name,
                is_dependency=is_dependency,
                indexed_at=indexed_at,
            )
            if commit_hash:
                value = "coalesce(r.commit_hash, $commit_hash)" if preserve_existing else "$commit_hash"
                session.run(
                    f"MATCH (r:Repository {{path: $path}}) SET r.commit_hash = {value}",
                    path=repo_path_str,
                    commit_hash=commit_hash,
                )
            if not preserve_existing:
                if not is_whole:
                    session.run("MATCH (r:Repository {path: $path}) SET r.index_state = ''", path=repo_path_str)
                elif ownership.indexed_by:
                    session.run(
                        "MATCH (r:Repository {path: $path}) SET r.indexed_by = $writer",
                        path=repo_path_str, writer=ownership.indexed_by,
                    )

        execute_write_operation(self.driver, backend, _work)
        if is_whole:
            ownership.is_whole = True
            claim(self._driver, repo_path_str, ownership.run)  # another index may have made the node since this one began
            ownership.found_files = self.has_files_of(repo_path, ownership.files)
            ownership.watch()

    def add_files_to_graph(
        self, files: List[Dict[str, Any]], repo_name: str, imports_map: dict, repo_path_str: str
    ) -> None:
        """As `add_file_to_graph` for each of *files*, with one run of each query for all of them."""
        recorders = []
        for file_data in files:
            recorders.append(Recorder())
            self.add_file_to_graph(file_data, repo_name, imports_map, repo_path_str, recorder=recorders[-1])

        def phase(query):
            imports = query in (IMPORTS_MODULE_QUERY, IMPORTS_EDGE_QUERY, IMPORTS_MERGE_QUERY)
            return active_phase("write_imports") if imports else nullcontext()

        execute_write_operation(
            self.driver,
            get_backend_type(self.driver, self._db_manager),
            lambda session: write_recorded(session, recorders, {IMPORTS_MODULE_QUERY: _module_node_rows}, phase),
        )

    def add_file_to_graph(
        self,
        file_data: Dict[str, Any],
        repo_name: str,
        imports_map: dict,
        repo_path_str: Optional[str] = None,
        recorder: Optional[Recorder] = None,
    ) -> None:
        # Normalize: always store with forward slashes
        file_path_str = _normalize_path(file_data["path"])
        file_name = Path(file_path_str).name
        is_dependency = file_data.get("is_dependency", False)
        lang = file_data.get("lang")

        backend = get_backend_type(self.driver, self._db_manager)
        secret_findings: List[Tuple[str, str, str, Optional[str]]] = []
        from ....cli.config_manager import get_config_value as _gcv
        _should_redact = (_gcv("REDACT_SECRETS") or "false").lower() == "true"
        def _work(session):
            if repo_path_str:
                resolved_repo_str = _normalize_path(repo_path_str)
            else:
                repo_result = session.run(
                    "MATCH (r:Repository {path: $repo_path}) RETURN r.path as path",
                    repo_path=_normalize_path(file_data["repo_path"]),
                ).single()
                resolved_repo_str = (
                    repo_result["path"] if repo_result else _normalize_path(file_data["repo_path"])
                )
                if not repo_result:
                    warning_logger(
                        f"Repository node not found for {file_data['repo_path']} during indexing of {file_name}."
                    )

            try:
                relative_path = Path(file_path_str).relative_to(Path(resolved_repo_str)).as_posix()
            except ValueError:
                relative_path = file_name

            session.run(
                """
                MERGE (f:File {path: $path})
                SET f.name = $name, f.relative_path = $relative_path, f.is_dependency = $is_dependency,
                    f.language = $language, f.package_name = $package_name
            """,
                path=file_path_str,
                name=file_name,
                relative_path=relative_path,
                is_dependency=is_dependency,
                # Bundle export reads f.language to build metadata["languages"].
                # Nothing set it before, so every bundle advertised no languages.
                language=lang,
                package_name=file_data.get("package_name"),
            )

            file_path_obj = Path(file_path_str)
            repo_path_obj = Path(resolved_repo_str)
            try:
                relative_path_to_file = file_path_obj.relative_to(repo_path_obj)
            except ValueError:
                # _normalize_path calls .resolve(), which follows symlinks, so a
                # symlink inside the repo pointing outside it lands here. This
                # call used to be bare — unlike the guarded one 17 lines above
                # and its sibling in add_minimal_file_node — and the ValueError
                # unwound all the way out of the indexing run, so every file
                # after this one was silently never indexed.
                warning_logger(
                    f"{file_path_str} resolves outside the repository "
                    f"{resolved_repo_str} (symlink?); indexing it without a "
                    "directory hierarchy."
                )
                relative_path_to_file = Path(file_path_obj.name)
            parent_path = resolved_repo_str
            parent_label = "Repository"
            for part in relative_path_to_file.parts[:-1]:
                # Normalize directory paths too
                current_path_str = _normalize_path(Path(parent_path) / part)
                session.run(
                    f"""
                    MATCH (p:`{parent_label}` {{path: $parent_path}})
                    MERGE (d:Directory {{path: $current_path}})
                    SET d.name = $part
                    MERGE (p)-[:CONTAINS]->(d)
                """,
                    parent_path=parent_path,
                    current_path=current_path_str,
                    part=part,
                )
                parent_path = current_path_str
                parent_label = "Directory"
            session.run(
                f"""
                MATCH (p:`{parent_label}` {{path: $parent_path}})
                MATCH (f:File {{path: $path}})
                MERGE (p)-[:CONTAINS]->(f)
            """,
                parent_path=parent_path,
                path=file_path_str,
            )

            item_mappings = [
                (file_data.get("functions", []), "Function"),
                (file_data.get("classes", []), "Class"),
                (file_data.get("traits", []), "Trait"),
                (file_data.get("variables", []), "Variable"),
                (file_data.get("interfaces", []), "Interface"),
                (file_data.get("macros", []), "Macro"),
                (file_data.get("structs", []), "Struct"),
                (file_data.get("enums", []), "Enum"),
                (file_data.get("unions", []), "Union"),
                (file_data.get("records", []), "Record"),
                (file_data.get("properties", []), "Property"),
                (file_data.get("mixins", []), "Mixin"),
                (file_data.get("extensions", []), "Extension"),
                (file_data.get("modules", []), "Module"),
                (file_data.get("objects", []), "Object"),
                (file_data.get("enum_members", []), "EnumMember"),
            ]

            params_batch: List[Dict[str, Any]] = []
            class_fn_batch: List[Dict[str, Any]] = []
            enum_member_batch: List[Dict[str, Any]] = []
            nested_fn_batch: List[Dict[str, Any]] = []

            for item_list, label in item_mappings:
                if not item_list:
                    continue

                # Symbols sharing (name, line_number) in one file used to merge
                # onto a single node and clobber each other's properties (#1393).
                # Give each one a per-file ordinal so they stay distinct. Labels
                # merged on name alone are global and keep their old identity.
                keyed_by_position = label not in _NAME_ONLY_MERGE_LABELS
                if label in _COALESCE_SAME_KEY_LABELS:
                    item_list = _coalesce_same_key_items(item_list)
                occurrence_indices, key_collisions = _assign_occurrence_indices(item_list)
                if keyed_by_position and key_collisions:
                    shown = ", ".join(
                        f"{name!r}@line {line} x{count}" for name, line, count in key_collisions[:5]
                    )
                    remainder = len(key_collisions) - 5
                    if remainder > 0:
                        shown += f", (+{remainder} more)"
                    warning_logger(
                        f"{file_path_str}: {len(key_collisions)} {label} merge-key "
                        f"collision(s) on (name, line_number); disambiguating with "
                        f"occurrence_index: {shown}"
                    )

                batch: List[Dict[str, Any]] = []
                for occurrence_index, item in zip(occurrence_indices, item_list):
                    row = dict(item)
                    row["path"] = file_path_str
                    if keyed_by_position:
                        row["occurrence_index"] = occurrence_index
                    # Inherit the file's is_dependency unless the extractor set its
                    # own. Only ~half the language extractors emit this per item, and
                    # find_dead_code filters on `func.is_dependency = false` -- in
                    # Cypher `null = false` is null, not false, so every function from
                    # an extractor that omitted it was silently dropped and the tool
                    # returned an empty list. Module has no such column in the schema.
                    if label != "Module":
                        row.setdefault("is_dependency", is_dependency)
                    if label == "Function" and "cyclomatic_complexity" not in row:
                        row["cyclomatic_complexity"] = 1
                    sanitized, findings = sanitize_props_with_secrets(row, redact=_should_redact)
                    batch.append(sanitized)
                    for prop_key, pattern in findings:
                        item_name = item.get("name", "<unknown>")
                        secret_findings.append((label, item_name, prop_key, pattern))
                    if label == "EnumMember":
                        enum_member_batch.append(
                            {
                                "class_name": item.get("enum_name"),
                                "class_line": item.get("enum_line_number", -1),
                                "member_name": item["name"],
                            }
                        )
                    if label == "Function":
                        for arg_name in item.get("args", []):
                            params_batch.append(
                                {
                                    "func_name": item["name"],
                                    "line_number": item["line_number"],
                                    "occurrence_index": occurrence_index,
                                    "arg_name": arg_name,
                                }
                            )
                        if item.get("class_context"):
                            class_fn_batch.append(
                                {
                                    "class_name": item["class_context"],
                                    "class_line": item.get("class_context_line", -1)
                                    if item.get("class_context_line") is not None
                                    else -1,
                                    "func_name": item["name"],
                                    "func_line": item["line_number"],
                                    "func_occ": occurrence_index,
                                }
                            )
                        if item.get("context_type") in _FUNCTION_CONTEXT_TYPES:
                            outer_ctx = item.get("context")
                            is_seq = isinstance(outer_ctx, (tuple, list)) and outer_ctx
                            outer_name = outer_ctx[0] if is_seq else outer_ctx
                            # The parser already reports the enclosing function's
                            # line (_get_parent_context returns name, type, line)
                            # but it was discarded, so the MATCH below keyed on
                            # name alone. Any file with two same-named functions
                            # — i.e. the same method name on two classes, which
                            # is extremely common — got a false CONTAINS edge.
                            if is_seq and len(outer_ctx) > 2 and isinstance(outer_ctx[2], int):
                                outer_line = outer_ctx[2]
                            else:
                                # Parsers that flatten `context` to a bare name
                                # report the line separately.
                                raw_line = item.get("context_line", -1)
                                outer_line = raw_line if isinstance(raw_line, int) else -1
                            nested_fn_batch.append(
                                {
                                    "outer": outer_name,
                                    "outer_line": outer_line,
                                    "inner_name": item["name"],
                                    "inner_line": item["line_number"],
                                    "inner_occ": occurrence_index,
                                }
                            )

                if batch:
                    import json as _json

                    all_keys = set()
                    for b in batch:
                        all_keys.update(b.keys())

                    for k in all_keys:
                        counts: Dict[str, int] = {}
                        for b in batch:
                            v = b.get(k)
                            if v is not None:
                                tname = type(v).__name__
                                counts[tname] = counts.get(tname, 0) + 1

                        dominant = max(counts, key=counts.get) if counts else "str"

                        for b in batch:
                            v = b.get(k)
                            if dominant == "list":
                                # An empty list persists as [], not [""] (#1607).
                                # The sentinel was not guarding a backend that
                                # rejects empty lists: Kùzu accepts [] for a
                                # STRING[] column in every shape used here --
                                # inside UNWIND $rows, as a single-row parameter,
                                # and when every row in the batch is empty, so
                                # there is no sibling row to infer an element
                                # type from. `dominant` above is unaffected too:
                                # it only skips None, and [] is not None, so an
                                # always-empty key still resolves to "list".
                                if isinstance(v, list):
                                    b[k] = [str(x) for x in v]
                                elif isinstance(v, str) and v:
                                    try:
                                        p = _json.loads(v)
                                        b[k] = [str(x) for x in p] if isinstance(p, list) and p else []
                                    except Exception:
                                        b[k] = [v]
                                else:
                                    b[k] = []
                            elif dominant == "int":
                                if v is None or v == "":
                                    b[k] = 0
                                elif not isinstance(v, int):
                                    try:
                                        b[k] = int(v)
                                    except Exception:
                                        b[k] = 0
                            elif dominant == "bool":
                                b[k] = bool(v) if v is not None else False
                            else:
                                if v is None:
                                    b.pop(k, None)
                                elif isinstance(v, list):
                                    b[k] = _json.dumps(v)
                                elif not isinstance(v, str):
                                    b[k] = str(v)

                    key_order = sorted(all_keys)
                    batch[:] = [{k: b[k] for k in key_order if k in b} for b in batch]

                if not keyed_by_position:
                    merge_clause = f"MERGE (n:{label} {{name: row.name}})"
                    match_clause = f"MATCH (n:{label} {{name: row.name}})"
                else:
                    # occurrence_index is 0 unless two symbols in this file share
                    # a (name, line_number), so the identity of every node in a
                    # collision-free file is unchanged (#1393).
                    node_key = (
                        "name: row.name, path: $file_path, "
                        "line_number: row.line_number, "
                        "occurrence_index: row.occurrence_index"
                    )
                    merge_clause = f"MERGE (n:{label} {{{node_key}}})"
                    match_clause = f"MATCH (n:{label} {{{node_key}}})"

                session.run(
                    f"""
                    UNWIND $batch AS row
                    {merge_clause}
                    SET n += row
                """,
                    batch=batch,
                    file_path=file_path_str,
                )
                session.run(
                    f"""
                    UNWIND $batch AS row
                    MATCH (f:File {{path: $file_path}})
                    {match_clause}
                    MERGE (f)-[:CONTAINS]->(n)
                """,
                    batch=batch,
                    file_path=file_path_str,
                )

            if params_batch:
                seen_params: set = set()
                unique_params: List[Dict[str, Any]] = []
                for p in params_batch:
                    # occurrence_index belongs in the dedupe key too: without it
                    # two colliding functions that share an argument name would
                    # collapse to one row and only one of them would be linked.
                    key = (p["func_name"], p["line_number"], p["occurrence_index"], p["arg_name"])
                    if key not in seen_params:
                        seen_params.add(key)
                        unique_params.append(p)
                fn_match = "MATCH (fn:Function {name: row.func_name, path: $file_path, line_number: row.line_number, occurrence_index: row.occurrence_index})"
                _run_node_then_rel(
                    session,
                    """
                    UNWIND $batch AS row
                    MERGE (p:Parameter {name: row.arg_name, path: $file_path, function_line_number: row.line_number})
                    SET p.name = row.arg_name, p.path = $file_path, p.function_line_number = row.line_number
                """,
                    # one row per Parameter key whose Function exists, as the combined query's MATCH required
                    lambda s: s.run(f"UNWIND $batch AS row {fn_match} RETURN DISTINCT row.arg_name AS arg_name, "
                                    "row.line_number AS line_number", batch=unique_params, file_path=file_path_str).data(),
                    f"""
                    UNWIND $batch AS row
                    {fn_match}
                    MATCH (p:Parameter {{name: row.arg_name, path: $file_path, function_line_number: row.line_number}})
                    MERGE (fn)-[:HAS_PARAMETER]->(p)
                """,
                    unique_params,
                    """
                    UNWIND $batch AS row
                    MATCH (fn:Function {name: row.func_name, path: $file_path, line_number: row.line_number, occurrence_index: row.occurrence_index})
                    MERGE (p:Parameter {name: row.arg_name, path: $file_path, function_line_number: row.line_number})
                    SET p.name = row.arg_name, p.path = $file_path, p.function_line_number = row.line_number
                    MERGE (fn)-[:HAS_PARAMETER]->(p)
                """,
                    unique_params,
                    split=backend != "ladybugdb",
                    file_path=file_path_str,
                )

            if enum_member_batch:
                for label in ("Class", "Enum"):
                    try:
                        session.run(
                            f"""
                            UNWIND $batch AS row
                            MATCH (c:{label} {{name: row.class_name, path: $file_path}})
                            MATCH (m:EnumMember {{name: row.member_name, path: $file_path}})
                            WHERE row.class_line < 0 OR c.line_number = row.class_line
                            MERGE (c)-[:CONTAINS]->(m)
                            """,
                            batch=enum_member_batch,
                            file_path=file_path_str,
                        )
                    except Exception as e:
                        if _is_binder_exception(e):
                            continue
                        raise e

            if class_fn_batch:
                for label in ("Class", "Module", "Interface", "Struct", "Record", "Trait", "Object", "Mixin"):
                    try:
                        session.run(
                            f"""
                            UNWIND $batch AS row
                            MATCH (c:{label} {{name: row.class_name, path: $file_path}})
                            MATCH (fn:Function {{name: row.func_name, path: $file_path, line_number: row.func_line}})
                            WHERE coalesce(fn.occurrence_index, 0) = row.func_occ
                              AND (row.class_line < 0 OR c.line_number = row.class_line)
                            MERGE (c)-[:CONTAINS]->(fn)
                            """,
                            batch=class_fn_batch,
                            file_path=file_path_str,
                        )
                    except Exception as e:
                        if _is_binder_exception(e):
                            continue
                        raise e


            if nested_fn_batch:
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (outer:Function {name: row.outer, path: $file_path})
                    WHERE row.outer_line < 0 OR outer.line_number = row.outer_line
                    MATCH (inner:Function {name: row.inner_name, path: $file_path, line_number: row.inner_line})
                    WHERE coalesce(inner.occurrence_index, 0) = row.inner_occ
                    MERGE (outer)-[:CONTAINS]->(inner)
                """,
                    batch=nested_fn_batch,
                    file_path=file_path_str,
                )

            import_rows = build_import_rows(file_data.get("imports", []), lang)
            if import_rows:
                # Node-only then relationship-only batches (#1748); the combined
                # query is the per-row fallback and LadybugDB's path. Rows sharing
                # an edge key collapse to the last one, as the row-by-row combined
                # SET leaves it. Timed as its own index phase (a no-op outside a
                # full index run).
                with active_phase("write_imports"):
                    _run_node_then_rel(
                        session,
                        IMPORTS_MODULE_QUERY,
                        _module_node_rows(import_rows),
                        IMPORTS_EDGE_QUERY,
                        _last_row_per_key(import_rows, lambda r: (r["name"], r["line_number"], r["imported_name"])),
                        IMPORTS_MERGE_QUERY,
                        import_rows,
                        split=backend != "ladybugdb",
                        file_path=file_path_str,
                    )

            inclusion_rows = build_module_inclusion_rows(file_data.get("module_inclusions", []))
            if inclusion_rows:
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (c:Class {name: row.class_name, path: $file_path})
                    MERGE (m:Module {name: row.module_name})
                    MERGE (c)-[:INCLUDES]->(m)
                """,
                    batch=inclusion_rows,
                    file_path=file_path_str,
                )

        def _complete_work(session):
            _work(session)
            # these two warn about rows that they could not write, and raise nothing: the file would count as written
            if backend in ("kuzudb", "ladybugdb") and getattr(session, "lost_rows", 0):
                raise RuntimeError(f"{session.lost_rows} rows of {file_name} were not written")

        if recorder is not None:
            _work(recorder)
        else:
            execute_write_operation(self.driver, backend, _complete_work)

        if secret_findings:
            from ....cli.config_manager import get_config_value
            redact_on = (get_config_value("REDACT_SECRETS") or "false").lower() == "true"
            count = len(secret_findings)
            sample = secret_findings[:5]
            sample_desc = "; ".join(
                f"{lbl} '{nm}' prop={pk} ({pat})" for lbl, nm, pk, pat in sample
            )
            suffix = f" (showing {len(sample)} of {count})" if count > 5 else ""
            if redact_on:
                warning_logger(
                    f"[SECRETS] {count} potential secret(s) detected and REDACTED in {file_name}{suffix}: {sample_desc}"
                )
            else:
                warning_logger(
                    f"[SECRETS] {count} potential secret(s) detected in {file_name} "
                    f"(values stored verbatim — set REDACT_SECRETS=true to redact){suffix}: {sample_desc}"
                )

    def add_minimal_file_node(
        self, file_path: Path, repo_path: Path, is_dependency: bool = False
    ) -> None:
        # Normalize both paths for cross-platform consistency
        file_path_str = _normalize_path(file_path)
        file_name = file_path.name
        repo_name = repo_path.name
        repo_path_str = _normalize_path(repo_path)

        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            session.run(
                """
                MERGE (r:Repository {path: $repo_path})
                SET r.name = $repo_name
                """,
                repo_path=repo_path_str,
                repo_name=repo_name,
            )

            session.run(
                """
                MERGE (f:File {path: $file_path})
                SET f.name = $file_name,
                    f.is_dependency = $is_dependency
                """,
                file_path=file_path_str,
                file_name=file_name,
                is_dependency=is_dependency,
            )

            file_path_obj = Path(file_path_str)
            repo_path_obj = Path(repo_path_str)
            try:
                relative_path_to_file = file_path_obj.relative_to(repo_path_obj)
            except ValueError:
                relative_path_to_file = Path(file_path_obj.name)

            parent_path = repo_path_str
            parent_label = "Repository"

            for part in relative_path_to_file.parts[:-1]:
                # Normalize directory node paths too
                current_path_str = _normalize_path(Path(parent_path) / part)

                session.run(
                    f"""
                    MATCH (p:{parent_label} {{path: $parent_path}})
                    MERGE (d:Directory {{path: $current_path}})
                    SET d.name = $part
                    MERGE (p)-[:CONTAINS]->(d)
                """,
                    parent_path=parent_path,
                    current_path=current_path_str,
                    part=part,
                )

                parent_path = current_path_str
                parent_label = "Directory"

            session.run(
                f"""
                MATCH (p:{parent_label} {{path: $parent_path}})
                MATCH (f:File {{path: $file_path}})
                MERGE (p)-[:CONTAINS]->(f)
            """,
                parent_path=parent_path,
                file_path=file_path_str,
            )

        execute_write_operation(self.driver, backend, _work)
    def write_function_call_groups(
        self,
        fn_to_fn: List[Dict] = None,
        fn_to_class: List[Dict] = None,
        fn_to_interface: List[Dict] = None,
        fn_to_object: List[Dict] = None,
        file_to_fn: List[Dict] = None,
        file_to_class: List[Dict] = None,
        file_to_interface: List[Dict] = None,
        file_to_object: List[Dict] = None,
        fn_to_param: List[Dict] = None,
        fn_to_file: List[Dict] = None,
    ) -> None:
        batch_size = 1000

        backend = get_backend_type(self.driver, self._db_manager)
        calls_keyword = "CREATE" if backend in ("neo4j", "nornic") else "MERGE"
        # Neo4j-only fast/slow MATCH split (PR #1192 perf). Embedded backends keep the
        # unified name+path MATCH + line WHERE filter for parity with FalkorDB/Neo4j.
        use_fast_slow_split = backend in ("neo4j", "nornic")
        info_logger(
            f"[CALLS] backend={backend}, using {calls_keyword} for CALLS edges"
            + (", fast/slow MATCH split" if use_fast_slow_split else ", unified MATCH")
        )

        fn_to_fn = fn_to_fn or []
        fn_to_class = fn_to_class or []
        fn_to_interface = fn_to_interface or []
        fn_to_object = fn_to_object or []
        file_to_fn = file_to_fn or []
        file_to_class = file_to_class or []
        file_to_interface = file_to_interface or []
        file_to_object = file_to_object or []
        fn_to_param = fn_to_param or []
        fn_to_file = fn_to_file or []

        queries = [
            (fn_to_fn, "Function", "Function"),
            (fn_to_class, "Function", "Class"),
            (fn_to_interface, "Function", "Interface"),
            (fn_to_object, "Function", "Object"),
            (fn_to_param, "Function", "Parameter"),
            (fn_to_file, "Function", "File"),
            (file_to_fn, "File", "Function"),
            (file_to_class, "File", "Class"),
            (file_to_interface, "File", "Interface"),
            (file_to_object, "File", "Object"),
        ]
        # A Java field initializer calls from the field, not from a function.
        def from_field(row: Any) -> bool:
            return isinstance(row, dict) and row.get("caller_label") == "Variable"

        queries = [
            ([row for row in rows if not from_field(row)], caller_label, called_label)
            for rows, caller_label, called_label in queries
        ] + [
            ([row for row in rows if from_field(row)], "Variable", called_label)
            for rows, caller_label, called_label in queries if caller_label == "Function"
        ]

        def relationship_label_for_row(row: Dict[str, Any]) -> str:
            tier = row.get("resolution_tier")
            try:
                tier_int = int(tier)
            except (TypeError, ValueError):
                tier_int = -1
            return "HEURISTIC_CALLS" if tier_int >= 8 else "CALLS"

        with self.driver.session() as session:
            for batch_data, caller_label, called_label in queries:
                if not batch_data:
                    continue

                sanitized_batch = []
                for row in batch_data:
                    if not isinstance(row, dict) or not row.get("caller_file_path") or not row.get("called_name"):
                        continue

                    if row.get("called_line_number") is False or row.get("called_context") is False:
                        continue

                    row = dict(row)
                    if "confidence" not in row or row["confidence"] is None:
                        row["confidence"] = 0.0
                    if "resolution_tier" not in row or row["resolution_tier"] is None:
                        row["resolution_tier"] = -1
                    if "confidence_label" not in row or row["confidence_label"] is None:
                        row["confidence_label"] = "EXTRACTED"

                    val = row.get("called_line_number")
                    if "called_line_number" not in row or not isinstance(val, int):
                        try:
                            row["called_line_number"] = int(val or 0)
                        except (ValueError, TypeError):
                            row["called_line_number"] = 0

                    if "called_context" not in row or row["called_context"] is None:
                        row["called_context"] = ""
                    if "line_number" not in row or row["line_number"] is None:
                        row["line_number"] = 0
                    if not isinstance(row.get("resolution_method"), str):
                        row["resolution_method"] = ""  # KuzuDB takes a batch only if all of its rows have the same keys

                    import json as _json
                    raw_args = row.get("args") or []
                    if isinstance(raw_args, list):
                        row["args_key"] = _json.dumps(raw_args, sort_keys=False)
                    else:
                        row["args_key"] = str(raw_args)

                    sanitized_batch.append(row)

                if not sanitized_batch:
                    continue

                seen_calls: set = set()
                unique_calls: List[Dict[str, Any]] = []
                for row in sanitized_batch:
                    dedup_key = (
                        row.get("caller_name", ""),
                        row.get("caller_file_path", ""),
                        row.get("caller_line_number", 0),
                        row.get("called_name", ""),
                        row.get("called_file_path", ""),
                        row.get("called_line_number", 0),
                        row.get("called_context", ""),
                        row.get("line_number", 0),
                        row.get("full_call_name", ""),
                        row.get("args_key", ""),
                    )
                    if dedup_key not in seen_calls:
                        seen_calls.add(dedup_key)
                        unique_calls.append(row)
                sanitized_batch = unique_calls

                precise_batch = []
                heuristic_batch = []
                for row in sanitized_batch:
                    if relationship_label_for_row(row) == "HEURISTIC_CALLS":
                        heuristic_batch.append(row)
                    else:
                        precise_batch.append(row)

                # Define which labels have a 'context' property in the schema
                # The label-aware helper matches context, class_context or
                # module_context depending on what the label's parsers emit —
                # the inline context-only predicate silently dropped Rust
                # module-scoped calls whose functions carry only
                # module_context (#1510).
                called_context_clause = _called_context_clause(called_label)

                # ...and which have a 'line_number'. File and Directory do not:
                # the Kùzu File table is (path, name, relative_path, package_name,
                # is_dependency). Referencing called.line_number against them raises
                # a binder exception on strongly-typed backends, which the caller
                # swallows via _is_binder_exception -> continue, silently dropping
                # the ENTIRE Function->File batch. Neo4j is untyped here and
                # evaluates the predicate to null, so it kept those edges — which is
                # why dynamic-import edges existed on Neo4j and nowhere else.
                labels_without_line_number = {"File", "Directory"}
                # A Parameter carries its function's line as `function_line_number`
                # (it has no `line_number`): the line predicate made Kùzu/LadybugDB
                # refuse every Function->Parameter batch and Neo4j/FalkorDB match
                # nothing, so a call of a parameter (`fn()` inside `def apply(fn)`)
                # was never written on any backend.
                line_property = {"Parameter": "function_line_number"}.get(called_label, "line_number")
                predicates = []
                if called_label not in labels_without_line_number:
                    predicates.append(
                        f"(row.called_line_number <= 0 OR called.{line_property} = row.called_line_number)"
                    )
                if called_context_clause:
                    predicates.append(called_context_clause.removeprefix("AND ").strip())
                where_clause = ("WHERE " + "\n                              AND ".join(predicates)) if predicates else ""

                def _write_batch(batch_rows: List[Dict[str, Any]], relation_label: str) -> None:
                    if not batch_rows:
                        return
                    if caller_label == "File":
                        q = f"""
                            UNWIND $batch AS row
                            MATCH (caller:File {{path: row.caller_file_path}})
                            MATCH (called:{called_label} {{name: row.called_name, path: row.called_file_path}})
                            {where_clause}
                            MERGE (caller)-[call:{relation_label} {{line_number: row.line_number, full_call_name: row.full_call_name, args_key: row.args_key}}]->(called)
                            SET call.args = row.args
                            SET call.confidence = row.confidence
                            SET call.resolution_tier = row.resolution_tier
                            SET call.confidence_label = row.confidence_label
                            SET call.resolution_method = CASE WHEN row.resolution_method = '' THEN call.resolution_method ELSE row.resolution_method END
                        """
                    else:
                        q = f"""
                            UNWIND $batch AS row
                            MATCH (caller:{caller_label} {{name: row.caller_name, path: row.caller_file_path, line_number: row.caller_line_number}})
                            MATCH (called:{called_label} {{name: row.called_name, path: row.called_file_path}})
                            {where_clause}
                            MERGE (caller)-[call:{relation_label} {{line_number: row.line_number, full_call_name: row.full_call_name, args_key: row.args_key}}]->(called)
                            SET call.args = row.args
                            SET call.confidence = row.confidence
                            SET call.resolution_tier = row.resolution_tier
                            SET call.confidence_label = row.confidence_label
                            SET call.resolution_method = CASE WHEN row.resolution_method = '' THEN call.resolution_method ELSE row.resolution_method END
                        """

                    t0 = time.time()
                    for i in range(0, len(batch_rows), batch_size):
                        batch = batch_rows[i : i + batch_size]
                        try:
                            session.run(q, batch=batch)
                        except Exception as e:
                            if _is_binder_exception(e):
                                continue
                            raise e
                    info_logger(
                        f"[{relation_label}] {caller_label}-to-{called_label}: {len(batch_rows)} edges written in {time.time()-t0:.1f}s"
                    )

                _write_batch(precise_batch, "CALLS")
                _write_batch(heuristic_batch, "HEURISTIC_CALLS")

        info_logger("[CALLS] All relationships processed.")

    def _create_csharp_inheritance_and_interfaces(
        self, session: Any, file_data: Dict[str, Any], imports_map: dict
    ) -> None:
        if file_data.get("lang") != "c_sharp":
            return

        caller_file_path = _normalize_path(file_data["path"])

        for type_list_name, type_label in [
            ("classes", "Class"),
            ("structs", "Struct"),
            ("records", "Record"),
            ("interfaces", "Interface"),
        ]:
            for type_item in file_data.get(type_list_name, []):
                if not type_item.get("bases"):
                    continue

                for base_str in type_item["bases"]:
                    base_name = base_str.split("<")[0].strip()

                    is_interface = False

                    for iface in file_data.get("interfaces", []):
                        if iface["name"] == base_name:
                            is_interface = True
                            break

                    if base_name in imports_map:
                        possible_paths = imports_map[base_name]
                        if len(possible_paths) > 0:
                            pass

                    base_index = type_item["bases"].index(base_str)

                    if is_interface or (base_index > 0 and type_label == "Class"):
                        for clab in ("Class", "Struct", "Record", "Mixin", "Extension"):
                            try:
                                session.run(
                                    f"""
                                    MATCH (child:`{clab}` {{name: $child_name, path: $path}})
                                    MATCH (iface:Interface {{name: $interface_name}})
                                    MERGE (child)-[:IMPLEMENTS]->(iface)
                                """,
                                    child_name=type_item["name"],
                                    path=caller_file_path,
                                    interface_name=base_name,
                                )
                            except Exception as e:
                                if _is_binder_exception(e):
                                    continue
                                raise e
                    else:
                        child_labels = ("Class", "Record", "Interface", "Mixin", "Extension")
                        parent_labels = ("Class", "Record", "Interface", "Mixin", "Extension")
                        for clab in child_labels:
                            for plab in parent_labels:
                                try:
                                    session.run(
                                        f"""
                                        MATCH (child:`{clab}` {{name: $child_name, path: $path}})
                                        MATCH (parent:`{plab}` {{name: $parent_name}})
                                        MERGE (child)-[:INHERITS]->(parent)
                                    """,
                                        child_name=type_item["name"],
                                        path=caller_file_path,
                                        parent_name=base_name,
                                    )
                                except Exception as e:
                                    if _is_binder_exception(e):
                                        continue
                                    raise e


    def write_inheritance_links(
        self,
        inheritance_batch: List[Dict[str, Any]],
        csharp_files: List[Dict[str, Any]],
        imports_map: dict,
    ) -> None:
        info_logger(
            f"[INHERITS] Resolving inheritance links across {len(inheritance_batch)} files..."
        )
        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        labels = ("Class", "Trait", "Interface", "Struct", "Enum", "Union", "Record", "Mixin", "Extension", "Module", "Object", "Variable")

        def _work(session):
            # Dedupe identical rows first: parsers can emit the same
            # (child, parent) record more than once, and while Neo4j's MERGE
            # absorbs the repeat, the embedded backends' rewritten
            # node-MERGE+rel-MERGE shape has been observed writing a duplicate
            # INHERITS edge for it. Deduping is correct on every backend. Rows
            # that differ by either pinned line identify distinct definitions
            # (same-named classes of one file, each in its own scope).
            seen_rows: set = set()
            deduped_batch: List[Dict[str, Any]] = []
            for r in inheritance_batch:
                key = (r.get("child_name"), r.get("path"), r.get("parent_name"),
                       r.get("resolved_parent_file_path"), r.get("parent_line"), r.get("child_line"))
                if key in seen_rows:
                    continue
                seen_rows.add(key)
                deduped_batch.append(r)

            internal_batch = [r for r in deduped_batch if r.get("resolved_parent_file_path") != "__external__"]
            external_batch = [r for r in deduped_batch if r.get("resolved_parent_file_path") == "__external__"]

            def _label_is_populated(label: str) -> bool:
                # An empty node table can never match, so skip the pair entirely.
                # If the existence probe itself fails for any reason, fall back to
                # treating the label as populated -- we must never *skip* a pair
                # that could have produced a real edge.
                cypher_label = _cypher_label(label, backend)
                try:
                    result = session.run(f"MATCH (n:{cypher_label}) RETURN n LIMIT 1")
                    return result.single() is not None
                except Exception:
                    return True

            # Probed once (~12 queries) and reused by the *fallback* enumerations
            # further down. Deliberately NOT applied to a group's known labels: those
            # (child_label, parent_label) pairs are derived from the rows
            # themselves, so they are never empty -- probing them would be pure
            # overhead, and a stale or lazily-created label table would make the
            # probe silently drop real INHERITS edges.
            populated_labels = {label for label in labels if _label_is_populated(label)}

            def _chunks(rows):
                for i in range(0, len(rows), batch_size):
                    yield rows[i:i + batch_size]

            def _run_internal(rows, child_label, parent_label, pinned=False, child_pinned=False):
                child_cypher = _cypher_label(child_label, backend)
                parent_cypher = _cypher_label(parent_label, backend)
                # *pinned*: rows naming their parent's line too (`parent_line`: the one
                # definition the base names, resolution/inheritance.py) — a nested class
                # or a function-local variable of that name in the file is not the parent
                line_key = ", line_number: row.parent_line" if pinned else ""
                child_key = ", line_number: row.child_line" if child_pinned else ""
                query = f"""
                    UNWIND $batch AS row
                    MATCH (child:{child_cypher} {{name: row.child_name, path: row.path{child_key}}})
                    MATCH (parent:{parent_cypher} {{name: row.parent_name, path: row.resolved_parent_file_path{line_key}}})
                    MERGE (child)-[r:INHERITS]->(parent)
                    SET r.confidence_label = coalesce(row.confidence_label, 'EXTRACTED')
                """
                for chunk in _chunks(rows):
                    try:
                        session.run(query, batch=chunk)
                    except Exception as e:
                        # A label absent in this backend fails to bind for the whole
                        # (child,parent) group; skip it exactly like the old per-pair loop.
                        if _is_binder_exception(e):
                            return
                        raise e

            def _run_external(rows, child_label, child_pinned=False):
                child_key = ", line_number: row.child_line" if child_pinned else ""
                child_match = f"MATCH (child:{_cypher_label(child_label, backend)} {{name: row.child_name, path: row.path{child_key}}})"
                parents = f"""
                    UNWIND $batch AS row
                    {child_match}
                    WITH DISTINCT row.parent_name AS parent_name
                    MERGE (:ExternalClass {{name: parent_name}})
                """
                links = f"""
                    UNWIND $batch AS row
                    {child_match}
                    MATCH (parent:ExternalClass {{name: row.parent_name}})
                    MERGE (child)-[r:INHERITS]->(parent)
                    SET r.confidence_label = coalesce(row.confidence_label, 'INFERRED')
                """
                query = f"""
                    UNWIND $batch AS row
                    {child_match}
                    MERGE (parent:ExternalClass {{name: row.parent_name}})
                    MERGE (child)-[r:INHERITS]->(parent)
                    SET r.confidence_label = coalesce(row.confidence_label, 'INFERRED')
                """
                for chunk in _chunks(rows):
                    try:
                        # every referenced field present: a key missing from all rows would not bind in a batch
                        rows_n = [{k: r.get(k) for k in ("child_name", "path", "parent_name", "confidence_label", "child_line")} for r in chunk]
                        _run_node_then_rel(
                            session, parents, rows_n, links, rows_n, query, chunk,
                            split=backend != "ladybugdb",
                        )
                    except Exception as e:
                        if _is_binder_exception(e):
                            return
                        raise e

            # Group internal rows by the labels resolution pinned down, so only the
            # (child_label, parent_label) pairs that actually occur run — instead of a
            # 12x12 brute force that re-scans the full batch for every combination.
            #   both labels known   -> one exact query per (child, parent) pair
            #   parent known only   -> enumerate child labels over just those rows
            #   child known only    -> enumerate parent labels over just those rows
            #   neither             -> full 12x12 (rare: ambiguous (name,path) label collision)
            # Rows never gain a label they wouldn't have matched, and unknown/ambiguous
            # cases fall back to enumeration, so the produced edge set is unchanged. A
            # row's parent and child line pins hold in every group: both are part of
            # the group key, whatever the child label's state.
            groups: Dict[tuple, List[Dict[str, Any]]] = {}
            for row in internal_batch:
                key = (row.get("child_label") or None, row.get("parent_label") or None,
                       row.get("parent_line") is not None, row.get("child_line") is not None)
                groups.setdefault(key, []).append(row)

            populated = [label for label in labels if label in populated_labels]
            for (cl, pl, pinned, child_pinned), rows in groups.items():
                # a known label is used as is (never probed: the rows name it); an
                # unknown one is enumerated over the populated labels
                for child_lab in ([cl] if cl else populated):
                    for parent_lab in ([pl] if pl else populated):
                        _run_internal(rows, child_lab, parent_lab, pinned, child_pinned)

            # External parents (ExternalClass): group by known child label; fall back to
            # enumerating child labels for any label-less rows.
            ext_by_child: Dict[tuple, List[Dict[str, Any]]] = {}
            for row in external_batch:
                key = (row.get("child_label") or None, row.get("child_line") is not None)
                ext_by_child.setdefault(key, []).append(row)
            for (cl, child_pinned), rows in ext_by_child.items():
                for child_lab in ([cl] if cl else populated):
                    _run_external(rows, child_lab, child_pinned)

            for file_data in csharp_files:
                self._create_csharp_inheritance_and_interfaces(session, file_data, imports_map)

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[INHERITS] Complete: {len(inheritance_batch)} inheritance links processed.")

    def write_implements_links(self, implements_batch: List[Dict[str, Any]]) -> None:
        if not implements_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)

        # a label cannot be a parameter, and KuzuDB has a link only between the labels that its schema names
        by_labels: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        for row in implements_batch:
            labels = row.get("child_label", "Struct"), row.get("parent_label", "Interface")
            by_labels.setdefault(labels, []).append({**row, "confidence_label": row.get("confidence_label", "INFERRED")})

        def _work(session):
            for (child_label, parent_label), rows in by_labels.items():
                query = f"""
                    UNWIND $batch AS row
                    MATCH (child:{_cypher_label(child_label, backend)} {{name: row.child_name, path: row.path}})
                    MATCH (parent:{_cypher_label(parent_label, backend)}
                           {{name: row.parent_name, path: row.resolved_parent_file_path}})
                    MERGE (child)-[r:IMPLEMENTS]->(parent)
                    SET r.confidence_label = coalesce(row.confidence_label, 'INFERRED')
                """
                for start in range(0, len(rows), 500):
                    try:
                        session.run(query, batch=rows[start:start + 500])
                    except Exception as e:
                        if _is_binder_exception(e):
                            break
                        raise e

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[IMPLEMENTS] Complete: {len(implements_batch)} implementation links processed.")

    def write_partial_of_links(self, partial_of_batch: List[Dict[str, Any]]) -> None:
        if not partial_of_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)

        def _work(session):
            for row in partial_of_batch:
                child_label = _cypher_label(row.get("child_label", "Class"), backend)
                parent_label = _cypher_label(row.get("parent_label", "Class"), backend)
                try:
                    session.run(
                        f"""
                        MATCH (child:{child_label} {{name: $child_name, path: $path}})
                        MATCH (parent:{parent_label} {{name: $parent_name, path: $resolved_parent_file_path}})
                        MERGE (child)-[r:PARTIAL_OF]->(parent)
                        SET r.confidence_label = coalesce($confidence_label, 'INFERRED')
                        """,
                        child_name=row["child_name"],
                        path=row["path"],
                        parent_name=row["parent_name"],
                        resolved_parent_file_path=row["resolved_parent_file_path"],
                        confidence_label=row.get("confidence_label", "INFERRED"),
                    )
                except Exception as e:
                    if _is_binder_exception(e):
                        continue
                    raise e

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[PARTIAL_OF] Complete: {len(partial_of_batch)} partial class links processed.")

    def write_part_of_links(self, part_of_batch: List[Dict[str, Any]]) -> None:
        if not part_of_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)

        def _work(session):
            for row in part_of_batch:
                try:
                    session.run(
                        """
                        MATCH (child:File {path: $child_path})
                        MATCH (parent:File {path: $parent_path})
                        MERGE (child)-[r:PART_OF]->(parent)
                        """,
                        child_path=row["child_path"],
                        parent_path=row["parent_path"],
                    )
                except Exception as e:
                    if _is_binder_exception(e):
                        continue
                    raise e

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[PART_OF] Complete: {len(part_of_batch)} library part links processed.")

    def write_decorated_by_links(self, decorated_by_batch: List[Dict[str, Any]]) -> None:
        """Create DECORATED_BY edges from a decorated declaration to its decorator.

        DECORATED_BY is declared as a REL TABLE GROUP with two FROM..TO
        pairs -- `FROM Function TO Function, FROM Class TO Function`. Only
        the *decorated* endpoint varies; the decorator is always a Function.

        This previously hardcoded `:Function` on both endpoints, so every
        row built for a decorated class matched nothing and was dropped
        with no error and no log, on every language that records
        class-level decorators (#1601). build_decorated_by_links emits
        those rows correctly -- they simply never landed.

        Like write_binds_links, we try each declared source label per row
        and stop at the first that matches real endpoints: a row carries
        name+path+line but no label, so a same-named node under the other
        label could otherwise pick up a second, spurious edge.

        The `context` predicate is emitted only for the Function label.
        `Class` has no `context` column, and referencing it raises a Kùzu
        binder exception -- which `_is_binder_exception` swallows, so simply
        parameterising the label without this would still have dropped every
        class row, just one layer further down. Omitting the predicate is
        exact rather than approximate: build_decorated_by_links only sets
        `decorated_context` from a function's `class_context` and always
        leaves it "" for classes, so the predicate is a no-op there anyway.
        """
        if not decorated_by_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)
        decorated_labels = ("Function", "Class")

        def _work(session):
            for row in decorated_by_batch:
                for decorated_label in decorated_labels:
                    decorated_cypher = _cypher_label(decorated_label, backend)
                    context_predicate = (
                        'WHERE $decorated_context = "" '
                        "OR decorated.context = $decorated_context"
                        if decorated_label == "Function"
                        else ""
                    )
                    try:
                        result = session.run(
                            f"""
                            MATCH (decorated:{decorated_cypher} {{
                                name: $decorated_name,
                                path: $decorated_path,
                                line_number: $decorated_line
                            }})
                            {context_predicate}
                            MATCH (decorator:Function {{
                                name: $decorator_name,
                                path: $decorator_path
                            }})
                            MERGE (decorated)-[r:DECORATED_BY]->(decorator)
                            SET r.line_number = $line_number
                            RETURN r
                            """,
                            decorated_name=row["decorated_name"],
                            decorated_path=row["decorated_path"],
                            decorated_line=row["decorated_line"],
                            decorated_context=row.get("decorated_context", ""),
                            decorator_name=row["decorator_name"],
                            decorator_path=row["decorator_path"],
                            line_number=row.get("line_number", row["decorated_line"]),
                        )
                    except Exception as e:
                        if _is_binder_exception(e):
                            continue
                        raise e
                    else:
                        if result.single() is not None:
                            break

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[DECORATED_BY] Complete: {len(decorated_by_batch)} decorator links processed.")

    def write_previews_links(self, previews_batch: List[Dict[str, Any]]) -> None:
        """Create PREVIEWS edges: a @Preview-annotated Compose function ->
        the composable it calls, so "which composables have no preview" is
        a plain no-inbound-PREVIEWS-edge query.

        PREVIEWS is declared with a single FROM Function TO Function pair
        (use_group=False), unlike DECORATED_BY's two-pair group, so unlike
        write_decorated_by_links there is no second label pair to try --
        hardcoding :Function on both endpoints here is correct.
        """
        if not previews_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)

        def _work(session):
            for row in previews_batch:
                try:
                    session.run(
                        """
                        MATCH (preview:Function {
                            name: $preview_name,
                            path: $preview_path,
                            line_number: $preview_line
                        })
                        MATCH (composable:Function {
                            name: $composable_name,
                            path: $composable_path
                        })
                        MERGE (preview)-[r:PREVIEWS]->(composable)
                        SET r.line_number = $line_number
                        """,
                        preview_name=row["preview_name"],
                        preview_path=row["preview_path"],
                        preview_line=row["preview_line"],
                        composable_name=row["composable_name"],
                        composable_path=row["composable_path"],
                        line_number=row.get("line_number", row["preview_line"]),
                    )
                except Exception as e:
                    if _is_binder_exception(e):
                        continue
                    raise e

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[PREVIEWS] Complete: {len(previews_batch)} preview links processed.")

    def write_binds_links(self, binds_batch: List[Dict[str, Any]]) -> None:
        """Create BINDS edges: Hilt's @Binds/@Provides link an interface (or
        class) to the concrete class (or interface) that satisfies it.

        BINDS is declared as a REL TABLE GROUP with three explicit FROM..TO
        pairs (Interface->Class, Class->Class, Interface->Interface). Kùzu
        needs both endpoint labels known at query-plan time for a grouped
        relationship -- an unlabeled MATCH raises "Create rel r bound by
        multiple node labels is not supported." So, like
        write_inheritance_links, we try each declared pair per row; a MATCH
        against the wrong label simply matches nothing and that pair's
        MERGE is a no-op for the row. All three pairs are declared in the
        schema, so a binder error here is a real write failure and must
        propagate rather than silently dropping the binding.

        A row carries only name/path, not a label, and Kotlin does not
        qualify `name` by enclosing scope (kotlin.py:1394-1436) -- a
        top-level interface and an unrelated nested class can legitimately
        share name+path. Once a pair's MATCH actually finds both endpoints
        we stop trying the remaining pairs for that row; otherwise a
        same-named node under a different label would pick up a second,
        spurious BINDS edge.
        """
        if not binds_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)
        label_pairs = (("Interface", "Class"), ("Class", "Class"), ("Interface", "Interface"))

        def _work(session):
            for row in binds_batch:
                for source_label, target_label in label_pairs:
                    source_cypher = _cypher_label(source_label, backend)
                    target_cypher = _cypher_label(target_label, backend)
                    result = session.run(
                        f"""
                        MATCH (source:{source_cypher} {{name: $source_name, path: $source_path}})
                        MATCH (target:{target_cypher} {{name: $target_name, path: $target_path}})
                        MERGE (source)-[r:BINDS]->(target)
                        SET r.line_number = $line_number,
                            r.provider = $provider,
                            r.confidence_label = coalesce($confidence_label, 'EXTRACTED')
                        RETURN r
                        """,
                        source_name=row["source_name"],
                        source_path=row["source_path"],
                        target_name=row["target_name"],
                        target_path=row["target_path"],
                        line_number=row.get("line_number"),
                        provider=row.get("provider"),
                        confidence_label=row.get("confidence_label"),
                    )
                    if result.single() is not None:
                        # This pair matched real endpoints -- do not let a
                        # coincidentally same-named node under another
                        # label add a second edge for this row.
                        break

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[BINDS] Complete: {len(binds_batch)} Hilt binding links processed.")

    def write_metaclass_links(self, metaclass_batch: List[Dict[str, Any]]) -> None:
        if not metaclass_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)

        def _work(session):
            for row in metaclass_batch:
                # `parent_line`: the one class an import names (resolution/inheritance.py)
                # — a nested class of that name in the file is not the metaclass
                pinned = row.get("parent_line") is not None
                line_key = ", line_number: $parent_line" if pinned else ""
                child_pinned = row.get("child_line") is not None
                child_key = ", line_number: $child_line" if child_pinned else ""
                params = dict(
                    child_name=row["child_name"],
                    path=row["path"],
                    parent_name=row["parent_name"],
                    resolved_parent_file_path=row["resolved_parent_file_path"],
                    line_number=row.get("line_number", 0),
                    confidence_label=row.get("confidence_label", "EXTRACTED"),
                )
                if child_pinned:
                    params["child_line"] = row["child_line"]
                if pinned:
                    params["parent_line"] = row["parent_line"]
                try:
                    session.run(
                        f"""
                        MATCH (child:Class {{name: $child_name, path: $path{child_key}}})
                        MATCH (parent:Class {{name: $parent_name, path: $resolved_parent_file_path{line_key}}})
                        MERGE (child)-[r:METACLASS]->(parent)
                        SET r.line_number = $line_number
                        SET r.confidence_label = coalesce($confidence_label, 'EXTRACTED')
                        """,
                        **params,
                    )
                except Exception as e:
                    if _is_binder_exception(e):
                        continue
                    raise e

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[METACLASS] Complete: {len(metaclass_batch)} metaclass links processed.")

    def write_companion_of_links(self, companion_batch: List[Dict[str, Any]]) -> None:
        if not companion_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)

        def _work(session):
            for row in companion_batch:
                try:
                    session.run(
                        """
                        MATCH (companion:Object {
                            name: $companion_name,
                            path: $companion_path,
                            line_number: $companion_line
                        })
                        MATCH (owner:Class {
                            name: $owner_name,
                            path: $owner_path,
                            line_number: $owner_line
                        })
                        MERGE (companion)-[r:COMPANION_OF]->(owner)
                        """,
                        companion_name=row["companion_name"],
                        companion_path=row["companion_path"],
                        companion_line=row["companion_line"],
                        owner_name=row["owner_name"],
                        owner_path=row["owner_path"],
                        owner_line=row["owner_line"],
                    )
                except Exception as e:
                    if _is_binder_exception(e):
                        continue
                    raise e

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[COMPANION_OF] Complete: {len(companion_batch)} companion links processed.")

    def write_embeds_links(self, embeds_batch: List[Dict[str, Any]]) -> None:
        if not embeds_batch:
            return

        backend = get_backend_type(self.driver, self._db_manager)

        def _work(session):
            for row in embeds_batch:
                try:
                    session.run(
                        """
                        MATCH (child:Struct {name: $child_name, path: $path})
                        MATCH (parent:Struct {name: $parent_name, path: $resolved_parent_file_path})
                        MERGE (child)-[r:EMBEDS]->(parent)
                        SET r.line_number = $line_number
                        """,
                        child_name=row["child_name"],
                        path=row["path"],
                        parent_name=row["parent_name"],
                        resolved_parent_file_path=row["resolved_parent_file_path"],
                        line_number=row.get("line_number", 0),
                    )
                except Exception as e:
                    if _is_binder_exception(e):
                        continue
                    raise e

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[EMBEDS] Complete: {len(embeds_batch)} embed links processed.")

    def write_scip_call_edges(
        self, files_data: Dict[str, Any], name_from_symbol: Callable[[str], str]
    ) -> Dict[Tuple[str, int, str], List[Tuple[str, str, int]]]:
        """Write the CALLS edges ScipIndexParser found, one batched query per label pair.

        The nodes were written from *files_data*, so it tells which (label, line) an
        endpoint has. An edge whose caller or callee has no node there is skipped.

        Returns the callees (file, name, line) written per call site: caller file, line
        and the callee's name as it is written there.
        """
        batch_size = 1000
        backend = get_backend_type(self.driver, self._db_manager)
        # Same form create_nodes stores. A raw Windows path does not match (#2001).
        normalized: Dict[str, str] = {}

        def _path(raw: str) -> str:
            if raw not in normalized:
                normalized[raw] = _normalize_path(raw)
            return normalized[raw]

        nodes: Dict[Tuple[str, str], List[Tuple[str, int]]] = {}
        for key, file_data in files_data.items():
            path = _path(file_data.get("path") or key)
            for bucket, label in _SCIP_CALL_LABELS.items():
                for item in file_data.get(bucket) or []:
                    found = nodes.setdefault((path, item.get("name")), [])
                    node = (label, item.get("line_number"))
                    if node not in found:
                        found.append(node)

        def _endpoints(path: str, name: str, line: Any, excluded_label: str) -> List[Tuple[str, int]]:
            # The line tells overloads apart; without one, every node of the name matches.
            return [
                (label, node_line) for label, node_line in nodes.get((path, name), [])
                if label != excluded_label and (not line or node_line == line)
            ]

        # Rows are dict keys: the same call twice on one line is one edge, and a
        # batched MERGE can write a repeated row twice.
        groups: Dict[Tuple[str, str], Dict[Tuple, Tuple[List[str], str]]] = {}
        skipped = 0
        for file_data in files_data.values():
            for edge in [*file_data.get("function_calls_scip", []), *file_data.get("module_level_calls_scip", [])]:
                caller_file = _path(edge["caller_file"])
                callee_file = _path(edge["callee_file"])
                if edge.get("caller_symbol"):
                    caller_name = edge.get("caller_name") or name_from_symbol(edge["caller_symbol"])
                    callers = _endpoints(caller_file, caller_name, edge["caller_line"], "Enum")
                else:
                    caller_name, callers = "", [("File", 0)]
                callees = _endpoints(callee_file, edge["callee_name"], edge.get("callee_line"), "Variable")
                if not callers or not callees:
                    skipped += 1
                args = edge.get("args") or []
                call_name = edge.get("full_call_name") or edge.get("written_name") or edge["callee_name"]
                for caller_label, caller_line in callers:
                    for callee_label, callee_line in callees:
                        groups.setdefault((caller_label, callee_label), {})[(
                            caller_name, caller_file, caller_line,
                            edge["callee_name"], callee_file, callee_line, edge["ref_line"],
                            call_name, json.dumps(args),
                        )] = (args, edge.get("written_name") or edge["callee_name"])
        if skipped:
            debug_log(f"[CALLS] {skipped} SCIP call(s) skipped: the caller or callee has no node")

        columns = (
            "caller_name", "caller_file", "caller_line", "callee_name", "callee_file", "callee_line", "ref_line",
            "full_call_name", "args_key",
        )

        def _work(session):
            written: Dict[Tuple[str, int, str], List[Tuple[str, str, int]]] = {}
            for (caller_label, callee_label), calls in groups.items():
                caller_key = "path: row.caller_file"
                if caller_label != "File":
                    caller_key += ", name: row.caller_name, line_number: row.caller_line"
                query = f"""
                    UNWIND $batch AS row
                    MATCH (caller:{_cypher_label(caller_label, backend)} {{{caller_key}}})
                    MATCH (callee:{_cypher_label(callee_label, backend)} {{name: row.callee_name, path: row.callee_file, line_number: row.callee_line}})
                    MERGE (caller)-[call:CALLS {{line_number: row.ref_line, full_call_name: row.full_call_name, args_key: row.args_key}}]->(callee)
                    SET call.source = 'scip'
                    SET call.args = row.args
                    SET call.confidence = 1.0
                    SET call.confidence_label = 'EXTRACTED'
                """
                items = list(calls.items())
                for i in range(0, len(items), batch_size):
                    batch = items[i : i + batch_size]
                    try:
                        session.run(query, batch=[{**dict(zip(columns, key)), "args": args} for key, (args, _) in batch])
                    except Exception as e:
                        if _is_binder_exception(e):
                            debug_log(f"No CALLS from {caller_label} to {callee_label} in this backend: {e}")
                            break
                        warning_logger(f"Failed to write {len(batch)} SCIP call edges: {e}")
                        continue
                    for (_, caller_file, _, name, callee_file, line, ref_line, _, _), (_, written_name) in batch:
                        written.setdefault((caller_file, ref_line, written_name), []).append((callee_file, name, line))
            return written

        return execute_write_operation(self.driver, backend, _work)

    def delete_file_from_graph(self, path: str) -> None:
        file_path_str = _normalize_path(path)
        self.forget_index_state(path)
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            parents_res = session.run(
                """
                MATCH (f:File {path: $path})<-[:CONTAINS*]-(d:Directory)
                RETURN d.path as path ORDER BY d.path DESC
            """,
                path=file_path_str,
            )
            parent_paths = [record["path"] for record in parents_res]

            # Module nodes are shared by their name: a module definition can be
            # contained by this file while other files keep INCLUDES or IMPORTS
            # edges to the same node. Remove only this file's containment edge
            # before deleting the file-owned graph elements.
            session.run(
                """
                MATCH (f:File {path: $path})-[r:CONTAINS]->(:Module)
                DELETE r
                """,
                path=file_path_str,
            )
            # CONTAINS links can be incomplete after a partial write or a
            # backend planning failure. File ownership is stored on every
            # symbol/parameter as well; use it so orphaned symbols do not
            # survive a rename/delete or get duplicated by an update.
            owned_labels = (
                "Function", "Class", "Variable", "Trait", "Interface", "Macro",
                "Struct", "Enum", "Union", "Annotation", "Record", "Property",
                "Mixin", "Extension", "Object", "Parameter",
            )
            for label in owned_labels:
                session.run(
                    f"MATCH (element:{_cypher_label(label, backend)} {{path: $path}}) DETACH DELETE element",
                    path=file_path_str,
                )
            session.run("MATCH (f:File {path: $path}) DETACH DELETE f", path=file_path_str)
            info_logger(f"Deleted file and its elements from graph: {file_path_str}")

            for p in parent_paths:
                session.run(
                    """
                    MATCH (d:Directory {path: $path})
                    WHERE NOT (d)-[:CONTAINS]->()
                    DETACH DELETE d
                """,
                    path=p,
                )

        execute_write_operation(self.driver, backend, _work)
        self._purge_dangling_pathless_nodes()
    def write_cpp_class_function_links(self, repo_path_str: str) -> None:
        """Post-pass: create Class-[:CONTAINS]->Function edges for C++ files.

        C++ defines class methods out-of-line in .cpp files while the Class node
        lives in the corresponding .h file.  The per-file write pass cannot create
        these edges because the Class node may not exist yet when the .cpp is
        processed.  This method runs AFTER all file nodes are in the graph and
        resolves every Function that carries a class_context property.

        Scoped strictly to C++ extensions (.cpp / .cc / .cxx / .c++ / .C) so
        other languages are completely unaffected.
        """
        # Normalize the incoming repo path so STARTS WITH matches stored paths
        repo_path_str = _normalize_path(repo_path_str)

        _cpp_exts = ('.cpp', '.cc', '.cxx', '.c++', '.C')
        ext_conditions = ' OR '.join(f'fn.path ENDS WITH "{ext}"' for ext in _cpp_exts)

        container_labels = ("Class", "Struct", "Module")
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            for clab in container_labels:
                query = f"""
                    MATCH (fn:Function)
                    WHERE fn.path STARTS WITH $repo_path
                      AND fn.class_context IS NOT NULL
                      AND ({ext_conditions})
                    MATCH (c:`{clab}`)
                    WHERE c.name = fn.class_context
                      AND c.path STARTS WITH $repo_path
                    MERGE (c)-[:CONTAINS]->(fn)
                """
                try:
                    session.run(query, repo_path=repo_path_str)
                except Exception as e:
                    warning_logger(f"Failed to link C++ methods for label {clab}: {e}")

        execute_write_operation(self.driver, backend, _work)

    def repair_missing_contains_links(self, repo_path_str: str) -> Dict[str, int]:
        """Post-index invariant: every symbol under the repo must be reachable
        from its ``File`` through ``CONTAINS``.

        The per-file linking MERGE keys on the ``occurrence_index`` property
        (#1393).  On FalkorDB Lite an index created while parallel workers are
        still writing can come up operational but empty, so those MATCHes
        silently match zero rows: the symbols persist, but not one
        ``File-[:CONTAINS]`` edge does, and the scoped ``cgc stats`` counters
        (which traverse ``Repository-[:CONTAINS*]->Function``) report 0.
        Detect the label-wise all-unlinked state, warn, and back-fill the
        edges from the already-stored ``path`` property.  Partially linked
        labels are left alone — that indicates a different, per-file defect.
        """
        repo_path_str = _normalize_path(repo_path_str)
        backend = get_backend_type(self.driver, self._db_manager)
        repaired: Dict[str, int] = {}

        def _work(session):
            for label in ("Function", "Class", "Variable"):
                symbols = session.run(
                    f"MATCH (n:{label}) WHERE n.path STARTS WITH $repo_path "
                    "RETURN count(n) AS c",
                    repo_path=repo_path_str,
                ).single()["c"]
                linked = session.run(
                    f"MATCH (f:File)-[:CONTAINS]->(n:{label}) "
                    "WHERE f.path STARTS WITH $repo_path RETURN count(n) AS c",
                    repo_path=repo_path_str,
                ).single()["c"]
                if symbols and not linked:
                    warning_logger(
                        f"[INVARIANT] {symbols} {label} node(s) have no "
                        "File-[:CONTAINS] edge — the per-file linking pass "
                        "matched nothing (known FalkorDB Lite empty-index "
                        "race). Back-filling from node paths."
                    )
                    session.run(
                        f"MATCH (f:File) WHERE f.path STARTS WITH $repo_path "
                        f"MATCH (n:{label}) WHERE n.path = f.path "
                        "MERGE (f)-[:CONTAINS]->(n)",
                        repo_path=repo_path_str,
                    )
                    repaired[label] = symbols
            return repaired

        return execute_write_operation(self.driver, backend, _work)

    def _resolve_scoped_java_class(
        self,
        session: Any,
        *,
        source_path: str,
        target_name: str,
        target_type: Optional[str] = None,
        source_package: Optional[str] = None,
        imports: Optional[List[str]] = None,
        repo_prefix: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Resolve one class using the same portable identity as add_file_to_graph.

        The synthetic uid used by Kuzu and Ladybug is absent on other backends.
        """
        effective_prefix = repo_prefix
        if effective_prefix is None:
            repo_rows = session.run(
                """
                MATCH (r:Repository)-[:CONTAINS]->(:File {path: $source_path})
                RETURN r.path AS repo_path
                LIMIT 1
                """,
                source_path=source_path,
            ).data()
            if repo_rows and repo_rows[0].get("repo_path"):
                effective_prefix = repository_directory_prefix(repo_rows[0]["repo_path"])

        if effective_prefix is not None:
            candidates = session.run(
                """
                MATCH (cls:Class {name: $target_name})
                WHERE cls.path STARTS WITH $repo_prefix
                OPTIONAL MATCH (f:File)-[:CONTAINS]->(cls)
                RETURN DISTINCT cls.name AS name, cls.path AS path, cls.line_number AS line_number,
                                coalesce(cls.occurrence_index, 0) AS occurrence_index, f.package_name AS package_name
                """,
                target_name=target_name,
                repo_prefix=effective_prefix,
            ).data()
        else:
            candidates = session.run(
                """
                MATCH (cls:Class {name: $target_name})
                OPTIONAL MATCH (f:File)-[:CONTAINS]->(cls)
                RETURN DISTINCT cls.name AS name, cls.path AS path, cls.line_number AS line_number,
                                coalesce(cls.occurrence_index, 0) AS occurrence_index, f.package_name AS package_name
                """,
                target_name=target_name,
            ).data()

        if not candidates:
            return None

        if source_package is None:
            file_rows = session.run(
                "MATCH (f:File {path: $source_path}) RETURN f.package_name AS pkg LIMIT 1",
                source_path=source_path,
            ).data()
            if file_rows:
                source_package = file_rows[0].get("pkg")

        if imports is None:
            imp_rows = session.run(
                "MATCH (:File {path: $source_path})-[:IMPORTS]->(m:Module) RETURN m.name AS name",
                source_path=source_path,
            ).data()
            imports = [r["name"] for r in imp_rows if r.get("name")]

        raw_type = (target_type or target_name).strip()
        if "." in raw_type:
            expected_pkg = raw_type.rsplit(".", 1)[0]
            matched = [c for c in candidates if c.get("package_name") == expected_pkg]
            return matched[0] if len(matched) == 1 else None

        explicit_imports = [
            imp for imp in imports if imp == target_name or imp.endswith(f".{target_name}")
        ]
        if explicit_imports:
            imported_pkgs = {imp.rsplit(".", 1)[0] for imp in explicit_imports if "." in imp}
            matched = [c for c in candidates if c.get("package_name") in imported_pkgs]
            return matched[0] if len(matched) == 1 else None

        same_file = [c for c in candidates if c.get("path") == source_path]
        if same_file:
            return same_file[0] if len(same_file) == 1 else None

        same_pkg = [c for c in candidates if c.get("package_name") == source_package]
        if same_pkg:
            return same_pkg[0] if len(same_pkg) == 1 else None

        wildcard_pkgs = {imp[:-2] for imp in imports if imp.endswith(".*")}
        if wildcard_pkgs:
            matched = [c for c in candidates if c.get("package_name") in wildcard_pkgs]
            return matched[0] if len(matched) == 1 else None

        return None

    def write_spring_inject_links(
        self, inject_batch: List[Dict[str, Any]], repo_path: Optional[str] = None
    ) -> None:
        """Create INJECTS edges: injector Class -> uniquely resolved injected Class."""
        if not inject_batch:
            return
        info_logger(f"[SPRING] Writing {len(inject_batch)} INJECTS edges...")
        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        repo_prefix = repository_directory_prefix(repo_path) if repo_path else None

        def _work(session):
            resolved: List[Dict[str, Any]] = []
            for row in inject_batch:
                target = self._resolve_scoped_java_class(
                    session,
                    source_path=row["injector_path"],
                    target_name=row["injected_class"],
                    target_type=row.get("injected_type"),
                    source_package=row.get("source_package"),
                    imports=row.get("imports"),
                    repo_prefix=repo_prefix,
                )
                if target is not None:
                    resolved.append({
                        "injector_class": row["injector_class"],
                        "injector_path": row["injector_path"],
                        "target_name": target["name"],
                        "target_path": target["path"],
                        "target_line": target["line_number"],
                        "target_occurrence": target["occurrence_index"],
                        "field_name": row["field_name"],
                        "inject_line": row["inject_line"],
                    })
            for i in range(0, len(resolved), batch_size):
                batch = resolved[i : i + batch_size]
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (injector:Class {name: row.injector_class, path: row.injector_path})
                    MATCH (injected:Class {name: row.target_name, path: row.target_path, line_number: row.target_line})
                    WHERE coalesce(injected.occurrence_index, 0) = row.target_occurrence
                    MERGE (injector)-[r:INJECTS]->(injected)
                    SET r.field_name = row.field_name,
                        r.inject_line = row.inject_line,
                        r.confidence_label = 'EXTRACTED'
                    """,
                    batch=batch,
                )
        execute_write_operation(self.driver, backend, _work)
        info_logger("[SPRING] INJECTS edges written.")

    def write_spring_bean_links(
        self, bean_batch: List[Dict[str, Any]], repo_path: Optional[str] = None
    ) -> None:
        """Create PROVIDES_BEAN edges: @Bean Function -> uniquely resolved target Class."""
        if not bean_batch:
            return
        info_logger(f"[SPRING] Writing {len(bean_batch)} PROVIDES_BEAN edges...")
        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        repo_prefix = repository_directory_prefix(repo_path) if repo_path else None

        def _work(session):
            resolved: List[Dict[str, Any]] = []
            for row in bean_batch:
                target = self._resolve_scoped_java_class(
                    session,
                    source_path=row["provider_path"],
                    target_name=row["bean_class"],
                    target_type=row.get("bean_type"),
                    source_package=row.get("source_package"),
                    imports=row.get("imports"),
                    repo_prefix=repo_prefix,
                )
                if target is not None:
                    resolved.append({
                        "provider_func": row["provider_func"],
                        "provider_path": row["provider_path"],
                        "provider_line": row["provider_line"],
                        "target_name": target["name"],
                        "target_path": target["path"],
                        "target_line": target["line_number"],
                        "target_occurrence": target["occurrence_index"],
                        "bean_name": row["bean_name"],
                    })
            for i in range(0, len(resolved), batch_size):
                batch = resolved[i : i + batch_size]
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (fn:Function {name: row.provider_func, path: row.provider_path, line_number: row.provider_line})
                    MATCH (bean_cls:Class {name: row.target_name, path: row.target_path, line_number: row.target_line})
                    WHERE coalesce(bean_cls.occurrence_index, 0) = row.target_occurrence
                    MERGE (fn)-[r:PROVIDES_BEAN]->(bean_cls)
                    SET r.bean_name = row.bean_name,
                        r.confidence_label = 'EXTRACTED'
                    """,
                    batch=batch,
                )
        execute_write_operation(self.driver, backend, _work)
        info_logger("[SPRING] PROVIDES_BEAN edges written.")

    def write_spring_endpoint_properties(self, endpoint_batch: List[Dict[str, Any]]) -> None:
        """Set http_method / http_path / transactional properties on Function nodes."""
        if not endpoint_batch:
            return
        info_logger(f"[SPRING] Updating {len(endpoint_batch)} endpoint function properties...")
        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            for i in range(0, len(endpoint_batch), batch_size):
                batch = [
                    {
                        "func_name": row["func_name"],
                        "path": row["path"],
                        "line_number": row["line_number"],
                        "http_method": row.get("http_method"),
                        "http_path": row.get("http_path"),
                        "transactional": row.get("transactional"),
                    }
                    for row in endpoint_batch[i : i + batch_size]
                ]
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (fn:Function {name: row.func_name, path: row.path, line_number: row.line_number})
                    SET fn.http_method = row.http_method,
                        fn.http_path = row.http_path,
                        fn.transactional = row.transactional
                    """,
                    batch=batch,
                )
        execute_write_operation(self.driver, backend, _work)
        info_logger("[SPRING] Endpoint properties updated.")

    def write_maven_build_graph(self, build_data: Dict[str, Any], repo_path_str: str) -> None:
        """Write MavenModule nodes, CHILD_MODULE, MODULE_DEPENDS_ON, USES_LIBRARY edges."""
        if not build_data:
            return
        modules = build_data.get("modules", [])
        external_libs = build_data.get("external_libs", [])
        inter_module_deps = build_data.get("inter_module_deps", [])
        child_relations = build_data.get("child_relations", [])

        if not modules:
            return

        # Normalize repo path for consistent STARTS WITH matching
        repo_path_str = _normalize_path(repo_path_str)

        info_logger(f"[MAVEN] Writing {len(modules)} modules, "
                    f"{len(inter_module_deps)} inter-module deps, "
                    f"{len(external_libs)} external libs...")

        batch_size = 200
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            for i in range(0, len(modules), batch_size):
                session.run(
                    """
                    UNWIND $batch AS row
                    MERGE (m:MavenModule {group_id: row.group_id, artifact_id: row.artifact_id})
                    SET m.version = row.version,
                        m.packaging = row.packaging,
                        m.pom_path = row.pom_path,
                        m.path = row.pom_path,
                        m.repo_path = $repo_path
                    """,
                    batch=modules[i : i + batch_size],
                    repo_path=repo_path_str,
                )
            for i in range(0, len(child_relations), batch_size):
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (parent:MavenModule {artifact_id: row.parent_artifact_id})
                    MATCH (child:MavenModule {artifact_id: row.child_artifact_id})
                    MERGE (parent)-[:CHILD_MODULE]->(child)
                    """,
                    batch=child_relations[i : i + batch_size],
                )
            for i in range(0, len(inter_module_deps), batch_size):
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (src:MavenModule {artifact_id: row.src_artifact_id})
                    MATCH (tgt:MavenModule {artifact_id: row.tgt_artifact_id})
                    MERGE (src)-[r:MODULE_DEPENDS_ON]->(tgt)
                    SET r.scope = row.scope
                    """,
                    batch=inter_module_deps[i : i + batch_size],
                )
            for i in range(0, len(external_libs), batch_size):
                session.run(
                    """
                    UNWIND $batch AS row
                    MERGE (lib:ExternalLibrary {group_id: row.group_id, artifact_id: row.artifact_id})
                    SET lib.version = row.version
                    WITH lib, row
                    MATCH (src:MavenModule {artifact_id: row.src_artifact_id})
                    MERGE (src)-[r:USES_LIBRARY]->(lib)
                    SET r.scope = row.scope
                    """,
                    batch=external_libs[i : i + batch_size],
                )

        execute_write_operation(self.driver, backend, _work)
        info_logger("[MAVEN] Build graph written.")

    def write_gradle_build_graph(self, build_data: Dict[str, Any], repo_path_str: str) -> None:
        """Write GradleModule nodes and MODULE_DEPENDS_ON / USES_LIBRARY edges."""
        if not build_data:
            return
        modules = build_data.get("modules", [])
        inter_module_deps = build_data.get("inter_module_deps", [])
        external_libs = build_data.get("external_libs", [])

        if not modules:
            return

        # Normalize repo path for consistent STARTS WITH matching
        repo_path_str = _normalize_path(repo_path_str)

        info_logger(f"[GRADLE] Writing {len(modules)} modules, "
                    f"{len(inter_module_deps)} inter-module deps, "
                    f"{len(external_libs)} external libs...")

        batch_size = 200
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            for i in range(0, len(modules), batch_size):
                session.run(
                    """
                    UNWIND $batch AS row
                    MERGE (m:GradleModule {name: row.name})
                    SET m.build_file = row.build_file, m.path = row.build_file, m.repo_path = $repo_path
                    """,
                    batch=modules[i : i + batch_size],
                    repo_path=repo_path_str,
                )
            for i in range(0, len(inter_module_deps), batch_size):
                session.run(
                    """
                    UNWIND $batch AS row
                    MATCH (src:GradleModule {name: row.src_name})
                    MATCH (tgt:GradleModule {name: row.tgt_name})
                    MERGE (src)-[r:MODULE_DEPENDS_ON]->(tgt)
                    SET r.configuration = row.configuration
                    """,
                    batch=inter_module_deps[i : i + batch_size],
                )
            for i in range(0, len(external_libs), batch_size):
                session.run(
                    """
                    UNWIND $batch AS row
                    MERGE (lib:ExternalLibrary {group_id: row.group_id, artifact_id: row.artifact_id})
                    SET lib.version = row.version
                    WITH lib, row
                    MATCH (src:GradleModule {name: row.src_name})
                    MERGE (src)-[r:USES_LIBRARY]->(lib)
                    SET r.configuration = row.configuration
                    """,
                    batch=external_libs[i : i + batch_size],
                )

        execute_write_operation(self.driver, backend, _work)
        info_logger("[GRADLE] Build graph written.")

    def write_datasource_graph(self, ingested: Dict[str, Any]) -> None:
        """Write Datasource / DbTable / DbColumn / RedisKeyPattern nodes and edges."""
        ds = ingested.get("datasource", {})
        if not ds:
            return
        ds_name = ds["name"]
        ds_kind = ds.get("kind", "unknown")

        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            session.run(
                """
                MERGE (d:Datasource {name: $name})
                SET d.kind = $kind, d.host = $host, d.env = $env
                """,
                name=ds_name,
                kind=ds_kind,
                host=ds.get("host", ""),
                env=ds.get("env", ""),
            )

            tables = ingested.get("tables", [])
            batch_size = 500

            for i in range(0, len(tables), batch_size):
                session.run(
                    """
                    UNWIND $batch AS t
                    MERGE (tbl:DbTable {fqn: t.fqn})
                    SET tbl.name = t.name,
                        tbl.datasource_name = t.datasource_name,
                        tbl.table_type = coalesce(t.table_type, ''),
                        tbl.comment = coalesce(t.comment, '')
                    WITH tbl, t
                    MATCH (d:Datasource {name: t.datasource_name})
                    MERGE (tbl)-[:STORED_IN]->(d)
                    """,
                    batch=tables[i : i + batch_size],
                )

            columns = ingested.get("columns", [])
            for i in range(0, len(columns), batch_size):
                session.run(
                    """
                    UNWIND $batch AS c
                    MERGE (col:DbColumn {name: c.name, table_fqn: c.table_fqn})
                    SET col.type = c.type,
                        col.nullable = c.nullable,
                        col.datasource_name = c.datasource_name,
                        col.is_primary_key = coalesce(c.is_primary_key, false)
                    WITH col, c
                    MATCH (tbl:DbTable {fqn: c.table_fqn})
                    MERGE (tbl)-[:HAS_COLUMN]->(col)
                    """,
                    batch=columns[i : i + batch_size],
                )

            key_patterns = ingested.get("key_patterns", [])
            for i in range(0, len(key_patterns), batch_size):
                session.run(
                    """
                    UNWIND $batch AS kp
                    MERGE (k:RedisKeyPattern {pattern: kp.pattern, datasource_name: kp.datasource_name})
                    SET k.key_type = kp.key_type,
                        k.example_key = kp.example_key,
                        k.count = kp.count
                    WITH k, kp
                    MATCH (d:Datasource {name: kp.datasource_name})
                    MERGE (k)-[:STORED_IN]->(d)
                    """,
                    batch=key_patterns[i : i + batch_size],
                )
            
            return len(tables), len(columns), len(key_patterns)

        tables_len, columns_len, key_patterns_len = execute_write_operation(self.driver, backend, _work)
        
        info_logger(f"[DATASOURCE] Written Datasource node: {ds_name} ({ds_kind})")
        if tables_len:
            info_logger(f"[DATASOURCE] Written {tables_len} DbTable nodes for {ds_name}")
        if columns_len:
            info_logger(f"[DATASOURCE] Written {columns_len} DbColumn nodes for {ds_name}")
        if key_patterns_len:
            info_logger(f"[DATASOURCE] Written {key_patterns_len} RedisKeyPattern nodes for {ds_name}")

    def write_orm_mappings(self, orm_batch: List[Dict[str, Any]]) -> None:
        """Write MAPS_TO edges from Class → DbTable (JPA, Cassandra, Redis)."""
        class_table = [r for r in orm_batch if r.get("kind") == "class_table"]
        if not class_table:
            return

        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            for i in range(0, len(class_table), batch_size):
                session.run(
                    """
                    UNWIND $batch AS m
                    MATCH (c:Class {name: m.class_name, path: m.class_path})
                    MERGE (tbl:DbTable {fqn: m.orm_table})
                    SET tbl.name = m.orm_table,
                        tbl.datasource_name = COALESCE(tbl.datasource_name, m.datastore)
                    MERGE (c)-[:MAPS_TO {datastore: m.datastore, line_number: m.line_number}]->(tbl)
                    """,
                    batch=class_table[i : i + batch_size],
                )
        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[ORM] Written {len(class_table)} MAPS_TO edges")

    def write_model_links(self, model_batch: List[Dict[str, Any]]) -> None:
        """Write MAPS_TO edges from a generated frontend model to the Go struct it mirrors."""
        if not model_batch:
            return

        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)

        def _work(session):
            for label in ("Class", "Interface"):
                rows = [row for row in model_batch if row["label"] == label]
                for i in range(0, len(rows), batch_size):
                    session.run(
                        f"""
                        UNWIND $batch AS m
                        MATCH (model:{label} {{name: m.name, path: m.path, line_number: m.line_number}})
                        MATCH (struct:Struct {{
                            name: m.struct_name, path: m.struct_path, line_number: m.struct_line_number
                        }})
                        MERGE (model)-[r:MAPS_TO]->(struct)
                        SET r.line_number = m.line_number
                        """,
                        batch=rows[i : i + batch_size],
                    )

        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[MAPS_TO] Complete: {len(model_batch)} generated models linked to Go structs.")

    def write_query_links(self, query_batch: List[Dict[str, Any]]) -> None:
        """Write READS / WRITES edges from Function → DbTable."""
        method_queries = [r for r in query_batch if r.get("kind") == "method_query" and r.get("db_tables")]
        if not method_queries:
            return

        edges = []
        for r in method_queries:
            for tbl in r["db_tables"]:
                edges.append({
                    "method_name": r.get("method_name"),
                    "class_name": r.get("class_name"),
                    "method_path": r.get("method_path"),
                    "table_name": tbl,
                    "operation": r.get("operation", "READS"),
                    "line_number": r.get("line_number", 0),
                })

        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            for op in ("READS", "WRITES"):
                op_edges = [e for e in edges if e["operation"] == op]
                for i in range(0, len(op_edges), batch_size):
                    session.run(
                        f"""
                        UNWIND $batch AS q
                        MATCH (fn:Function {{name: q.method_name, path: q.method_path}})
                        MERGE (tbl:DbTable {{fqn: q.table_name}})
                        SET tbl.name = q.table_name,
                            tbl.datasource_name = COALESCE(tbl.datasource_name, 'mysql')
                        MERGE (fn)-[:{op} {{line_number: q.line_number}}]->(tbl)
                        """,
                        batch=op_edges[i : i + batch_size],
                    )
        execute_write_operation(self.driver, backend, _work)
        info_logger(f"[ORM] Written {len(edges)} READS/WRITES query edges")

    def write_mybatis_links(self, mybatis_batch: List[Dict[str, Any]]) -> None:
        """Write READS / WRITES edges from Function → DbTable for MyBatis XML mappers."""
        edges = []
        unresolved = 0
        for r in mybatis_batch:
            if not r.get("method_path"):
                unresolved += 1
                continue
            for tbl in r.get("db_tables", []):
                edges.append({
                    "method_name": r["method_name"],
                    "method_path": r["method_path"],
                    "table_name": tbl,
                    "operation": r.get("operation", "READS"),
                })

        if unresolved:
            warning_logger(f"[MYBATIS] Skipped {unresolved} operations without a unique indexed Java mapper source")
        if not edges:
            return

        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            local_written = 0
            for op in ("READS", "WRITES"):
                op_edges = [e for e in edges if e["operation"] == op]
                if not op_edges:
                    continue
                for i in range(0, len(op_edges), batch_size):
                    session.run(
                        f"""
                        UNWIND $batch AS q
                        MATCH (fn:Function {{name: q.method_name, path: q.method_path}})
                        MERGE (tbl:DbTable {{fqn: q.table_name}})
                        SET tbl.name = q.table_name,
                            tbl.datasource_name = COALESCE(tbl.datasource_name, 'mysql')
                        MERGE (fn)-[:{op}]->(tbl)
                        """,
                        batch=op_edges[i : i + batch_size],
                    )
                    local_written += len(op_edges[i : i + batch_size])
            return local_written
        written = execute_write_operation(self.driver, backend, _work)
        info_logger(f"[MYBATIS] Submitted {written} READS/WRITES MyBatis records")

    def write_spring_data_repo_links(self, orm_batch: List[Dict[str, Any]]) -> None:
        """Write READS/WRITES edges for Spring Data repository derived-query methods."""
        records = [r for r in orm_batch if r.get("kind") == "spring_data_method"]
        if not records:
            return

        edges = [
            {
                "method_name": r["method_name"],
                "method_path": r["method_path"],
                "entity_class": r["entity_class"],
                "operation": r.get("operation", "READS"),
                "line_number": r.get("line_number", 0),
            }
            for r in records
        ]

        batch_size = 500
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            local_written = 0
            for op in ("READS", "WRITES"):
                op_edges = [e for e in edges if e["operation"] == op]
                if not op_edges:
                    continue
                for i in range(0, len(op_edges), batch_size):
                    session.run(
                        f"""
                        UNWIND $batch AS q
                        MATCH (fn:Function {{name: q.method_name, path: q.method_path}})
                        MATCH (entity:Class {{name: q.entity_class}})-[:MAPS_TO]->(tbl:DbTable)
                        MERGE (fn)-[:{op} {{line_number: q.line_number, source: 'spring_data'}}]->(tbl)
                        """,
                        batch=op_edges[i : i + batch_size],
                    )
                    local_written += len(op_edges[i : i + batch_size])
            return local_written
        written = execute_write_operation(self.driver, backend, _work)
        info_logger(f"[SPRING_DATA] Written {written} READS/WRITES derived-query edges")

    def delete_repository_from_graph(self, repo_path: str, spare: Sequence[str] = ()) -> bool:
        """Resolve an explicit user path before deleting its graph, but for the repositories *spare* inside of it."""
        return self._delete_repository(repo_path, resolve_path=True, spare=spare)

    def delete_indexed_repository_from_graph(self, stored_path: str) -> bool:
        """Delete the exact key returned by repository listing."""
        return self._delete_repository(stored_path, resolve_path=False)

    def _delete_repository(self, repo_path: str, *, resolve_path: bool, spare: Sequence[str] = ()) -> bool:
        from ..index_state import end_run, new_run  # which reads through this module

        run = new_run()
        try:
            return self._delete(repo_path, run, resolve_path=resolve_path, spare=spare)
        finally:
            end_run(run)

    def _delete(self, repo_path: str, run: str, *, resolve_path: bool, spare: Sequence[str] = ()) -> bool:
        if resolve_path:
            repo_path_str = _normalize_path(repo_path)
            path_prefix = _normalize_prefix(repo_path)
        else:
            repo_path_str = repo_path
            # Old Windows graph keys use backslashes. Derive the boundary
            # lexically; Path.resolve() could retarget a selected symlink.
            separator = "\\" if "\\" in repo_path and "/" not in repo_path else "/"
            path_prefix = repo_path.rstrip("/\\") + separator

        backend = get_backend_type(self.driver, self._db_manager)

        def _existence_check(session):
            result = session.run(
                "MATCH (r:Repository {path: $path}) RETURN count(r) as cnt",
                path=repo_path_str,
            ).single()
            return bool(result and result["cnt"] > 0)

        found = execute_write_operation(self.driver, backend, _existence_check)

        # Backward-compat applies only to explicit paths. A selected key
        # that disappears must never fall back to a different repository.
        if not found and resolve_path:
            native = str(Path(repo_path).resolve())
            if native != repo_path_str:

                def _legacy_check(session):
                    result = session.run(
                        "MATCH (r:Repository {path: $path}) RETURN count(r) as cnt",
                        path=native,
                    ).single()
                    return bool(result and result["cnt"] > 0)

                if execute_write_operation(self.driver, backend, _legacy_check):
                    found = True
                    info_logger(f"[DELETE] Found legacy backslash repo entry: {native}")
                    repo_path_str = native
                    path_prefix = native + os.sep

        if not found:
            warning_logger(f"Attempted to delete non-existent repository: {repo_path}")
            return False
        self._take(repo_path_str, run, spare=spare)  # an interrupted deletion leaves a part of the graph
        spared = {f"spare{i}": path.rstrip("/") for i, path in enumerate(spare)}
        spared.update({f"{name}_": path + "/" for name, path in spared.items()})

        def but_spared(node: str, label: str = "") -> str:
            names = [name for name in spared if not name.endswith("_")]
            # a `Directory` with the path of the spared repository is of an earlier index that covered it
            root = "false" if label == "Directory" else f"{node}.path = $%s"
            return "".join(f" AND NOT ({root.replace('%s', name)} OR {node}.path STARTS WITH ${name}_)" for name in names)

        for rel_type in ("CALLS", "INHERITS", "IMPORTS", "INCLUDES"):
            while True:
                backend = get_backend_type(self.driver, self._db_manager)
                def _work(session):
                    result = session.run(
                        f"MATCH (a)-[r:{rel_type}]->(b) "
                        "WHERE (a.path STARTS WITH $prefix OR a.path = $path "
                        f"OR b.path STARTS WITH $prefix OR b.path = $path){but_spared('a')} "
                        "WITH r LIMIT 5000 DELETE r RETURN count(r) AS deleted",
                        prefix=path_prefix,
                        path=repo_path_str,
                        **spared,
                    ).single()
                    return result["deleted"] if result else 0
                deleted = execute_write_operation(self.driver, backend, _work)
                if deleted == 0:
                    break
                info_logger(f"[DELETE] Removed {deleted} {rel_type} rels for {repo_path_str}")

        while True:
            backend = get_backend_type(self.driver, self._db_manager)
            def _work(session):
                result = session.run(
                    "MATCH (a)-[r:CONTAINS]->(b) "
                    f"WHERE (a.path STARTS WITH $prefix OR a.path = $path){but_spared('a')} "
                    "WITH r LIMIT 10000 DELETE r RETURN count(r) AS deleted",
                    prefix=path_prefix,
                    path=repo_path_str,
                    **spared,
                ).single()
                return result["deleted"] if result else 0
            deleted = execute_write_operation(self.driver, backend, _work)
            if deleted == 0:
                break
            info_logger(f"[DELETE] Removed {deleted} CONTAINS rels for {repo_path_str}")

        all_labels = self._get_all_node_labels()

        for label in all_labels:
            while True:
                backend = get_backend_type(self.driver, self._db_manager)
                def _work(session):
                    result = session.run(
                        f"MATCH (n:{label}) WHERE (n.path STARTS WITH $prefix OR n.path = $path){but_spared('n', label)} "
                        "WITH n LIMIT 10000 DETACH DELETE n RETURN count(n) AS deleted",
                        prefix=path_prefix,
                        path=repo_path_str,
                        **spared,
                    ).single()
                    return result["deleted"] if result else 0
                deleted = execute_write_operation(self.driver, backend, _work)
                if deleted == 0:
                    break
                info_logger(f"[DELETE] Removed {deleted} {label} nodes for {repo_path_str}")

        self._purge_dangling_pathless_nodes()

        backend = get_backend_type(self.driver, self._db_manager)

        def _delete_repo_node(session):
            session.run("""
MATCH (r:Repository {path: $path})
OPTIONAL MATCH (r)-[:CONTAINS*]->(n)
DETACH DELETE r, n
""", path=repo_path_str)
        execute_write_operation(self.driver, backend, _delete_repo_node)
        info_logger(f"Deleted repository and its contents from graph: {repo_path_str}")
        return True

    def _purge_dangling_pathless_nodes(self) -> None:
        """Remove shared pathless nodes (e.g. imported Module headers) left without references."""
        dangling_queries = [
            (
                "MATCH (m:Module) WHERE NOT ()-[:IMPORTS|INCLUDES]->(m) "
                "WITH m LIMIT 5000 DETACH DELETE m RETURN count(m) AS deleted"
            ),
            (
                "MATCH (n:ExternalClass) WHERE NOT ()-[]->(n) "
                "WITH n LIMIT 5000 DETACH DELETE n RETURN count(n) AS deleted"
            ),
            (
                "MATCH (n:ExternalFunction) WHERE NOT ()-[]->(n) "
                "WITH n LIMIT 5000 DETACH DELETE n RETURN count(n) AS deleted"
            ),
            (
                "MATCH (p:Parameter) WHERE NOT ()-[:HAS_PARAMETER]->(p) "
                "WITH p LIMIT 5000 DETACH DELETE p RETURN count(p) AS deleted"
            ),
        ]
        for query in dangling_queries:
            try:
                while True:
                    with self.driver.session() as session:
                        result = session.run(query).single()
                        deleted = result["deleted"] if result else 0
                    if deleted == 0:
                        break
                    info_logger(f"[DELETE] Purged {deleted} dangling pathless nodes")
            except Exception as e:
                if _is_binder_exception(e):
                    continue
                raise

    def get_caller_file_paths(self, file_path_str: str) -> set:
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            result = session.run(
                "MATCH (caller)-[:CALLS|HEURISTIC_CALLS]->(callee) "
                "WHERE callee.path = $path "
                "RETURN DISTINCT coalesce(caller.path, '') AS p",
                path=file_path_str,
            )
            return {r["p"] for r in result if r["p"] and r["p"] != file_path_str}

        return execute_read_operation(self.driver, backend, _work)

    def get_repo_file_paths(self, repo_path: Path, files: Iterable[str] = ()) -> set:
        """Return every indexed File path below a repository root, but not those of a repository inside of it that is
        indexed only by itself, see `_sharing_repositories`."""
        prefix = _normalize_prefix(repo_path)
        backend = get_backend_type(self.driver, self._db_manager)
        inner = self.repositories_inside(repo_path)

        def _work(session):
            result = session.run(
                "MATCH (f:File) WHERE f.path STARTS WITH $prefix RETURN f.path AS p",
                prefix=prefix,
            )
            return {record["p"] for record in result if record["p"]}

        found = execute_read_operation(self.driver, backend, _work)
        if inner and found:
            shared = self._sharing_repositories(_normalize_path(repo_path), files, is_repository=True)
            apart = tuple(path.rstrip("/") + "/" for path in inner if path not in shared)
            found = {path for path in found if not path.startswith(apart)}
        return found

    def get_inheritance_neighbor_paths(self, file_path_str: str) -> set:
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            result = session.run(
                "MATCH (a)-[:INHERITS|IMPLEMENTS|MAPS_TO]->(b) "
                "WHERE a.path = $path OR b.path = $path "
                "RETURN DISTINCT CASE WHEN a.path = $path THEN b.path ELSE a.path END AS p",
                path=file_path_str,
            )
            return {r["p"] for r in result if r["p"] and r["p"] != file_path_str}

        return execute_read_operation(self.driver, backend, _work)
    def delete_outgoing_calls_from_files(self, file_paths: List[str]) -> None:
        with self.driver.session() as session:
            result = session.run(
                "MATCH (a)-[r:CALLS|HEURISTIC_CALLS]->(b) WHERE a.path IN $paths DELETE r RETURN count(r) AS cnt",
                paths=file_paths,
            ).single()
        cnt = result["cnt"] if result else 0
        info_logger(f"[RELINK] Deleted {cnt} outgoing CALLS from {len(file_paths)} caller files")

    def delete_inherits_for_files(self, file_paths: List[str]) -> None:
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            result = session.run(
                "MATCH (a)-[r:INHERITS]->(b) WHERE a.path IN $paths OR b.path IN $paths "
                "DELETE r RETURN count(r) AS cnt",
                paths=file_paths,
            ).single()
            session.run("MATCH (a)-[r:IMPLEMENTS]->(b) WHERE a.path IN $paths DELETE r", paths=file_paths)
            return result["cnt"] if result else 0
        cnt = execute_write_operation(self.driver, backend, _work)
        info_logger(f"[RELINK] Deleted {cnt} INHERITS for {len(file_paths)} affected files")

    def delete_model_links_for_files(self, file_paths: List[str]) -> None:
        """Remove the MAPS_TO links from the generated models in *file_paths* to their Go structs."""

        def _work(session):
            for label in ("Class", "Interface"):  # to a Struct only: Class -> DbTable is another matter
                session.run(
                    f"MATCH (a:{label})-[r:MAPS_TO]->(:Struct) WHERE a.path IN $paths DELETE r",
                    paths=file_paths,
                )

        execute_write_operation(self.driver, get_backend_type(self.driver, self._db_manager), _work)

    def get_repo_class_lookup(self, repo_path: Path) -> Dict[str, set]:
        # Use _normalize_prefix so the STARTS WITH matches forward-slash stored paths
        prefix = _normalize_prefix(repo_path)
        result_map: Dict[str, set] = {}
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            local_map = {}
            result = session.run(
                "MATCH (c:Class) WHERE c.path STARTS WITH $prefix "
                "RETURN c.name AS name, c.path AS path",
                prefix=prefix,
            )
            for record in result:
                path = record["path"]
                if path not in local_map:
                    local_map[path] = set()
                local_map[path].add(record["name"])
            return local_map
        result_map.update(execute_read_operation(self.driver, backend, _work))
        return result_map

    def delete_relationship_links(self, repo_path: Path) -> None:
        # Use _normalize_prefix so the STARTS WITH matches forward-slash stored paths
        repo_path_str = _normalize_prefix(repo_path)
        backend = get_backend_type(self.driver, self._db_manager)
        def _work(session):
            result = session.run(
                "MATCH (a)-[r:CALLS|HEURISTIC_CALLS]->(b) WHERE a.path STARTS WITH $prefix DELETE r RETURN count(r) AS cnt",
                prefix=repo_path_str,
            ).single()
            calls_deleted = result["cnt"] if result else 0

            result = session.run(
                "MATCH (a)-[r:INHERITS]->(b) WHERE a.path STARTS WITH $prefix DELETE r RETURN count(r) AS cnt",
                prefix=repo_path_str,
            ).single()
            inherits_deleted = result["cnt"] if result else 0
            return calls_deleted, inherits_deleted

        calls_deleted, inherits_deleted = execute_write_operation(self.driver, backend, _work)
        info_logger(
            f"[RELINK] Cleared {calls_deleted} CALLS/HEURISTIC_CALLS and {inherits_deleted} INHERITS before re-linking: {repo_path}"
        )
