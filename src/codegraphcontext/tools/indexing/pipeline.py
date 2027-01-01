# src/codegraphcontext/tools/indexing/pipeline.py
"""Orchestrates full-repo indexing (Tree-sitter path)."""

from __future__ import annotations

import asyncio
import time
import warnings
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import os
from ...core.jobs import JobManager, JobStatus
from ...utils.debug_log import debug_log, error_logger, info_logger, warning_logger
from .discovery import discover_files_to_index
from .parse_cache import ParseCache, enabled, redacts
from .persistence.writer import GraphWriter
from .pre_scan import pre_scan_for_imports
from .operation import IndexingOperation
from .phase_timings import SECONDS_DECIMALS, PhaseTimings, recording
from .resolution.calls import build_function_call_groups
from .resolution.inheritance import (
    build_binds_links,
    build_companion_of_links,
    build_decorated_by_links,
    build_elixir_implements_links,
    build_embeds_links,
    build_go_implements_links,
    build_haskell_implements_links,
    build_inheritance_and_csharp_files,
    build_metaclass_links,
    build_partial_of_links,
    build_part_of_links,
    build_previews_links,
)
from .resolution.wails_bridge import build_wails_model_links


DEFAULT_PARALLEL_WORKERS = 10
# Used only when PARALLEL_WORKERS is empty or not a positive integer.
# load_config() copies DEFAULT_CONFIG first, where the key is "4", so a
# normal install reads 4 for both indexing and the watcher. This smaller
# fallback is for the watcher alone: incremental re-parse runs in the
# background during editing.
WATCHER_DEFAULT_PARALLEL_WORKERS = 4
MAX_PARALLEL_WORKERS = 32


def _clamp_parallel_workers(workers: int) -> int:
    """Cap a resolved worker count. A config of 5000 must not spawn 5000 threads."""
    if workers > MAX_PARALLEL_WORKERS:
        warning_logger(
            f"PARALLEL_WORKERS={workers} exceeds {MAX_PARALLEL_WORKERS}; "
            f"using {MAX_PARALLEL_WORKERS}"
        )
        return MAX_PARALLEL_WORKERS
    return workers


def get_parallel_workers(default: int = DEFAULT_PARALLEL_WORKERS) -> int:
    """Resolve PARALLEL_WORKERS for indexing and the file watcher.

    ``default`` is used when the value is empty or not a positive integer.
    A full index uses ``DEFAULT_PARALLEL_WORKERS`` (10). The watcher passes
    ``WATCHER_DEFAULT_PARALLEL_WORKERS`` (4). A positive integer is returned
    to every caller, capped at ``MAX_PARALLEL_WORKERS``. ``load_config``
    supplies ``"4"`` from ``DEFAULT_CONFIG`` when the user has not set the
    key, so both paths use 4 in that case.

    A non-integer or non-positive value logs a warning before falling back.
    """
    from ...cli.config_manager import get_config_value

    raw = get_config_value("PARALLEL_WORKERS")
    if raw is None or str(raw).strip() == "":
        return _clamp_parallel_workers(default)

    try:
        workers = int(str(raw).strip())
    except (TypeError, ValueError):
        warning_logger(f"Invalid PARALLEL_WORKERS={raw!r}; using {default}")
        return _clamp_parallel_workers(default)

    if workers <= 0:
        warning_logger(f"Invalid PARALLEL_WORKERS={raw!r}; using {default}")
        return _clamp_parallel_workers(default)

    return _clamp_parallel_workers(workers)


def _seconds(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value), SECONDS_DECIMALS)


def index_timing_fields(
    timings: Optional[PhaseTimings],
    total_seconds: Optional[float],
    post_parse_seconds: Optional[float],
) -> Dict[str, Any]:
    """The timing keys of an index summary (both pipelines).

    ``phase_seconds``: the phases that ran (``PhaseTimings.as_dict``);
    ``total_seconds``: the pipeline's wall time up to the summary;
    ``post_parse_seconds``: everything after parsing, up to the summary — the
    window ``serialization_seconds`` always measured, which it keeps as a
    deprecated alias (to be removed one release later).
    """
    fields: Dict[str, Any] = {}
    if timings is not None:
        fields["phase_seconds"] = timings.as_dict()
    if total_seconds is not None:
        fields["total_seconds"] = _seconds(total_seconds)
    if post_parse_seconds is not None:
        fields["post_parse_seconds"] = _seconds(post_parse_seconds)
        fields["serialization_seconds"] = fields["post_parse_seconds"]
    return fields


def build_index_summary(
    files: List[Path],
    parsers: Dict[str, str],
    all_file_data: List[Dict[str, Any]],
    resolved_call_groups: tuple,
    post_parse_seconds: Optional[float] = None,
    parse_failures: Optional[List[Dict[str, Any]]] = None,
    *,
    timings: Optional[PhaseTimings] = None,
    total_seconds: Optional[float] = None,
    serialization_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Build CLI-facing metrics for a completed Tree-sitter indexing run.

    ``serialization_seconds`` is the deprecated name of ``post_parse_seconds``.
    """
    if serialization_seconds is not None:
        warnings.warn(
            "build_index_summary(serialization_seconds=...) is deprecated; pass "
            "post_parse_seconds (the same window: everything after parsing)",
            DeprecationWarning,
            stacklevel=2,
        )
        if post_parse_seconds is None:
            post_parse_seconds = serialization_seconds
    extension_counts = Counter()
    for file in files:
        extension = file.suffix or file.name
        language = parsers.get(file.suffix, "generic")
        extension_counts[f"{extension} ({language})"] += 1

    # Exclude the synthetic `<module>` frame the Python parser adds per file —
    # it is the attribution target for module-level calls, not a function the
    # user wrote, and counting it inflated every reported total by one per file.
    function_nodes = sum(
        1
        for file_data in all_file_data
        for func in file_data.get("functions", [])
        if not func.get("is_synthetic") and func.get("name") != "<module>"
    )
    class_nodes = sum(len(file_data.get("classes", [])) for file_data in all_file_data)
    call_edges = sum(len(group) for group in resolved_call_groups)

    failed = list(parse_failures or [])

    return {
        "total_scanned_files": len(files),
        "files_by_extension": dict(sorted(extension_counts.items())),
        "function_nodes": function_nodes,
        "class_nodes": class_nodes,
        "call_edges": call_edges,
        **index_timing_fields(timings, total_seconds, post_parse_seconds),
        # A run where files failed to parse used to be indistinguishable from a
        # clean one: the summary had no failure row at all.
        "failed_files": len(failed),
        "failed_file_details": failed,
    }


def publish_index_summary(
    summary: Dict[str, Any],
    index_summary: Optional[Dict[str, Any]],
    job_manager: JobManager,
    job_id: Optional[str],
) -> None:
    """Hand a finished run's summary to the caller's dict (CLI: ``GraphBuilder.last_index_summary``)
    and to the MCP job (``result.index_summary``, shown by ``check_job_status``). The job
    keeps its own copy: the builder's dict is cleared by its next run."""
    if index_summary is not None:
        index_summary.clear()
        index_summary.update(summary)
    if job_id:
        job_manager.update_job(job_id, result={"index_summary": dict(summary)})


_BATCH_ROWS = 5000  # of all queries for a group of files, which bounds the memory that one of them takes


def _batches(files: List[Dict[str, Any]], rows: int):
    """Neighbouring files with some *rows* rows to write together.

    A file that declares a `Module` is alone. The same Module can be declared in many files, as in Ruby: it is one node
    that takes the path of the file written last, and the links to its members are found by that path.
    """
    batch, count = [], 0
    for data in files:
        if data.get("modules"):
            if batch:
                yield batch
            yield [data]
            batch, count = [], 0
            continue
        batch.append(data)
        count += 1 + sum(len(v) for key, v in data.items() if isinstance(v, list) and key != "function_calls")
        if count >= rows:
            yield batch
            batch, count = [], 0
    if batch:
        yield batch


async def run_tree_sitter_index_async(
    path: Path,
    is_dependency: bool,
    job_id: Optional[str],
    cgcignore_path: Optional[str],
    writer: GraphWriter,
    job_manager: JobManager,
    parsers: Dict[str, str],
    get_parser: Callable[[str], Any],
    parse_file: Callable[[Path, Path, bool], Dict[str, Any]],
    add_minimal_file_node: Callable[[Path, Path, bool], None],
    call_resolution_diagnostics: Optional[List[Dict[str, Any]]] = None,
    index_summary: Optional[Dict[str, Any]] = None,
    *,
    _operation: Optional[IndexingOperation] = None,
) -> None:
    """Parse all discovered files, write symbols, then inheritance + CALLS."""
    if _operation is None:
        return await IndexingOperation(job_manager, job_id).run(
            lambda operation: run_tree_sitter_index_async(
                path, is_dependency, job_id, cgcignore_path, writer, job_manager,
                parsers, get_parser, parse_file, add_minimal_file_node,
                call_resolution_diagnostics, index_summary, _operation=operation,
            )
        )
    # Per-phase wall time (summary["phase_seconds"]); published to the writer, which
    # times its IMPORTS writes as their own phase inside write_nodes.
    timings = PhaseTimings()
    with recording(timings):
        await _run_tree_sitter_phases(
            path, is_dependency, job_id, cgcignore_path, writer, job_manager, parsers,
            get_parser, parse_file, add_minimal_file_node, call_resolution_diagnostics,
            index_summary, _operation, timings,
        )


async def _run_tree_sitter_phases(
    path: Path,
    is_dependency: bool,
    job_id: Optional[str],
    cgcignore_path: Optional[str],
    writer: GraphWriter,
    job_manager: JobManager,
    parsers: Dict[str, str],
    get_parser: Callable[[str], Any],
    parse_file: Callable[[Path, Path, bool], Dict[str, Any]],
    add_minimal_file_node: Callable[[Path, Path, bool], None],
    call_resolution_diagnostics: Optional[List[Dict[str, Any]]],
    index_summary: Optional[Dict[str, Any]],
    _operation: IndexingOperation,
    timings: PhaseTimings,
) -> None:
    _operation.check_cancelled()
    if job_id:
        job_manager.update_job(job_id, status=JobStatus.RUNNING)

    repo_root = path if path.is_dir() else path.parent.resolve()
    with timings.phase("discover"):
        await _operation.run_in_thread(writer.add_repository_to_graph, repo_root, is_dependency)
        repo_name = repo_root.name

        files, _ignore_root = await _operation.run_in_thread(
            discover_files_to_index, path, cgcignore_path, supported_extensions=set(parsers.keys())
        )

    if job_id:
        job_manager.update_job(job_id, total_files=len(files))

    debug_log("Starting pre-scan to build imports map...")
    with timings.phase("pre_scan"):
        imports_map = await _operation.run_in_thread(pre_scan_for_imports, files, parsers.keys(), get_parser)
    debug_log(f"Pre-scan complete. Found {len(imports_map)} definitions.")

    all_file_data: List[Dict[str, Any]] = []
    resolved_repo_path_str = path.resolve().as_posix() if path.is_dir() else path.parent.resolve().as_posix()

    processed_count = 0
    concurrency_limit = get_parallel_workers()
    semaphore = asyncio.Semaphore(concurrency_limit)
    
    async def process_file(file: Path) -> Optional[Dict[str, Any]]:
        nonlocal processed_count
        async with semaphore:
            _operation.check_cancelled()
            if not file.is_file():
                return None
            
            if job_id:
                job_manager.update_job(job_id, current_file=str(file))
            
            repo_path = path.resolve() if path.is_dir() else file.parent.resolve()
            
            try:
                # 1. Parse file (CPU bound, run in thread)
                file_data = await _operation.run_in_thread(parse_file, repo_path, file, is_dependency)
                
                file_data["_index_repo_path"] = str(repo_path)
                return file_data
            except Exception as e:
                _operation.check_cancelled(e)
                error_logger(f"Error indexing file {file}: {e}")
            
            return None

    # Process all files in parallel with the semaphore limit
    with timings.phase("parse"):
        tasks = [asyncio.create_task(process_file(f)) for f in files]
        try:
            for coro in asyncio.as_completed(tasks):
                file_data = await coro
                if file_data:
                    all_file_data.append(file_data)

                processed_count += 1
                if job_id:
                    job_manager.update_job(job_id, processed_files=processed_count)

                if processed_count % 50 == 0:
                    if os.environ.get("CGC_ACTIVE_PROGRESS_BAR") != "1":
                        info_logger(f"Processed {processed_count}/{len(files)} files...")
        finally:
            # as_completed does not join siblings when one task raises. Queued
            # parses must stop, and native workers must finish before finalization.
            await _operation.drain(tasks)

    if path.is_dir():
        kept = ParseCache(path.resolve())
        if redacts():
            await _operation.run_in_thread(kept.clear)  # from before the setting was turned on
        elif enabled():
            await _operation.run_in_thread(kept.trim, files)

    # Everything from here to the summary is the post-parse window (the window the
    # deprecated serialization_seconds always measured).
    post_parse_start = time.perf_counter()

    # Parsing remains concurrent, but graph writes are ordered so shared nodes
    # such as imported modules receive deterministic canonical metadata.
    # One unwritable file must not abort the run. There is no transaction here,
    # so an exception escaping this loop left a partially written graph with no
    # rollback and every remaining file silently unindexed.
    write_failures: List[Dict[str, Any]] = []
    # IMPORTS edges are written inside add_file_to_graph and timed there as their
    # own phase (write_imports), which write_nodes excludes.
    with timings.phase("write_nodes"):
        in_order = sorted(all_file_data, key=lambda data: str(data.get("path") or ""))
        batches: Dict[int, List[Dict[str, Any]]] = {}  # by the id of their first file
        parsed = [data for data in in_order if "error" not in data]
        for batch in _batches(parsed, _BATCH_ROWS):
            if len(batch) > 1:
                batches[id(batch[0])] = batch
        together: set = set()  # ids of the files that a batch has written
        for file_data in in_order:
            batch = batches.get(id(file_data))
            if batch:
                try:
                    await _operation.run_in_thread(
                        writer.add_files_to_graph, batch, repo_name, imports_map, resolved_repo_path_str
                    )
                    together.update(map(id, batch))
                except Exception as exc:  # noqa: BLE001 - they are written one by one, in their turn
                    _operation.check_cancelled(exc)
                    warning_logger(f"Writing {len(batch)} files together failed, writing them one by one: {exc}")
            repo_path = Path(file_data.pop("_index_repo_path"))
            if id(file_data) in together:
                continue
            try:
                if "error" not in file_data:
                    await _operation.run_in_thread(
                        writer.add_file_to_graph,
                        file_data,
                        repo_name,
                        imports_map,
                        repo_path_str=resolved_repo_path_str,
                    )
                elif not file_data.get("unsupported"):
                    await _operation.run_in_thread(
                        add_minimal_file_node,
                        Path(file_data["path"]),
                        repo_path,
                        is_dependency,
                    )
            except Exception as exc:  # noqa: BLE001 - keep indexing the other files
                _operation.check_cancelled(exc)
                # Must not be named `path`: that is the function's repo-root Path
                # parameter, still needed further down (`path.is_dir()`). Rebinding
                # it to this file's path string turned a single recoverable write
                # failure into an AttributeError that aborted the whole job.
                failed_path = file_data.get("path")
                # Retry once before giving up: writes are MERGE-idempotent, and a
                # transient failure under runner load silently costs the graph the
                # whole file's edges (observed as LadybugDB intermittently writing
                # ~51 fewer CONTAINS edges in the parity run, #1612).
                retried_ok = False
                if "error" not in file_data:
                    try:
                        await asyncio.sleep(0.2)
                        await _operation.run_in_thread(
                            writer.add_file_to_graph,
                            file_data,
                            repo_name,
                            imports_map,
                            repo_path_str=resolved_repo_path_str,
                        )
                        retried_ok = True
                        warning_logger(
                            f"Write for {failed_path} succeeded on retry after: {exc}"
                        )
                    except Exception as retry_exc:  # noqa: BLE001
                        _operation.check_cancelled(retry_exc)
                        exc = retry_exc
                if not retried_ok:
                    write_failures.append({"path": failed_path, "error": str(exc)})
                    error_logger(f"Failed to write {failed_path} to the graph: {exc}")
                    file_data["error"] = str(exc)
                    file_data["parse_failed"] = True

    if write_failures:
        warning_logger(
            f"{len(write_failures)} file(s) could not be written to the graph; "
            "the rest of the repository was still indexed."
        )

    # Capture genuine parse failures before the error entries are dropped —
    # build_index_summary runs much later, against the filtered list.
    parse_failures = [
        {"path": file_data.get("path"), "error": file_data.get("error")}
        for file_data in all_file_data
        if file_data.get("parse_failed")
    ]
    if parse_failures:
        warning_logger(
            f"{len(parse_failures)} file(s) failed to parse and contributed no "
            "symbols to the graph."
        )
        for failure in parse_failures[:10]:
            warning_logger(f"  parse failed: {failure['path']}: {failure['error']}")

    # Sort before post-processing. Files are appended in `asyncio.as_completed`
    # order, so the list order varies run to run with task scheduling. Everything
    # downstream that builds a map by iterating it — global_class_bases,
    # interface_implementors, class_method_index — then inherits that ordering,
    # and any last-writer-wins or first-match-wins choice becomes
    # nondeterministic. The graph write loop already sorted for exactly this
    # reason; resolution was left unsorted.
    all_file_data = sorted(
        (file_data for file_data in all_file_data if "error" not in file_data),
        key=lambda data: str(data.get("path") or ""),
    )

    info_logger(
        f"File processing complete. {len(all_file_data)} files parsed. "
        f"Starting post-processing phase (inheritance + function calls)..."
    )

    if job_id:
        job_manager.update_job(job_id, status_message="Resolving inheritance links...")
    info_logger(f"[INHERITS] Resolving inheritance links across {len(all_file_data)} files...")
    with timings.phase("inheritance"):
        inheritance_batch, csharp_files = await _operation.run_in_thread(
            build_inheritance_and_csharp_files, all_file_data, imports_map
        )
        implements_batch = await _operation.run_in_thread(build_go_implements_links, all_file_data)
        implements_batch.extend(await _operation.run_in_thread(build_haskell_implements_links, all_file_data))
        implements_batch.extend(await _operation.run_in_thread(build_elixir_implements_links, all_file_data))
        await _operation.run_in_thread(writer.write_inheritance_links, inheritance_batch, csharp_files, imports_map)
        await _operation.run_in_thread(writer.write_implements_links, implements_batch)
    # Keep graph writes sequential. Each await yields to health/status requests
    # and prevents scheduling the next phase after coroutine cancellation.
    with timings.phase("type_links"):
        for build_links, write_links in (
            (build_embeds_links, writer.write_embeds_links),
            (build_companion_of_links, writer.write_companion_of_links),
            (build_partial_of_links, writer.write_partial_of_links),
            (build_part_of_links, writer.write_part_of_links),
            (build_wails_model_links, writer.write_model_links),
        ):
            links = await _operation.run_in_thread(build_links, all_file_data)
            await _operation.run_in_thread(write_links, links)
    for build_links, write_links in (
        (build_metaclass_links, writer.write_metaclass_links),
        (build_decorated_by_links, writer.write_decorated_by_links),
        (build_binds_links, writer.write_binds_links),
        (build_previews_links, writer.write_previews_links),
    ):
        with timings.phase("decorated_by" if build_links is build_decorated_by_links else "type_links"):
            links = await _operation.run_in_thread(build_links, all_file_data, imports_map)
            await _operation.run_in_thread(write_links, links)
    # The two post-processing lines report phase sums (same text and windows as before).
    links_seconds = timings.seconds("inheritance", "type_links", "decorated_by")
    info_logger(f"Inheritance links created in {links_seconds:.1f}s. Starting function calls...")

    with timings.phase("calls_resolve"):
        resolved_calls = await _operation.run_in_thread(
            build_function_call_groups,
            all_file_data,
            imports_map,
            None,
            diagnostics=call_resolution_diagnostics,
        )
    if job_id:
        job_manager.update_job(job_id, status_message="Writing function CALLS edges...")
    with timings.phase("calls_write"):
        await _operation.run_in_thread(writer.write_function_call_groups, *resolved_calls)
    calls_seconds = timings.seconds("calls_resolve", "calls_write")
    info_logger(
        f"Function calls created in {calls_seconds:.1f}s. "
        f"Total post-processing: {links_seconds + calls_seconds:.1f}s"
    )

    # ── Framework post-passes: one phase (framework_links) ───────────────────
    with timings.phase("framework_links"):
        # ── C++: Class->Function edges (post-pass, after all files written) ───────
        # C++ method definitions live in .cpp while the Class node lives in .h.
        # The per-file write cannot create these edges reliably due to ordering;
        # this single repo-scoped pass runs after every node is in the graph.
        if job_id:
            job_manager.update_job(job_id, status_message="Linking C++ class-function edges...")
        info_logger("[CPP] Linking C++ out-of-line method definitions to their classes...")
        await _operation.run_in_thread(writer.write_cpp_class_function_links, resolved_repo_path_str)

        # ── File->CONTAINS invariant (empty-index race self-heal) ────────────────
        if job_id:
            job_manager.update_job(job_id, status_message="Verifying File->CONTAINS linking...")
        repaired_contains = await _operation.run_in_thread(writer.repair_missing_contains_links, resolved_repo_path_str)
        if repaired_contains:
            warning_logger(
                f"[INVARIANT] Back-filled File-[:CONTAINS] edges for: {repaired_contains}"
            )

        # ── Spring injection edges (#887) ─────────────────────────────────────────
        if job_id:
            job_manager.update_job(job_id, status_message="Processing Spring injection edges...")
        spring_inject_batch = []
        for fd in all_file_data:
            injections = fd.get("spring_injections")
            if injections:
                spring_inject_batch.extend(injections)
        if spring_inject_batch:
            info_logger(f"[SPRING] Writing {len(spring_inject_batch)} Spring injection edges...")
            await _operation.run_in_thread(
                writer.write_spring_inject_links, spring_inject_batch, str(path.resolve())
            )

        spring_bean_batch = []
        for fd in all_file_data:
            provisions = fd.get("spring_bean_provisions")
            if provisions:
                spring_bean_batch.extend(provisions)
        if spring_bean_batch:
            info_logger(f"[SPRING] Writing {len(spring_bean_batch)} Spring @Bean edges...")
            await _operation.run_in_thread(
                writer.write_spring_bean_links, spring_bean_batch, str(path.resolve())
            )

        # Also collect Spring endpoint / @Transactional properties from functions and write them
        endpoint_batch = []
        for fd in all_file_data:
            for fn in fd.get("functions", []):
                if fn.get("http_method") or fn.get("transactional"):
                    endpoint_batch.append({
                        "func_name": fn["name"],
                        "path": fn["path"],
                        "line_number": fn["line_number"],
                        "http_method": fn.get("http_method"),
                        "http_path": fn.get("http_path"),
                        "transactional": fn.get("transactional"),
                    })
        if endpoint_batch:
            await _operation.run_in_thread(writer.write_spring_endpoint_properties, endpoint_batch)

        # ── Maven / Gradle build graph (#888) ────────────────────────────────────
        if not is_dependency and path.is_dir():
            if job_id:
                job_manager.update_job(job_id, status_message="Processing Maven build graph...")
            try:
                from ...tools.languages.maven import parse_repo_maven
                maven_data = await _operation.run_in_thread(parse_repo_maven, path.resolve())
                if maven_data.get("modules"):
                    await _operation.run_in_thread(writer.write_maven_build_graph, maven_data, str(path.resolve()))
            except Exception as _me:
                info_logger(f"[MAVEN] Build graph failed (skipping): {_me}")

            if job_id:
                job_manager.update_job(job_id, status_message="Processing Gradle build graph...")
            try:
                from ...tools.languages.gradle import parse_repo_gradle
                gradle_data = await _operation.run_in_thread(parse_repo_gradle, path.resolve())
                if gradle_data.get("modules"):
                    await _operation.run_in_thread(writer.write_gradle_build_graph, gradle_data, str(path.resolve()))
            except Exception as _ge:
                info_logger(f"[GRADLE] Build graph failed (skipping): {_ge}")

        # ── ORM / datasource code linkage (#843) ─────────────────────────────────
        if job_id:
            job_manager.update_job(job_id, status_message="Processing ORM mappings...")
        orm_batch = []
        for fd in all_file_data:
            orm_mappings = fd.get("orm_mappings")
            if orm_mappings:
                orm_batch.extend(orm_mappings)
        if orm_batch:
            class_table_count = sum(1 for r in orm_batch if r.get("kind") == "class_table")
            query_count = sum(1 for r in orm_batch if r.get("kind") == "method_query")
            info_logger(
                f"[ORM] Writing {class_table_count} class→table mappings and {query_count} query links..."
            )
            await _operation.run_in_thread(writer.write_orm_mappings, orm_batch)
            await _operation.run_in_thread(writer.write_query_links, orm_batch)
            await _operation.run_in_thread(writer.write_spring_data_repo_links, orm_batch)

        # ── MyBatis XML mapper READS / WRITES edges ───────────────────────────────
        if not is_dependency and path.is_dir():
            if job_id:
                job_manager.update_job(job_id, status_message="Processing MyBatis XML mappers...")
            try:
                from ...tools.languages.mybatis import find_and_parse_mybatis_mappers
                mybatis_batch = await _operation.run_in_thread(find_and_parse_mybatis_mappers, path.resolve(), all_file_data)
                if mybatis_batch:
                    await _operation.run_in_thread(writer.write_mybatis_links, mybatis_batch)
            except Exception as _me:
                info_logger(f"[MYBATIS] Mapper parsing failed (skipping): {_me}")

    # ── Phase 4: embedding generation (optional, config-gated) ────────────────
    from ...cli.config_manager import get_config_value as _gcv
    embed_warning: Optional[str] = None
    if (_gcv("ENABLE_VECTOR_RESOLVE") or "false").lower() == "true":
        with timings.phase("embeddings"):
            # Probe first: with no backend installed the pipeline used to fail
            # inside a swallowed except at a log level that is off by default,
            # so 'vector resolve is working' and 'vector resolve has never run'
            # were indistinguishable (#1597).
            from .embeddings import probe_embedding_backend
            _ok, _detail = await _operation.run_in_thread(probe_embedding_backend)
            if not _ok:
                embed_warning = f"ENABLE_VECTOR_RESOLVE=true but embeddings were NOT generated: {_detail}"
                error_logger(f"[EMBED] {embed_warning}")
            else:
                if job_id:
                    job_manager.update_job(job_id, status_message="Generating embeddings...")
                try:
                    from .embeddings import EmbeddingPipeline
                    repo_path_str = path.resolve().as_posix()
                    info_logger("[EMBED] Starting embedding pipeline...")
                    def generate_embeddings():
                        EmbeddingPipeline(writer.driver).run(repo_path_str)

                    await _operation.run_in_thread(generate_embeddings)
                    info_logger("[EMBED] Embedding pipeline complete.")
                except Exception as _ee:
                    embed_warning = f"ENABLE_VECTOR_RESOLVE=true but the embedding pipeline failed: {_ee}"
                    error_logger(f"[EMBED] {embed_warning}")

    # ── Phase 5: inheritance-aware re-resolution (optional, config-gated) ─────
    if (_gcv("ENABLE_INHERIT_RESOLVE") or "false").lower() == "true":
        with timings.phase("inherit_reresolve"):
            if job_id:
                job_manager.update_job(job_id, status_message="Running inheritance re-resolution...")
            try:
                from .resolution.post_resolution import run_inheritance_reresolve
                repo_path_str = path.resolve().as_posix()

                def reresolve_inheritance():
                    vector_resolver = None
                    if (_gcv("ENABLE_VECTOR_RESOLVE") or "false").lower() == "true":
                        try:
                            from .vector_resolver import VectorResolver
                            vector_resolver = VectorResolver(writer.driver)
                        except Exception as _ve:
                            info_logger(f"[VECTOR] Resolver unavailable: {_ve}")
                    return run_inheritance_reresolve(writer.driver, repo_path_str, vector_resolver)

                improved = await _operation.run_in_thread(reresolve_inheritance)
                info_logger(f"[INHERIT-RESOLVE] Post-resolution complete: {improved} edges improved")
            except Exception as _ie:
                info_logger(f"[INHERIT-RESOLVE] Post-resolution failed (skipping): {_ie}")

    if index_summary is not None or job_id:
        post_parse_seconds = time.perf_counter() - post_parse_start
        summary = await _operation.run_in_thread(
            build_index_summary,
            files,
            parsers,
            all_file_data,
            resolved_calls,
            post_parse_seconds,
            parse_failures=parse_failures,
            timings=timings,
            total_seconds=timings.elapsed(),
        )
        if embed_warning:
            summary.setdefault("warnings", []).append(embed_warning)
        if write_failures:
            summary["unwritten_files"] = len(write_failures)
        publish_index_summary(summary, index_summary, job_manager, job_id)

    if job_id:
        job_manager.update_job(job_id, status=JobStatus.COMPLETED, end_time=datetime.now())
