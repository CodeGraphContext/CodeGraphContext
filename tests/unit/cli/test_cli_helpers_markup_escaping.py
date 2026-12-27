from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import typer
from rich.console import Console

from codegraphcontext.cli import cli_helpers
from codegraphcontext.cli.config_manager import ContextConfigError


def _make_console() -> tuple[Console, StringIO]:
    buf = StringIO()
    return Console(file=buf, force_terminal=False, color_system=None, width=200), buf


def test_print_index_execution_summary_escapes_warnings(monkeypatch):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)

    gb = SimpleNamespace(
        last_index_summary={
            "total_scanned_files": 1,
            "files_by_extension": {".py": 1},
            "failed_files": 0,
            "function_nodes": 1,
            "class_nodes": 0,
            "call_edges": 0,
            "warnings": ["SCIP skipped for [/bold yellow]foo[bar]"],
        }
    )

    cli_helpers._print_index_execution_summary(gb)
    output = buf.getvalue()
    assert "SCIP skipped for [/bold yellow]foo[bar]" in output


def test_initialize_services_escapes_context_and_db_errors(monkeypatch):
    monkeypatch.setenv("DEFAULT_DATABASE", "")
    monkeypatch.delenv("DEFAULT_DATABASE", raising=False)
    monkeypatch.delenv("CGC_RUNTIME_DB_TYPE", raising=False)
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)
    monkeypatch.setattr(cli_helpers, "ensure_first_run_bootstrap", lambda: None)

    def _bad_context(*args, **kwargs):
        raise ContextConfigError("bad context [/bold red]name")

    monkeypatch.setattr(cli_helpers, "resolve_context", _bad_context)
    with pytest.raises(typer.Exit):
        cli_helpers._initialize_services("ctx")
    assert "bad context [/bold red]name" in buf.getvalue()

    buf.truncate(0)
    buf.seek(0)
    ctx = SimpleNamespace(
        mode="named",
        context_name="my[/cyan]ctx",
        database="kuzu[/cyan]db",
        db_path="/tmp/db",
        cgcignore_path=None,
    )
    monkeypatch.setattr(cli_helpers, "resolve_context", lambda *a, **kw: ctx)
    monkeypatch.setattr(
        cli_helpers,
        "get_database_manager",
        MagicMock(side_effect=ValueError("invalid [/bold red]config")),
    )
    with pytest.raises(typer.Exit):
        cli_helpers._initialize_services("ctx")
    output = buf.getvalue()
    assert "my[/cyan]ctx" in output
    assert "invalid [/bold red]config" in output


def test_index_helper_escapes_path_and_errors(monkeypatch, tmp_path):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)

    missing_path = tmp_path / "repo[/red]missing"
    db_manager = MagicMock()
    ctx = SimpleNamespace(mode="global", cgcignore_path=None)
    monkeypatch.setattr(
        cli_helpers,
        "_initialize_services",
        lambda *a, **kw: (db_manager, MagicMock(), MagicMock(), ctx),
    )

    with pytest.raises(typer.Exit):
        cli_helpers.index_helper(str(missing_path))
    assert "repo[/red]missing" in buf.getvalue()


def test_add_package_helper_escapes_package_and_language(monkeypatch):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)

    db_manager = MagicMock()
    ctx = SimpleNamespace(mode="global", cgcignore_path=None)
    monkeypatch.setattr(
        cli_helpers,
        "_initialize_services",
        lambda *a, **kw: (db_manager, MagicMock(), MagicMock(), ctx),
    )
    monkeypatch.setattr(cli_helpers, "get_local_package_path", lambda *a, **kw: None)

    with pytest.raises(typer.Exit):
        cli_helpers.add_package_helper("pkg[/red]name", "py[/red]lang")
    output = buf.getvalue()
    assert "pkg[/red]name" in output
    assert "py[/red]lang" in output


def test_delete_helper_escapes_repo_path_and_error(monkeypatch):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)

    db_manager = MagicMock()
    graph_builder = MagicMock()
    graph_builder.delete_repository_from_graph.return_value = True
    ctx = SimpleNamespace(mode="global", cgcignore_path=None)
    monkeypatch.setattr(
        cli_helpers,
        "_initialize_services",
        lambda *a, **kw: (db_manager, graph_builder, MagicMock(), ctx),
    )

    cli_helpers.delete_helper("/tmp/repo[/green]name")
    assert "/tmp/repo[/green]name" in buf.getvalue()

    buf.truncate(0)
    buf.seek(0)
    graph_builder.delete_repository_from_graph.return_value = False
    with pytest.raises(typer.Exit):
        cli_helpers.delete_helper("/tmp/repo[/yellow]missing")
    assert "/tmp/repo[/yellow]missing" in buf.getvalue()


def test_cypher_helper_and_query_exception_escape_markup(monkeypatch):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)

    # 1. JSON output containing closing markup tag
    record = MagicMock()
    record.data.return_value = {"name": "fn[/red]name"}
    session = MagicMock()
    session.run.return_value = [record]
    driver = MagicMock()
    driver.session.return_value.__enter__.return_value = session
    db_manager = MagicMock()
    db_manager.get_backend_type.return_value = "kuzudb"
    ctx = SimpleNamespace(mode="global", cgcignore_path=None)
    monkeypatch.setattr(
        cli_helpers,
        "_initialize_services",
        lambda *a, **kw: (db_manager, MagicMock(), MagicMock(), ctx),
    )
    monkeypatch.setattr(cli_helpers, "read_driver", lambda *a, **kw: driver)

    cli_helpers.cypher_helper("MATCH (n) RETURN n")
    assert "fn[/red]name" in buf.getvalue()

    # 2. Query exception with closing markup tags in error message and query
    buf.truncate(0)
    buf.seek(0)
    cli_helpers._print_query_exception(
        RuntimeError("syntax error near [/yellow]token"),
        "MATCH (n {name: '[/dim]x'}) RETURN n",
    )
    output = buf.getvalue()
    assert "syntax error near [/yellow]token" in output
    assert "MATCH (n {name: '[/dim]x'}) RETURN n" in output


def test_reindex_stats_and_watch_helpers_escape_paths(monkeypatch, tmp_path):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)

    db_manager = MagicMock()
    graph_builder = MagicMock()
    code_finder = MagicMock()
    code_finder.list_indexed_repositories.return_value = []
    ctx = SimpleNamespace(mode="global", cgcignore_path=None)
    monkeypatch.setattr(
        cli_helpers,
        "_initialize_services",
        lambda *a, **kw: (db_manager, graph_builder, code_finder, ctx),
    )

    # stats_helper with path containing [/cyan] and [/red]
    repo_dir = tmp_path / "repo[/cyan][/red]stats"
    repo_dir.mkdir(parents=True)
    monkeypatch.setattr(cli_helpers, "_gateway_cli_read", lambda *a, **kw: None)
    monkeypatch.setattr(cli_helpers, "repository_stats", lambda *a, **kw: {"found": False, "counts": {}})
    cli_helpers.stats_helper(str(repo_dir))
    assert "repo[/cyan][/red]stats" in buf.getvalue()

    # watch_helper with missing path containing [/red]
    buf.truncate(0)
    buf.seek(0)
    missing_watch = tmp_path / "watch[/red]missing"
    with pytest.raises(typer.Exit):
        cli_helpers.watch_helper(str(missing_watch))
    assert "watch[/red]missing" in buf.getvalue()

    # reindex_helper with exception containing [/red]
    buf.truncate(0)
    buf.seek(0)
    monkeypatch.setattr(
        cli_helpers,
        "_initialize_index_services",
        lambda *a, **kw: (db_manager, graph_builder, code_finder, ctx),
    )

    def _fail_run(coro):
        coro.close()
        raise RuntimeError("boom [/bold red]fail")

    monkeypatch.setattr(cli_helpers.asyncio, "run", _fail_run)
    with pytest.raises(typer.Exit):
        cli_helpers.reindex_helper(str(repo_dir))
    output = buf.getvalue()
    assert "repo[/cyan][/red]stats" in output
    assert "boom [/bold red]fail" in output


def test_list_repos_helper_escapes_name_and_path(monkeypatch):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)
    monkeypatch.setattr(
        cli_helpers,
        "_gateway_cli_read",
        lambda *a, **kw: {
            "repositories": [
                {
                    "name": "repo[/dim]name",
                    "path": "/tmp/repo[/red]x",
                    "is_dependency": False,
                }
            ]
        },
    )

    cli_helpers.list_repos_helper()
    output = buf.getvalue()
    assert "repo[/dim]name" in output
    assert "/tmp/repo[/red]x" in output


def test_print_call_resolution_diagnostics_escapes_table_cells(monkeypatch):
    console, buf = _make_console()
    monkeypatch.setattr(cli_helpers, "console", console)

    gb = SimpleNamespace(
        last_call_resolution_diagnostics=[
            {
                "full_call_name": "foo[/cyan]bar",
                "reason": "ambiguous[/yellow]target",
                "caller_file_path": "/tmp/src[/dim]/mod.py",
                "line_number": 42,
            }
        ]
    )

    cli_helpers._print_call_resolution_diagnostics(gb)
    output = buf.getvalue()
    assert "foo[/cyan]bar" in output
    assert "ambiguous[/yellow]target" in output
    assert "/tmp/src[/dim]/mod.py:42" in output


def test_run_index_with_progress_escapes_filename(monkeypatch, tmp_path):
    import asyncio
    from codegraphcontext.core.jobs import JobStatus

    buf = StringIO()
    console = Console(
        file=buf,
        force_terminal=True,
        force_interactive=True,
        color_system=None,
        width=200,
    )
    monkeypatch.setattr(cli_helpers, "console", console)
    monkeypatch.delenv("CI", raising=False)

    class _SyncProgress(cli_helpers.Progress):
        def update(self, *args, **kwargs):
            super().update(*args, **kwargs)
            if "filename" in kwargs:
                self.console.print(self.get_renderable())

    monkeypatch.setattr(cli_helpers, "Progress", _SyncProgress)

    job = SimpleNamespace(
        total_files=1,
        processed_files=0,
        status_message="",
        current_file="repo[/red]foo/a.py",
        status=JobStatus.RUNNING,
        errors=[],
    )

    async def _build_graph(*args, **kwargs):
        await asyncio.sleep(0.05)
        job.status = JobStatus.COMPLETED

    graph_builder = SimpleNamespace(
        job_manager=SimpleNamespace(
            create_job=lambda *a, **kw: "job-1",
            get_job=lambda _job_id: job,
        ),
        build_graph_from_path_async=_build_graph,
    )

    asyncio.run(
        cli_helpers._run_index_with_progress(
            graph_builder,
            tmp_path,
            is_dependency=False,
            disable_progress=False,
        )
    )
    assert "repo[/red]foo/a.py" in buf.getvalue()
