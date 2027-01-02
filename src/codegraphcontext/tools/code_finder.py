# src/codegraphcontext/tools/code_finder.py
from __future__ import annotations
import logging
import re
from collections import Counter
from contextvars import ContextVar
from functools import lru_cache

from typing import Any, Dict, List, Literal, Optional, Tuple, TYPE_CHECKING
from pathlib import Path

if TYPE_CHECKING:
    from ..core.database import DatabaseManager
from ..core.read_timeout import ReadQueryTimeout, read_driver
from ..utils.path_ignore import cypher_path_not_under_ignore_dirs
from ..utils.repo_path import repository_directory_prefix
from ..utils.tool_limits import get_tool_result_limit, resolve_relationship_result_limit

logger = logging.getLogger(__name__)

_MAX_TRAVERSAL_DEPTH = 20

_LUCENE_SPECIAL = frozenset('+-&|!(){}[]^"~*?:\\/')
_LUCENE_OPERATOR = re.compile(r'(?<!\S)(AND|OR|NOT|TO)(?!\S)')


def _escape_lucene(text: str) -> str:
    escaped = ''.join('\\' + char if char in _LUCENE_SPECIAL else char for char in text)
    return _LUCENE_OPERATOR.sub(lambda match: match.group().lower(), escaped)


def _sanitize_edit_distance(value) -> int:
    try:
        return max(0, min(2, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 2


def _cypher_str(value: str) -> str:
    """Escape a string for safe embedding in a Cypher single-quoted literal."""
    return (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def _lucene_query(text: str, edit_distance: Optional[int] = None, field: str = '') -> str:
    """Build Lucene syntax from literal code text, escaping before fuzzy suffixes."""
    if not any(char.isalnum() for char in text):
        return ''
    if edit_distance is None:
        return _escape_lucene(text)
    edit_distance = _sanitize_edit_distance(edit_distance)
    prefix = f'{field}:' if field else ''
    return ' '.join(f'{prefix}{_escape_lucene(token)}~{edit_distance}'
                    for token in text.split()
                    if any(char.isalnum() for char in token))

# Names that are entry points rather than dead code. Matched on the *whole*
# name, lowercased. This used to be a substring test (`name CONTAINS 'main'`,
# `toLower(name) CONTAINS 'entry'`), which silently excluded any function whose
# name merely contained one of them — `domain_check`, `remainder`,
# `maintain_index`, `entry_count` — so genuinely unused code was never
# reported and there was no way to tell.
_ENTRY_POINT_NAMES = (
    "main",
    "setup",
    "run",
    "application",
    "entry",
    "entrypoint",
)
_ENTRY_POINT_NAMES_CYPHER = "[" + ", ".join(f"'{n}'" for n in _ENTRY_POINT_NAMES) + "]"

# Framework-invoked entry points for JVM/Android. These are never called by
# another function in the project -- the framework, the manifest, or an
# annotation processor invokes them -- so an uncalled one is not dead code.
# Scoped to kotlin/java so other languages keep the original global list.
_ANDROID_ENTRY_POINT_NAMES = (
    "oncreate", "onstart", "onresume", "onpause", "onstop", "ondestroy",
    "oncreateview", "onviewcreated", "ondestroyview", "onattach", "ondetach",
    "onbind", "onunbind", "onrebind", "onstartcommand", "onreceive",
    "onhandlework", "dowork", "onsaveinstancestate", "onrestoreinstancestate",
    "onactivityresult", "onrequestpermissionsresult", "onnewintent",
    "onconfigurationchanged", "onlowmemory", "ontrimmemory",
    "onbindviewholder", "oncreateviewholder", "getitemcount",
)
_TEST_HOOK_NAMES = {
    "setup", "teardown", "setupclass", "teardownclass",
    "setupmodule", "teardownmodule", "setup_method", "teardown_method",
}


def _classify_dead_code_confidence(row: dict) -> tuple:
    """(confidence, reason) for a zero-caller symbol (#1332).

    low    — matches a category that is almost always a false positive
             (dunder, test hook/prefix, entry-point name, override, test file)
    medium — decorated: decorators frequently register implicit callers
             (@property, @app.route, @pytest.fixture, …)
    high   — none of the above; very likely genuinely dead
    """
    name = (row.get("function_name") or "")
    lname = name.lower()
    path = (row.get("path") or "")
    if name.startswith("__") and name.endswith("__"):
        return "low", "dunder — called implicitly by the runtime"
    if lname in _TEST_HOOK_NAMES or name.startswith(("test_", "_test")):
        return "low", "test hook/prefix — invoked by the test runner"
    if lname in {n.lower() for n in _ENTRY_POINT_NAMES}:
        return "low", "entry-point name — typically called externally"
    if lname in {n.lower() for n in _ANDROID_ENTRY_POINT_NAMES}:
        return "low", "framework entry point"
    if "override" in (row.get("modifiers") or []):
        return "low", "override — dispatched via its base declaration"
    if "/tests/" in path or "/test/" in path or path.endswith("conftest.py"):
        return "low", "test-tree file — commonly runner-invoked"
    if row.get("decorators"):
        return "medium", "decorated — decorators often add implicit callers"
    return "high", "no callers, no excluding signal"


_ANDROID_ENTRY_POINT_NAMES_CYPHER = "[" + ", ".join(
    f"'{n}'" for n in _ANDROID_ENTRY_POINT_NAMES
) + "]"
_JVM_LANGS_CYPHER = "['kotlin', 'java']"

def _markup_filter(alias: str) -> str:
    """Return a Cypher expression that excludes markup-file Function nodes.

    The CSS parser stores every selector (class/id/tag) as a Function node
    (tools/languages/css.py).  Those selectors are never "called", so each one
    becomes a false positive in find_dead_code without this filter.

    Critically, the CSS parser does *not* set a per-item ``lang`` field — the
    node gets ``lang = None`` rather than ``lang = 'css'``.  A lang-IN-list
    check would silently exclude *every* null-lang node because Cypher evaluates
    ``NOT (null IN ['css', 'html'])`` as ``null``, which is falsy in a WHERE
    clause.  Path extension is the null-safe discriminator: every CSS node has
    a path that ends in ``.css``.
    """
    return (
        f"NOT ({alias}.path ENDS WITH '.css'"
        f" OR {alias}.path ENDS WITH '.html'"
        f" OR {alias}.path ENDS WITH '.htm')"
    )

# Annotations whose presence means "something other than project code calls
# this": the Compose runtime, a test runner, the Hilt container, an annotation
# processor, or tooling. Pass as exclude_decorated_with when analysing an
# Android codebase. Matching is by substring (see find_dead_code), so bare
# names match annotations carrying arguments.
ANDROID_DECORATOR_PRESET = (
    "Composable", "Preview",
    "Test", "Before", "After", "BeforeEach", "AfterEach", "ParameterizedTest",
    "Inject", "Provides", "Binds", "HiltViewModel", "AndroidEntryPoint",
    "Dao", "Query", "Insert", "Update", "Delete", "Transaction", "TypeConverter",
    "JvmStatic", "Keep", "Serializable",
)


def _sanitize_depth(depth, default: int = 3) -> int:
    """Coerce and clamp a traversal depth before interpolating it into Cypher.

    The depth value ends up inside the query string (``[:CALLS*1..N]``), so it
    must be a plain bounded integer to prevent Cypher injection.
    """
    try:
        depth = int(depth)
    except (TypeError, ValueError):
        return default
    return max(1, min(depth, _MAX_TRAVERSAL_DEPTH))


def _levenshtein_distance(a: str, b: str) -> int:
    """Levenshtein distance for short identifiers (typo-tolerant name search)."""
    if len(a) < len(b):
        return _levenshtein_distance(b, a)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, c1 in enumerate(a):
        curr = [i + 1]
        for j, c2 in enumerate(b):
            curr.append(min(prev[j + 1] + 1, curr[j] + 1, prev[j] + (c1 != c2)))
        prev = curr
    return prev[-1]


def _normalize_identifier(s: str) -> str:
    """Lowercase and strip separator chars so camelCase / snake_case / spaces
    all compare on equal footing.

    Examples::

        _normalize_identifier('myFunction')    -> 'myfunction'
        _normalize_identifier('my_function')   -> 'myfunction'
        _normalize_identifier('my function')   -> 'myfunction'
        _normalize_identifier('MyFunc tion')   -> 'myfunction'
    """
    return s.lower().replace('_', '').replace(' ', '')


def summarize_kotlin_call_ambiguity(
    rows: List[Dict[str, Any]],
    limit: int = 20,
) -> Dict[str, Any]:
    """Summarize multi-target Kotlin function CALLS edges by callsite/name group."""
    groups: Dict[tuple, Dict[str, Any]] = {}
    for row in rows:
        key = (
            row.get("caller_path"),
            row.get("caller_line"),
            row.get("caller_end_line"),
            row.get("call_line"),
            row.get("full_call_name"),
            row.get("target_name"),
        )
        target = (
            row.get("target_path"),
            row.get("target_line"),
            row.get("target_context"),
        )
        group = groups.setdefault(
            key,
            {
                "caller_name": row.get("caller_name"),
                "caller_path": row.get("caller_path"),
                "caller_line": row.get("caller_line"),
                "caller_end_line": row.get("caller_end_line"),
                "call_line": row.get("call_line"),
                "full_call_name": row.get("full_call_name"),
                "target_name": row.get("target_name"),
                "args": row.get("args"),
                "targets": set(),
            },
        )
        group["targets"].add(target)

    ambiguous_groups = [
        {
            **{k: v for k, v in group.items() if k != "targets"},
            "targets": [
                {
                    "path": target_path,
                    "line_number": target_line,
                    "context": target_context,
                }
                for target_path, target_line, target_context in sorted(
                    group["targets"],
                    key=lambda target: (
                        str(target[0] or ""),
                        target[1] or 0,
                        str(target[2] or ""),
                    ),
                )
            ],
            "target_count": len(group["targets"]),
        }
        for group in groups.values()
        if len(group["targets"]) > 1
    ]
    ambiguous_groups.sort(
        key=lambda group: (
            -group["target_count"],
            str(group.get("caller_path") or ""),
            group.get("call_line") or 0,
            str(group.get("full_call_name") or ""),
        )
    )
    top_names = Counter(
        group.get("target_name")
        for group in ambiguous_groups
        if group.get("target_name")
    )
    return {
        "kotlin_fn_to_fn_edges": len(rows),
        "ambiguous_groups": len(ambiguous_groups),
        "ambiguous_edges": sum(group["target_count"] for group in ambiguous_groups),
        "top_names": [
            {"name": name, "groups": count}
            for name, count in top_names.most_common(limit)
        ],
        "examples": ambiguous_groups[:limit],
    }


class CodeFinder:
    """Module for finding relevant code snippets and analyzing relationships."""

    def __init__(self, db_manager: DatabaseManager):
        self.db_manager = db_manager
        self._lacks_native_fulltext = getattr(db_manager, 'get_backend_type', lambda: 'neo4j')() != 'neo4j'
        # asyncio.to_thread copies the calling context. A graph choice belongs
        # to that call, even when several tools share this CodeFinder (#1920).
        self._graph_context = ContextVar('cgc_active_graph', default=None)

    @property
    def driver(self):
        """Read driver for the active graph (set via graph_name params), or default.

        CodeFinder only reads. On Neo4j/Nornic every statement carries the
        current tool's time ceiling (core/read_timeout.py). Relate uses its
        native statement timeout; other backends keep their existing driver.
        """
        return read_driver(self.db_manager, self._graph_context.get())

    def _resolve_repo_scope(
        self,
        repo_path: Optional[str],
        graph_name: Optional[str] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Resolve a caller-supplied repo_path and report an ambiguous or unknown scope.

        Returns (resolved_path, warning_message). If the scope is valid or empty,
        warning_message is None. If the scope matches no indexed repository or is
        ambiguous, warning_message is populated and resolved_path remains unbroadened.
        """
        if not isinstance(repo_path, str):
            return repo_path, None

        candidate = repo_path.strip()
        if not candidate:
            return None, None

        active_graph = graph_name if graph_name is not None else self._graph_context.get()
        repos = self.list_indexed_repositories(graph_name=active_graph)
        indexed_roots = [
            str(repo.get("path", "")).strip().rstrip("/")
            for repo in repos
            if repo.get("path")
        ]
        indexed_names = sorted(
            set(
                str(repo.get("name") or Path(repo.get("path", "")).name)
                for repo in repos
                if repo.get("name") or repo.get("path")
            )
        )

        if Path(candidate).is_absolute():
            cand_posix = Path(candidate).as_posix().rstrip("/")
            is_valid = any(
                cand_posix == root
                or cand_posix.startswith(root + "/")
                or root.startswith(cand_posix + "/")
                for root in indexed_roots
            )
            if is_valid:
                return Path(candidate).as_posix(), None
            warning = f"repo_path '{candidate}' did not match any indexed repository (indexed: {indexed_names})"
            return Path(candidate).as_posix(), warning

        candidate_clean = candidate.rstrip("/")
        norm = candidate_clean.lower()
        matches: List[str] = []
        for repo in repos:
            raw_path = str(repo.get("path", "")).strip().rstrip("/")
            if not raw_path:
                continue
            repo_name = str(repo.get("name", "")).strip().lower()
            base_name = Path(raw_path).name.lower()
            path_lower = raw_path.lower()
            if (
                norm == repo_name
                or norm == base_name
                or norm == path_lower
                or path_lower.endswith("/" + norm)
            ):
                matches.append(raw_path)

        unique_matches = sorted(set(matches))
        if len(unique_matches) == 1:
            return unique_matches[0], None
        elif len(unique_matches) > 1:
            matched_names = []
            for m in unique_matches:
                for r in repos:
                    if str(r.get("path", "")).strip().rstrip("/") == m:
                        matched_names.append(r.get("name") or Path(m).name)
                        break
                else:
                    matched_names.append(Path(m).name)
            warning = f"repo_path '{candidate}' is ambiguous and matched multiple indexed repositories: {sorted(set(matched_names))}"
            return candidate, warning

        try:
            cwd_candidate = str((Path.cwd() / candidate_clean).resolve()).rstrip("/")
        except Exception:
            cwd_candidate = None

        if cwd_candidate and any(
            root == cwd_candidate
            or cwd_candidate.startswith(root + "/")
            or root.startswith(cwd_candidate + "/")
            for root in indexed_roots
        ):
            return cwd_candidate, None

        warning = f"repo_path '{candidate}' did not match any indexed repository (indexed: {indexed_names})"
        return candidate, warning

    def _normalize_repo_path_filter(self, repo_path: Optional[str]) -> Optional[str]:
        """Resolve a caller-supplied repo_path to the absolute path stored on indexed
        nodes, so that 'STARTS WITH $repo_path' filters actually match.

        Callers naturally pass whatever list_indexed_repositories()/list_graphs() just
        showed them — a bare repo name, or a relative path — but node.path is stored as
        the absolute filesystem path used at indexing time. Without this, any non-exact
        repo_path silently filters every result out with no error (see issue #1633).
        """
        resolved, _ = self._resolve_repo_scope(repo_path)
        return resolved

    def _repo_path_prefix(self, repo_path: Optional[str]) -> Optional[str]:
        return repository_directory_prefix(self._normalize_repo_path_filter(repo_path))

    def audit_kotlin_call_ambiguity(
        self,
        repo_path: Optional[str] = None,
        limit: int = 20,
    ) -> Dict[str, Any]:
        """Audit Kotlin function-to-function CALLS edges for multi-target callsites."""
        repo_path = self._repo_path_prefix(repo_path)
        repo_filter = "AND a.path STARTS WITH $repo_path" if repo_path else ""
        query = f"""
            MATCH (a:Function)-[r:CALLS|HEURISTIC_CALLS]->(b:Function)
            WHERE a.path ENDS WITH '.kt'
              AND b.path ENDS WITH '.kt'
              {repo_filter}
            RETURN a.name as caller_name,
                   a.path as caller_path,
                   a.line_number as caller_line,
                   a.end_line as caller_end_line,
                   r.line_number as call_line,
                   r.full_call_name as full_call_name,
                   b.name as target_name,
                   b.path as target_path,
                   b.line_number as target_line,
                   b.context as target_context,
                   r.args as args
        """
        with self.driver.session() as session:
            rows = session.run(query, repo_path=repo_path).data()
        return summarize_kotlin_call_ambiguity(rows, limit=limit)

    def format_query(self, find_by: Literal["Class", "Function"], fuzzy_search:bool, repo_path: Optional[str] = None) -> str:
        """Format the search query based on the search type and fuzzy search settings."""
        repo_filter = "AND node.path STARTS WITH $repo_path" if repo_path else ""
        if self._lacks_native_fulltext:
            # FalkorDB does not support CALL db.idx.fulltext.queryNodes.
            # Fall back to a pure Cypher CONTAINS/toLower match on node name.
            name_filter = "toLower(node.name) CONTAINS toLower($search_term)"
            return f"""
                MATCH (node:{find_by})
                WHERE {name_filter} {repo_filter}
                RETURN node.name as name, node.path as path, node.line_number as line_number,
                    node.source as source, node.docstring as docstring, node.is_dependency as is_dependency
                ORDER BY node.is_dependency ASC, node.name, node.path, node.line_number
                LIMIT $limit
            """
        return f"""
            CALL db.index.fulltext.queryNodes("code_search_index", $search_term) YIELD node, score
                WITH node, score
                WHERE node:{find_by} {'AND node.name CONTAINS $search_term' if not fuzzy_search else ''} {repo_filter}
                RETURN node.name as name, node.path as path, node.line_number as line_number,
                    node.source as source, node.docstring as docstring, node.is_dependency as is_dependency
                ORDER BY node.is_dependency ASC, score DESC, node.name, node.path, node.line_number
                LIMIT $limit
            """

    def _find_by_name_fuzzy_portable(
        self,
        label: Literal["Function", "Class"],
        search_term: str,
        edit_distance: int,
        repo_path: Optional[str],
        limit: int = 20,
    ) -> List[Dict]:
        """Fuzzy name match for backends without Lucene fuzzy syntax (Kùzu, FalkorDB, …).

        Compares both the raw query and its identifier-normalised form against each
        candidate name, taking the minimum distance.  This lets camelCase queries
        match snake_case stored names and vice-versa without inflating the distance.
        """
        if not search_term.strip():
            return []
        where_clause = "WHERE node.path STARTS WITH $repo_path" if repo_path else ""
        # Without a repo filter we must cap the candidate scan.  20 000 is enough to
        # cover any realistic single-repo codebase while keeping latency acceptable.
        limit_tail = "" if repo_path else " LIMIT 20000"
        params: Dict[str, Any] = {}
        if repo_path:
            params["repo_path"] = repo_path
        query = f"""
            MATCH (node:{label})
            {where_clause}
            RETURN node.name as name, node.path as path, node.line_number as line_number,
                node.source as source, node.docstring as docstring, node.is_dependency as is_dependency
            ORDER BY node.name, node.path, node.line_number
            {limit_tail}
        """
        with self.driver.session() as session:
            rows = session.run(query, **params).data()

        # Two query forms:
        #    q_raw  – lowercased original (e.g. "myFuncton" → "myfuncton")
        #    q_norm – separator-stripped  (e.g. "my_functon" → "myfuncton")
        # Using the minimum of both distances avoids the space-inflation bug where
        # the handler's replace('_', ' ') turns "my_functon" into "my functon",
        # which compares poorly against camelCase stored names.
        q_raw = search_term.lower()
        q_norm = _normalize_identifier(search_term)

        scored: List[tuple[int, Dict]] = []
        for row in rows:
            nm = row.get("name")
            if not isinstance(nm, str):
                continue
            nm_lower = nm.lower()
            nm_norm = _normalize_identifier(nm)
            d = min(
                _levenshtein_distance(q_raw, nm_lower),
                _levenshtein_distance(q_norm, nm_norm),
            )
            if d <= edit_distance:
                scored.append((d, row))
        scored.sort(key=lambda x: (bool(x[1].get("is_dependency")), x[0]))
        return [r for _, r in scored[:limit]]

    def find_by_function_name(
        self,
        search_term: str,
        fuzzy_search: bool,
        repo_path: Optional[str] = None,
        edit_distance: int = 2,
        limit: int = 20,
    ) -> List[Dict]:
        """Find functions by name matching."""
        repo_path = self._repo_path_prefix(repo_path)
        if not fuzzy_search:
            with self.driver.session() as session:
                result = session.run(f"""
                    MATCH (node:Function {{name: $name}})
                    {"WHERE node.path STARTS WITH $repo_path" if repo_path else ""}
                    RETURN node.name as name, node.path as path, node.line_number as line_number,
                           node.source as source, node.docstring as docstring, node.is_dependency as is_dependency
                    ORDER BY node.is_dependency ASC, node.path, node.line_number
                    LIMIT $limit
                """, name=search_term, repo_path=repo_path, limit=limit)
                return result.data()

        if self._lacks_native_fulltext:
            return self._find_by_name_fuzzy_portable(
                "Function", search_term, edit_distance, repo_path, limit
            )

        formatted_search_term = _lucene_query(search_term, edit_distance, field='name')
        if not formatted_search_term:
            return []
        with self.driver.session() as session:
            result = session.run(
                self.format_query("Function", fuzzy_search, repo_path),
                search_term=formatted_search_term,
                repo_path=repo_path, limit=limit,
            )
            return result.data()

    def find_by_class_name(
        self,
        search_term: str,
        fuzzy_search: bool,
        repo_path: Optional[str] = None,
        edit_distance: int = 2,
        limit: int = 20,
    ) -> List[Dict]:
        """Find classes by name matching."""
        repo_path = self._repo_path_prefix(repo_path)
        if not fuzzy_search:
            with self.driver.session() as session:
                result = session.run(f"""
                    MATCH (node:Class {{name: $name}})
                    {"WHERE node.path STARTS WITH $repo_path" if repo_path else ""}
                    RETURN node.name as name, node.path as path, node.line_number as line_number,
                           node.source as source, node.docstring as docstring, node.is_dependency as is_dependency
                    ORDER BY node.is_dependency ASC, node.path, node.line_number
                    LIMIT $limit
                """, name=search_term, repo_path=repo_path, limit=limit)
                return result.data()

        if self._lacks_native_fulltext:
            return self._find_by_name_fuzzy_portable(
                "Class", search_term, edit_distance, repo_path, limit
            )

        formatted_search_term = _lucene_query(search_term, edit_distance, field='name')
        if not formatted_search_term:
            return []
        with self.driver.session() as session:
            result = session.run(
                self.format_query("Class", fuzzy_search, repo_path),
                search_term=formatted_search_term,
                repo_path=repo_path, limit=limit,
            )
            return result.data()

    def find_by_variable_name(self, search_term: str, repo_path: Optional[str] = None, limit: int = 20) -> List[Dict]:
        """Find variables by name matching"""
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            result = session.run(f"""
                MATCH (v:Variable)
                WHERE v.name CONTAINS $search_term {"AND v.path STARTS WITH $repo_path" if repo_path else ""}
                RETURN v.name as name, v.path as path, v.line_number as line_number,
                       v.value as value, v.context as context, v.is_dependency as is_dependency
                ORDER BY v.is_dependency ASC, v.name, v.path, v.line_number
                LIMIT $limit
            """, search_term=search_term, repo_path=repo_path, limit=limit)
            
            return result.data()

    def find_by_content(self, search_term: str, repo_path: Optional[str] = None,
                        *, fuzzy_search: bool = False, edit_distance: int = 2, limit: int = 20) -> List[Dict]:
        """Find code by content matching in source or docstrings using the full-text index."""
        repo_path = self._repo_path_prefix(repo_path)
        if self._lacks_native_fulltext:
            return self._find_by_content_falkordb(search_term, repo_path, limit)
        search_term = _lucene_query(search_term, edit_distance if fuzzy_search else None)
        if not search_term:
            return []
        with self.driver.session() as session:
            result = session.run(f"""
                CALL db.index.fulltext.queryNodes("code_search_index", $search_term) YIELD node, score
                WITH node, score
                WHERE (node:Function OR node:Class OR node:Variable) {"AND node.path STARTS WITH $repo_path" if repo_path else ""}
                MATCH (node)<-[:CONTAINS]-(f:File)
                RETURN
                    CASE
                        WHEN node:Function THEN 'function'
                        WHEN node:Class THEN 'class'
                        ELSE 'variable'
                    END as type,
                    node.name as name, f.path as path,
                    node.line_number as line_number, node.source as source,
                    node.docstring as docstring, node.is_dependency as is_dependency
                ORDER BY node.is_dependency ASC, score DESC, node.name, node.path, node.line_number
                LIMIT $limit
            """, search_term=search_term, repo_path=repo_path, limit=limit)
            return result.data()

    def _find_by_content_falkordb(self, search_term: str, repo_path: Optional[str] = None, limit: int = 20) -> List[Dict]:
        """FalkorDB-compatible content search using pure Cypher CONTAINS matching.
        FalkorDB does not support CALL db.idx.fulltext.queryNodes, so we fall back
        to substring matching on name, source, and docstring fields."""
        all_results = []
        with self.driver.session() as session:
            repo_filter = "AND node.path STARTS WITH $repo_path" if repo_path else ""
            for label, type_name in [('Function', 'function'), ('Class', 'class')]:
                try:
                    result = session.run(f"""
                        MATCH (node:{label})
                        WHERE (toLower(node.name) CONTAINS toLower($search_term)
                            OR (node.source IS NOT NULL AND toLower(node.source) CONTAINS toLower($search_term))
                            OR (node.docstring IS NOT NULL AND toLower(node.docstring) CONTAINS toLower($search_term)))
                            {repo_filter}
                        RETURN
                            '{type_name}' as type,
                            node.name as name, node.path as path,
                            node.line_number as line_number, node.source as source,
                            node.docstring as docstring, node.is_dependency as is_dependency
                        ORDER BY node.is_dependency ASC, node.name, node.path, node.line_number
                        LIMIT $limit
                    """, search_term=search_term, repo_path=repo_path, limit=limit)
                    all_results.extend(result.data())
                except Exception:
                    logger.debug(f"FalkorDB content query failed for label {label}", exc_info=True)
        # Keep local rows ahead of dependency rows across both labels.
        all_results.sort(key=lambda row: bool(row.get("is_dependency")))
        return all_results[:limit]
    
    def find_by_module_name(self, search_term: str) -> List[Dict]:
        """Find modules by name matching"""
        with self.driver.session() as session:
            result = session.run("""
                MATCH (m:Module)
                WHERE m.name CONTAINS $search_term
                RETURN m.name as name, m.lang as lang
                ORDER BY m.name
                LIMIT 20
            """, search_term=search_term)
            return result.data()

    def find_imports(self, search_term: str) -> List[Dict]:
        """Find imported symbols (aliases or original names)."""
        with self.driver.session() as session:
            result = session.run("""
                MATCH (f:File)-[r:IMPORTS]->(m:Module)
                WHERE r.alias = $search_term OR r.imported_name = $search_term
                RETURN 
                    r.alias as alias, 
                    r.imported_name as imported_name, 
                    m.name as module_name, 
                    f.path as path, 
                    r.line_number as line_number
                ORDER BY f.path
                LIMIT 20
            """, search_term=search_term)
            return result.data()

    def find_related_code(
        self, user_query: str, fuzzy_search: bool, edit_distance: int,
        repo_path: Optional[str] = None, graph_name: Optional[str] = None,
        *, source_limit: int = 20, ranked_limit: int = 15,
    ) -> Dict[str, Any]:
        """Find code related to a query using multiple search strategies."""
        self._graph_context.set(graph_name)
        repo_path = self._normalize_repo_path_filter(repo_path)
        edit_distance = _sanitize_edit_distance(edit_distance)
        # The standard analyzer retains underscores inside identifiers. Escape
        # each whitespace token before appending its fuzzy modifier.
        if fuzzy_search and not self._lacks_native_fulltext:
            lucene_fuzzy_query = _lucene_query(user_query, edit_distance)
        else:
            lucene_fuzzy_query = user_query

        # Each database boundary constructs its query from the original text.
        name_lookup_q = user_query
        content_lookup_q = user_query

        results: Dict[str, Any] = {
            "query": lucene_fuzzy_query if fuzzy_search else user_query,
            "functions_by_name": self.find_by_function_name(
                name_lookup_q, fuzzy_search, repo_path, edit_distance, source_limit
            ),
            "classes_by_name": self.find_by_class_name(
                name_lookup_q, fuzzy_search, repo_path, edit_distance, source_limit
            ),
            "variables_by_name": self.find_by_variable_name(user_query, repo_path, source_limit),
            "content_matches": [],
        }
        try:
            results["content_matches"] = self.find_by_content(
                content_lookup_q, repo_path, fuzzy_search=fuzzy_search, edit_distance=edit_distance, limit=source_limit
            )
        except ReadQueryTimeout:
            raise
        except Exception as exc:
            results["content_error"] = str(exc)
            logger.warning("Content search failed; retaining name matches: %s", exc)
        
        all_results: List[Dict[str, Any]] = []
        
        for func in results["functions_by_name"]:
            func["search_type"] = "function_name"
            func["relevance_score"] = 0.9 if not func["is_dependency"] else 0.7
            all_results.append(func)
        
        for cls in results["classes_by_name"]:
            cls["search_type"] = "class_name"
            cls["relevance_score"] = 0.8 if not cls["is_dependency"] else 0.6
            all_results.append(cls)

        for var in results["variables_by_name"]:
            var["search_type"] = "variable_name"
            var["relevance_score"] = 0.7 if not var["is_dependency"] else 0.5
            all_results.append(var)
        
        for content in results["content_matches"]:
            content["search_type"] = "content"
            content["relevance_score"] = 0.6 if not content["is_dependency"] else 0.4
            all_results.append(content)
        
        all_results.sort(key=lambda x: x["relevance_score"], reverse=True)
        
        results["ranked_results"] = all_results[:ranked_limit]
        results["total_matches"] = len(all_results)
        
        return results
    
    def find_functions_by_argument(self, argument_name: str, path: Optional[str] = None, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find functions that take a specific argument name or type."""
        if path:
            path = Path(path).resolve().as_posix()
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            path_filter = "AND f.path = $path" if path else ""
            repo_filter = "AND f.path STARTS WITH $repo_path" if repo_path else ""
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"argument_name": argument_name, "repo_path": repo_path}
            if path:
                params["path"] = path
            if limit is not None:
                params["limit"] = limit

            # A WHERE attached to an OPTIONAL MATCH only constrains the
            # optional part — it can never filter f, so the original form
            # returned EVERY function for any search term. Filter f itself
            # after materializing the optional parameter match.
            query = f"""
                MATCH (f:Function)
                WHERE 1=1 {path_filter} {repo_filter}
                OPTIONAL MATCH (f)-[:HAS_PARAMETER]->(p:Parameter {{name: $argument_name}})
                WITH DISTINCT f, p
                WHERE p IS NOT NULL
                   OR (f.arg_types IS NOT NULL AND $argument_name IN f.arg_types)
                RETURN DISTINCT f.name AS function_name, f.path AS path,
                       f.line_number AS line_number, f.docstring AS docstring,
                       f.is_dependency AS is_dependency
                ORDER BY is_dependency ASC, path, line_number, function_name, docstring
                {limit_clause}
            """
            result = session.run(query, **params)
            return result.data()

    def find_functions_by_decorator(self, decorator_name: str, path: Optional[str] = None, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find functions that have a specific decorator applied to them.

        Decorators are stored as written in the source, e.g. ``@app.route("/x")``.
        ``app.route`` and ``@app.route`` match every use of that decorator, with or
        without arguments; the full text matches only that exact use.
        """
        name = decorator_name.strip().removeprefix("@").strip()
        if not name:
            return []
        if path:
            path = Path(path).resolve().as_posix()
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            path_filter = "AND f.path = $path" if path else ""
            repo_filter = "AND f.path STARTS WITH $repo_path" if repo_path else ""
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params: Dict[str, Any] = {}
            if repo_path:
                params["repo_path"] = repo_path
            if path:
                params["path"] = path
            if limit is not None:
                params["limit"] = limit
            # String literals, not $params: KùzuDB and LadybugDB crash when a
            # parameter is bound inside a list predicate (see find_dead_code).
            literal = _cypher_str(name)
            query = f"""
                MATCH (f:Function)
                WHERE ANY(d IN f.decorators WHERE d = '@{literal}' OR d STARTS WITH '@{literal}('
                          OR d = '{literal}' OR d STARTS WITH '{literal}(') {path_filter} {repo_filter}
                RETURN f.name AS function_name, f.path AS path, f.line_number AS line_number,
                       f.docstring AS docstring, f.is_dependency AS is_dependency, f.decorators AS decorators
                ORDER BY is_dependency ASC, path, line_number, function_name, docstring
                {limit_clause}
            """
            result = session.run(query, **params)
            return result.data()
    
    def who_calls_function(self, function_name: str, path: Optional[str] = None, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find callers of a function or class constructor using CALLS relationships with improved matching"""
        if path:
            path = Path(path).resolve().as_posix()
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND caller.path STARTS WITH $repo_path" if repo_path else ""
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"function_name": function_name, "repo_path": repo_path}
            if limit is not None:
                params["limit"] = limit
            if path:
                params["path"] = path
                result = session.run(f"""
                    MATCH (caller)-[call_edge:CALLS|HEURISTIC_CALLS]->(target {{name: $function_name, path: $path}})
                    WHERE (target:Function OR target:Class) AND (caller:Function OR caller:Class OR caller:File) {repo_filter}
                    OPTIONAL MATCH (caller_file:File)-[:CONTAINS]->(caller)
                    RETURN
                        caller.name as caller_function,
                        COALESCE(caller.path, caller_file.path) as caller_file_path,
                        caller.line_number as caller_line_number,
                        call_edge.line_number as call_line_number,
                        call_edge.args as call_args,
                        caller.is_dependency as caller_is_dependency,
                        target.path as target_file_path,
                        min(call_edge.args_key) as call_args_key
                    ORDER BY caller_is_dependency ASC, caller_file_path, caller_line_number,
                             caller_function, target_file_path, call_line_number, call_args_key
                    {limit_clause}
                """, **params)
            else:
                result = session.run(f"""
                    MATCH (caller)-[call_edge:CALLS|HEURISTIC_CALLS]->(target {{name: $function_name}})
                    WHERE (target:Function OR target:Class) AND (caller:Function OR caller:Class OR caller:File) {repo_filter}
                    OPTIONAL MATCH (caller_file:File)-[:CONTAINS]->(caller)
                    RETURN
                        caller.name as caller_function,
                        COALESCE(caller.path, caller_file.path) as caller_file_path,
                        caller.line_number as caller_line_number,
                        call_edge.line_number as call_line_number,
                        call_edge.args as call_args,
                        caller.is_dependency as caller_is_dependency,
                        target.path as target_file_path,
                        min(call_edge.args_key) as call_args_key
                    ORDER BY caller_is_dependency ASC, caller_file_path, caller_line_number,
                             caller_function, target_file_path, call_line_number, call_args_key
                    {limit_clause}
                """, **params)
            results = result.data()
            for row in results:
                row.pop("call_args_key", None)
            return results
    
    def what_does_function_call(self, function_name: str, path: Optional[str] = None, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find functions and class constructors a specific function calls using CALLS relationships"""
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"function_name": function_name, "repo_path": repo_path}
            if limit is not None:
                params["limit"] = limit
            if path:
                # Convert path to absolute path
                absolute_file_path = Path(path).resolve().as_posix()
                params["absolute_file_path"] = absolute_file_path
                result = session.run(f"""
                    MATCH (caller:Function {{name: $function_name, path: $absolute_file_path}})
                    MATCH (caller)-[call_edge:CALLS|HEURISTIC_CALLS]->(called)
                    WHERE (called:Function OR called:Class)
                      AND (called.path STARTS WITH $repo_path OR $repo_path IS NULL)
                    OPTIONAL MATCH (called_file:File)-[:CONTAINS]->(called)
                    RETURN
                        called.name as called_function,
                        called.path as called_file_path,
                        called.line_number as called_line_number,
                        called.docstring as called_docstring,
                        called.is_dependency as called_is_dependency,
                        call_edge.line_number as call_line_number,
                        call_edge.args as call_args,
                        call_edge.full_call_name as full_call_name,
                        min(call_edge.args_key) as call_args_key
                    ORDER BY called_is_dependency ASC, called_function, called_file_path, called_line_number,
                             call_line_number, full_call_name, called_docstring, call_args_key
                    {limit_clause}
                """, **params)
            else:
                result = session.run(f"""
                    MATCH (caller:Function {{name: $function_name}})-[call_edge:CALLS|HEURISTIC_CALLS]->(called)
                    WHERE (called:Function OR called:Class)
                      AND (called.path STARTS WITH $repo_path OR $repo_path IS NULL)
                    OPTIONAL MATCH (called_file:File)-[:CONTAINS]->(called)
                    RETURN
                        called.name as called_function,
                        called.path as called_file_path,
                        called.line_number as called_line_number,
                        called.docstring as called_docstring,
                        called.is_dependency as called_is_dependency,
                        call_edge.line_number as call_line_number,
                        call_edge.args as call_args,
                        call_edge.full_call_name as full_call_name,
                        min(call_edge.args_key) as call_args_key
                    ORDER BY called_is_dependency ASC, called_function, called_file_path, called_line_number,
                             call_line_number, full_call_name, called_docstring, call_args_key
                    {limit_clause}
                """, **params)
            results = result.data()
            for row in results:
                row.pop("call_args_key", None)
            return results
    
    def _local_js_imports(self, session, target: str, repo_path: Optional[str]) -> List[str]:
        """``importer path|specifier`` of each relative JS/TS import that reaches the file ``target`` names.

        The graph keeps a JS/TS specifier as written ('./pages/Home'), so it never equals
        the file's own name or path. Resolving it per query, instead of storing the result,
        means that adding or moving a file cannot leave a stale link.

        shortcut: relative specifiers only, tsconfig ``paths`` aliases ('@/pages/Home') need the
        project's config; add them here once it is indexed.
        """
        from .indexing.resolution.javascript_import_targets import EXTENSIONS, JavascriptImportTargets
        from .indexing.resolution.python_import_targets import _resolved_posix

        def importable_names(path: str) -> List[str]:
            """The path itself, without its extension, and its directory for an index file."""
            stem = next((path[:-len(ext)] for ext in (*EXTENSIONS, ".vue", ".svelte") if path.endswith(ext)), path)
            return [path, stem] + ([stem[:-len("/index")]] if stem.endswith("/index") else [])

        if target.startswith("."):
            return []  # a specifier as written, which the Module name already matches
        target = "/" + Path(target).as_posix().strip("/")
        name = importable_names(target)[-1].rpartition("/")[2]
        if not name:
            return []

        # Every file sharing the name, so that a specifier picks between Home.ts and Home/index.ts.
        repo_filter = "AND file.path STARTS WITH $repo_path" if repo_path else ""
        paths = [row["path"] for row in session.run(f"""
            MATCH (file:File)
            WHERE (file.path ENDS WITH $whole_name OR file.path CONTAINS $file_stem OR file.path CONTAINS $index_file) {repo_filter}
            RETURN file.path as path
        """, whole_name=f"/{name}", file_stem=f"/{name}.", index_file=f"/{name}/index.", repo_path=repo_path).data()]
        targets = {path for path in paths if any(n.endswith(target) for n in importable_names(path))}
        if not targets:
            return []

        # './Home', './Home.js', './Home/index'; an index file is also '.', '..' or './index' from nearby.
        index_filter = ""
        if any(len(importable_names(path)) == 3 for path in targets):
            index_filter = "OR module.name ENDS WITH '.' OR module.name ENDS WITH './' OR module.name CONTAINS './index'"
        rows = session.run(f"""
            MATCH (file:File)-[:IMPORTS]->(module:Module)
            WHERE module.name STARTS WITH '.' AND (module.name CONTAINS $name {index_filter}) {repo_filter}
            RETURN DISTINCT file.path as path, module.name as specifier
        """, name=f"/{name}", repo_path=repo_path).data()
        # Only the path matters to module(); the language just admits the file.
        resolver = JavascriptImportTargets({"path": path, "lang": "typescript"} for path in paths)
        reached = {_resolved_posix(path) for path in targets}

        @lru_cache(maxsize=None)
        def reaches_target(directory: str, specifier: str) -> bool:
            # Sibling files resolve a specifier alike; a shared module can have thousands of importers.
            return resolver.module(f"{directory}/_", specifier) in reached

        return [
            f"{row['path']}|{row['specifier']}" for row in rows
            if row["path"].endswith((*EXTENSIONS, ".vue", ".svelte"))
            and reaches_target(row["path"].rpartition("/")[0], row["specifier"])
        ]

    def who_imports_module(self, module_name: str, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find what files import a specific module using IMPORTS relationships"""
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND file.path STARTS WITH $repo_path" if repo_path else ""
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"module_name": module_name, "repo_path": repo_path}
            local_filter = ""
            if local_imports := self._local_js_imports(session, module_name, repo_path):
                local_filter = "OR (file.path + '|' + module.name) IN $local_imports"
                params["local_imports"] = local_imports
            if limit is not None:
                params["limit"] = limit
            result = session.run(f"""
                MATCH (file:File)-[imp:IMPORTS]->(module:Module)
                WHERE (module.name = $module_name OR module.full_import_name CONTAINS $module_name {local_filter}) {repo_filter}
                OPTIONAL MATCH (repo:Repository)-[:CONTAINS]->(file)
                WITH file, repo, COLLECT({{
                    imported_module: module.name,
                    import_alias: imp.alias,
                    full_import_name: module.full_import_name
                }}) AS imports
                RETURN
                    file.name AS file_name,
                    file.path AS path,
                    file.relative_path AS file_relative_path,
                    file.is_dependency AS file_is_dependency,
                    repo.name AS repository_name,
                    imports
                ORDER BY file_is_dependency ASC, path, repository_name, file_name, file_relative_path
                {limit_clause}
            """, **params)
            
            return result.data()
    
    def who_modifies_variable(self, variable_name: str, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find what functions contain or modify a specific variable"""
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND container.path STARTS WITH $repo_path" if repo_path else ""
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"variable_name": variable_name, "repo_path": repo_path}
            if limit is not None:
                params["limit"] = limit
            result = session.run(f"""
                MATCH (var:Variable {{name: $variable_name}})
                MATCH (container)-[:CONTAINS]->(var)
                WHERE (container:Function OR container:Class OR container:File) {repo_filter}
                OPTIONAL MATCH (file:File)-[:CONTAINS]->(container)
                RETURN DISTINCT
                    CASE 
                        WHEN container:Function THEN container.name
                        WHEN container:Class THEN container.name
                        ELSE 'file_level'
                    END as container_name,
                    CASE 
                        WHEN container:Function THEN 'function'
                        WHEN container:Class THEN 'class'
                        ELSE 'file'
                    END as container_type,
                    COALESCE(container.path, file.path) as path,
                    container.line_number as container_line_number,
                    var.line_number as variable_line_number,
                    var.value as variable_value,
                    var.context as variable_context,
                    COALESCE(container.is_dependency, file.is_dependency, false) as is_dependency
                ORDER BY is_dependency ASC, path, variable_line_number, container_line_number,
                         container_type, container_name, variable_context, variable_value
                {limit_clause}
            """, **params)
            
            return result.data()
    
    def find_class_hierarchy(self, class_name: str, path: Optional[str] = None, repo_path: Optional[str] = None) -> Dict[str, Any]:
        """Find class inheritance relationships using INHERITS relationships"""
        if path:
            path = Path(path).resolve().as_posix()
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND parent.path STARTS WITH $repo_path" if repo_path else ""
            if path:
                match_clause = "MATCH (child:Class {name: $class_name, path: $path})"
            else:
                match_clause = "MATCH (child:Class {name: $class_name})"

            parents_query = f"""
                {match_clause}
                MATCH (child)-[:INHERITS]->(parent:Class)
                WHERE 1=1 {repo_filter}
                OPTIONAL MATCH (parent_file:File)-[:CONTAINS]->(parent)
                RETURN DISTINCT
                    parent.name as parent_class,
                    parent.path as parent_file_path,
                    parent.line_number as parent_line_number,
                    parent.docstring as parent_docstring,
                    parent.is_dependency as parent_is_dependency
                ORDER BY parent_is_dependency ASC, parent_class
            """
            parents_result = session.run(parents_query, class_name=class_name, path=path, repo_path=repo_path)
            
            repo_filter_child = "AND grandchild.path STARTS WITH $repo_path" if repo_path else ""
            children_query = f"""
                {match_clause}
                MATCH (grandchild:Class)-[:INHERITS]->(child)
                WHERE 1=1 {repo_filter_child}
                OPTIONAL MATCH (child_file:File)-[:CONTAINS]->(grandchild)
                RETURN DISTINCT
                    grandchild.name as child_class,
                    grandchild.path as child_file_path,
                    grandchild.line_number as child_line_number,
                    grandchild.docstring as child_docstring,
                    grandchild.is_dependency as child_is_dependency
                ORDER BY child_is_dependency ASC, child_class
            """
            children_result = session.run(children_query, class_name=class_name, path=path, repo_path=repo_path)
            
            repo_filter_method = "WHERE method.path STARTS WITH $repo_path" if repo_path else ""
            methods_query = f"""
                {match_clause}
                MATCH (child)-[:CONTAINS]->(method:Function)
                {repo_filter_method}
                RETURN DISTINCT
                    method.name as method_name,
                    method.path as method_file_path,
                    method.line_number as method_line_number,
                    method.args as method_args,
                    method.docstring as method_docstring,
                    method.is_dependency as method_is_dependency
                ORDER BY method_is_dependency ASC, method_line_number
            """
            methods_result = session.run(methods_query, class_name=class_name, path=path, repo_path=repo_path)
            
            return {
                "class_name": class_name,
                "parent_classes": parents_result.data(),
                "child_classes": children_result.data(),
                "methods": methods_result.data()
            }
    
    def find_function_overrides(self, function_name: str, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find all implementations of a function across different classes"""
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND class.path STARTS WITH $repo_path" if repo_path else ""
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"function_name": function_name, "repo_path": repo_path}
            if limit is not None:
                params["limit"] = limit
            result = session.run(f"""
                MATCH (class:Class)-[:CONTAINS]->(func:Function {{name: $function_name}})
                WHERE 1=1 {repo_filter}
                OPTIONAL MATCH (file:File)-[:CONTAINS]->(class)
                RETURN DISTINCT
                    class.name as class_name,
                    class.path as class_file_path,
                    func.name as function_name,
                    func.line_number as function_line_number,
                    func.args as function_args,
                    func.docstring as function_docstring,
                    func.is_dependency as is_dependency,
                    file.name as file_name
                ORDER BY is_dependency ASC, class_name, class_file_path, function_line_number,
                         file_name, function_docstring
                {limit_clause}
            """, **params)
            
            return result.data()
    
    def find_dead_code(self, exclude_decorated_with: Optional[List[str]] = None, repo_path: Optional[str] = None, graph_name: str = None, limit: Optional[int] = None, include_low_confidence: bool = False) -> Dict[str, Any]:
        self._graph_context.set(graph_name)
        """Find potentially unused functions (not called by other functions in the project), optionally excluding those with specific decorators.

        Returns `potentially_unused_functions` (at most `limit` rows, all of
        them when `limit` is None) alongside `total_count`, the full number
        of matches before paging. Ordering is by path then line number, so a
        limited result is a path-ordered prefix and clusters in the first few
        files rather than sampling the codebase -- callers wanting a
        representative sample should request the full set and sample
        themselves.
        """
        repo_path = self._repo_path_prefix(repo_path)
        if exclude_decorated_with is None:
            exclude_decorated_with = []

        with self.driver.session() as session:
            params: Dict[str, Any] = {}
            if repo_path:
                params["repo_path"] = repo_path
            repo_filter = "AND func.path STARTS WITH $repo_path" if repo_path else ""
            decorator_filter = ""
            if exclude_decorated_with:
                # Keep string literals rather than $params inside ANY(...):
                # KùzuDB and LadybugDB crash in parsed_parameter_expression.h
                # when binding parameters inside list predicates.
                any_conditions = " AND ".join(
                    f"NOT ANY(d IN func.decorators WHERE d CONTAINS '{_cypher_str(p)}')"
                    for p in exclude_decorated_with
                )
                decorator_filter = f"AND {any_conditions}"
            func_ignore = cypher_path_not_under_ignore_dirs("func.path")
            caller_ignore = cypher_path_not_under_ignore_dirs("caller.path")
            
            query = f"""
                MATCH (func:Function)
                WHERE func.is_dependency = false {repo_filter} {func_ignore}
                  AND {_markup_filter('func')}
                  AND NOT toLower(func.name) IN {_ENTRY_POINT_NAMES_CYPHER}
                  AND NOT (
                        func.lang IN {_JVM_LANGS_CYPHER}
                        AND toLower(func.name) IN {_ANDROID_ENTRY_POINT_NAMES_CYPHER}
                      )
                  AND NOT (
                        func.modifiers IS NOT NULL
                        AND 'override' IN func.modifiers
                      )
                  AND func.name <> '<module>'
                  AND NOT (func.name STARTS WITH '__' AND func.name ENDS WITH '__')
                  AND NOT func.name STARTS WITH '_test'
                  AND NOT func.name STARTS WITH 'test_'
                  {decorator_filter}
                WITH func
                OPTIONAL MATCH (caller)-[:CALLS|HEURISTIC_CALLS]->(func)
                WHERE (caller.is_dependency IS NULL OR caller.is_dependency = false)
                  {caller_ignore}
                WITH func, count(caller) as caller_count
                WHERE caller_count = 0
                OPTIONAL MATCH (file:File)-[:CONTAINS]->(func)
                RETURN
                    func.name as function_name,
                    func.path as path,
                    func.line_number as line_number,
                    func.docstring as docstring,
                    func.context as context,
                    func.decorators as decorators,
                    func.modifiers as modifiers,
                    file.name as file_name
                ORDER BY func.path, func.line_number, func.name
            """

            result = session.run(query, **params)
            rows = result.data()

            # The query is deliberately unbounded and the page is taken here,
            # so total_count is the true number of dead functions rather than
            # the size of the page. A `LIMIT 50` inside the query applied
            # *after* the decorator filter instead, which made
            # exclude_decorated_with look inert: excluded rows were backfilled
            # by the next ones in path order and the count came back 50 either
            # way (#1606).
            for row in rows:
                confidence, reason = _classify_dead_code_confidence(row)
                row["confidence"] = confidence
                row["confidence_reason"] = reason

            if include_low_confidence:
                # The main query hard-excludes categories that are almost
                # always false positives (dunders, test hooks, entry-point
                # names, overrides). --show-all reintroduces them as
                # low-confidence rows instead of leaving them invisible
                # (#1332).
                low_query = f"""
                    MATCH (func:Function)
                    WHERE func.is_dependency = false {repo_filter} {func_ignore}
                      AND {_markup_filter('func')}
                      AND func.name <> '<module>'
                      AND (
                            toLower(func.name) IN {_ENTRY_POINT_NAMES_CYPHER}
                            OR (func.lang IN {_JVM_LANGS_CYPHER}
                                AND toLower(func.name) IN {_ANDROID_ENTRY_POINT_NAMES_CYPHER})
                            OR (func.modifiers IS NOT NULL AND 'override' IN func.modifiers)
                            OR (func.name STARTS WITH '__' AND func.name ENDS WITH '__')
                            OR func.name STARTS WITH '_test'
                            OR func.name STARTS WITH 'test_'
                          )
                      {decorator_filter}
                    WITH func
                    OPTIONAL MATCH (caller)-[:CALLS|HEURISTIC_CALLS]->(func)
                    WHERE (caller.is_dependency IS NULL OR caller.is_dependency = false)
                      {caller_ignore}
                    WITH func, count(caller) as caller_count
                    WHERE caller_count = 0
                    OPTIONAL MATCH (file:File)-[:CONTAINS]->(func)
                    RETURN
                        func.name as function_name,
                        func.path as path,
                        func.line_number as line_number,
                        func.docstring as docstring,
                        func.context as context,
                        func.decorators as decorators,
                        func.modifiers as modifiers,
                        file.name as file_name
                    ORDER BY func.path, func.line_number, func.name
                """
                low_rows = session.run(low_query, **params).data()
                for row in low_rows:
                    confidence, reason = _classify_dead_code_confidence(row)
                    # Everything the main query excluded is low by construction,
                    # but reuse the classifier so the reason strings match.
                    row["confidence"] = "low" if confidence == "high" else confidence
                    row["confidence_reason"] = reason
                rows = rows + low_rows
                rows.sort(key=lambda r: (str(r.get("path") or ""), r.get("line_number") or 0, str(r.get("function_name") or "")))

            total_count = len(rows)
            confidence_counts = {"high": 0, "medium": 0, "low": 0}
            for row in rows:
                confidence_counts[row.get("confidence", "high")] += 1
            page = rows[:limit] if limit else rows

            return {
                "potentially_unused_functions": page,
                "total_count": total_count,
                "confidence_counts": confidence_counts,
                "note": "These functions might be unused, but could be entry points, callbacks, or called dynamically"
            }
    
    def export_diagram_edges(self, level: str = "file", repo_path: Optional[str] = None, limit: Optional[int] = 300) -> Dict[str, Any]:
        """Edges for a Mermaid/DOT export (#1287).

        level="file": File -[IMPORTS]-> Module dependencies.
        level="call": Function -[CALLS]-> Function within the repo.

        Returns {"edges": [(src, dst), ...], "total_count": n, "truncated": bool}
        — the cap is reported, never silent.
        """
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            if level == "call":
                repo_filter = "AND caller.path STARTS WITH $repo_path" if repo_path else ""
                query = f"""
                    MATCH (caller:Function)-[:CALLS]->(callee:Function)
                    WHERE caller.is_dependency = false AND callee.is_dependency = false
                      AND caller.name <> '<module>' AND callee.name <> '<module>'
                      {repo_filter}
                    RETURN DISTINCT caller.name AS src, callee.name AS dst
                    ORDER BY src, dst
                """
            else:
                repo_filter = "AND file.path STARTS WITH $repo_path" if repo_path else ""
                query = f"""
                    MATCH (file:File)-[:IMPORTS]->(module:Module)
                    WHERE file.is_dependency = false {repo_filter}
                    RETURN DISTINCT file.relative_path AS src_rel, file.name AS src_name,
                                    module.name AS dst
                    ORDER BY src_rel, dst
                """
            params = {"repo_path": repo_path} if repo_path else {}
            rows = session.run(query, **params).data()

        if level == "call":
            edges = [(r["src"], r["dst"]) for r in rows if r.get("src") and r.get("dst")]
        else:
            edges = [
                ((r.get("src_rel") or r.get("src_name") or ""), r["dst"])
                for r in rows
                if (r.get("src_rel") or r.get("src_name")) and r.get("dst")
            ]
        total = len(edges)
        truncated = limit is not None and total > limit
        if truncated:
            edges = edges[:limit]
        return {"edges": edges, "total_count": total, "truncated": truncated}

    def find_all_callers(self, function_name: str, path: Optional[str] = None, repo_path: Optional[str] = None, depth: int = 3) -> List[Dict]:
        from .bounded_calls import CallTraversal, traversal_budget
        with self.driver.session() as session:
            return CallTraversal(session, self._repo_path_prefix(repo_path), min(500, traversal_budget())).transitive(
                function_name, Path(path).as_posix() if path else None, True, _sanitize_depth(depth))

    def find_all_callees(self, function_name: str, path: Optional[str] = None, repo_path: Optional[str] = None, depth: int = 3) -> List[Dict]:
        from .bounded_calls import CallTraversal, traversal_budget
        with self.driver.session() as session:
            return CallTraversal(session, self._repo_path_prefix(repo_path), min(500, traversal_budget())).transitive(
                function_name, Path(path).as_posix() if path else None, False, _sanitize_depth(depth))

    def find_function_call_chain(self, start_function: str, end_function: str, max_depth: int = 5, start_file: Optional[str] = None, end_file: Optional[str] = None, repo_path: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
        """Find call chains between two functions"""
        from .bounded_calls import CallTraversal, traversal_budget

        if start_file:
            start_file = Path(start_file).resolve().as_posix()
        if end_file:
            end_file = Path(end_file).resolve().as_posix()
        with self.driver.session() as session:
            return CallTraversal(session, self._repo_path_prefix(repo_path), traversal_budget()).chains(
                start_function, end_function, _sanitize_depth(max_depth), start_file, end_file, limit or 500)

    def find_by_type(self, element_type: str, limit: int = 50) -> List[Dict]:
        """Find all elements of a specific type (Function, Class, File, Module)."""
        # Map input type to node label
        type_map = {
            "function": "Function",
            "class": "Class",
            "file": "File",
            "module": "Module",
            "interface": "Interface",
            "trait": "Trait",
            "struct": "Struct",
            "enum": "Enum",
        }
        label = type_map.get(element_type.lower())
        
        if not label:
            return []
            
        with self.driver.session() as session:
            if label == "File":
                query = f"""
                    MATCH (n:File)
                    RETURN n.name as name, n.path as path, n.is_dependency as is_dependency
                    ORDER BY n.path
                    LIMIT $limit
                """
            elif label == "Module":
                query = f"""
                    MATCH (n:Module)
                    RETURN n.name as name, n.name as path, false as is_dependency
                    ORDER BY n.name
                    LIMIT $limit
                """
            else:
                query = f"""
                    MATCH (n:{label})
                    RETURN n.name as name, n.path as path, n.line_number as line_number, n.is_dependency as is_dependency
                    ORDER BY is_dependency ASC, name
                    LIMIT $limit
                """
            
            result = session.run(query, limit=limit)
            return result.data()
    
    def find_module_dependencies(self, module_name: str, repo_path: Optional[str] = None) -> Dict[str, Any]:
        """Find all dependencies and dependents of a module.

        ``importers`` and ``imports`` are each cut at the ``module_deps`` result limit;
        ``importers_truncated`` / ``imports_truncated`` say which of them was cut.
        """
        repo_path = self._repo_path_prefix(repo_path)
        limit = get_tool_result_limit("module_deps")

        def cut(importers: List[Dict], imports: List[Dict]) -> Dict[str, Any]:
            return {
                "module_name": module_name,
                "importers": importers[:limit],
                "imports": imports[:limit],
                "result_limit": limit,
                "importers_truncated": len(importers) > limit,
                "imports_truncated": len(imports) > limit,
            }

        with self.driver.session() as session:
            repo_filter = "AND file.path STARTS WITH $repo_path" if repo_path else ""
            backend = getattr(self.db_manager, "get_backend_type", lambda: "")()
            params = {"module_name": module_name, "repo_path": repo_path, "limit": limit + 1}
            local_filter = local_target_filter = ""
            if local_imports := self._local_js_imports(session, module_name, repo_path):
                local_filter = "OR (file.path + '|' + module.name) IN $local_imports"
                local_target_filter = "OR (file.path + '|' + target_module.name) IN $local_imports"
                params["local_imports"] = local_imports

            # KuzuDB is stricter about OPTIONAL MATCH variable scoping, and nested
            # repository ownership is already represented in the file path.
            if backend == "kuzudb":
                importers_result = session.run(f"""
                    MATCH (file:File)-[imp:IMPORTS]->(module:Module)
                    WHERE (module.name = $module_name OR module.full_import_name CONTAINS $module_name {local_filter}) {repo_filter}
                    RETURN DISTINCT
                        file.path as importer_file_path,
                        imp.line_number as import_line_number,
                        file.is_dependency as file_is_dependency,
                        '' as repository_name
                    ORDER BY file_is_dependency ASC, importer_file_path, import_line_number
                    LIMIT $limit
                """, **params)

                imports_result = session.run(f"""
                    MATCH (file:File)-[:IMPORTS]->(target_module:Module)
                    WHERE (target_module.name = $module_name OR target_module.full_import_name CONTAINS $module_name {local_target_filter}) {repo_filter}
                    WITH file, target_module
                    MATCH (file)-[imp:IMPORTS]->(other_module:Module)
                    WHERE other_module.name <> target_module.name
                    RETURN DISTINCT
                        other_module.name as imported_module,
                        imp.alias as import_alias
                    ORDER BY imported_module, import_alias
                    LIMIT $limit
                """, **params)

                return cut(importers_result.data(), imports_result.data())

            # Find files that import this module (who imports this module)
            importers_result = session.run(f"""
                MATCH (file:File)-[imp:IMPORTS]->(module:Module)
                WHERE (module.name = $module_name {local_filter}) {repo_filter}
                OPTIONAL MATCH (repo:Repository)-[:CONTAINS]->(file)
                RETURN DISTINCT
                    file.path as importer_file_path,
                    imp.line_number as import_line_number,
                    file.is_dependency as file_is_dependency,
                    repo.name as repository_name
                ORDER BY file_is_dependency ASC, importer_file_path, import_line_number, repository_name
                LIMIT $limit
            """, **params)
            
            # Find modules that are imported by files that also import the target module
            # This helps understand what this module is typically used with
            imports_result = session.run(f"""
                MATCH (file:File)-[:IMPORTS]->(target_module:Module)
                WHERE (target_module.name = $module_name {local_target_filter}) {repo_filter}
                MATCH (file)-[imp:IMPORTS]->(other_module:Module)
                WHERE other_module <> target_module
                RETURN DISTINCT
                    other_module.name as imported_module,
                    imp.alias as import_alias
                ORDER BY imported_module, import_alias
                LIMIT $limit
            """, **params)
            
            return cut(importers_result.data(), imports_result.data())
    
    def find_variable_usage_scope(self, variable_name: str, path: Optional[str] = None, repo_path: Optional[str] = None) -> Dict[str, Any]:
        """Find the scope and usage patterns of a variable, optional file path filtering"""
        if path:
            path = Path(path).as_posix()
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND var.path STARTS WITH $repo_path" if repo_path else ""
            path_filter = "(var.path ENDS WITH $path OR var.path = $path)" if path else "1=1"

            # Two-pass approach for KuzuDB compatibility (doesn't support
            # OPTIONAL MATCH referencing variables bound in a prior MATCH).
            # Pass 1: variables WITH a container
            contained = session.run(f"""
                MATCH (container)-[:CONTAINS]->(var:Variable {{name: $variable_name}})
                WHERE {path_filter} {repo_filter}
                RETURN DISTINCT
                    var.name as variable_name,
                    var.value as variable_value,
                    var.line_number as line_number,
                    var.context as context,
                    var.path as path,
                    CASE
                        WHEN container:Function THEN 'function'
                        WHEN container:Class THEN 'class'
                        ELSE 'module'
                    END as scope_type,
                    CASE
                        WHEN container:Function THEN container.name
                        WHEN container:Class THEN container.name
                        ELSE 'module_level'
                    END as scope_name,
                    var.is_dependency as is_dependency
            """, variable_name=variable_name, path=path, repo_path=repo_path)
            instances = contained.data()

            # Pass 2: variables WITHOUT any container (module-level)
            try:
                orphaned = session.run(f"""
                    MATCH (var:Variable {{name: $variable_name}})
                    WHERE {path_filter} {repo_filter}
                      AND NOT ()-[:CONTAINS]->(var)
                    RETURN DISTINCT
                        var.name as variable_name,
                        var.value as variable_value,
                        var.line_number as line_number,
                        var.context as context,
                        var.path as path,
                        'module' as scope_type,
                        'module_level' as scope_name,
                        var.is_dependency as is_dependency
                """, variable_name=variable_name, path=path, repo_path=repo_path)
                instances.extend(orphaned.data())
            except Exception:
                pass

            instances.sort(key=lambda r: (
                r.get("is_dependency") or False,
                r.get("path") or "",
                r.get("line_number") or 0,
            ))
            
            return {
                "variable_name": variable_name,
                "instances": instances,
            }

    def analyze_code_relationships(self, query_type: str, target: str, context: Optional[str] = None, repo_path: Optional[str] = None, depth: Optional[int] = None, graph_name: str = None, *, result_limit: Optional[int] = None) -> Dict[str, Any]:
        """Main method to analyze different types of code relationships with fixed return types"""
        self._graph_context.set(graph_name)
        query_type = query_type.lower().strip()
        try:
            req_limit = resolve_relationship_result_limit(query_type, result_limit)
        except ValueError as error:
            return {"error": str(error)}

        limit_details = {}
        if result_limit is not None and result_limit > req_limit:
            limit_details = {
                "result_limit_requested": result_limit,
                "result_limit_notice": (
                    f"Reduced result_limit to the configured ceiling of {req_limit}. "
                    "Use execute_cypher_query for a full count."
                ),
            }
        repo_path = self._normalize_repo_path_filter(repo_path)
        
        # Use depth if provided, otherwise default to 3 for 'all' queries
        effective_depth = depth if depth is not None else 3
        
        try:
            if query_type == "find_callers":
                raw_results = self.who_calls_function(target, context, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                truncated = bool(req_limit and len(raw_results) > req_limit)
                results = raw_results[:req_limit] if truncated else raw_results

                target_paths = {r.get("target_file_path") for r in results}
                target_file_path = target_paths.pop() if len(target_paths) == 1 else None
                if target_file_path is not None:
                    for r in results:
                        r.pop("target_file_path", None)

                summary = f"Found {len(results)} functions that call '{target}'"
                if truncated:
                    summary += " (truncated — more exist)"

                envelope = {
                    "query_type": "find_callers", "target": target, "context": context,
                    "target_file_path": target_file_path, "results": results,
                    "summary": summary, "truncated": truncated, "result_limit": req_limit, **limit_details,
                }
                if target_file_path is None and len(target_paths) > 1:
                    envelope["note"] = (
                        f"'{target}' is defined in {len(target_paths)} files; each result "
                        "carries its own target_file_path. Pass `context` to disambiguate."
                    )
                return envelope
            
            elif query_type == "find_callees":
                raw_results = self.what_does_function_call(target, context, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                truncated = bool(req_limit and len(raw_results) > req_limit)
                results = raw_results[:req_limit] if truncated else raw_results

                summary = f"Function '{target}' calls {len(results)} other functions"
                if truncated:
                    summary += " (truncated — more exist)"

                return {
                    "query_type": "find_callees", "target": target, "context": context, "results": results,
                    "summary": summary, "truncated": truncated, "result_limit": req_limit, **limit_details,
                }
                
            elif query_type == "find_importers":
                raw_results = self.who_imports_module(target, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                truncated = bool(req_limit and len(raw_results) > req_limit)
                results = raw_results[:req_limit] if truncated else raw_results

                summary = f"Found {len(results)} files that import '{target}'"
                if truncated:
                    summary += " (truncated — more exist)"

                return {
                    "query_type": "find_importers", "target": target, "results": results,
                    "summary": summary, "truncated": truncated, "result_limit": req_limit, **limit_details,
                }
                
            elif query_type == "find_functions_by_argument":
                raw_results = self.find_functions_by_argument(target, context, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                truncated = bool(req_limit and len(raw_results) > req_limit)
                results = raw_results[:req_limit] if truncated else raw_results

                summary = f"Found {len(results)} functions that take '{target}' as an argument"
                if truncated:
                    summary += " (truncated — more exist)"

                return {
                    "query_type": "find_functions_by_argument", "target": target, "context": context, "results": results,
                    "summary": summary, "truncated": truncated, "result_limit": req_limit, **limit_details,
                }
            
            elif query_type == "find_functions_by_decorator":
                raw_results = self.find_functions_by_decorator(target, context, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                truncated = bool(req_limit and len(raw_results) > req_limit)
                results = raw_results[:req_limit] if truncated else raw_results

                summary = f"Found {len(results)} functions decorated with '{target}'"
                if truncated:
                    summary += " (truncated — more exist)"

                return {
                    "query_type": "find_functions_by_decorator", "target": target, "context": context, "results": results,
                    "summary": summary, "truncated": truncated, "result_limit": req_limit, **limit_details,
                }
                
            elif query_type in ["who_modifies", "modifies", "mutations", "changes", "variable_usage"]:
                raw_results = self.who_modifies_variable(target, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                truncated = bool(req_limit and len(raw_results) > req_limit)
                results = raw_results[:req_limit] if truncated else raw_results

                summary = f"Found {len(results)} containers that hold variable '{target}'"
                if truncated:
                    summary += " (truncated — more exist)"

                return {
                    "query_type": "who_modifies", "target": target, "results": results,
                    "analysis_kind": "variable_binding_containers",
                    "limitations": "This locates stored variable bindings and their containers; it does not trace write sites, aliases or dataflow.",
                    "summary": summary, "truncated": truncated, "result_limit": req_limit, **limit_details,
                }
            
            elif query_type in ["class_hierarchy", "inheritance", "extends"]:
                results = self.find_class_hierarchy(target, context, repo_path=repo_path)
                return {
                    "query_type": "class_hierarchy", "target": target, "results": results,
                    "summary": f"Class '{target}' has {len(results['parent_classes'])} parents, {len(results['child_classes'])} children, and {len(results['methods'])} methods"
                }
            
            elif query_type in ["overrides", "implementations", "polymorphism"]:
                raw_results = self.find_function_overrides(target, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                truncated = bool(req_limit and len(raw_results) > req_limit)
                results = raw_results[:req_limit] if truncated else raw_results

                summary = f"Found {len(results)} implementations of function '{target}'"
                if truncated:
                    summary += " (truncated — more exist)"

                return {
                    "query_type": "overrides", "target": target, "results": results,
                    "summary": summary, "truncated": truncated, "result_limit": req_limit, **limit_details,
                }
            
            elif query_type in ["dead_code", "unused", "unreachable"]:
                # graph_name must be forwarded: find_dead_code defaults it to None and
                # selects the call's graph context, so omitting it here
                # silently redirected the query to the default graph.
                results = self.find_dead_code(repo_path=repo_path, graph_name=graph_name)
                return {
                    "query_type": "dead_code", "results": results,
                    "summary": f"Found {len(results['potentially_unused_functions'])} potentially unused functions"
                }
            
            elif query_type == "find_complexity":
                limit_val = context if context else target
                limit = int(limit_val) if limit_val and str(limit_val).isdigit() else 10
                results = self.find_most_complex_functions(limit, repo_path=repo_path, graph_name=graph_name)
                return {
                    "query_type": "find_complexity", "limit": limit, "results": results,
                    "summary": f"Found the top {len(results)} most complex functions"
                }
            
            elif query_type == "find_all_callers":
                results = self.find_all_callers(target, context, repo_path=repo_path, depth=effective_depth)
                metadata = getattr(results, "metadata", {})
                summary = f"Found {len(results)} direct and indirect callers of '{target}' (depth: {effective_depth})"
                if metadata.get("truncated"):
                    summary += f" (truncated; complete through depth {metadata.get('depth_completed', 0)})"
                return {
                    "query_type": "find_all_callers", "target": target, "context": context, "results": results, "depth": effective_depth,
                    **getattr(results, "metadata", {}),
                    "summary": summary
                }
 
            elif query_type == "find_all_callees":
                results = self.find_all_callees(target, context, repo_path=repo_path, depth=effective_depth)
                metadata = getattr(results, "metadata", {})
                summary = f"Found {len(results)} direct and indirect callees of '{target}' (depth: {effective_depth})"
                if metadata.get("truncated"):
                    summary += f" (truncated; complete through depth {metadata.get('depth_completed', 0)})"
                return {
                    "query_type": "find_all_callees", "target": target, "context": context, "results": results, "depth": effective_depth,
                    **getattr(results, "metadata", {}),
                    "summary": summary
                }
                
            elif query_type in ["call_chain", "path", "chain"]:
                if '->' in target:
                    start_func, end_func = target.split('->', 1)
                    max_depth = int(context) if context and str(context).isdigit() else 5
                    req_limit = get_tool_result_limit("call_chain")
                    raw_results = self.find_function_call_chain(start_func.strip(), end_func.strip(), max_depth, repo_path=repo_path, limit=req_limit + 1 if req_limit is not None else None)
                    truncated = bool(req_limit and len(raw_results) > req_limit)
                    results = raw_results[:req_limit] if truncated else raw_results

                    summary = f"Found {len(results)} call chains from '{start_func.strip()}' to '{end_func.strip()}' (max depth: {max_depth})"
                    if truncated:
                        summary += " (truncated — more exist)"

                    if getattr(raw_results, "metadata", {}).get("search_truncated"):
                        summary += " (search budget reached; additional chains may exist)"
                    if getattr(raw_results, "metadata", {}).get("page_truncated"):
                        summary += " (result page truncated)"

                    return {
                        "query_type": "call_chain", "target": target, "results": results,
                        "summary": summary, "truncated": truncated or getattr(raw_results, "metadata", {}).get("page_truncated", False), "result_limit": req_limit,
                        **getattr(raw_results, "metadata", {})
                    }
                else:
                    return {
                        "error": "For call_chain queries, use format 'start_function->end_function'",
                        "example": "main->process_data"
                    }
            
            elif query_type in ["module_deps", "module_dependencies", "module_usage"]:
                results = self.find_module_dependencies(target, repo_path=repo_path)
                cut_lists = [name for name in ("importers", "imports") if results[f"{name}_truncated"]]

                # A cut importers list holds import statements, not every importing file.
                if results["importers_truncated"]:
                    summary = f"Showing the first {len(results['importers'])} imports of module '{target}'"
                else:
                    summary = f"Module '{target}' is imported by {len(results['importers'])} files"
                if cut_lists:
                    summary += f" ({' and '.join(cut_lists)} truncated — more exist)"

                return {
                    "query_type": "module_dependencies", "target": target, "results": results,
                    "summary": summary, "truncated": bool(cut_lists), "result_limit": results["result_limit"],
                }
            
            elif query_type in ["variable_scope", "var_scope", "variable_usage_scope"]:
                results = self.find_variable_usage_scope(target, repo_path=repo_path)
                return {
                    "query_type": "variable_scope", "target": target, "results": results,
                    "summary": f"Variable '{target}' has {len(results['instances'])} instances across different scopes"
                }
            
            else:
                return {
                    "error": f"Unknown query type: {query_type}",
                    "supported_types": [
                        "find_callers", "find_callees", "find_importers", "who_modifies",
                        "class_hierarchy", "overrides", "dead_code", "call_chain",
                        "module_deps", "variable_scope", "find_complexity"
                    ]
                }
        
        except ReadQueryTimeout:
            raise  # the handler turns it into the uniform timeout error
        except Exception as e:
            return {
                "error": f"Error executing relationship query: {str(e)}",
                "query_type": query_type,
                "target": target
            }

    def get_cyclomatic_complexity(self, function_name: str, path: Optional[str] = None, repo_path: Optional[str] = None, graph_name: str = None) -> Optional[Dict]:
        self._graph_context.set(graph_name)
        """Get the cyclomatic complexity of a function."""
        if path:
            path = Path(path).as_posix()
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND f.path STARTS WITH $repo_path" if repo_path else ""
            if path:
                # Use ENDS WITH for flexible path matching, or exact match
                query = f"""
                    MATCH (f:Function {{name: $function_name}})
                    WHERE (f.path ENDS WITH $path OR f.path = $path) {repo_filter}
                    RETURN f.name as function_name, f.cyclomatic_complexity as complexity,
                           f.path as path, f.line_number as line_number
                """
                result = session.run(query, function_name=function_name, path=path, repo_path=repo_path)
            else:
                query = f"""
                    MATCH (f:Function {{name: $function_name}})
                    WHERE 1=1 {repo_filter}
                    RETURN f.name as function_name, f.cyclomatic_complexity as complexity,
                           f.path as path, f.line_number as line_number
                """
                result = session.run(query, function_name=function_name, repo_path=repo_path)
            
            result_data = result.data()
            if result_data:
                return result_data[0]
            return None

    def find_most_complex_functions(self, limit: Optional[int] = 10, repo_path: Optional[str] = None, graph_name: str = None) -> List[Dict]:
        self._graph_context.set(graph_name)
        """Find the most complex functions based on cyclomatic complexity.

        ``limit=None`` returns the full set — CI enforcement must not have its
        violation count truncated by a display page (#1333).
        """
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND f.path STARTS WITH $repo_path" if repo_path else ""
            path_ignore = cypher_path_not_under_ignore_dirs("f.path")
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"repo_path": repo_path}
            if limit is not None:
                params["limit"] = limit
            query = f"""
                MATCH (f:Function)
                WHERE f.cyclomatic_complexity IS NOT NULL AND f.is_dependency = false {repo_filter} {path_ignore}
                RETURN f.name as function_name, f.path as path, f.cyclomatic_complexity as complexity, f.line_number as line_number
                ORDER BY f.cyclomatic_complexity DESC
                {limit_clause}
            """
            result = session.run(query, **params)
            return result.data()

    def find_most_complex_functions_in_file(self, file_path: str, limit: Optional[int] = 20, repo_path: Optional[str] = None) -> List[Dict]:
        """Find the most complex functions in a specific file (limit=None = all)."""
        file_path = Path(file_path).as_posix()
        repo_path = self._repo_path_prefix(repo_path)
        with self.driver.session() as session:
            repo_filter = "AND f.path STARTS WITH $repo_path" if repo_path else ""
            limit_clause = "LIMIT $limit" if limit is not None else ""
            params = {"file_path": file_path, "repo_path": repo_path}
            if limit is not None:
                params["limit"] = limit
            query = f"""
                MATCH (f:Function)
                WHERE f.cyclomatic_complexity IS NOT NULL
                  AND (f.path ENDS WITH $file_path OR f.path = $file_path)
                  {repo_filter}
                RETURN f.name as function_name, f.path as path,
                       f.cyclomatic_complexity as complexity, f.line_number as line_number
                ORDER BY f.cyclomatic_complexity DESC
                {limit_clause}
            """
            result = session.run(query, **params)
            return result.data()

    def list_indexed_repositories(self, graph_name: str = None) -> List[Dict]:
        self._graph_context.set(graph_name)
        """List all indexed repositories."""
        with self.driver.session() as session:
            result = session.run("""
                MATCH (r:Repository)
                RETURN r.name as name, r.path as path, r.is_dependency as is_dependency
                ORDER BY r.name
            """)
            rows = result.data()
            bad = [r for r in rows if r.get("path") in (None, "")]
            if bad:
                logger.warning(
                    "Found %s Repository record(s) with missing path in the graph; "
                    "they are ignored when matching filesystem paths. If this persists, "
                    "remove stale Repository nodes (e.g. Neo4j: "
                    "MATCH (r:Repository) WHERE r.path IS NULL DETACH DELETE r) and re-index.",
                    len(bad),
                )
            return rows

    def analyze_impact(
        self,
        target: str,
        target_type: Optional[str] = None,
        repo_path: Optional[str] = None,
        depth: int = 3,
    ) -> Dict[str, Any]:
        """Analyze semantic code impact and propagation upstream."""
        import subprocess
        import shutil
        from pathlib import Path

        depth = _sanitize_depth(depth, default=3)

        # 1. Resolve repo root
        repo_root = repo_path
        if not repo_root:
            repos = self.list_indexed_repositories()
            if repos and repos[0].get("path"):
                repo_root = repos[0]["path"]
            else:
                repo_root = str(Path.cwd())

        target_nodes = []
        with self.driver.session() as session:
            # Check if target matches a file path
            file_query = """
                MATCH (f:File)
                WHERE f.path = $target OR f.path ENDS WITH $target
                RETURN f.uid as uid, f.name as name, f.path as path, 'File' as type
            """
            res_file = session.run(file_query, target=target)
            file_nodes = res_file.data()

            if file_nodes:
                # Target is a file. Add the file itself.
                target_nodes.extend(file_nodes)
                # Get all entities defined inside the file
                contains_query = """
                    MATCH (f:File)-[:CONTAINS*1..2]->(c)
                    WHERE f.uid = $uid
                      AND (c:Function OR c:Class OR c:Module OR c:Interface OR c:Struct OR c:Enum OR c:Record OR c:Mixin OR c:Extension OR c:Object OR c:Variable)
                    RETURN c.uid as uid, c.name as name, c.path as path, labels(c) as labels
                """
                for fn in file_nodes:
                    res_contains = session.run(contains_query, uid=fn["uid"])
                    for row in res_contains:
                        label_val = row.get("labels")
                        node_type = (
                            label_val[0]
                            if isinstance(label_val, list)
                            else str(label_val)
                        )
                        target_nodes.append({
                            "uid": row["uid"],
                            "name": row["name"],
                            "path": row["path"],
                            "type": node_type,
                        })
            else:
                # Search by symbol name
                symbol_query = """
                    MATCH (c)
                    WHERE (c:Function OR c:Class OR c:Module OR c:Interface OR c:Struct OR c:Enum OR c:Record OR c:Mixin OR c:Extension OR c:Object OR c:Variable)
                      AND c.name = $target
                    RETURN c.uid as uid, c.name as name, c.path as path, labels(c) as labels
                """
                res_sym = session.run(symbol_query, target=target)
                for row in res_sym:
                    label_val = row.get("labels")
                    node_type = (
                        label_val[0]
                        if isinstance(label_val, list)
                        else str(label_val)
                    )
                    target_nodes.append({
                        "uid": row["uid"],
                        "name": row["name"],
                        "path": row["path"],
                        "type": node_type,
                    })

        if not target_nodes:
            return {
                "target": {"name": target, "type": target_type or "Unknown", "path": ""},
                "impact_score": 0.0,
                "risk_level": "Low",
                "warning": f"No code symbol or file named '{target}' was found in the graph.",
                "affected_nodes": [],
                "propagation_paths": [],
                "explanations": [],
                "risk_breakdown": {
                    "depth_score": 0.0,
                    "module_score": 0.0,
                    "criticality_score": 0.0,
                    "churn_score": 0.0,
                },
            }

        target_uids = [n["uid"] for n in target_nodes]

        # 2. Upstream change propagation query
        propagation_query = f"""
            MATCH p = (source)-[:CALLS|INHERITS|IMPLEMENTS|INJECTS|DECORATED_BY|IMPORTS*1..{depth}]->(target)
            WHERE target.uid IN $target_uids
            RETURN [n in nodes(p) | {{uid: n.uid, name: n.name, path: n.path, labels: labels(n)}}] as path_nodes,
                   [rel in relationships(p) | {{type: type(rel), line_number: coalesce(rel.line_number, 0)}}] as path_rels
        """

        paths = []
        affected_nodes_map = {}
        with self.driver.session() as session:
            res_prop = session.run(propagation_query, target_uids=target_uids)
            for row in res_prop:
                p_nodes = []
                for node_data in row["path_nodes"]:
                    label_val = node_data.get("labels")
                    node_type = (
                        label_val[0]
                        if isinstance(label_val, list)
                        else str(label_val)
                    )
                    p_nodes.append({
                        "uid": node_data["uid"],
                        "name": node_data["name"],
                        "path": node_data["path"],
                        "type": node_type,
                    })
                p_rels = row["path_rels"]
                paths.append({"nodes": p_nodes, "relationships": p_rels})

                # Record affected nodes
                for idx, node in enumerate(p_nodes[:-1]):
                    uid = node["uid"]
                    dist = len(p_nodes) - 1 - idx
                    if uid not in affected_nodes_map:
                        affected_nodes_map[uid] = {
                            "uid": uid,
                            "name": node["name"],
                            "type": node["type"],
                            "path": node["path"],
                            "depth": dist,
                        }
                    else:
                        affected_nodes_map[uid]["depth"] = min(
                            affected_nodes_map[uid]["depth"], dist
                        )

        # 3. Calculate Scoring Metrics
        max_depth_seen = 0
        if affected_nodes_map:
            max_depth_seen = max(n["depth"] for n in affected_nodes_map.values())
        depth_score = min(max_depth_seen * 1.6, 5.0)

        affected_files = set(
            n["path"] for n in affected_nodes_map.values() if n.get("path")
        )
        module_score = min(len(affected_files) * 0.75, 5.0)

        in_degree = 0
        with self.driver.session() as session:
            criticality_query = """
                MATCH (target)<-[r:CALLS|INHERITS|IMPLEMENTS|INJECTS|DECORATED_BY|IMPORTS]-()
                WHERE target.uid IN $target_uids
                RETURN count(r) as count
            """
            res_crit = session.run(criticality_query, target_uids=target_uids)
            record = res_crit.single()
            if record:
                in_degree = record["count"]
        criticality_score = min(in_degree * 0.2, 5.0)

        max_commits = 0
        target_files = set(n["path"] for n in target_nodes if n.get("path"))
        for file_path in target_files:
            commits = 0
            if shutil.which("git"):
                try:
                    res_git = subprocess.run(
                        ["git", "rev-list", "--count", "HEAD", "--", file_path],
                        cwd=repo_root,
                        capture_output=True,
                        text=True,
                        timeout=2.0,
                    )
                    if res_git.returncode == 0:
                        commits = int(res_git.stdout.strip())
                except Exception:
                    pass
            max_commits = max(max_commits, commits)
        churn_score = min(max_commits * 0.05, 5.0)

        impact_score = min(
            10.0,
            max(
                1.0,
                depth_score + module_score + criticality_score + churn_score,
            ),
        )
        impact_score = round(impact_score, 1)

        if impact_score >= 7.0:
            risk_level = "High"
        elif impact_score >= 4.0:
            risk_level = "Medium"
        else:
            risk_level = "Low"

        # 4. Generate Explanations and Suggestions
        explanations = []
        for path in paths:
            nodes_list = path["nodes"]
            rels_list = path["relationships"]
            for i in range(len(rels_list)):
                node_a = nodes_list[i]
                node_b = nodes_list[i + 1]
                rel = rels_list[i]
                rel_type = rel["type"]
                line_str = f" at line {rel['line_number']}" if rel["line_number"] > 0 else ""

                if rel_type == "CALLS":
                    explanation_text = f"'{node_a['name']}' ({node_a['type']}) calls '{node_b['name']}' ({node_b['type']}){line_str}."
                    test_suggestion = f"Recommended: Run unit and integration tests for function/class '{node_a['name']}' to verify call contract validity."
                elif rel_type in ("INHERITS", "IMPLEMENTS"):
                    explanation_text = f"'{node_a['name']}' ({node_a['type']}) inherits from or implements '{node_b['name']}' ({node_b['type']})."
                    test_suggestion = f"Recommended: Verify subclass implementation '{node_a['name']}' builds and maintains polymorphism correctness."
                elif rel_type == "INJECTS":
                    explanation_text = f"'{node_a['name']}' ({node_a['type']}) has a dependency injected of type '{node_b['name']}' ({node_b['type']})."
                    test_suggestion = f"Recommended: Check Dependency Injection context and configuration for '{node_a['name']}'."
                elif rel_type == "DECORATED_BY":
                    explanation_text = f"'{node_a['name']}' ({node_a['type']}) is decorated by '{node_b['name']}' ({node_b['type']})."
                    test_suggestion = f"Recommended: Validate decorator logic changes against target '{node_a['name']}'."
                elif rel_type == "IMPORTS":
                    explanation_text = f"File '{node_a['name']}' ({node_a['type']}) imports module/symbol '{node_b['name']}' ({node_b['type']}){line_str}."
                    test_suggestion = f"Recommended: Perform namespace integration testing for '{node_a['name']}'."
                else:
                    explanation_text = f"'{node_a['name']}' depends on '{node_b['name']}' via {rel_type} relationship."
                    test_suggestion = f"Recommended: Test dependent component '{node_a['name']}'."

                if not any(e["text"] == explanation_text for e in explanations):
                    explanations.append({
                        "node_uid": node_a["uid"],
                        "node_name": node_a["name"],
                        "node_type": node_a["type"],
                        "target_uid": node_b["uid"],
                        "target_name": node_b["name"],
                        "relationship_type": rel_type,
                        "text": explanation_text,
                        "suggestion": test_suggestion,
                    })

        primary_target = {
            "name": target_nodes[0]["name"],
            "type": target_nodes[0]["type"],
            "path": target_nodes[0]["path"],
        }

        return {
            "target": primary_target,
            "impact_score": impact_score,
            "risk_level": risk_level,
            "affected_nodes": list(affected_nodes_map.values()),
            "propagation_paths": paths,
            "explanations": explanations,
            "risk_breakdown": {
                "depth_score": round(depth_score, 2),
                "module_score": round(module_score, 2),
                "criticality_score": round(criticality_score, 2),
                "churn_score": round(churn_score, 2),
            },
        }

