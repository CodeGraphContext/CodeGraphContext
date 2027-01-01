"""
This module implements the live file-watching functionality using the `watchdog` library.
It observes directories for changes and triggers updates to the code graph.
"""

import hashlib
import os
import threading
import time
from pathlib import Path
import typing

from watchdog.observers import Observer
from watchdog.observers.polling import PollingObserver
from watchdog.events import FileSystemEventHandler

if typing.TYPE_CHECKING:
    from pathspec import PathSpec
    from ..tools.graph_builder import GraphBuilder

from .cgcignore import build_ignore_spec
from ..tools.indexing.constants import DEFAULT_IGNORE_PATTERNS
from ..tools.indexing.resolution.project_config import is_project_config, project_config_facts
from ..tools.indexing.resolution.rpc_bridge import go_wire_facts
from ..cli.config_manager import get_config_value
from ..utils.debug_log import debug_log, info_logger, error_logger, warning_logger
from ..utils.path_ignore import IndexPathFilter, is_in_python_env


POLLING_ENV_VAR = "CGC_WATCH_POLLING"
TRUE_ENV_VALUES = {"1", "true", "yes", "on"}
PROJECT_CONFIG_EVENT = "<project configuration>"


def _resolution_facts(parsed: dict, source_digest=None) -> dict:
    """Keep symbol metadata for linking without retaining indexed source bodies.

    A module, its classes and their methods can each contain the same source.
    The writer needs those strings, but the resolvers only need symbol facts.
    In particular, leave imports alone: their 'source' is a module specifier.
    """
    facts = parsed.copy()
    for key in (
        "functions", "classes", "traits", "variables", "interfaces", "macros",
        "structs", "enums", "unions", "records", "properties", "mixins",
        "extensions", "modules", "objects", "enum_members", "type_aliases", "components",
    ):
        symbols = parsed.get(key)
        if not isinstance(symbols, list):
            continue
        for index, symbol in enumerate(symbols):
            if not isinstance(symbol, dict) or not isinstance(symbol.get("source"), str):
                continue
            if facts[key] is symbols:
                facts[key] = symbols.copy()
            stripped = symbol.copy()
            source = stripped.pop("source")
            facts[key][index] = stripped
            if source_digest is not None:
                # Preserve invalidation on source-only edits without caching the text.
                source_digest.update(f"{key}:{index}:{len(source)}:".encode())
                source_digest.update(source.encode("utf-8", errors="surrogatepass"))
    return facts


def should_use_polling_observer(use_polling: typing.Optional[bool] = None) -> bool:
    if use_polling is not None:
        return use_polling
    return os.getenv(POLLING_ENV_VAR, "").strip().lower() in TRUE_ENV_VALUES


class RepositoryEventHandler(FileSystemEventHandler):
    # what the last linking of the whole repository read from go.mod and the like
    _project_config: typing.Optional[dict] = None
    # the paths of these files, known also when the repository was linked before this process
    _project_config_paths: typing.Collection[str] = ()

    def __init__(
        self,
        graph_builder: "GraphBuilder",
        repo_path: Path,
        debounce_interval=2.0,
        perform_initial_scan: bool = True,
        cgcignore_path: str = None,
        ignore_spec: "PathSpec" = None,
        sync_on_start: bool = False,
    ):
        super().__init__()
        self.graph_builder = graph_builder
        self.repo_path = repo_path.resolve()
        self.debounce_interval = debounce_interval
        self.timers = {}
        self._stopped = False
        # One pending action per path and one worker per repository, regardless
        # of event volume. A Timer per path exhausts macOS threads on bursts.
        self._timers_lock = threading.Lock()
        self._debounce_condition = threading.Condition(self._timers_lock)
        self._debounce_thread = None
        self._update_lock = threading.RLock()

        self.ignore_root = self.repo_path
        self.ignore_spec = ignore_spec
        self.cgcignore_path = cgcignore_path
        self._load_ignore_spec(cgcignore_path)

        self.all_file_data = []
        self.imports_map = {}
        self._resolution_cache = {}

        # GraphBuilder initializes the schema; every watch mode also needs a
        # Repository before sync or live updates can attach files to it (#599).
        self.graph_builder.add_repository_to_graph(
            self.repo_path,
            is_dependency=False,
            preserve_existing=sync_on_start or not perform_initial_scan,
        )

        if sync_on_start:
            self.synchronize_with_disk()
        elif perform_initial_scan:
            self._initial_scan()

    def _load_ignore_spec(self, cgcignore_path: str = None) -> None:
        if self.ignore_spec is not None:
            return
        try:
            self.ignore_spec, resolved = build_ignore_spec(
                ignore_root=self.ignore_root,
                default_patterns=DEFAULT_IGNORE_PATTERNS,
                explicit_path=cgcignore_path,
            )
            if resolved:
                debug_log(f"Watcher using ignore file: {resolved}")
        except OSError as e:
            self.ignore_spec = None
            warning_logger(f"Could not load ignore rules: {e}")

    def _should_ignore(self, path: str | Path) -> bool:
        from ..utils.path_sandbox import is_index_path_allowed

        if not is_index_path_allowed(Path(path), self.repo_path):
            return True
        lexical_path = Path(path).absolute()
        path_obj = lexical_path.resolve()
        ignore_root = getattr(self, "ignore_root", self.repo_path)
        scope = IndexPathFilter.from_config()
        if lexical_path != path_obj and lexical_path.is_relative_to(ignore_root):
            if scope.excludes(lexical_path.relative_to(ignore_root)):
                return True

        try:
            relative_path = path_obj.relative_to(ignore_root)
        except ValueError:
            return False

        if scope.excludes(relative_path):
            return True

        ignore_dirs_str = get_config_value("IGNORE_DIRS") or ""
        if ignore_dirs_str:
            ignore_dirs = {d.strip().lower() for d in ignore_dirs_str.split(",") if d.strip()}
            parts = {p.lower() for p in relative_path.parent.parts}
            if parts.intersection(ignore_dirs):
                return True

        if is_in_python_env(path_obj, ignore_root):
            return True

        ignore_spec = getattr(self, "ignore_spec", None)
        return bool(ignore_spec and ignore_spec.match_file(relative_path.as_posix()))

    def _is_supported_code_path(self, path: str | Path) -> bool:
        path_obj = Path(path)
        return (
            path_obj.suffix in self.graph_builder.parsers
            and not self._should_ignore(path_obj)
        )

    def _is_supported_code_file(self, path: str | Path) -> bool:
        return Path(path).is_file() and self._is_supported_code_path(path)

    def _iter_supported_files(self, subtree: typing.Optional[Path] = None) -> list[Path]:
        from ..tools.indexing.discovery import discover_files_to_index

        supported = self.graph_builder.parsers.keys()
        # Forward the explicit ignore file and re-apply this handler's own spec.
        # Without them, discovery fell back to the repo-local .cgcignore, so the
        # initial scan and disk sync indexed files that later change events
        # would skip — the graph kept entries the user asked to exclude, and
        # they went stale on edit.
        files, _ = discover_files_to_index(
            self.repo_path,
            cgcignore_path=getattr(self, "cgcignore_path", None),
            supported_extensions=set(supported),
            subtree=subtree,
        )
        return [f for f in files if not self._should_ignore(f)]

    def _initial_scan(self):
        info_logger(f"Initial scan: {self.repo_path}")
        all_files = self._iter_supported_files()
        self._project_config = project_config_facts(self.repo_path, all_files)

        self.imports_map = self.graph_builder.pre_scan_imports(all_files)

        repo_name = self.repo_path.name
        repo_path_str = self.repo_path.resolve().as_posix()

        try:
            for path in all_files:
                parsed = self.graph_builder.parse_file(self.repo_path, path)
                if "error" in parsed:
                    continue
                self.graph_builder.add_file_to_graph(
                    parsed, repo_name, self.imports_map, repo_path_str=repo_path_str
                )
                self.all_file_data.append(_resolution_facts(parsed))
                del parsed

            self.graph_builder.link_function_calls(self.all_file_data, self.imports_map)
            self.graph_builder.link_inheritance(self.all_file_data, self.imports_map)
        finally:
            self.all_file_data.clear()
        info_logger("Initial scan complete")

    def synchronize_with_disk(self) -> None:
        info_logger(f"Syncing: {self.repo_path}")

        current_files = self._iter_supported_files()
        self._project_config = project_config_facts(self.repo_path, current_files)
        current_paths = {p.resolve().as_posix() for p in current_files}
        # Normalize stored paths lexically only: older Windows indexes stored
        # backslash paths, but resolving a foreign-platform path against the
        # local filesystem would prefix cwd and mark every file stale.
        indexed = {
            p.replace("\\", "/")
            for p in self.graph_builder.get_repo_file_paths(self.repo_path)
        }

        self.imports_map = self.graph_builder.pre_scan_imports(current_files)

        for stale in indexed - current_paths:
            self.graph_builder.delete_file_from_graph(stale)

        refreshed = []
        refreshed_paths: list[str] = []
        for p in current_files:
            fd = self.graph_builder.update_file_in_graph(
                p, self.repo_path, self.imports_map
            )
            if fd and "error" not in fd:
                refreshed.append(_resolution_facts(fd))
                refreshed_paths.append(p.resolve().as_posix())
            del fd

        if refreshed_paths:
            # Only clear edges originating from the files we touched — do not
            # wipe the entire repo call graph like delete_relationship_links().
            self.graph_builder.delete_outgoing_calls_from_files(refreshed_paths)
            self.graph_builder.delete_inherits_for_files(refreshed_paths)
            self.graph_builder.delete_model_links_for_files(refreshed_paths)
            self.graph_builder.link_function_calls(refreshed, self.imports_map)
            self.graph_builder.link_inheritance(refreshed, self.imports_map)

        info_logger("Sync complete")

    def catch_up(self, since: float) -> None:
        """Take over what was saved, added or deleted after the time *since*, when nobody watched yet."""
        files = {path.resolve().as_posix(): path for path in self._iter_supported_files()}
        indexed = {str(path).replace("\\", "/") for path in self.graph_builder.get_repo_file_paths(self.repo_path)}
        # `mv` and `cp -p` keep the old time of a file
        changed = {
            name for name, path in files.items() if path.is_file() and (name not in indexed or path.stat().st_mtime >= since)
        }
        for name in sorted(changed | {name for name in indexed - files.keys() if self._is_supported_code_path(name)}):
            self._debounce(name, lambda name=name: self._handle_modification(name))

    def _debounce(self, event_path, action):
        with self._debounce_condition:
            if self._stopped:
                return
            self.timers[event_path] = (time.monotonic() + self.debounce_interval, action)
            if self._debounce_thread is None:
                self._debounce_thread = threading.Thread(
                    target=self._run_debounced_actions, name="cgc-watch-debounce", daemon=True,
                )
                self._debounce_thread.start()
            self._debounce_condition.notify()

    def _run_debounced_actions(self):
        while True:
            with self._debounce_condition:
                while not self._stopped:
                    now = time.monotonic()
                    ready = [(path, item) for path, item in self.timers.items() if item[0] <= now]
                    if ready:
                        break
                    delay = min((item[0] - now for item in self.timers.values()), default=None)
                    self._debounce_condition.wait(timeout=delay)
                if self._stopped:
                    return
            # Drain a ready batch without re-scanning the pending map per file.
            # Events can replace a ready path while a prior update is running;
            # identity-check it again before taking ownership of its action.
            for path, item in ready:
                with self._update_lock:
                    with self._debounce_condition:
                        if self._stopped:
                            return
                        if self.timers.get(path) is not item:
                            continue
                        del self.timers[path]
                    try:
                        item[1]()
                    except Exception as exc:
                        error_logger(f"Watcher update failed for {path}: {exc}")

    def cancel_timers(self):
        with self._debounce_condition:
            self._stopped = True
            self.timers.clear()
            self._debounce_condition.notify_all()
            worker = self._debounce_thread
        # Join outside _timers_lock: an in-flight callback needs it to finish.
        # This also drains owned work before unwatch/shutdown closes its DB.
        if worker is not None and worker is not threading.current_thread():
            worker.join()
        with self._update_lock:
            pass

    def _update_imports_map_for_file(self, changed_path: Path):
        """Re-scan a single file and merge its contributions into self.imports_map."""
        changed_str = str(changed_path.resolve())
        for symbol in list(self.imports_map.keys()):
            old_list = self.imports_map[symbol]
            if changed_str in old_list:
                new_list = [p for p in old_list if p != changed_str]
                if new_list:
                    self.imports_map[symbol] = new_list
                else:
                    del self.imports_map[symbol]
        if changed_path.exists():
            new_map = self.graph_builder.pre_scan_imports([changed_path])
            for symbol, paths in new_map.items():
                if symbol not in self.imports_map:
                    self.imports_map[symbol] = []
                self.imports_map[symbol].extend(paths)

    def _incremental_parse_workers(self) -> int:
        """Bounded worker count for re-parsing files affected by one watch event.

        Delegates to the indexing pipeline's helper so ``PARALLEL_WORKERS`` is
        resolved in one place, including the cap of 32. The fallback stays at 4:
        the watcher runs during editing, and should not take a full-index thread
        pool on every save.
        """
        from ..tools.indexing.pipeline import (
            WATCHER_DEFAULT_PARALLEL_WORKERS,
            get_parallel_workers,
        )

        return get_parallel_workers(default=WATCHER_DEFAULT_PARALLEL_WORKERS)

    def _handle_modification(self, event_path_str: str):
        """Rewrite affected files using the full repository's resolution context."""
        # Serialised: concurrent handlers previously did read-modify-write on
        # the shared imports_map (lost updates) and interleaved
        # delete_file_from_graph / add_file_to_graph /
        # delete_outgoing_calls_from_files for overlapping caller sets, so one
        # could delete edges another had just created.
        with self._update_lock:
            self._handle_modification_locked(event_path_str)

    def _resolution_context(self, changed_path: Path, changed_data=None):
        """Cache parsed facts, but resolve against every current repository file.

        The cache contains parser output, not resolved edges. A deep copy keeps
        resolver annotations from becoming stale inputs on the next save.
        Called only while _update_lock is held.
        """
        from copy import deepcopy

        cache = getattr(self, '_resolution_cache', {})
        current = {}
        changed = changed_path.resolve().as_posix()
        for path in self._iter_supported_files():
            key = path.resolve().as_posix()
            try:
                stat = path.stat()
            except OSError:
                continue
            signature = (stat.st_mtime_ns, stat.st_size)
            cached = cache.get(key)
            if key == changed and isinstance(changed_data, dict) and changed_data.get('path') and 'error' not in changed_data:
                parsed = changed_data
            elif key != changed and cached is not None and cached[0] == signature:
                current[key] = cached
                continue
            else:
                parsed = self.graph_builder.parse_file(self.repo_path, path)
            if isinstance(parsed, dict) and parsed.get('path') and 'error' not in parsed:
                source_digest = hashlib.sha256()
                facts = _resolution_facts(parsed, source_digest)
                if parsed.get("lang") == "go":
                    # RPC calls are linked by declared types, which the symbols do not spell out
                    source_digest.update(go_wire_facts(parsed).encode("utf-8", errors="surrogatepass"))
                current[key] = (signature, deepcopy(facts), source_digest.digest())
        self._resolution_context_changed = cache.keys() != current.keys() or any(
            cache[key][1:] != value[1:]
            for key, value in current.items()
        )
        self._resolution_cache = current
        del cache
        # Bound deepcopy's temporary memo to one file, even for a large repository.
        return [deepcopy(current[key][1]) for key in sorted(current)]

    def _handle_modification_locked(self, event_path_str: str):
        info_logger(f"File change detected (incremental update): {event_path_str}")
        changed_path = Path(event_path_str)
        if self._should_ignore(changed_path):
            debug_log(f"Ignored watcher update based on .cgcignore: {changed_path}")
            return

        changed_path_str = changed_path.resolve().as_posix()
        was_indexed = changed_path_str in {
            str(path).replace('\\', '/')
            for path in self.graph_builder.get_repo_file_paths(self.repo_path)
        }

        caller_paths = {
            p
            for p in self.graph_builder.get_caller_file_paths(changed_path_str)
            if p and not self._should_ignore(p)
        }
        inheritor_paths = {
            p
            for p in self.graph_builder.get_inheritance_neighbor_paths(changed_path_str)
            if p and not self._should_ignore(p)
        }
        affected_paths = {changed_path_str} | caller_paths | inheritor_paths
        info_logger(
            f"[INCREMENTAL] affected={len(affected_paths)} files "
            f"(callers={len(caller_paths)}, inheritors={len(inheritor_paths)})"
        )

        self._update_imports_map_for_file(changed_path)

        changed_data = self.graph_builder.update_file_in_graph(changed_path, self.repo_path, self.imports_map)
        resolution_context = self._resolution_context(changed_path, changed_data)
        if self._resolution_context_changed or not was_indexed:
            # Existing edges cannot identify unresolved/ambiguous callers or
            # consumers of a newly added definition. Conservatively invalidate
            # every source when parsed facts change (including a cold cache).
            # Warm unchanged saves still write only the graph neighbourhood.
            affected_paths.update(Path(data['path']).resolve().as_posix() for data in resolution_context)
            self.imports_map = self.graph_builder.pre_scan_imports(self._iter_supported_files())

        # Every file in affected_paths is emitted below from full resolution
        # context, so every one of them needs its outgoing CALLS
        # cleared first. Clearing only caller_paths left the inheritance-only
        # neighbours to have their edges re-created on top of the existing ones
        # — and on Neo4j/Nornic the writer uses CREATE, not MERGE, so duplicate
        # CALLS multiplied on every save. (FalkorDB and Kùzu use MERGE, which is
        # why this never showed up there.) The changed file itself is excluded:
        # update_file_in_graph above already deleted and rebuilt it.
        other_callers = list(affected_paths - {changed_path_str})
        other_inheritors = list(affected_paths - {changed_path_str})
        if other_callers:
            self.graph_builder.delete_outgoing_calls_from_files(other_callers)
        if other_inheritors:
            self.graph_builder.delete_inherits_for_files(other_inheritors)
            self.graph_builder.delete_model_links_for_files(other_inheritors)

        file_class_lookup = self.graph_builder.get_repo_class_lookup(self.repo_path)

        info_logger(f"[INCREMENTAL] Resolving against {len(resolution_context)} files; emitting {len(affected_paths)} files...")
        self.graph_builder.link_function_calls(
            resolution_context, self.imports_map, file_class_lookup, emit_paths=affected_paths
        )
        self.graph_builder.link_inheritance(resolution_context, self.imports_map, emit_paths=affected_paths)
        if self.graph_builder.parsers.get(changed_path.suffix) == "cpp":
            self.graph_builder.link_cpp_methods(self.repo_path)
        if self._project_config is not None and not (was_indexed and changed_path.exists()):
            # the first source file of a directory makes its go.mod count
            facts = project_config_facts(self.repo_path, self._iter_supported_files())
            self._project_config = {**facts, **self._project_config}

        try:
            from codegraphcontext.cli.config_manager import get_config_value as _gcv
            _vector_enabled = (_gcv("ENABLE_VECTOR_RESOLVE") or "false").lower() == "true"
            _inherit_enabled = (_gcv("ENABLE_INHERIT_RESOLVE") or "false").lower() == "true"
        except Exception as _cfg_e:
            warning_logger(f"[PHASE4/5] Could not read config flags: {_cfg_e}")
            _vector_enabled = False
            _inherit_enabled = False

        if _vector_enabled:
            # Probe once per handler: with no backend installed, the old code
            # re-attempted (and re-failed) the import on every file event and
            # only said so at a suppressed log level (#1597).
            if not hasattr(self, "_embed_backend_ok"):
                from codegraphcontext.tools.indexing.embeddings import probe_embedding_backend
                self._embed_backend_ok, _detail = probe_embedding_backend()
                if not self._embed_backend_ok:
                    error_logger(
                        f"[EMBED] ENABLE_VECTOR_RESOLVE=true but incremental embeddings "
                        f"cannot run: {_detail} (reported once; further file events skip this)"
                    )
            if self._embed_backend_ok:
                try:
                    from codegraphcontext.tools.indexing.embeddings import EmbeddingPipeline
                    embed_pipeline = EmbeddingPipeline(self.graph_builder.driver)
                    embed_pipeline.invalidate_for_file(changed_path_str)
                    embed_pipeline.run(str(self.repo_path))
                    info_logger(f"[EMBED] Incremental embedding complete for {changed_path_str}")
                except Exception as _e:
                    warning_logger(f"[EMBED] Incremental embedding failed: {_e}")

        if _inherit_enabled:
            self._improve_inheritance(_vector_enabled)

        info_logger(f"[INCREMENTAL] Done. Graph refresh for {event_path_str} complete! ✅")

    def _improve_inheritance(self, vector_enabled: bool) -> None:
        try:
            from codegraphcontext.tools.indexing.resolution.post_resolution import run_inheritance_reresolve
            vector_resolver = None
            if vector_enabled:
                try:
                    from codegraphcontext.tools.indexing.vector_resolver import VectorResolver
                    vector_resolver = VectorResolver(self.graph_builder.driver)
                except Exception as exc:
                    warning_logger(f"[VECTOR] Resolver unavailable for watcher: {exc}")
            n_improved = run_inheritance_reresolve(self.graph_builder.driver, str(self.repo_path), vector_resolver)
            info_logger(f"[INHERIT-RESOLVE] Incremental: {n_improved} edges improved")
        except Exception as exc:
            warning_logger(f"[INHERIT-RESOLVE] Incremental failed: {exc}")

    def _debounce_project_config(self, path_str) -> bool:
        """Schedule one relinking for a burst of edits of project configuration; False for another file."""
        known = is_project_config(path_str) or str(Path(path_str).resolve()) in (
            self._project_config or self._project_config_paths
        )
        if not known or self._should_ignore(path_str):
            return False
        self._debounce(PROJECT_CONFIG_EVENT, self._handle_project_config_change)
        return True

    def _handle_project_config_change(self):
        """Link the whole repository again when go.mod, tsconfig.json and the like map imports otherwise."""
        with self._debounce_condition:
            others_pending = bool(self.timers)
        if others_pending:
            # a checkout: an edge needs the current nodes of both files, so their updates go first
            self._debounce(PROJECT_CONFIG_EVENT, self._handle_project_config_change)
            return
        with self._update_lock:
            files = self._iter_supported_files()
            facts = project_config_facts(self.repo_path, files)
            if facts == self._project_config:
                return
            info_logger("[INCREMENTAL] Project configuration changed: resolving every file again")
            self.graph_builder.forget_index_state(self.repo_path)
            self.imports_map = self.graph_builder.pre_scan_imports(files)
            before = self._resolution_cache
            context = self._resolution_context(self.repo_path)
            # A file saved meanwhile has its own event to come, and that event has to see the change.
            self._resolution_cache = before
            paths = {Path(data["path"]).resolve().as_posix() for data in context}
            self.graph_builder.delete_outgoing_calls_from_files(list(paths))
            self.graph_builder.delete_inherits_for_files(list(paths))
            self.graph_builder.delete_model_links_for_files(list(paths))
            file_class_lookup = self.graph_builder.get_repo_class_lookup(self.repo_path)
            self.graph_builder.link_function_calls(context, self.imports_map, file_class_lookup, emit_paths=paths)
            self.graph_builder.link_inheritance(context, self.imports_map, emit_paths=paths)
            self._project_config = facts
            if (get_config_value("ENABLE_INHERIT_RESOLVE") or "false").lower() == "true":
                self._improve_inheritance((get_config_value("ENABLE_VECTOR_RESOLVE") or "false").lower() == "true")

    def on_created(self, event):
        if event.is_directory:
            self._debounce_added_directory(event.src_path)
            return
        if self._debounce_project_config(event.src_path):
            return
        if self._is_supported_code_file(event.src_path):
            self._debounce(event.src_path, lambda: self._handle_modification(event.src_path))

    def on_modified(self, event):
        if not event.is_directory and self._debounce_project_config(event.src_path):
            return
        if not event.is_directory and self._is_supported_code_file(event.src_path):
            self._debounce(event.src_path, lambda: self._handle_modification(event.src_path))

    def on_deleted(self, event):
        path = event.src_path
        if not event.is_directory and self._debounce_project_config(path):
            return
        if not event.is_directory and self._is_supported_code_path(path):
            self._debounce(path, lambda: self._handle_path_deletion(path))
        elif not self._should_ignore(path):
            self._debounce(path, lambda: self._queue_removed_children(path))

    def _handle_path_deletion(self, path_str: str):
        # A directory can be named like a source file ("chart.js/").
        self._queue_removed_children(path_str)
        self._handle_modification(path_str)

    def _queue_removed_children(self, path_str: str):
        """Queue every indexed file that disappeared together with a directory.

        Moving a directory out of the repository, or to the trash, is a single
        rename: the observer reports the directory and none of its files. On
        Windows that event is not even marked as a directory, so the graph is
        what tells a removed directory from a removed non-code file.
        """
        removed = Path(path_str)
        if removed.absolute() == self.repo_path or not self.repo_path.is_dir():
            # Losing the root (e.g. an unmounted drive) must not empty the graph.
            return
        for config in self._project_config or self._project_config_paths:
            if Path(config).is_relative_to(removed):
                self._debounce_project_config(config)
        for indexed in self.graph_builder.get_repo_file_paths(removed):
            child = str(Path(indexed))
            if not os.path.exists(child):
                self._debounce(child, lambda child=child: self._handle_modification(child))

    def _debounce_added_directory(self, path_str: str):
        if not path_str or not self._is_repository_subdirectory(path_str) or self._should_ignore(path_str):
            return
        self._debounce(path_str, lambda: self._queue_added_children(path_str))

    def _is_repository_subdirectory(self, path_str: str) -> bool:
        path = Path(path_str).absolute()
        return path != self.repo_path and path.is_relative_to(self.repo_path)

    def _queue_added_children(self, path_str: str):
        """A directory move or creation can be the only event for its contents."""
        files = self._iter_supported_files(Path(path_str).absolute())
        if files:
            self._debounce(PROJECT_CONFIG_EVENT, self._handle_project_config_change)
        for file in files:
            path = str(file)
            self._debounce(path, lambda path=path: self._handle_modification(path))

    def on_moved(self, event):
        src_path = getattr(event, "src_path", None)
        dest_path = event.dest_path
        if event.is_directory or (dest_path and Path(dest_path).is_dir()):
            if src_path and self._is_repository_subdirectory(src_path) and not self._should_ignore(src_path):
                self._debounce(src_path, lambda: self._queue_removed_children(src_path))
            self._debounce_added_directory(dest_path)
            return
        # Both endpoints matter. Only dest_path was handled, so the node for
        # the *old* path and all of its symbols stayed in the graph forever:
        # every rename duplicated every symbol in the file, and a normal
        # refactoring session or a `git checkout` between branches accumulated
        # them indefinitely until find_callers started returning dead paths.
        for path in filter(None, (src_path, dest_path)):
            self._debounce_project_config(path)
        if src_path and self._is_supported_code_path(src_path):
            self._debounce(src_path, lambda: self._handle_removal(src_path))
        if dest_path and self._is_supported_code_path(dest_path):
            self._debounce(dest_path, lambda: self._handle_modification(dest_path))

    def _handle_removal(self, path_str):
        """Remove a renamed-away path and recompute consumers of its definitions."""
        with self._update_lock:
            try:
                self._handle_modification_locked(path_str)
                info_logger(f"[WATCH] removed stale node for moved file: {path_str}")
            except Exception as exc:  # noqa: BLE001 - a watcher must not die on one file
                error_logger(f"[WATCH] failed to remove {path_str}: {exc}")


class CodeWatcher:
    def __init__(
        self,
        graph_builder: "GraphBuilder",
        job_manager="JobManager",
        use_polling: typing.Optional[bool] = None,
    ):
        self.graph_builder = graph_builder
        observer_cls = PollingObserver if should_use_polling_observer(use_polling) else Observer
        self.observer = observer_cls()

        self.watched_paths = set()
        self.watches = {}
        self.handlers = {}

    def watch_directory(
        self,
        path: str,
        perform_initial_scan: bool = True,
        cgcignore_path: str = None,
        sync_on_start: bool = False,
        changed_since: typing.Optional[float] = None,
    ):
        """*changed_since*: when an index began that this follows, as files may have been saved while it ran."""
        path_obj = Path(path).resolve()
        path_str = str(path_obj)

        if path_str in self.watched_paths:
            return {"message": "Already watching"}

        handler = RepositoryEventHandler(
            self.graph_builder,
            path_obj,
            perform_initial_scan=perform_initial_scan,
            sync_on_start=sync_on_start,
            cgcignore_path=cgcignore_path,
        )

        watch = self.observer.schedule(handler, path_str, recursive=True)
        if handler._project_config is None:
            # Only now: an edit made during this walk is already an event.
            handler._project_config_paths = set(project_config_facts(path_obj, handler._iter_supported_files()))

        self.watches[path_str] = watch
        self.handlers[path_str] = handler
        self.watched_paths.add(path_str)
        if changed_since is not None:
            handler.catch_up(changed_since)

        return {"message": f"Watching {path_str}"}

    def unwatch_directory(self, path: str):
        path_str = str(Path(path).resolve())

        handler = self.handlers.pop(path_str, None)
        if handler:
            handler.cancel_timers()

        watch = self.watches.pop(path_str, None)
        if watch:
            self.observer.unschedule(watch)

        self.watched_paths.discard(path_str)

        return {"message": f"Stopped watching {path_str}"}

    def list_watched_paths(self):
        return list(self.watched_paths)

    def start(self):
        if not self.observer.is_alive():
            self.observer.start()

    def stop(self):
        for h in self.handlers.values():
            h.cancel_timers()
        self.handlers.clear()

        # A stopped watchdog Observer cannot be restarted, so the watch state
        # must not survive it: a stale entry makes watch_directory answer
        # "Already watching" for a dead observer and the graph silently goes
        # stale (#1519).
        self.watched_paths.clear()
        self.watches.clear()

        if self.observer.is_alive():
            self.observer.stop()
            self.observer.join()
