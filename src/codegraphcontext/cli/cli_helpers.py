# src/codegraphcontext/cli/cli_helpers.py
import asyncio
import json
import uuid
import urllib.parse
from collections import Counter
from contextvars import ContextVar
from pathlib import Path
import time
import os
import sys
from typing import Optional, List, Dict, Any
import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.progress import (
    Progress,
    SpinnerColumn,
    TextColumn,
    BarColumn,
    TaskProgressColumn,
    TimeRemainingColumn,
    MofNCompleteColumn,
)

from ..core import get_database_manager
from ..core.embedded_recovery import DamagedDatabaseError, recover as recover_embedded_database
from ..core.repository_stats import repository_stats
from ..gateway_discovery import GatewayReadError, try_gateway_read
from ..core.jobs import JobManager
from ..core.read_timeout import read_driver
from ..tools.code_finder import CodeFinder
from ..tools.graph_builder import GraphBuilder
from ..utils import graph_shapes
from ..tools.package_resolver import get_local_package_path
from ..utils.debug_log import info_logger, warning_logger
from ..core.database import Neo4jConnectionError
from ..utils.repo_path import any_repo_matches_path, repo_record_matches_path
from .repository_selection import select_repository
from .config_manager import (
    resolve_context,
    ResolvedContext,
    register_repo_in_context,
    ensure_first_run_bootstrap,
    ContextConfigError,
    ContextNotFoundError,
    is_db_deletion_allowed,
)

console = Console()
_read_only_cli = ContextVar("cgc_read_only_cli", default=False)


def _fail_services_init() -> None:
    """Abort the CLI command when database/services could not be initialized."""
    raise typer.Exit(code=1)


def _kuzu_fallback_path(ctx: ResolvedContext) -> Optional[str]:
    """Derive a KùzuDB directory when falling back from another backend."""
    runtime = os.getenv("CGC_RUNTIME_DB_PATH")
    if runtime:
        return str(Path(runtime).expanduser().resolve())
    if ctx.db_path:
        return str(Path(ctx.db_path).parent / "kuzudb")
    try:
        from .config_manager import _default_global_db_path
        return _default_global_db_path("kuzudb")
    except Exception:
        return None


def _print_call_resolution_diagnostics(graph_builder: GraphBuilder, limit: int = 5) -> None:
    diagnostics = getattr(graph_builder, "last_call_resolution_diagnostics", [])
    if not diagnostics:
        return

    reason_counts = Counter(d.get("reason", "unknown") for d in diagnostics)
    summary = ", ".join(
        f"{reason}={count}" for reason, count in reason_counts.most_common()
    )
    console.print(
        f"[yellow]Skipped {len(diagnostics)} unresolved call relationship(s): {escape(summary)}[/yellow]"
    )
    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("Call", style="cyan", overflow="fold")
    table.add_column("Reason", style="yellow")
    table.add_column("Location", style="dim", overflow="fold")
    for diagnostic in diagnostics[:limit]:
        table.add_row(
            escape(str(diagnostic.get("full_call_name") or "")),
            escape(str(diagnostic.get("reason") or "")),
            escape(f"{diagnostic.get('caller_file_path')}:{diagnostic.get('line_number')}"),
        )
    console.print(table)


def _format_extension_counts(files_by_extension: Dict[str, int]) -> str:
    if not files_by_extension:
        return "None"
    return ", ".join(
        f"{extension}: {count}" for extension, count in files_by_extension.items()
    )


def _print_index_phase_timings(phase_seconds: Optional[Dict[str, float]],
                               total_seconds: Optional[float]) -> None:
    """Where the index time went: one row per phase that ran, in pipeline order."""
    if not phase_seconds:
        return
    from ..tools.indexing.phase_timings import INDEX_PHASES

    order = {name: i for i, name in enumerate(INDEX_PHASES)}
    table = Table(
        title="Index phase timings",
        show_header=True,
        header_style="bold cyan",
        box=box.ASCII,
    )
    table.add_column("Phase", style="cyan", no_wrap=True)
    table.add_column("Seconds", style="green", justify="right")
    table.add_column("% of total", style="green", justify="right")
    for name in sorted(phase_seconds, key=lambda n: (order.get(n, len(order)), n)):
        seconds = phase_seconds[name]
        share = f"{100.0 * seconds / total_seconds:.1f}%" if total_seconds else "-"
        table.add_row(name, f"{seconds:.2f}", share)
    console.print(table)


def _print_index_execution_summary(graph_builder: GraphBuilder) -> None:
    summary = getattr(graph_builder, "last_index_summary", None)
    if not summary:
        return

    table = Table(
        title="CGC Index Execution Summary",
        show_header=True,
        header_style="bold cyan",
        box=box.ASCII,
    )
    table.add_column("Metric", style="cyan", no_wrap=True)
    table.add_column("Value", style="green", overflow="fold")
    table.add_row("Total scanned files", str(summary.get("total_scanned_files", 0)))
    table.add_row(
        "Files by extension",
        _format_extension_counts(summary.get("files_by_extension", {})),
    )
    failed_files = summary.get("failed_files", 0)
    if failed_files:
        table.add_row("[red]Files failed to parse[/red]", f"[red]{failed_files}[/red]")
    table.add_row("Function nodes", str(summary.get("function_nodes", 0)))
    table.add_row("Class nodes", str(summary.get("class_nodes", 0)))
    table.add_row("CALLS edges", str(summary.get("call_edges", 0)))
    total_seconds = summary.get("total_seconds")
    if total_seconds is not None:
        table.add_row("Index seconds (total)", f"{total_seconds:.2f}")
    else:
        # A summary from before per-phase timings: its only timing is the window
        # after parsing (the deprecated serialization_seconds).
        post_parse = summary.get("post_parse_seconds", summary.get("serialization_seconds"))
        if post_parse is not None:
            table.add_row("Post-parse seconds", f"{post_parse:.2f}")
    console.print(table)
    _print_index_phase_timings(summary.get("phase_seconds"), total_seconds)
    # Always-visible warnings (#1597): these describe an explicitly enabled
    # feature that did NOT run — they must not depend on the log level.
    for warning in summary.get("warnings", []):
        console.print(f"[bold yellow]⚠ {escape(str(warning))}[/bold yellow]")


def _recover_database(db_manager: Any, error: DamagedDatabaseError, confirmed: bool) -> None:
    # not `console`, which says nothing in the quiet commands of the Git hooks
    Console(stderr=True).print(f"[bold red]{escape(str(error))}[/bold red]")
    asks = sys.stdin.isatty() and sys.stdout.isatty() and not console.quiet
    if not confirmed and not (asks and typer.confirm("Do that now?")):
        _fail_services_init()
    try:
        recovery = recover_embedded_database(db_manager)
    except Exception as e:
        console.print(f"[bold red]The database could not be recovered:[/bold red] {escape(str(e))}")
        _fail_services_init()
    console.print(f"[green]✓[/green] A copy of the damaged files is in {escape(str(recovery.kept))}")
    if recovery.repositories:
        console.print("The database still has these projects:")
        for path in recovery.repositories:
            console.print(f"  {escape(path)}")
        console.print("Run 'cgc index' in the one that was interrupted, and in each project that is not in the list.")
    else:
        console.print("Nothing could be read of them, the database is empty now. Run 'cgc index' in each of your projects.")


def recover_helper(context: Optional[str] = None) -> None:
    """Opens the database of the context, and recovers it if it is damaged."""
    db_manager, *_ = _initialize_services(context, recover=True)
    db_manager.close_driver()
    console.print("[green]✓[/green] The database can be opened.")


def _initialize_services(
    cli_context_flag: Optional[str] = None,
    cwd: Optional[Path] = None,
    *, read_only: bool = False, require_valid_config: bool = False, recover: bool = False,
) -> tuple[Any, Any, Any, ResolvedContext]:
    """
    Initializes and returns core service managers based on the resolved context.
    Returns (db_manager, graph_builder, code_finder, resolved_context).
    With *recover*, a damaged embedded database is recovered without a question.
    """
    ensure_first_run_bootstrap()
    console.print("[dim]Resolving context...[/dim]")
    try:
        ctx = resolve_context(cli_context_flag, cwd=cwd, require_valid_config=require_valid_config)
    except ContextConfigError as exc:
        console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1)
    
    # Let the user know what context we're operating in
    if ctx.mode == "named":
        console.print(f"[cyan]Context:[/cyan] {escape(str(ctx.context_name))} (Database: {escape(str(ctx.database))})")
    elif ctx.mode == "per-repo":
        console.print(f"[cyan]Context:[/cyan] Per-repo local mode (Database: {escape(str(ctx.database))})")
    else:
        # Default global mode — silent to keep CLI clean for existing users
        pass

    console.print("[dim]Initializing services and database connection...[/dim]")
    try:
        # Respect runtime/backend overrides. Context DB is only a default when
        # neither runtime override nor DEFAULT_DATABASE is already set.
        if (
            ctx.database
            and not os.getenv("CGC_RUNTIME_DB_TYPE")
            and not os.getenv("DEFAULT_DATABASE")
        ):
            os.environ["DEFAULT_DATABASE"] = ctx.database
        
        # Pass the exact DB path resolved from the context, or the runtime override
        runtime_path = os.getenv("CGC_RUNTIME_DB_PATH")
        db_manager = get_database_manager(db_path=runtime_path or ctx.db_path)
        if getattr(db_manager, "get_backend_type", lambda: "")() == "relate":
            # Pure reads must not contend with a gateway/watcher's writer lock.
            # A new CLI invocation opens a fresh native read-only snapshot.
            db_manager.read_only = read_only or _read_only_cli.get()
    except ValueError as e:
        console.print(f"[bold red]Database Configuration Error:[/bold red] {escape(str(e))}")
        _fail_services_init()

    try:
        db_manager.get_driver()
    except Exception as e:
        # Check if this is a FalkorDB failure that should trigger a KùzuDB fallback
        from ..core.database_falkordb import FalkorDBUnavailableError
        if isinstance(e, DamagedDatabaseError):
            _recover_database(db_manager, e, confirmed=recover)
        elif isinstance(e, FalkorDBUnavailableError):
            from ..core import mark_falkordb_unavailable
            mark_falkordb_unavailable()
            console.print(f"[yellow]⚠ FalkorDB Lite is not functional in this environment: {escape(str(e))}[/yellow]")
            console.print("[cyan]Falling back to KùzuDB for a reliable experience...[/cyan]")
            
            # Close the broken driver/socket
            try:
                db_manager.close_driver()
            except Exception:
                pass
            
            # Re-initialize explicitly with KùzuDB (never reuse the FalkorDB directory)
            from ..core.database_kuzu import KuzuDBManager
            kuzu_path = _kuzu_fallback_path(ctx)
            db_manager = KuzuDBManager(db_path=kuzu_path)
            try:
                db_manager.get_driver()
                console.print("[green]✓[/green] Successfully switched to KùzuDB fallback")
            except Exception as kuzu_e:
                console.print(f"[bold red]Critical Error:[/bold red] Both FalkorDB and KùzuDB failed: {escape(str(kuzu_e))}")
                _fail_services_init()
        else:
            selected_db = (
                os.environ.get("CGC_RUNTIME_DB_TYPE")
                or os.environ.get("DATABASE_TYPE")
                or os.environ.get("DEFAULT_DATABASE")
                or ""
            ).lower()

            if isinstance(e, Neo4jConnectionError):
                console.print(f"[bold red]{escape(str(e))}[/bold red]")
                allow_fallback = os.environ.get("CGC_ALLOW_NEO4J_FALLBACK", "false").lower() in {"1", "true", "yes", "on"}

                if selected_db == "neo4j" and allow_fallback:
                    console.print("[cyan]Neo4j failed and CGC_ALLOW_NEO4J_FALLBACK=true. Falling back to KuzuDB...[/cyan]")
                    try:
                        from ..core.database_kuzu import KuzuDBManager
                        db_manager = KuzuDBManager(db_path=_kuzu_fallback_path(ctx))
                        db_manager.get_driver()
                        console.print("[green]✓[/green] Successfully switched to KuzuDB fallback")
                    except Exception as kuzu_e:
                        console.print(f"[bold red]Critical Error:[/bold red] Neo4j failed and KuzuDB fallback failed: {escape(str(kuzu_e))}")
                        _fail_services_init()
                else:
                    if selected_db == "neo4j":
                        console.print("[yellow]Tip:[/yellow] To continue without Neo4j, rerun with --db kuzudb")
                    _fail_services_init()
            else:
                console.print(f"[bold red]Database Connection Error:[/bold red] {escape(str(e))}")
                if "Could not set lock on file" in str(e):
                    console.print(
                        "[yellow]Another CGC process already has this embedded database open. "
                        "If a CGC Gateway or watcher is running, use its MCP/HTTP interface "
                        "or stop it before running database-backed CLI commands.[/yellow]"
                    )
                else:
                    console.print("Please ensure your database is configured correctly or run 'cgc doctor'.")
                _fail_services_init()
    
    # The GraphBuilder requires an event loop, even for synchronous-style execution
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    graph_builder = GraphBuilder(db_manager, JobManager(), loop)
    code_finder = CodeFinder(db_manager)
    console.print("[dim]Services initialized.[/dim]")
    return db_manager, graph_builder, code_finder, ctx


async def _run_index_with_progress(graph_builder: GraphBuilder, path_obj: Path, is_dependency: bool = False, cgcignore_path: str = None, disable_progress: bool = False):
    """Internal helper to run indexing with a Live progress bar."""
    job_id = graph_builder.job_manager.create_job(str(path_obj), is_dependency=is_dependency)
    
    disable_progress = (
        disable_progress
        or not console.is_terminal
        or os.environ.get("CI", "").lower() == "true"
    )

    if not disable_progress:
        os.environ["CGC_ACTIVE_PROGRESS_BAR"] = "1"

    try:
        # Create the progress bar
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            MofNCompleteColumn(),
            TimeRemainingColumn(),
            TextColumn("[dim]{task.fields[filename]}"),
            console=console,
            transient=True,
            disable=disable_progress,
        ) as progress:
        
            task_id = progress.add_task(
                "Indexing...", 
                total=None,  # Will be updated once file discovery is done
                filename=""
            )

            indexing_task = asyncio.create_task(
                graph_builder.build_graph_from_path_async(path_obj, is_dependency=is_dependency, job_id=job_id, cgcignore_path=cgcignore_path)
            )

            from ..core.jobs import JobStatus
            
            # Poll for updates
            while not indexing_task.done():
                job = graph_builder.job_manager.get_job(job_id)
                if job:
                    if job.total_files > 0:
                        progress.update(task_id, total=job.total_files, completed=job.processed_files)
                    
                    # Prefer post-processing status over the last parsed file path
                    current_file = job.status_message or job.current_file or ""
                    if len(current_file) > 40:
                        current_file = "..." + current_file[-37:]
                    progress.update(task_id, filename=escape(current_file))

                    if job.status in [JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED]:
                        break
                
                await asyncio.sleep(0.1)

            # Wait for actual completion and handle final state
            try:
                await indexing_task
                job = graph_builder.job_manager.get_job(job_id)
                if job and job.status == JobStatus.FAILED:
                    error_msg = job.errors[0] if job.errors else "Unknown error"
                    raise RuntimeError(error_msg)
            except Exception as e:
                raise e
    finally:
        os.environ.pop("CGC_ACTIVE_PROGRESS_BAR", None)


def _initialize_index_services(path_obj: Path, context: Optional[str]) -> tuple[Any, Any, Any, ResolvedContext]:
    index_cwd = path_obj if path_obj.is_dir() else path_obj.parent
    services = _initialize_services(context, cwd=index_cwd, require_valid_config=True)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, _, _, ctx = services

    if not path_obj.exists():
        console.print(f"[red]Error: Path does not exist: {escape(str(path_obj))}[/red]")
        db_manager.close_driver()
        raise typer.Exit(code=1)

    # Register before skipping an existing graph (#1317) or deleting it for a forced rebuild.
    if ctx.mode == "named" and not register_repo_in_context(ctx.context_name, str(path_obj), auto_create=False):
        db_manager.close_driver()
        raise typer.Exit(code=1)
    return services


def _changes_since_index(graph_builder, path: Path, cgcignore_path: Optional[str]):
    """What changed since *path* was indexed, None if that is not known. Says so, unless nothing did."""
    try:
        changes = graph_builder.changes_since_index(path, cgcignore_path)
    except Exception as e:
        console.print(f"[yellow]Warning: Could not compare the files with the index: {escape(str(e))}[/yellow]")
        return None
    if changes is not None and not changes:
        graph_builder.refresh_commit_hash(path)
    elif changes is None:
        console.print(f"[yellow]Not known whether '{escape(str(path))}' changed since it was indexed. Indexing it again.[/yellow]")
    else:
        console.print(f"[yellow]Changed since the last index: {escape(str(changes))}[/yellow]")
        if changes.added:
            shown = ", ".join(Path(m).name for m in changes.added[:5])
            more = f" (+{len(changes.added) - 5} more)" if len(changes.added) > 5 else ""
            console.print(f"[dim]Missing: {escape(shown)}{more}[/dim]")
    return changes


def _delete_index(graph_builder, db_manager, path: Path, cgcignore_path: Optional[str] = None) -> None:
    console.print(f"[yellow]Deleting existing index for: {escape(str(path))}[/yellow]")
    try:
        inner = graph_builder.delete_for_rebuild(path, cgcignore_path)
        console.print("[green]✓[/green] Deleted old index")
        if inner:
            console.print(
                f"[yellow]Its files are also those of {escape(', '.join(inner))}. "
                "Index that again if you need it as a repository of its own.[/yellow]"
            )
    except Exception as e:
        console.print(f"[red]Error deleting old index: {escape(str(e))}[/red]")
        db_manager.close_driver()
        raise typer.Exit(code=1)


def index_helper(path: str, context: Optional[str] = None, no_progress: bool = False):
    """Synchronously indexes a repository in a given context."""
    time_start = time.time()
    path_obj = Path(path).resolve()
    db_manager, graph_builder, code_finder, ctx = _initialize_index_services(path_obj, context)

    indexed_repos = code_finder.list_indexed_repositories()
    repo_exists = any_repo_matches_path(indexed_repos, path_obj)

    if repo_exists:
        changes = _changes_since_index(graph_builder, path_obj, ctx.cgcignore_path)
        if changes is not None and not changes:
            console.print(f"[yellow]Repository '{escape(str(path))}' is already indexed and has not changed. Skipping.[/yellow]")
            console.print("[dim]💡 Tip: Use 'cgc index --force' to re-index[/dim]")
            db_manager.close_driver()
            return
        _delete_index(graph_builder, db_manager, path_obj, ctx.cgcignore_path)

    console.print(f"Starting indexing for: {path_obj}", markup=False)

    try:
        asyncio.run(_run_index_with_progress(graph_builder, path_obj, is_dependency=False, cgcignore_path=ctx.cgcignore_path, disable_progress=no_progress))
        time_end = time.time()
        elapsed = time_end - time_start
        _print_call_resolution_diagnostics(graph_builder)
        _print_index_execution_summary(graph_builder)
        console.print(f"[green]Successfully finished indexing: {escape(str(path_obj))} in {elapsed:.2f} seconds[/green]")
        
        # Check if auto-watch is enabled
        try:
            from codegraphcontext.cli.config_manager import get_config_value
            auto_watch = get_config_value('ENABLE_AUTO_WATCH')
            if auto_watch and str(auto_watch).lower() == 'true':
                console.print("\n[cyan]🔍 ENABLE_AUTO_WATCH is enabled. Starting watcher...[/cyan]")
                db_manager.close_driver()  # Close before starting watcher
                watch_helper(path)  # This will block the terminal
                return  # watch_helper handles its own cleanup
        except Exception as e:
            console.print(f"[yellow]Warning: Could not check ENABLE_AUTO_WATCH: {escape(str(e))}[/yellow]")
            
    except Exception as e:
        console.print(f"[bold red]An error occurred during indexing:[/bold red] {escape(str(e))}")
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()


def add_package_helper(package_name: str, language: str, context: Optional[str] = None):
    """Synchronously indexes a package."""
    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, graph_builder, code_finder, ctx = services

    package_path_str = get_local_package_path(package_name, language)
    if not package_path_str:
        console.print(f"[red]Error: Could not find package '{escape(str(package_name))}' for language '{escape(str(language))}'.[/red]")
        db_manager.close_driver()
        raise typer.Exit(code=1)

    package_path = Path(package_path_str)
    
    indexed_repos = code_finder.list_indexed_repositories()
    if any(repo.get("name") == package_name for repo in indexed_repos if repo.get("is_dependency")):
        console.print(f"[yellow]Package '{escape(str(package_name))}' is already indexed. Skipping.[/yellow]")
        db_manager.close_driver()
        return

    console.print(f"Starting indexing for package '{package_name}' at: {package_path}", markup=False)

    try:
        asyncio.run(_run_index_with_progress(graph_builder, package_path, is_dependency=True, cgcignore_path=ctx.cgcignore_path))
        _print_call_resolution_diagnostics(graph_builder)
        _print_index_execution_summary(graph_builder)
        console.print(f"[green]Successfully finished indexing package: {escape(str(package_name))}[/green]")
    except Exception as e:
        console.print(f"[bold red]An error occurred during package indexing:[/bold red] {escape(str(e))}")
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()


def _gateway_cli_read(operation, path, context):
    """Resolve context and try private discovery before opening any database."""
    ensure_first_run_bootstrap()
    try:
        ctx = resolve_context(context)
    except ContextNotFoundError:
        return None  # The ordinary initialization path renders this error.
    try:
        data = try_gateway_read(ctx, operation, path)
    except GatewayReadError as exc:
        console.print(f"[bold red]Gateway read failed:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc
    if data is not None:
        console.print("[dim]Resolving context...[/dim]")
        if ctx.mode == "named":
            console.print(f"[cyan]Context:[/cyan] {escape(str(ctx.context_name))} (Database: {escape(str(ctx.database))})")
        elif ctx.mode == "per-repo":
            console.print(f"[cyan]Context:[/cyan] Per-repo local mode (Database: {escape(str(ctx.database))})")
        console.print("[dim]Reading through local CGC Gateway...[/dim]")
    return data


def list_repos_helper(context: Optional[str] = None):
    """Lists all indexed repositories."""
    data = _gateway_cli_read("list", None, context)
    db_manager = None
    if data is None:
        services = _initialize_services(context)
        if not all(services[:3]):
            _fail_services_init()
        db_manager, _, code_finder, ctx = services
    
    try:
        repos = data["repositories"] if data is not None else code_finder.list_indexed_repositories()
        if not repos:
            console.print("[yellow]No repositories indexed yet.[/yellow]")
            return

        table = Table(show_header=True, header_style="bold magenta")
        table.add_column("Name", style="dim")
        table.add_column("Path")
        table.add_column("Type")

        for repo in repos:
            repo_type = "Dependency" if repo.get("is_dependency") else "Project"
            table.add_row(
                escape(str(repo.get("name") or "")),
                escape(str(repo.get("path") or "")),
                repo_type,
            )
        
        console.print(table)
    except Exception as e:
        console.print(f"[bold red]An error occurred:[/bold red] {escape(str(e))}")
    finally:
        if db_manager is not None:
            db_manager.close_driver()


def delete_selected_repository_helper(context: Optional[str] = None):
    """Select and confirm an indexed key while keeping its database open."""
    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()
    db_manager, graph_builder, code_finder, _ = services
    try:
        repositories = code_finder.list_indexed_repositories()
        if not repositories:
            console.print("[yellow]No repositories to delete.[/yellow]")
            raise typer.Exit(code=1)
        repo_path = select_repository(repositories)
        if repo_path is None:
            console.print("[yellow]Deletion cancelled.[/yellow]")
            raise typer.Exit(code=1)
        console.print("About to delete the graph for: " + repo_path, markup=False)
        console.print("[dim]This is irreversible; re-indexing is the only way back.[/dim]")
        if not typer.confirm("Proceed?", default=False):
            console.print("[yellow]Deletion cancelled.[/yellow]")
            raise typer.Exit(code=1)
        # The selection is a database identity, not a path supplied by the user.
        # Resolving it again could follow a new symlink to a different repository.
        if not graph_builder.delete_indexed_repository_from_graph(repo_path):
            console.print("Repository not found in graph: " + repo_path, markup=False)
            raise typer.Exit(code=1)
        console.print("Successfully deleted repository: " + repo_path, markup=False)
    except (KeyboardInterrupt, EOFError, typer.Abort):
        console.print("[yellow]Deletion cancelled.[/yellow]")
        raise typer.Exit(code=1)
    except typer.Exit:
        raise
    except Exception as e:
        console.print(f"[bold red]An error occurred:[/bold red] {escape(str(e))}")
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()


def delete_helper(repo_path: str, context: Optional[str] = None):
    """Deletes a repository from the graph."""
    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, graph_builder, _, ctx = services
    
    try:
        if graph_builder.delete_repository_from_graph(repo_path):
            console.print(f"[green]Successfully deleted repository: {escape(str(repo_path))}[/green]")
        else:
            console.print(f"[yellow]Repository not found in graph: {escape(str(repo_path))}[/yellow]")
            console.print("[dim]Tip: Use 'cgc list' to see available repositories.[/dim]")
            raise typer.Exit(code=1)
    except typer.Exit:
        # Control flow, not an error — let it through so the exit code survives.
        raise
    except Exception as e:
        console.print(f"[bold red]An error occurred:[/bold red] {escape(str(e))}")
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()

def _print_query_exception(e: Exception, query: str) -> None:
    """
    Pretty-print a database query exception, surfacing the raw driver
    error message so Cypher syntax problems are clearly visible.
    """
    import traceback

    error_type = type(e).__name__
    error_module = type(e).__module__ or ""

    # Neo4j: CypherSyntaxError and other ClientError subclasses carry
    # a .message and .code attribute with the full server-side detail.
    if "neo4j" in error_module:
        code = getattr(e, "code", None)
        msg = getattr(e, "message", None) or str(e)
        console.print(f"[bold red]Query Error ({error_type}):[/bold red]")
        if code:
            console.print(f"  [yellow]Code:[/yellow] {escape(str(code))}")
        console.print(f"  [yellow]Message:[/yellow] {escape(str(msg))}")

    # FalkorDB: ResponseError / exceptions in falkordb or redis packages
    elif "falkordb" in error_module or "redis" in error_module:
        console.print(f"[bold red]Query Error ({error_type}):[/bold red]")
        console.print(f"  [yellow]Database message:[/yellow] {escape(str(e))}")

    # KuzuDB: RuntimeError from the kuzu extension
    # KuzuDB: RuntimeError from the kuzu extension or database_kuzu wrapper
    elif "kuzu" in error_module or (
        error_type == "RuntimeError" and "Parser exception" in str(e)
    ):
        console.print(f"[bold red]Query Error ({error_type}):[/bold red]")
        console.print(f"  [yellow]Database message:[/yellow] {escape(str(e))}")

    else:
        # Fallback: unknown backend — print type + message + traceback
        console.print(f"[bold red]An error occurred while executing query ({error_type}):[/bold red]")
        console.print(f"  [yellow]Message:[/yellow] {escape(str(e))}")
        console.print("[dim]--- Traceback ---[/dim]")
        console.print(f"[dim]{escape(traceback.format_exc())}[/dim]")

    console.print(f"\n[dim]Failed query:[/dim]")
    console.print(f"[dim]  {escape(str(query))}[/dim]")


def cypher_helper(query: str, context: Optional[str] = None):
    """Executes a read-only Cypher query."""
    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, _, _, ctx = services

    from ..utils.cypher_readonly import is_read_only_cypher, read_only_rejection_message

    if not is_read_only_cypher(query):
        console.print(f"[bold red]Error:[/bold red] {read_only_rejection_message()}")
        db_manager.close_driver()
        raise typer.Exit(code=1)

    backend = getattr(db_manager, "get_backend_type", lambda: "neo4j")()
    # Neo4j honours default_access_mode natively; FalkorDB routes READ sessions
    # through GRAPH.RO_QUERY for server-enforced read-only execution.
    session_kwargs = (
        {"default_access_mode": "READ"}
        if backend in ("neo4j", "falkordb", "falkordb-remote")
        else {}
    )

    try:
        # the execute_cypher_query ceiling (TOOL_QUERY_TIMEOUTS) applies to `cgc query` too
        with read_driver(db_manager, tool="execute_cypher_query").session(**session_kwargs) as session:
            result = session.run(query)
            records = [record.data() for record in result]
            console.print(json.dumps(records, indent=2), markup=False)
    except Exception as e:
        _print_query_exception(e, query)
        db_manager.close_driver()
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()


def cypher_helper_visual(query: str, context: Optional[str] = None):
    """Executes a read-only Cypher query and visualizes the results."""
    from .visualizer import visualize_cypher_results
    from ..utils.cypher_readonly import is_read_only_cypher, read_only_rejection_message

    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, _, _, ctx = services

    if not is_read_only_cypher(query):
        console.print(f"[bold red]Error:[/bold red] {read_only_rejection_message()}")
        db_manager.close_driver()
        raise typer.Exit(code=1)

    try:
        visualize_cypher_results(query)
    except Exception as e:
        _print_query_exception(e, query)
        db_manager.close_driver()
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()


import uvicorn
import urllib.parse
from ..viz.server import run_server, set_db_manager

_OFFLINE_VIZ_DEFAULT_QUERY = """
MATCH (n)-[r]->(m)
RETURN n, r, m
LIMIT 300
"""


def _render_offline_visualization(
    db_manager,
    repo_path: Optional[str] = None,
    cypher_query: Optional[str] = None,
    output_path: Optional[str] = None,
) -> None:
    """Render the graph with the dependency-free single-file HTML renderer.

    The React frontend in ``viz/dist`` is not shipped in the wheel, which made
    every visualization entry point a hard failure on a plain ``pip install``.
    ``utils/visualize_graph.py`` is a complete, zero-dependency renderer that
    was sitting in the package with no callers — this wires it up so the
    command degrades to a working (simpler) view instead of exiting 1.
    """
    from ..utils.visualize_graph import open_in_browser, build_graph_data

    query = cypher_query or _OFFLINE_VIZ_DEFAULT_QUERY
    nodes: Dict[Any, Dict[str, Any]] = {}
    edges: List[Dict[str, Any]] = []

    def _ident(value) -> Optional[str]:
        return None if value is None else str(value)

    # Backend shape handling — which driver returns what, and why each spelling
    # has to be accepted — lives in utils/graph_shapes, shared with the live
    # web renderer in viz/server.py so the two cannot drift apart again.
    _meta = graph_shapes.meta
    _has_meta = graph_shapes.has_meta
    _is_relationship = graph_shapes.is_relationship
    _is_node = graph_shapes.is_node

    def _node_payload(value) -> Dict[str, Any]:
        if hasattr(value, "labels"):
            # FalkorDB's Node keeps properties in `.properties` and is not
            # itself iterable; Neo4j's Node supports dict() via Mapping.
            props = dict(value.properties) if hasattr(value, "properties") else dict(value)
            labels = list(getattr(value, "labels", []) or [])
            label = labels[0] if labels else "Node"
            node_id = getattr(value, "element_id", None) or getattr(value, "id", None)
        else:
            props, label = dict(value), _meta(value, "_label", "Node")
            node_id = _meta(value, "_id")
        if node_id is None:
            node_id = props.get("path") or props.get("name")
        
        name = props.get("name") or props.get("path") or ""
        if name == "<module>":
            _fpath = props.get("path") or props.get("file_path") or ""
            if _fpath:
                name = Path(_fpath).name
            else:
                name = "<module>"

        return {
            "id": _ident(node_id),
            "label": label,
            "name": name,
            "file_path": props.get("path", ""),
            "line_number": props.get("line_number"),
        }

    def _node_ref_id(ref) -> Any:
        # Neo4j's start_node/end_node are full Node objects; FalkorDB's
        # src_node/dest_node are already the bare node id (an int).
        if isinstance(ref, (int, str)):
            return ref
        return getattr(ref, "element_id", None) or getattr(ref, "id", None)

    def _edge_payload(value) -> Optional[Dict[str, Any]]:
        # Neo4j: .start_node/.end_node/.type. FalkorDB: .src_node/.dest_node/
        # .relation.
        start = getattr(value, "start_node", None)
        if start is None:
            start = getattr(value, "src_node", None)
        end = getattr(value, "end_node", None)
        if end is None:
            end = getattr(value, "dest_node", None)
        if start is not None and end is not None:
            return {
                "source": _ident(_node_ref_id(start)),
                "target": _ident(_node_ref_id(end)),
                "type": getattr(value, "type", None) or getattr(value, "relation", "RELATED"),
            }
        if isinstance(value, dict):
            return {
                "source": _ident(_meta(value, "_src")),
                "target": _ident(_meta(value, "_dst")),
                "type": _meta(value, "_label", "RELATED"),
            }
        return None

    with read_driver(db_manager).session() as session:
        for record in session.run(query):
            values = list(record.values()) if hasattr(record, "values") else list(record)
            for value in values:
                if _is_node(value):
                    payload = _node_payload(value)
                    if payload["id"] is not None:
                        nodes[payload["id"]] = payload
                elif _is_relationship(value):
                    edge = _edge_payload(value)
                    if edge and edge["source"] and edge["target"]:
                        edges.append(edge)

    if not nodes:
        console.print(
            "[yellow]No graph data returned — index a repository first "
            "with 'cgc index <path>'.[/yellow]"
        )
        raise typer.Exit(code=1)

    title = f"CGC Code Graph — {Path(repo_path).name}" if repo_path else "CGC Code Graph"
    graph_data = build_graph_data(list(nodes.values()), edges)
    path = open_in_browser(graph_data, title=title, output_path=output_path)
    console.print(
        f"[green]Rendered {len(nodes)} nodes and {len(edges)} edges to[/green] {escape(str(path))}"
    )


def visualize_helper(
    repo_path: Optional[str] = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    context: Optional[str] = None,
    cypher_query: Optional[str] = None,
):
    """Generates an interactive visualization using the Playground UI."""
    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, _, _, ctx = services
    
    # Set the DB manager for the server
    set_db_manager(db_manager)
    
    # Determine the static directory (built React app)
    # This points to src/codegraphcontext/viz/dist where we build the website
    # (relative to src/codegraphcontext/cli/cli_helpers.py)
    # Using .resolve() is more robust for path comparison and existence checks
    this_file = Path(__file__).resolve()
    package_root = this_file.parent.parent
    static_dir = package_root / "viz" / "dist"
    
    # Fallback for development if not yet built in viz/dist
    if not static_dir.exists():
        # Look for website/dist in the project root (3 levels up from cli/cli_helpers.py, 4 parents)
        # 1: cli/, 2: codegraphcontext/, 3: src/, 4: project_root/
        project_root = this_file.parent.parent.parent.parent
        dev_static_dir = project_root / "website" / "dist"
        
        # Also try one level up from package_root just in case of different layouts
        alt_dev_dir = package_root.parent.parent / "website" / "dist"
        
        if dev_static_dir.exists():
            static_dir = dev_static_dir
        elif alt_dev_dir.exists():
            static_dir = alt_dev_dir
        else:
            # Last resort: try current working directory
            cwd_static_dir = Path.cwd() / "website" / "dist"
            if cwd_static_dir.exists():
                static_dir = cwd_static_dir
            else:
                console.print("[bold red]Visualization assets not found.[/bold red]")
                console.print("[dim]Checked paths:[/dim]")
                console.print(f"  [dim]- {escape(str(package_root / 'viz' / 'dist'))}[/dim]")
                console.print(f"  [dim]- {escape(str(dev_static_dir))}[/dim]")
                console.print(f"  [dim]- {escape(str(alt_dev_dir))}[/dim]")
                console.print(f"  [dim]- {escape(str(cwd_static_dir))}[/dim]")
                console.print(
                    "[dim]If you installed from PyPI, upgrade after the next release "
                    "(wheels must bundle viz/dist). If you are developing from source, run:[/dim]"
                )
                console.print("  [cyan]./scripts/sync_viz_dist.sh[/cyan]")
                console.print(
                    "[dim]or[/dim] [cyan]cd website && npm ci && npm run build[/cyan] "
                    "[dim]then sync[/dim] [cyan]website/dist[/cyan] [dim]→[/dim] "
                    "[cyan]src/codegraphcontext/viz/dist[/cyan][dim].[/dim]"
                )
                console.print(
                    "\n[yellow]Falling back to the built-in offline renderer.[/yellow]"
                )
                try:
                    return _render_offline_visualization(
                        db_manager, repo_path=repo_path, cypher_query=cypher_query
                    )
                finally:
                    db_manager.close_driver()

    index_html = static_dir / "index.html"
    if not index_html.is_file():
        console.print(
            f"[bold red]Invalid visualization bundle:[/bold red] missing {escape(str(index_html))}"
        )
        db_manager.close_driver()
        raise SystemExit(1)

    # Construct the URL
    backend_url = f"http://localhost:{port}"
    params = {"backend": backend_url}
    if repo_path:
        params["repo_path"] = str(Path(repo_path).resolve())
    if cypher_query:
        params["cypher_query"] = cypher_query

    query_string = urllib.parse.urlencode(params)
    visualization_url = f"{backend_url}/explore?{query_string}"
    
    console.print(f"[green]Starting visualizer server on {escape(backend_url)}...[/green]")
    console.print(f"[cyan]Opening Playground UI:[/cyan] {escape(visualization_url)}")
    
    # Open browser in a separate thread/process if possible, or just before starting server
    def open_browser():
        import time
        import webbrowser
        time.sleep(1.5) # Give the server a moment to start
        webbrowser.open(visualization_url)
    
    import threading
    threading.Thread(target=open_browser, daemon=True).start()
    
    try:
        run_server(host=host, port=port, static_dir=str(static_dir))
    except Exception as e:
        console.print(f"[bold red]An error occurred while running the server:[/bold red] {escape(str(e))}")
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()


def reindex_helper(path: str, context: Optional[str] = None, no_progress: bool = False, if_changed: bool = False):
    """Re-index by deleting and rebuilding the repository, with *if_changed* only if its files changed."""
    time_start = time.time()
    path_obj = Path(path).resolve()
    db_manager, graph_builder, code_finder, ctx = _initialize_index_services(path_obj, context)

    # Check if already indexed
    indexed_repos = code_finder.list_indexed_repositories()
    repo_exists = any_repo_matches_path(indexed_repos, path_obj)

    if repo_exists:
        if if_changed:
            changes = _changes_since_index(graph_builder, path_obj, ctx.cgcignore_path)
            if changes is not None and not changes:
                console.print(f"[green]The index of '{escape(str(path))}' is up to date.[/green]")
                db_manager.close_driver()
                return
        _delete_index(graph_builder, db_manager, path_obj, ctx.cgcignore_path)

    console.print(f"[cyan]Re-indexing: {escape(str(path_obj))}[/cyan]")
    
    try:
        asyncio.run(_run_index_with_progress(graph_builder, path_obj, is_dependency=False, cgcignore_path=ctx.cgcignore_path, disable_progress=no_progress))
        time_end = time.time()
        elapsed = time_end - time_start
        _print_call_resolution_diagnostics(graph_builder)
        _print_index_execution_summary(graph_builder)
        console.print(f"[green]Successfully re-indexed: {escape(str(path))} in {elapsed:.2f} seconds[/green]")
    except Exception as e:
        console.print(f"[bold red]An error occurred during re-indexing:[/bold red] {escape(str(e))}")
        raise typer.Exit(code=1)
    finally:
        db_manager.close_driver()


def update_helper(path: str, context: Optional[str] = None, quiet: bool = False):
    """Rebuild the index of a path if its files changed.

    When *quiet* is True (e.g. when invoked from Git hooks with --quiet),
    Rich console output, including progress rendering, is suppressed.
    """
    if quiet:
        console.quiet = True
        try:
            reindex_helper(path, context, if_changed=True)
        finally:
            console.quiet = False
        return
    console.print("[cyan]Updating repository index...[/cyan]")
    reindex_helper(path, context, if_changed=True)


def clean_helper(context: Optional[str] = None):
    """Remove orphaned nodes and relationships from the database."""
    if not is_db_deletion_allowed():
        console.print(
            "[bold red]Error:[/bold red] Database cleanup is disabled. "
            "Set ALLOW_DB_DELETION=true in config to enable."
        )
        raise typer.Exit(code=1)

    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, _, _, ctx = services
    
    console.print("[cyan]🧹 Cleaning database (removing orphaned nodes)...[/cyan]")
    
    try:
        total_deleted = 0
        batch_size = 500
        
        with db_manager.get_driver().session() as session:
            # Delete nodes with no incoming relationships (true orphans).
            # Parameters (HAS_PARAMETER), import Modules (IMPORTS), etc. are kept.
            while True:
                result = session.run("""
                    MATCH (n)
                    WHERE NOT n:Repository
                      AND NOT ()-[]->(n)
                    WITH n LIMIT $batch_size
                    DETACH DELETE n
                    RETURN count(n) as deleted
                """, batch_size=batch_size)
                record = result.single()
                deleted_count = record["deleted"] if record else 0
                total_deleted += deleted_count
                
                if deleted_count == 0:
                    break
                    
                console.print(f"[dim]  Deleted {deleted_count} orphaned nodes (batch)...[/dim]")
            
            if total_deleted > 0:
                console.print(f"[green]✓[/green] Deleted {total_deleted} orphaned nodes total")
            else:
                console.print("[green]✓[/green] No orphaned nodes found")
            
        console.print("[green]✅ Database cleanup complete![/green]")
    except Exception as e:
        console.print(f"[bold red]An error occurred during cleanup:[/bold red] {escape(str(e))}")
    finally:
        db_manager.close_driver()


def stats_helper(path: str = None, context: Optional[str] = None):
    """Show indexing statistics for a repository or overall."""
    path_obj = Path(path).resolve() if path else None
    # Stored repository paths use forward slashes on every platform.
    repo_path = path_obj.as_posix() if path_obj else None
    data = _gateway_cli_read("stats", repo_path, context)
    db_manager = None
    if data is None:
        services = _initialize_services(context)
        if not all(services[:3]):
            _fail_services_init()
        db_manager, _, _, _ = services

    try:
        if path_obj:
            console.print(f"[cyan]📊 Statistics for: {escape(str(path_obj))}[/cyan]\n")
        else:
            console.print("[cyan]📊 Overall Database Statistics[/cyan]\n")
        if data is None:
            data = repository_stats(db_manager, repo_path)
        if not data["found"]:
            console.print(f"[red]Repository not found: {escape(str(path_obj))}[/red]")
            return
        counts = data["counts"]
        if not counts:
            console.print("[yellow]No data indexed yet.[/yellow]")
            return
        table = Table(show_header=True, header_style="bold magenta")
        table.add_column("Metric", style="cyan")
        table.add_column("Count", style="green", justify="right")
        for label, count in counts.items():
            if label in {"Interfaces", "Traits", "Structs", "Enums"} and not count:
                continue
            table.add_row(label, str(count))
        console.print(table)
    except Exception as e:
        console.print(f"[bold red]An error occurred:[/bold red] {escape(str(e))}")
    finally:
        if db_manager is not None:
            db_manager.close_driver()


def watch_helper(
    path: str,
    context: Optional[str] = None,
    use_polling: Optional[bool] = None,
    sync_on_start: bool = False,
):
    """Watch a directory for changes and auto-update the graph (blocking mode)."""
    import logging
    from ..core.watcher import CodeWatcher
    
    # Suppress verbose watchdog DEBUG logs
    logging.getLogger('watchdog').setLevel(logging.WARNING)
    logging.getLogger('watchdog.observers').setLevel(logging.WARNING)
    logging.getLogger('watchdog.observers.inotify_buffer').setLevel(logging.WARNING)
    
    services = _initialize_services(context)
    if not all(services[:3]):
        _fail_services_init()

    db_manager, graph_builder, code_finder, ctx = services
    path_obj = Path(path).resolve()

    if not path_obj.exists():
        console.print(f"[red]Error: Path does not exist: {escape(str(path_obj))}[/red]")
        db_manager.close_driver()
        raise typer.Exit(code=1)
    
    if not path_obj.is_dir():
        console.print(f"[red]Error: Path must be a directory: {escape(str(path_obj))}[/red]")
        db_manager.close_driver()
        raise typer.Exit(code=1)

    console.print(f"[bold cyan]🔍 Watching {escape(str(path_obj))} for changes...[/bold cyan]")
    
    # Check if already indexed — use File node count as a robust fallback so a
    # transient empty result from list_indexed_repositories never triggers a
    # destructive full rescan of an already-populated graph.
    indexed_repos = code_finder.list_indexed_repositories()
    is_indexed = any_repo_matches_path(indexed_repos, path_obj)
    record = next((repo for repo in indexed_repos if repo_record_matches_path(repo, path_obj)), {})
    is_outdated = bool(record.get("outdated")) or record.get("unfinished") == "interrupted"
    if is_outdated:
        # What the watcher writes would stand beside what another version wrote.
        console.print(
            "[yellow]⚠[/yellow]  Another version of CodeGraphContext, or one with other settings, wrote the index, "
            "it was interrupted, or KuzuDB lost links of it. Indexing again..."
        )
        _delete_index(graph_builder, db_manager, path_obj, ctx.cgcignore_path)
        is_indexed = False
    elif record.get("unfinished"):
        console.print("[yellow]⚠[/yellow]  Another process seems to index the repository right now.")
    elif not is_indexed:
        # Fallback: count File nodes whose path starts with this repo's path.
        # If > 100 exist, the repo is clearly already indexed — skip the scan.
        try:
            with code_finder.driver.session() as _s:
                _r = _s.run(
                    "MATCH (n:File) WHERE n.path STARTS WITH $p RETURN count(n) AS c",
                    p=path_obj.as_posix() + "/"
                )
                _count = _r.single()["c"]
            if _count > 100:
                info_logger(
                    f"[watch] list_indexed_repositories returned no match for {path_obj} "
                    f"but {_count} File nodes exist — treating as already indexed."
                )
                is_indexed = True
        except Exception as _e:
            warning_logger(f"[watch] Fallback indexed check failed: {_e}")
    
    # Create watcher instance
    job_manager = JobManager()
    watcher = CodeWatcher(graph_builder, job_manager, use_polling=use_polling)
    
    try:
        # Start the observer thread
        watcher.start()
        
        # Add the directory to watch
        if is_indexed:
            if sync_on_start:
                console.print("[green]✓[/green] Already indexed. Synchronizing current files...")
            else:
                console.print("[green]✓[/green] Already indexed. Watching for future changes only.")
                console.print(
                    "[dim]Use 'cgc index --force' or 'cgc watch --sync-on-start' to reconcile existing changes.[/dim]"
                )
            watcher.watch_directory(
                str(path_obj),
                perform_initial_scan=False,
                sync_on_start=sync_on_start,
                cgcignore_path=ctx.cgcignore_path,
            )
        else:
            if not is_outdated:
                console.print("[yellow]⚠[/yellow]  Not indexed yet. Performing initial scan...")
            
            # Index the repository first (like MCP does)
            async def do_index():
                await graph_builder.build_graph_from_path_async(
                    path_obj,
                    is_dependency=False,
                    cgcignore_path=ctx.cgcignore_path,
                )
            
            began = time.time() - 1  # a file system may keep the time of a file in whole seconds
            asyncio.run(do_index())
            console.print("[green]✓[/green] Initial scan complete")
            
            # Now start watching (without another scan)
            watcher.watch_directory(
                str(path_obj),
                perform_initial_scan=False,
                cgcignore_path=ctx.cgcignore_path,
                changed_since=began,
            )
        
        console.print("[bold green]👀 Monitoring for file changes...[/bold green] (Press Ctrl+C to stop)")
        console.print("[dim]💡 Tip: Open a new terminal window to continue working[/dim]\n")
        
        # Block here and keep the watcher running
        import threading
        stop_event = threading.Event()
        
        try:
            stop_event.wait()  # Wait indefinitely until interrupted
        except KeyboardInterrupt:
            console.print("\n[yellow]🛑 Stopping watcher...[/yellow]")
            
    except KeyboardInterrupt:
        console.print("\n[yellow]🛑 Stopping watcher...[/yellow]")
    except Exception as e:
        console.print(f"[bold red]An error occurred:[/bold red] {escape(str(e))}")
    finally:
        watcher.stop()
        db_manager.close_driver()
        console.print("[green]✓[/green] Watcher stopped.")



def unwatch_helper(path: str):
    """Report that unwatching is not available from the CLI.

    This command touches no watcher state at all — it never has. It used to
    print a note, echo the requested path back as "Path specified:" (which
    reads like confirmation that something happened, even for a path that was
    never watched and does not exist) and exit 0.
    """
    console.print(
        "[bold red]Error:[/bold red] 'cgc unwatch' is not supported from the CLI — "
        "it cannot reach a watcher started in another process."
    )
    console.print("[dim]For CLI watch mode, press Ctrl+C in the terminal running 'cgc watch'.[/dim]")
    console.print(
        "[dim]For MCP mode, call the 'unwatch_directory' tool from your IDE.[/dim]"
    )
    raise typer.Exit(code=1)


def list_watching_helper():
    """Report that listing watched paths is not available from the CLI.

    Same as unwatch: no watcher state is consulted, so exiting 0 advertised a
    successful listing of nothing.
    """
    console.print(
        "[bold red]Error:[/bold red] 'cgc watching' is not supported from the CLI — "
        "it cannot reach a watcher started in another process."
    )
    console.print("[dim]For CLI watch mode, check the terminal where you ran 'cgc watch'.[/dim]")
    console.print("[dim]For MCP mode: start 'cgc mcp start', then call the "
                  "'list_watched_paths' tool from your IDE.[/dim]")
    raise typer.Exit(code=1)


def setup_scip_helper() -> None:
    """Diagnostic and setup helper for SCIP indexers."""
    from ..tools.scip_indexer import EXTENSION_TO_SCIP
    import shutil
    
    console.print("[bold cyan]🔍 Checking SCIP Indexer Availability...[/bold cyan]\n")
    
    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("Language", style="cyan")
    table.add_column("Binary", style="yellow")
    table.add_column("Status", style="green")
    table.add_column("Install Hint", style="dim")
    
    langs = {}
    for ext, (lang, binary, hint, docker) in EXTENSION_TO_SCIP.items():
        if lang not in langs:
            langs[lang] = (binary, hint, docker)
            
    for lang, (binary, hint, docker) in sorted(langs.items()):
        is_installed = shutil.which(binary) is not None
        status = "[green]✓ Installed[/green]" if is_installed else "[red]✗ Not Found[/red]"
        table.add_row(lang, binary, status, hint)
        
    console.print(table)
    
    # Check Docker
    has_docker = shutil.which("docker") is not None
    if has_docker:
        console.print("\n[green]✓ Docker is available (Auto-fallback enabled)[/green]")
    else:
        console.print("\n[yellow]⚠ Docker not found. Local binaries are required for SCIP.[/yellow]")

    console.print("\n[dim]To enable SCIP indexing, run:[/dim]")
    console.print("[bold white]cgc config set SCIP_INDEXER true[/bold white]")
