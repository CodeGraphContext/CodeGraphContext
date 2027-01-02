# src/codegraphcontext/server.py
import urllib.parse
import asyncio
import json
import importlib
import stdlibs
import sys
import traceback
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from dataclasses import asdict

from typing import Any, Dict, Coroutine, Optional, List, Set

from .utils.gcf_encoder import encode_response
from .utils.tool_limits import bound_tool_response

from .prompts import LLM_SYSTEM_PROMPT, build_system_prompt
from .core import database_fallback_reason, get_database_manager
from .core.jobs import JobManager, JobStatus
from .core.read_timeout import ReadQueryTimeout, timeout_error, tool_call_scope
from .core.watcher import CodeWatcher
from .tools.graph_builder import GraphBuilder
from .tools.code_finder import CodeFinder
from .tools.package_resolver import get_local_package_path
from .utils.debug_log import debug_log, info_logger, error_logger, warning_logger, debug_logger
from .cli.config_manager import (
    resolve_context,
    discover_child_contexts,
    save_workspace_mapping,
    get_workspace_mapping,
    _default_global_db_path,
    CONFIG_DIR,
    load_config,
    default_database,
)

# Import Tool Definitions and Handlers
from .tool_definitions import TOOLS
from jsonschema import Draft202012Validator
from .tools.handlers import (
    analysis_handlers,
    codeowners_handlers,
    indexing_handlers,
    management_handlers,
    query_handlers,
    watcher_handlers
)

DEFAULT_EDIT_DISTANCE = 2
DEFAULT_FUZZY_SEARCH = False

WORKSPACE_PREFIX = "/workspace/"


def _database_in_use(db_manager, requested: str, db_path: Optional[str]) -> Dict[str, Any]:
    """The database a context reports: the requested one, or the one that had to replace it and why."""
    reason = database_fallback_reason()
    if not reason:
        return {"database": requested, "db_path": db_path}
    in_use = db_manager.get_backend_type()
    warning = f"{reason} Using {in_use} instead."
    print(f"[CGC WARNING] {warning}", file=sys.stderr, flush=True)
    return {"database": in_use, "db_path": getattr(db_manager, "db_path", None), "warning": warning}


def _teardown_db_manager(db_manager) -> None:
    """Release DB resources; stop FalkorDB Lite worker when switching contexts."""
    if getattr(db_manager, "get_backend_type", lambda: "")() == "falkordb":
        db_manager.close_driver(teardown=True)
    else:
        db_manager.close_driver()


def _is_path_key(key: str) -> bool:
    """Check if a dict key represents a file path field.

    Matches keys like 'path', 'clone_path', 'caller_file_path', and also
    Cypher-aliased keys like 'f.path', 'n.caller_file_path'.
    """
    # Strip Cypher alias prefix (e.g. "f.path" -> "path")
    bare = key.rsplit(".", 1)[-1] if "." in key else key
    return bare == "path" or bare.endswith("_path")


def _strip_path_value(value):
    """Strip /workspace/ prefix from a single string value."""
    if isinstance(value, str) and value.startswith(WORKSPACE_PREFIX):
        return value[len(WORKSPACE_PREFIX):]
    return value


def _strip_workspace_prefix(obj):
    """Recursively strip /workspace/ prefix from path values in results."""
    if isinstance(obj, dict):
        return {
            k: _strip_path_value(v) if _is_path_key(k) else _strip_workspace_prefix(v)
            for k, v in obj.items()
        }
    elif isinstance(obj, list):
        return [_strip_workspace_prefix(item) for item in obj]
    return obj


# Approximate chars-per-token used for budget conversion.
# GPT-family tokenizers average ~4 chars/token; using 4 is a safe conservative estimate.
_CHARS_PER_TOKEN = 4


def _effective_char_limit(max_tokens: int, max_chars_direct: int) -> int:
    """Return the effective character budget from both config knobs.

    Picks the stricter (smallest) non-zero value.  Returns 0 when both
    are zero, meaning no limit is active.
    """
    candidates = [c for c in (max_tokens * _CHARS_PER_TOKEN, max_chars_direct) if c > 0]
    return min(candidates) if candidates else 0


def _limit_source_label(max_tokens: int, max_chars_direct: int, effective: int) -> str:
    """Human-readable description of which config key produced *effective*."""
    token_chars = max_tokens * _CHARS_PER_TOKEN
    both_active = token_chars > 0 and max_chars_direct > 0
    if both_active:
        winner = "MAX_TOOL_RESPONSE_TOKENS" if token_chars <= max_chars_direct else "MAX_PROMPT_CHARS"
        return f"{winner} ({effective} chars)"
    if token_chars > 0:
        return f"MAX_TOOL_RESPONSE_TOKENS ({max_tokens} tokens → {effective} chars)"
    return f"MAX_PROMPT_CHARS ({effective} chars)"


def _fit_find_code_snippets(payload: Any, budget: int, notice: str) -> Optional[str]:
    """Preserve ranking, paths and row references when large bodies dominate (#412).

    Only the local decoded copy is changed. If even the metadata will not fit,
    let the usual size-checked preview handle it.
    """
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, dict):
        return None
    fields = [
        (row, key, row[key])
        for rows in results.values() if isinstance(rows, list)
        for row in rows if isinstance(row, dict)
        for key in ("source", "docstring") if isinstance(row.get(key), str) and row[key]
    ]
    if not fields:
        return None

    # Dropping whitespace alone may suffice, without losing any information.
    if sum(len(value) for _, _, value in fields) <= budget:
        compact = json.dumps(payload, separators=(",", ":"))
        if len(compact) <= budget:
            return compact
    payload["truncated"] = True
    payload["notice"] = notice
    # Restrict the initial prefix before encoding. Escaped Unicode, quotes and
    # newlines can cost several JSON characters for one source character.
    width = budget // len(fields)
    while True:
        for row, key, original in fields:
            if len(original) > width:
                row[key + "_total_chars"] = len(original)
                row[key] = original[:width]
        text = json.dumps(payload, separators=(",", ":"))
        if len(text) <= budget:
            return text
        if not width:
            return None
        width //= 2


def _apply_response_token_limit(tool_name: str, text: str) -> str:
    """Truncate *text* to the configured budget and append a visible notice.

    The stricter nonzero global budget wins (four characters per estimated
    token). For find_code, a separate budget also applies to source-heavy
    results. Warnings go to stderr to keep the JSON-RPC stream clean.
    """
    from .cli.config_manager import DEFAULT_CONFIG, get_config_value

    raw_tokens = get_config_value("MAX_TOOL_RESPONSE_TOKENS") or "0"
    try:
        max_tokens = int(raw_tokens)
    except ValueError:
        max_tokens = 0

    raw_chars = get_config_value("MAX_PROMPT_CHARS") or "0"
    try:
        max_chars_direct = int(raw_chars)
    except ValueError:
        max_chars_direct = 0

    max_chars = _effective_char_limit(max_tokens, max_chars_direct)
    search_limit = 0
    if tool_name == "find_code":
        try:
            search_limit = int(get_config_value("FIND_CODE_MAX_CHARS"))
            if search_limit < 0:
                raise ValueError
        except (TypeError, ValueError):
            search_limit = int(DEFAULT_CONFIG["FIND_CODE_MAX_CHARS"])
    limit_search = search_limit > 0 and (not max_chars or search_limit < max_chars)
    if limit_search:
        max_chars = search_limit
    if max_chars <= 0 or len(text) <= max_chars:
        return text

    label = (f"FIND_CODE_MAX_CHARS ({max_chars} chars)" if limit_search
             else _limit_source_label(max_tokens, max_chars_direct, max_chars))
    notice = (
        f"[CGC] Response truncated: output exceeded {label} "
        f"for tool '{tool_name}'. "
        "Increase the limit or narrow your query for full results."
    )

    print(
        f"[CGC WARNING] Truncation fired | tool={tool_name} | "
        f"original_chars={len(text)} | truncated_chars={max_chars} | "
        f"limit={label}",
        file=sys.stderr,
        flush=True,
    )

    try:
        payload = json.loads(text)
        if limit_search:
            fitted = _fit_find_code_snippets(payload, max_chars, notice)
            if fitted is not None:
                return fitted
        preview = json.dumps(payload, indent=2)
    except json.JSONDecodeError:
        preview = text

    def encoded(size, message=notice):
        return json.dumps({"truncated": True, "preview": preview[:size], "notice": message}, separators=(",", ":"))

    if len(encoded(0)) > max_chars:
        notice = f"[CGC] Response truncated: {label}; tool={tool_name}"
    if len(encoded(0, notice)) > max_chars:
        minimal = json.dumps({"truncated": True}, separators=(",", ":"))
        return minimal if len(minimal) <= max_chars else ("null" if max_chars >= 4 else "0")
    low, high = 0, len(preview)
    while low < high:
        middle = (low + high + 1) // 2
        if len(encoded(middle, notice)) <= max_chars:
            low = middle
        else:
            high = middle - 1
    return encoded(low, notice)



class MCPServer:
    """
    The main MCP Server class.
    
    This class orchestrates all the major components of the application, including:
    - Database connection management (`DatabaseManager` or `FalkorDBManager`)
    - Background job tracking (`JobManager`)
    - File system watching for live updates (`CodeWatcher`)
    - Tool handlers for graph building, code searching, etc.
    - The main JSON-RPC communication loop for interacting with an AI assistant.
    """

    def __init__(self, loop=None, cwd: Path | None = None):
        """
        Initializes the MCP server and its components. 
        
        Args:
            loop: The asyncio event loop to use. If not provided, it gets the current
                  running loop or creates a new one.
            cwd: Working directory used for context resolution. Defaults to Path.cwd().
        """
        self.cwd = (cwd or Path.cwd()).resolve()
        # A delegated CLI read holds this through identity validation and data
        # acquisition. Context switching cannot close or replace its database.
        self._context_lock = threading.RLock()
        self._gateway_owner = None
        self.discovered_child_contexts: List[dict] = []
        self._context_note_pending = False
        self.disabled_tools: Set[str] = set()

        try:
            ctx = resolve_context(cwd=self.cwd)
            self.resolved_context = ctx

            if ctx.database and not os.environ.get('CGC_RUNTIME_DB_TYPE'):
                os.environ['CGC_RUNTIME_DB_TYPE'] = ctx.database

            self.db_manager = get_database_manager(db_path=ctx.db_path)
            self.db_manager.get_driver()
            _database_in_use(self.db_manager, ctx.database, ctx.db_path)

            if not ctx.is_local:
                try:
                    children = discover_child_contexts(self.cwd, max_depth=1)
                    if children:
                        self.discovered_child_contexts = [asdict(c) for c in children]
                        self._context_note_pending = True
                except Exception:
                    pass
        except ValueError as e:
            raise ValueError(f"Database configuration error: {e}")

        # Initialize managers for jobs and file watching.
        self.job_manager = JobManager()
        
        # Get the current event loop to pass to thread-sensitive components like the graph builder.
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
        self.loop = loop

        # Initialize all the tool handlers, passing them the necessary managers and the event loop.
        self.graph_builder = GraphBuilder(self.db_manager, self.job_manager, loop)
        self.code_finder = CodeFinder(self.db_manager)
        self.code_watcher = CodeWatcher(self.graph_builder, self.job_manager)
        
        # Define the tool manifest that will be exposed to the AI assistant.
        self._init_tools()

    def _init_tools(self):
        """
        Defines the complete tool manifest for the LLM.
        """
        self.disabled_tools = self._load_disabled_tools()
        self.tools = {
            name: definition
            for name, definition in TOOLS.items()
            if name not in self.disabled_tools
        }

    def _normalize_tool_name(self, name: Any) -> Optional[str]:
        """Normalize tool names from mcp.json to internal tool identifiers."""
        if not isinstance(name, str):
            return None

        normalized = name.strip()
        if not normalized:
            return None

        if normalized.startswith("codegraphcontext_"):
            normalized = normalized[len("codegraphcontext_"):]

        aliases = {
            "add_code_to_folder": "add_code_to_graph",
        }

        return aliases.get(normalized, normalized)

    def _load_disabled_tools(self) -> Set[str]:
        """Load disabled tool names from `<cwd>/mcp.json` config."""
        mcp_file = self.cwd / "mcp.json"
        if not mcp_file.exists():
            return set()

        try:
            with open(mcp_file, "r", encoding="utf-8") as f:
                mcp_config = json.load(f)
        except Exception as exc:
            warning_logger(f"Failed to read {mcp_file}: {exc}")
            return set()

        disabled_tools = (
            mcp_config
            .get("mcpServers", {})
            .get("CodeGraphContext", {})
            .get("tools", {})
            .get("disabledTools", [])
        )

        if not isinstance(disabled_tools, list):
            warning_logger("mcp.json tools.disabledTools must be a list; ignoring invalid value.")
            return set()

        normalized_disabled: Set[str] = set()
        unknown_tools: List[str] = []

        for name in disabled_tools:
            normalized_name = self._normalize_tool_name(name)
            if not normalized_name:
                continue

            if normalized_name in TOOLS:
                normalized_disabled.add(normalized_name)
            else:
                unknown_tools.append(str(name))

        if unknown_tools:
            warning_logger(
                "Ignoring unknown tools in mcp.json tools.disabledTools: "
                + ", ".join(sorted(set(unknown_tools)))
            )

        return normalized_disabled

    def _get_version(self) -> str:
        try:
            from importlib.metadata import version
            return version("codegraphcontext")
        except Exception:
            return "0.0.0-dev"

    def get_database_status(self) -> dict:
        """Returns the current connection status of the Neo4j database."""
        return {"connected": self.db_manager.is_connected()}
        

    # --- Tool Wrappers ---
    # These methods delegate to the functional handlers, injecting the necessary dependencies.

    def execute_cypher_query_tool(self, **args) -> Dict[str, Any]:
        return query_handlers.execute_cypher_query(self.db_manager, **args)
    
    def visualize_graph_query_tool(self, **args) -> Dict[str, Any]:
        return query_handlers.visualize_graph_query(self.db_manager, **args)

    def find_dead_code_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.find_dead_code(self.code_finder, **args)

    def calculate_cyclomatic_complexity_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.calculate_cyclomatic_complexity(self.code_finder, **args)

    def find_most_complex_functions_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.find_most_complex_functions(self.code_finder, **args)

    def analyze_code_relationships_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.analyze_code_relationships(self.code_finder, **args)

    def find_code_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.find_code(self.code_finder, **args)

    def get_repository_map_tool(self, **args) -> Dict[str, Any]:
        if not args.get("repo_path"):
            # The MCP server may run with a different process cwd than the
            # workspace it serves; the map must scope to the workspace.
            args = {**args, "repo_path": str(self.cwd)}
        return analysis_handlers.get_repository_map(self.code_finder, **args)

    def list_indexed_repositories_tool(self, **args) -> Dict[str, Any]:
        return management_handlers.list_indexed_repositories(self.code_finder, **args)

    def delete_repository_tool(self, **args) -> Dict[str, Any]:
        return management_handlers.delete_repository(self.graph_builder, **args)

    def check_job_status_tool(self, **args) -> Dict[str, Any]:
        return management_handlers.check_job_status(self.job_manager, **args)
    
    def list_jobs_tool(self, **args: Any) -> Dict[str, Any]:
        return management_handlers.list_jobs(self.job_manager)

    def list_watched_paths_tool(self, **args) -> Dict[str, Any]:
        return watcher_handlers.list_watched_paths(self.code_watcher, **args)

    def unwatch_directory_tool(self, **args) -> Dict[str, Any]:
        return watcher_handlers.unwatch_directory(self.code_watcher, **args)

    def add_code_to_graph_tool(self, **args) -> Dict[str, Any]:
        return indexing_handlers.add_code_to_graph(
            self.graph_builder, 
            self.job_manager, 
            self.loop, 
            self.list_indexed_repositories_tool, # Pass the wrapper or bound method so it executes correctly
            **args
        )
    
    def add_package_to_graph_tool(self, **args) -> Dict[str, Any]:
        return indexing_handlers.add_package_to_graph(
            self.graph_builder, 
            self.job_manager, 
            self.loop, 
            self.list_indexed_repositories_tool, 
            **args
        )

    def watch_directory_tool(self, **args) -> Dict[str, Any]:
        # watch_directory needs to call metadata tools.
        return watcher_handlers.watch_directory(
            self.code_watcher,
            self.list_indexed_repositories_tool,
            self.add_code_to_graph_tool,
            **args
        )

    def load_bundle_tool(self, **args) -> Dict[str, Any]:
        return management_handlers.load_bundle(self.code_finder, **args)
    
    def search_registry_bundles_tool(self, **args) -> Dict[str, Any]:
        return management_handlers.search_registry_bundles(self.code_finder, **args)
    
    def get_repository_stats_tool(self, **args) -> Dict[str, Any]:
        return management_handlers.get_repository_stats(self.code_finder, **args)

    def get_code_owners_tool(self, **args) -> Dict[str, Any]:
        return codeowners_handlers.get_code_owners(**args)

    def list_graphs_tool(self, **args) -> Dict[str, Any]:
        return management_handlers.list_graphs(self.db_manager, **args)

    def generate_report_tool(self, **args) -> Dict[str, Any]:
        from .tools.report_generator import generate_report

        output_path_raw = args.get("output_path")
        output_path = Path(output_path_raw) if output_path_raw else self.cwd / "CGC_REPORT.md"

        from .utils.path_sandbox import is_path_allowed

        output_path = output_path.resolve()
        if not is_path_allowed(output_path):
            return {"error": "Invalid output_path: path is outside allowed roots"}

        try:
            report = generate_report(
                self.db_manager,
                output_path=output_path,
                include_java=bool(args.get("include_java", False)),
                god_node_limit=int(args.get("god_node_limit", 15)),
                complexity_limit=int(args.get("complexity_limit", 15)),
                cross_module_limit=int(args.get("cross_module_limit", 20)),
                )
            return {"status": "ok", "output_path": str(output_path), "report": report}
        except Exception as exc:
            return {"error": str(exc)}

    def find_java_spring_endpoints_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.find_java_spring_endpoints(self.code_finder, **args)

    def find_java_spring_beans_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.find_java_spring_beans(self.code_finder, **args)

    def find_datasource_nodes_tool(self, **args) -> Dict[str, Any]:
        return analysis_handlers.find_datasource_nodes(self.code_finder, **args)

    def simulate_metrics_tool(self, **args) -> Dict[str, Any]:
        if args.get("context"):
            return {"error": "Simulation uses the active context. Call switch_context explicitly first.", "unsupported_argument": "context"}
        from .core.simulator import CodeGraphTwin
        repo_path = args.get("repo_path") or args.get("path") or str(self.cwd)
        try:
            twin = CodeGraphTwin(repo_path).load_from_db(self.db_manager)
            return {"status": "ok", "metrics": twin.get_metrics_summary()}
        except Exception as e:
            return {"error": f"Failed to calculate simulation metrics: {e}"}

    def simulate_architectural_change_tool(self, **args) -> Dict[str, Any]:
        if args.get("context"):
            return {"error": "Simulation uses the active context. Call switch_context explicitly first.", "unsupported_argument": "context"}
        from .core.simulator import CodeGraphTwin
        repo_path = args.get("repo_path") or args.get("path") or str(self.cwd)
        changes = args.get("changes", [])
        try:
            baseline = CodeGraphTwin(repo_path).load_from_db(self.db_manager)
            simulated = CodeGraphTwin(repo_path).load_from_db(self.db_manager)
            
            operations = []
            for index, step in enumerate(changes):
                stype = step.get("type")
                if stype == "decompose":
                    changed = simulated.decompose_service(step.get("mapping", {}))
                elif stype == "remove_dependency":
                    changed = simulated.remove_dependency(step.get("source"), step.get("target"), step.get("rel_type"))
                elif stype == "add_dependency":
                    changed = simulated.add_dependency(step.get("source"), step.get("target"), step.get("rel_type"))
                elif stype == "remove_node":
                    changed = simulated.remove_node(step.get("node_id"))
                else:
                    raise ValueError(f"Unknown simulation step type: {stype!r}")
                operations.append({"index": index, "type": stype, "changed_count": changed})
                    
            diff = baseline.compare_scenarios(simulated)
            return {
                "status": "ok",
                "operations": operations,
                "baseline_metrics": baseline.get_metrics_summary(),
                "simulated_metrics": simulated.get_metrics_summary(),
                "comparison": diff
            }
        except Exception as e:
            return {"error": f"Failed to simulate architectural change: {e}"}

    def analyze_architectural_evolution_tool(self, **args) -> Dict[str, Any]:
        if args.get("context"):
            return {"error": "Simulation uses the active context. Call switch_context explicitly first.", "unsupported_argument": "context"}
        from .core.simulator import EvolutionTimeline
        repo_path = args.get("repo_path") or args.get("path") or str(self.cwd)
        commits = int(args.get("commits", 50))
        try:
            hotspots = EvolutionTimeline.analyze_hotspots(self.db_manager, repo_path, num_commits=commits)
            growth = EvolutionTimeline.get_growth_trend(repo_path, num_commits=min(15, commits))
            formatted_hotspots = []
            for hs in hotspots:
                formatted_hotspots.append({
                    "relative_path": hs["relative_path"],
                    "churn": hs["churn"],
                    "complexity": hs["complexity"],
                    "hotspot_score": hs["hotspot_score"]
                })
            return {
                "status": "ok",
                "hotspots": formatted_hotspots,
                "growth_trend": growth
            }
        except Exception as e:
            return {"error": f"Failed to analyze architectural evolution: {e}"}

    def discover_codegraph_contexts_tool(self, **args) -> Dict[str, Any]:
        from .utils.path_sandbox import is_path_allowed, clamp_discovery_depth

        scan_path = Path(args.get("path") or args.get("repo_path") or str(self.cwd)).resolve()
        if not is_path_allowed(scan_path):
            return {
                "error": (
                    f"Path '{scan_path}' is outside allowed roots. "
                    "Set CGC_ALLOWED_ROOTS to scan additional directories."
                )
            }
        max_depth = clamp_discovery_depth(args.get("max_depth", 1))
        try:
            children = discover_child_contexts(scan_path, max_depth=max_depth)
            if not children:
                return {
                    "status": "no_contexts_found",
                    "message": f"No .codegraphcontext folders found under {scan_path} (depth={max_depth}).",
                    "contexts": [],
                }
            return {
                "status": "ok",
                "message": f"Found {len(children)} context(s) under {scan_path}.",
                "contexts": [asdict(c) for c in children],
            }
        except Exception as e:
            return {"error": f"Discovery failed: {e}"}

    def _stop_current_watcher(self) -> bool:
        """Stop the active code watcher (if any). Returns whether it was running."""
        was_running = False
        try:
            watcher = getattr(self, "code_watcher", None)
            if watcher is not None:
                was_running = watcher.observer.is_alive()
                watcher.stop()
        except Exception as exc:
            warning_logger(f"Failed to stop old code watcher during context switch: {exc}")
        return was_running

    def _start_watcher_if(self, should_start: bool) -> None:
        """Start the (new) code watcher when the previous one was running."""
        if not should_start:
            return
        try:
            self.code_watcher.start()
        except Exception as exc:
            warning_logger(f"Failed to start new code watcher after context switch: {exc}")

    def _active_jobs_block_context_switch(self) -> Optional[Dict[str, Any]]:
        """Refuse context switches while indexing jobs still hold the current DB (#1536)."""
        active = self.job_manager.list_active_jobs()
        if not active:
            return None
        job_ids = [j.job_id for j in active]
        details = [
            {"job_id": j.job_id, "status": j.status.value, "path": j.path}
            for j in active
        ]
        return {
            "error": (
                "Cannot switch context while indexing jobs are still active "
                f"({', '.join(job_ids)}). Wait for them to finish "
                "(check_job_status / list_jobs), then retry switch_context."
            ),
            "active_jobs": details,
        }

    def switch_context_tool(self, **args) -> Dict[str, Any]:
        with self._context_lock:
            return self._switch_context_locked(**args)

    def _switch_context_locked(self, **args) -> Dict[str, Any]:
        raw_path = args.get("context_path", "")
        should_save = args.get("save", True)

        if not raw_path:
            return {"error": "context_path is required."}

        # --- Special case: switch back to the global context ---
        if raw_path == "global":
            blocked = self._active_jobs_block_context_switch()
            if blocked:
                return blocked
            try:
                if self._gateway_owner is not None:
                    self._gateway_owner.invalidate()
                watcher_was_running = self._stop_current_watcher()
                try:
                    _teardown_db_manager(self.db_manager)
                except Exception as exc:
                    warning_logger(f"Failed to tear down old DB manager during context switch: {exc}")

                # Resolve global DB path directly — do NOT use resolve_context()
                # because that checks CWD for local .codegraphcontext/ and may
                # return per-repo instead of global.
                db = os.getenv("CGC_RUNTIME_DB_TYPE") or load_config().get("DEFAULT_DATABASE", default_database())
                global_db_path = _default_global_db_path(db)
                new_manager = get_database_manager(db_path=global_db_path)
                new_manager.get_driver()

                self.db_manager = new_manager
                self.resolved_context = type(self.resolved_context)(
                    mode="global",
                    context_name="",
                    database=db,
                    db_path=global_db_path,
                    cgcignore_path=str(CONFIG_DIR / "global" / ".cgcignore"),
                    is_local=False,
                )

                # Rebuild dependent components
                self.graph_builder = GraphBuilder(self.db_manager, self.job_manager, self.loop)
                self.code_finder = CodeFinder(self.db_manager)
                self.code_watcher = CodeWatcher(self.graph_builder, self.job_manager)
                self._start_watcher_if(watcher_was_running)
                self._context_note_pending = False

                if self._gateway_owner is not None:
                    self._gateway_owner.publish(self)

                return {
                    "status": "ok",
                    "message": f"Switched back to global context at {global_db_path}.",
                    **_database_in_use(new_manager, db, global_db_path),
                }
            except Exception as e:
                return {"error": f"Failed to switch to global context: {e}"}

        # --- Normal path-based switch ---
        from .utils.path_sandbox import is_path_allowed

        target = Path(raw_path).resolve()
        if not is_path_allowed(target):
            return {"error": f"Context path '{target}' is outside allowed roots."}
        # Accept either the repo dir or the .codegraphcontext dir directly
        if target.name == ".codegraphcontext":
            cgc_dir = target
        else:
            cgc_dir = target / ".codegraphcontext"

        if not cgc_dir.exists() or not cgc_dir.is_dir():
            return {"error": f"No .codegraphcontext directory found at {cgc_dir}."}

        blocked = self._active_jobs_block_context_switch()
        if blocked:
            return blocked

        local_db = "falkordb"
        local_yaml = cgc_dir / "config.yaml"
        if local_yaml.exists():
            try:
                import yaml
                with open(local_yaml) as f:
                    raw = yaml.safe_load(f) or {}
                local_db = raw.get("database", "falkordb")
            except Exception:
                pass

        new_db_path = str(cgc_dir / "db" / local_db)

        try:
            if self._gateway_owner is not None:
                self._gateway_owner.invalidate()
            watcher_was_running = self._stop_current_watcher()
            # Tear down old connection
            try:
                _teardown_db_manager(self.db_manager)
            except Exception as exc:
                warning_logger(f"Failed to tear down old DB manager during context switch: {exc}")

            os.environ['CGC_RUNTIME_DB_TYPE'] = local_db
            new_manager = get_database_manager(db_path=new_db_path)
            new_manager.get_driver()

            self.db_manager = new_manager
            self.resolved_context = type(self.resolved_context)(
                mode="per-repo",
                context_name="",
                database=local_db,
                db_path=new_db_path,
                cgcignore_path=str(cgc_dir / ".cgcignore"),
                is_local=True,
            )

            # Rebuild dependent components with the new DB manager
            self.graph_builder = GraphBuilder(self.db_manager, self.job_manager, self.loop)
            self.code_finder = CodeFinder(self.db_manager)
            self.code_watcher = CodeWatcher(self.graph_builder, self.job_manager)
            self._start_watcher_if(watcher_was_running)

            if should_save:
                save_workspace_mapping(self.cwd, cgc_dir)

            self._context_note_pending = False

            if self._gateway_owner is not None:
                self._gateway_owner.publish(self)

            return {
                "status": "ok",
                "message": f"Switched to context at {cgc_dir}.",
                **_database_in_use(new_manager, local_db, new_db_path),
                "saved": should_save,
            }
        except Exception as e:
            return {"error": f"Failed to switch context: {e}"}


    async def handle_tool_call(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Routes a tool call from the AI assistant to the appropriate handler function. 
        """
        if not isinstance(tool_name, str):
            return {"error": "Tool name must be a string", "error_type": "invalid_arguments"}
        if tool_name in self.disabled_tools:
            return {"error": f"Tool '{tool_name}' is disabled in mcp.json (disabledTools)."}

        # Normalize path/repo_path aliasing: tool schemas declare `repo_path`
        # while several handlers read `path` (and vice versa). Skip the
        # repo_path -> path direction for tools where the two keys carry
        # different meanings (path = file path, repo_path = repo filter).
        if isinstance(args, dict):
            args = dict(args)
            # path_means_file: for these tools `path` is a file disambiguator and
            # `repo_path` is a separate repo-prefix filter. Aliasing either way
            # collapses the two meanings (#1532: path → repo_path made
            # calculate_cyclomatic_complexity return null).
            path_means_file = tool_name in ("calculate_cyclomatic_complexity", "get_code_owners")
            if "repo_path" in args and "path" not in args and not path_means_file:
                args["path"] = args["repo_path"]
            elif "path" in args and "repo_path" not in args and not path_means_file:
                args["repo_path"] = args["path"]

        definition = TOOLS.get(tool_name) if isinstance(tool_name, str) else None
        if definition is None:
            return {"error": f"Unknown tool: {tool_name}", "error_type": "unknown_tool"}
        errors = sorted(Draft202012Validator(definition["inputSchema"]).iter_errors(args), key=lambda e: str(list(e.absolute_path)))
        if errors:
            return {
                "error": "Invalid tool arguments",
                "error_type": "invalid_arguments",
                "details": [{"path": list(e.absolute_path), "message": e.message} for e in errors],
            }

        tool_map: Dict[str, Coroutine] = {
            "add_package_to_graph": self.add_package_to_graph_tool,
            "find_dead_code": self.find_dead_code_tool,
            "find_code": self.find_code_tool,
            "get_repository_map": self.get_repository_map_tool,
            "analyze_code_relationships": self.analyze_code_relationships_tool,
            "watch_directory": self.watch_directory_tool,
            "execute_cypher_query": self.execute_cypher_query_tool,
            "add_code_to_graph": self.add_code_to_graph_tool,
            "check_job_status": self.check_job_status_tool,
            "list_jobs": self.list_jobs_tool,
            "calculate_cyclomatic_complexity": self.calculate_cyclomatic_complexity_tool,
            "find_most_complex_functions": self.find_most_complex_functions_tool,
            "list_indexed_repositories": self.list_indexed_repositories_tool,
            "delete_repository": self.delete_repository_tool,
            "visualize_graph_query": self.visualize_graph_query_tool,
            "list_watched_paths": self.list_watched_paths_tool,
            "unwatch_directory": self.unwatch_directory_tool,
            "load_bundle": self.load_bundle_tool,
            "search_registry_bundles": self.search_registry_bundles_tool,
            "get_repository_stats": self.get_repository_stats_tool,
            "list_graphs": self.list_graphs_tool,
            "discover_codegraph_contexts": self.discover_codegraph_contexts_tool,
            "switch_context": self.switch_context_tool,
            "generate_report": self.generate_report_tool,
            "find_java_spring_endpoints": self.find_java_spring_endpoints_tool,
            "find_java_spring_beans": self.find_java_spring_beans_tool,
            "find_datasource_nodes": self.find_datasource_nodes_tool,
            "simulate_metrics": self.simulate_metrics_tool,
            "simulate_architectural_change": self.simulate_architectural_change_tool,
            "analyze_architectural_evolution": self.analyze_architectural_evolution_tool,
            "get_code_owners": self.get_code_owners_tool,
        }
        handler = tool_map.get(tool_name)
        if handler:
            # The read-query ceiling is per tool (core/read_timeout.py):
            # to_thread copies this context, so read_driver() in the handler's
            # thread sees the tool name. A read that timed out anywhere in the
            # call makes the answer the uniform timeout error, whatever the
            # handler did with the exception (wrapped it, fell back, …).
            with tool_call_scope(tool_name) as timeouts:
                try:
                    result = await asyncio.to_thread(handler, **args)
                except ReadQueryTimeout as exc:
                    result = timeout_error(exc)
            if timeouts and not (isinstance(result, dict) and result.get("timed_out")):
                extra = {"query": result["query"]} if isinstance(result, dict) and "query" in result else {}
                result = timeout_error(timeouts[0], **extra)
            if isinstance(result, dict) and isinstance(result.get("results"), dict) and result["results"].get("error"):
                result = {**result, "success": False, "error": result["results"]["error"]}

            if self._context_note_pending and tool_name not in (
                "discover_codegraph_contexts", "switch_context"
            ):
                names = [c["repo_name"] for c in self.discovered_child_contexts]
                note = (
                    "NOTE: No CodeGraphContext database was found at the current workspace root. "
                    f"However, the following child directories have indexed databases: {names}. "
                    "Use the `switch_context` tool to connect to one, or "
                    "`discover_codegraph_contexts` for a deeper scan."
                )
                if isinstance(result, dict):
                    result["_context_discovery_note"] = note
                self._context_note_pending = False

            result = bound_tool_response(tool_name, args, result)
            return result
        else:
            return {"error": f"Unknown tool: {tool_name}"}

    async def run(self):
        """
        Runs the main server loop, listening for JSON-RPC requests from stdin.
        """
        # info_logger("MCP Server is running. Waiting for requests...")
        print("MCP Server is running. Waiting for requests...", file=sys.stderr, flush=True)
        self.code_watcher.start()
        
        loop = asyncio.get_event_loop()
        try:
            await self._run_loop(loop)
        finally:
            # Release watcher/DB resources even when stdin reaches EOF or the
            # loop exits unexpectedly.
            try:
                await self.shutdown_async()
            except Exception as exc:
                warning_logger(f"Error during server shutdown: {exc}")

    async def _run_loop(self, loop):
        request_count = 0
        while True:
            # Reset per iteration: on a parse error `request` would otherwise
            # still hold the PREVIOUS request, and the error response would
            # reuse its id — a second response for an already-answered id,
            # which desyncs clients that match responses by id.
            request = None
            try:
                if request_count and request_count % 50 == 0:
                    self.job_manager.cleanup_old_jobs(max_age_hours=24)
                # Read a request from the standard input.
                line = await loop.run_in_executor(None, sys.stdin.readline)
                if not line:
                    debug_logger("Client disconnected (EOF received). Shutting down.")
                    break
                
                request = json.loads(line.strip())
                if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
                    request_id = request.get("id") if isinstance(request, dict) else None
                    if not isinstance(request_id, (str, int)) or isinstance(request_id, bool):
                        request_id = None
                    print(json.dumps({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32600, "message": "Invalid Request"}}), flush=True)
                    continue
                if "params" in request and not isinstance(request["params"], dict):
                    if "id" in request:
                        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32602, "message": "params must be an object"}}), flush=True)
                    continue
                method = request.get('method')
                params = request.get('params', {})
                request_id = request.get('id')
                request_count += 1
                
                response = {}
                # Route the request based on the JSON-RPC method.
                if method == 'initialize':
                    # Build system prompt with custom prompts if any
                    system_prompt = build_system_prompt()
                    
                    response = {
                        "jsonrpc": "2.0", "id": request_id,
                        "result": {
                            "protocolVersion": "2025-03-26",
                            "serverInfo": {
                                "name": "CodeGraphContext",
                                "version": self._get_version(),
                                "systemPrompt": system_prompt,
                                "instructionsAvailable": True,
                            },
                            "capabilities": {"tools": {"listTools": True}},
                            "instructions": LLM_SYSTEM_PROMPT,
                        }
                    }
                elif method == 'ping':
                    # Liveness check: the spec requires an empty result. Clients
                    # such as Gemini CLI report the server as disconnected otherwise.
                    response = {"jsonrpc": "2.0", "id": request_id, "result": {}}
                elif method == 'tools/list':
                    # Return the list of tools defined in _init_tools.
                    response = {
                        "jsonrpc": "2.0", "id": request_id,
                        "result": {"tools": list(self.tools.values())}
                    }
                elif method == 'tools/call':
                    # Execute a tool call and return the result.
                    tool_name = params.get('name')
                    args = params.get('arguments', {})
                    result = await self.handle_tool_call(tool_name, args)
                    result = _strip_workspace_prefix(result)

                    response_text = _apply_response_token_limit(tool_name, encode_response(result))
                    response = {
                        "jsonrpc": "2.0", "id": request_id,
                        "result": {"content": [{"type": "text", "text": response_text}], "isError": "error" in result},
                    }
                elif method == 'notifications/initialized':
                    # This is a notification, no response needed.
                    pass
                else:
                    # Handle unknown methods.
                    if request_id is not None:
                        response = {
                            "jsonrpc": "2.0", "id": request_id,
                            "error": {"code": -32601, "message": f"Method not found: {method}"}
                        }
                
                # Send the response to standard output if it's not a notification.
                if request_id is not None and response:
                    print(json.dumps(response), flush=True)

            except Exception as e:
                error_logger(f"Error processing request: {e}\n{traceback.format_exc()}")
                # JSON-RPC: parse errors respond with id null and -32700;
                # errors while handling a parsed request keep that request's id.
                request_id = request.get('id') if isinstance(request, dict) else None
                is_parse_error = isinstance(e, json.JSONDecodeError)

                error_response = {
                    "jsonrpc": "2.0", "id": request_id,
                    "error": {
                        "code": -32700 if is_parse_error else -32603,
                        "message": (
                            f"Parse error: {str(e)}" if is_parse_error
                            else f"Internal error: {str(e)}"
                        ),
                    },
                }
                print(json.dumps(error_response), flush=True)

    async def shutdown_async(self):
        """Stop producers, finish scheduled indexing, then release native DBs."""
        self.code_watcher.stop()
        futures = self.job_manager.pending_futures()
        if futures:
            await asyncio.gather(*(asyncio.wrap_future(future) for future in futures), return_exceptions=True)
        self.shutdown()

    def shutdown(self):
        """Gracefully shuts down the server and its components."""
        debug_logger("Shutting down server...")
        with self._context_lock:
            if self._gateway_owner is not None:
                self._gateway_owner.invalidate()
            self.code_watcher.stop()
            if self.job_manager.pending_futures():
                raise RuntimeError("Indexing is still active; await shutdown_async() before closing the database")
            _teardown_db_manager(self.db_manager)
