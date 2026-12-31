"""Regression tests for CGC_RUNTIME_DB_TYPE isolation across MCP context switches (#2117)."""

import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from codegraphcontext import gateway_discovery as discovery
from codegraphcontext import server as server_module
from codegraphcontext.cli import config_manager
from codegraphcontext.cli import main as cli_main
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.server import MCPServer


def _make_fake_manager(observed_env: list[tuple[str | None, str | None]], *, fail_on: str | None = None):
    """Build a fake DB manager factory that records CGC_RUNTIME_DB_TYPE at creation time."""

    def factory(db_path=None):
        observed_env.append((db_path, server_module.os.environ.get("CGC_RUNTIME_DB_TYPE")))
        if fail_on == "manager":
            raise RuntimeError("boom in get_database_manager")
        mgr = MagicMock()
        mgr.get_backend_type.return_value = server_module.os.environ.get("CGC_RUNTIME_DB_TYPE") or "falkordb"
        mgr.db_path = db_path
        if fail_on == "driver":
            mgr.get_driver.side_effect = RuntimeError("boom in get_driver")
        return mgr

    return factory


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Isolate config dir, env vars, and server collaborators for context-switch tests."""
    config_dir = tmp_path / ".codegraphcontext"
    config_dir.mkdir()
    (config_dir / ".env").write_text("DEFAULT_DATABASE=ladybugdb\n", encoding="utf-8")
    (config_dir / "config.yaml").write_text("version: 1\nmode: global\n", encoding="utf-8")

    monkeypatch.setattr(config_manager, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(config_manager, "CONFIG_FILE", config_dir / ".env")
    monkeypatch.setattr(config_manager, "CONTEXT_CONFIG_FILE", config_dir / "config.yaml")
    monkeypatch.setattr(config_manager, "_LEGACY_CONTEXT_CONFIG_FILE", config_dir / "cgc_config.yaml")
    monkeypatch.setattr(config_manager, "ensure_config_dir", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server_module, "CONFIG_DIR", config_dir)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("codegraphcontext.utils.path_sandbox.is_path_allowed", lambda _path: True)

    for key in ("CGC_RUNTIME_DB_TYPE", "CGC_RUNTIME_DB_PATH", "DEFAULT_DATABASE", "DATABASE_TYPE"):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(server_module, "JobManager", JobManager)
    monkeypatch.setattr(server_module, "GraphBuilder", MagicMock())
    monkeypatch.setattr(server_module, "CodeFinder", MagicMock())
    monkeypatch.setattr(server_module, "CodeWatcher", MagicMock())
    monkeypatch.setattr(server_module, "_teardown_db_manager", lambda _mgr: None)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    with patch.dict(os.environ, {}, clear=False):
        yield SimpleNamespace(tmp_path=tmp_path, config_dir=config_dir, workspace=workspace)


def _make_per_repo(base_dir, name: str, database: str | None = None, *, with_config_yaml: bool = True):
    repo = base_dir / name
    cgc_dir = repo / ".codegraphcontext"
    cgc_dir.mkdir(parents=True)
    if with_config_yaml:
        content = f"database: {database}\n" if database is not None else "{}\n"
        (cgc_dir / "config.yaml").write_text(content, encoding="utf-8")
    return repo


def _make_uninit_server(workspace, initial_db: str = "ladybugdb") -> MCPServer:
    server = MCPServer.__new__(MCPServer)
    server.cwd = workspace
    server.loop = None
    server._context_lock = threading.RLock()
    server._gateway_owner = None
    server._context_note_pending = False
    server.discovered_child_contexts = []
    server.disabled_tools = set()
    server.job_manager = JobManager()
    server.resolved_context = config_manager.ResolvedContext(
        mode="global",
        context_name="",
        database=initial_db,
        db_path=str(workspace / "init-db"),
        cgcignore_path=str(workspace / ".cgcignore"),
        is_local=False,
    )
    server.db_manager = MagicMock()
    server.code_watcher = MagicMock()
    server.code_watcher.observer.is_alive.return_value = False
    return server


def test_switch_context_global_uses_global_config_after_per_repo_without_caller_env(isolated_env, monkeypatch):
    """Case A1: starting in global mode without CGC_RUNTIME_DB_TYPE, switching to per-repo kuzudb,
    then switching back to global must use global config and leave CGC_RUNTIME_DB_TYPE unset."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    server = MCPServer(cwd=isolated_env.workspace)
    assert server.resolved_context.database == "ladybugdb"

    res_repo = server.switch_context_tool(context_path=str(repo_a), save=False)
    assert res_repo["status"] == "ok"
    assert res_repo["database"] == "kuzudb"
    assert server.resolved_context.database == "kuzudb"

    res_global = server.switch_context_tool(context_path="global")
    assert res_global["status"] == "ok"
    assert res_global["database"] == "ladybugdb"
    assert server.resolved_context.database == "ladybugdb"
    assert server.resolved_context.mode == "global"
    assert observed[-1][1] == "ladybugdb"
    assert "CGC_RUNTIME_DB_TYPE" not in server_module.os.environ


def test_switch_context_global_from_per_repo_startup_without_caller_env(isolated_env, monkeypatch):
    """Case A2: starting directly in per-repo kuzudb without caller CGC_RUNTIME_DB_TYPE,
    then switching to global must resolve global config rather than kuzudb."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))
    (isolated_env.config_dir / "config.yaml").write_text("version: 1\nmode: per-repo\n", encoding="utf-8")

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    monkeypatch.chdir(repo_a)
    server = MCPServer(cwd=repo_a)
    assert server.resolved_context.mode == "per-repo"
    assert server.resolved_context.database == "kuzudb"

    res_global = server.switch_context_tool(context_path="global")
    assert res_global["status"] == "ok"
    assert res_global["database"] == "ladybugdb"
    assert server.resolved_context.database == "ladybugdb"
    assert observed[-1][1] == "ladybugdb"
    assert "CGC_RUNTIME_DB_TYPE" not in server_module.os.environ


def test_switch_context_global_preserves_caller_supplied_runtime_db_type(isolated_env, monkeypatch):
    """Case B1: caller starts server with CGC_RUNTIME_DB_TYPE='neo4j'; switching to per-repo
    and back to global must restore and use 'neo4j'."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))
    monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", "neo4j")

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    server = MCPServer(cwd=isolated_env.workspace)
    assert server.resolved_context.database == "neo4j"

    res_repo = server.switch_context_tool(context_path=str(repo_a), save=False)
    assert res_repo["status"] == "ok"
    assert res_repo["database"] == "kuzudb"
    assert observed[-1][1] == "kuzudb"

    res_global = server.switch_context_tool(context_path="global")
    assert res_global["status"] == "ok"
    assert res_global["database"] == "neo4j"
    assert server.resolved_context.database == "neo4j"
    assert observed[-1][1] == "neo4j"
    assert server_module.os.environ.get("CGC_RUNTIME_DB_TYPE") == "neo4j"


@pytest.mark.parametrize("caller_env", [None, "neo4j"])
def test_switch_context_on_new_instance_handles_caller_env(isolated_env, monkeypatch, caller_env):
    """Case B2: MCPServer.__new__ skips __init__; both unset and caller-set CGC_RUNTIME_DB_TYPE
    must behave cleanly across per-repo -> global transitions."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))
    if caller_env is not None:
        monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", caller_env)

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    server = _make_uninit_server(isolated_env.workspace, initial_db=caller_env or "ladybugdb")

    res_repo = server.switch_context_tool(context_path=str(repo_a), save=False)
    assert res_repo["status"] == "ok"
    assert res_repo["database"] == "kuzudb"

    res_global = server.switch_context_tool(context_path="global")
    expected_global = caller_env or "ladybugdb"
    assert res_global["status"] == "ok"
    assert res_global["database"] == expected_global
    assert server.resolved_context.database == expected_global
    assert observed[-1][1] == expected_global
    assert server_module.os.environ.get("CGC_RUNTIME_DB_TYPE") == caller_env


def test_switch_context_per_repo_a_does_not_bleed_into_per_repo_b(isolated_env, monkeypatch):
    """Case C: switching to per-repo A (kuzudb) must not bleed into per-repo B (unpinned)
    via either resolve_context or switch_context."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))
    (isolated_env.config_dir / "config.yaml").write_text("version: 1\nmode: per-repo\n", encoding="utf-8")

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    repo_b = _make_per_repo(isolated_env.tmp_path, "repo_b", database=None, with_config_yaml=True)
    repo_c = _make_per_repo(isolated_env.tmp_path, "repo_c", with_config_yaml=False)

    server = MCPServer(cwd=isolated_env.workspace)
    assert server.switch_context_tool(context_path=str(repo_a), save=False)["database"] == "kuzudb"

    # Calling resolve_context directly for repo_b must not see repo_a's kuzudb in os.environ.
    assert config_manager.resolve_context(cwd=repo_b).database == "ladybugdb"
    assert "CGC_RUNTIME_DB_TYPE" not in server_module.os.environ

    res_b = server.switch_context_tool(context_path=str(repo_b), save=False)
    assert res_b["status"] == "ok"
    assert res_b["database"] == "ladybugdb"
    assert observed[-1][1] == "ladybugdb"

    res_c = server.switch_context_tool(context_path=str(repo_c), save=False)
    assert res_c["status"] == "ok"
    assert res_c["database"] == "ladybugdb"
    assert observed[-1][1] == "ladybugdb"
    assert "CGC_RUNTIME_DB_TYPE" not in server_module.os.environ


@pytest.mark.parametrize("caller_env", [None, "neo4j"])
@pytest.mark.parametrize("fail_on", ["manager", "driver"])
@pytest.mark.parametrize("target_kind", ["per_repo", "global"])
def test_failed_switch_restores_runtime_db_type_env(isolated_env, monkeypatch, caller_env, fail_on, target_kind):
    """Case D: a failure mid-switch must restore CGC_RUNTIME_DB_TYPE and preserve prior server state."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))
    if caller_env is not None:
        monkeypatch.setenv("CGC_RUNTIME_DB_TYPE", caller_env)

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    server = MCPServer(cwd=isolated_env.workspace)
    prior_manager = server.db_manager
    prior_context = server.resolved_context

    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed, fail_on=fail_on))
    destination = "global" if target_kind == "global" else str(repo_a)
    result = server.switch_context_tool(context_path=destination, save=False)

    assert "error" in result
    assert server.db_manager is prior_manager
    assert server.resolved_context is prior_context
    assert server_module.os.environ.get("CGC_RUNTIME_DB_TYPE") == caller_env


def test_switch_context_global_ignores_project_dotenv_override(isolated_env, monkeypatch):
    """Per-repo .codegraphcontext/.env must not override ~/.codegraphcontext/.env on global switch."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))
    (isolated_env.config_dir / "config.yaml").write_text("version: 1\nmode: per-repo\n", encoding="utf-8")

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    (repo_a / ".codegraphcontext" / ".env").write_text("DEFAULT_DATABASE=kuzudb\n", encoding="utf-8")
    monkeypatch.chdir(repo_a)

    server = MCPServer(cwd=repo_a)
    assert server.resolved_context.database == "kuzudb"

    res_global = server.switch_context_tool(context_path="global")
    assert res_global["status"] == "ok"
    assert res_global["database"] == "ladybugdb"
    assert observed[-1][1] == "ladybugdb"


def test_load_credentials_for_mcp_startup_preserves_global_default_and_gateway_identity(
    isolated_env, monkeypatch
):
    """cgc mcp start / api _load_credentials must not poison global default or gateway identity."""
    observed: list[tuple[str | None, str | None]] = []
    monkeypatch.setattr(server_module, "get_database_manager", _make_fake_manager(observed))
    (isolated_env.config_dir / "config.yaml").write_text("version: 1\nmode: per-repo\n", encoding="utf-8")

    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    (repo_a / ".codegraphcontext" / ".env").write_text("DEFAULT_DATABASE=kuzudb\n", encoding="utf-8")
    monkeypatch.chdir(repo_a)

    with cli_main._preserve_global_default_database():
        cli_main._load_credentials()

    assert cli_main.os.environ.get("DEFAULT_DATABASE") == "ladybugdb"

    server = MCPServer(cwd=repo_a)
    assert server.resolved_context.database == "kuzudb"
    repo_identity = discovery.context_identity(
        server.resolved_context,
        server.db_manager.get_backend_type(),
        server.db_manager.db_path,
    )
    cli_repo_ctx = config_manager.resolve_context(cwd=repo_a)
    assert repo_identity == discovery.context_identity(cli_repo_ctx, cli_repo_ctx.database, cli_repo_ctx.db_path)

    res_global = server.switch_context_tool(context_path="global")
    assert res_global["status"] == "ok"
    assert res_global["database"] == "ladybugdb"

    monkeypatch.chdir(isolated_env.workspace)
    (isolated_env.config_dir / "config.yaml").write_text("version: 1\nmode: global\n", encoding="utf-8")
    cli_global_ctx = config_manager.resolve_context(cwd=isolated_env.workspace)
    server_global_identity = discovery.context_identity(
        server.resolved_context,
        server.db_manager.get_backend_type(),
        server.db_manager.db_path,
    )
    assert server_global_identity == discovery.context_identity(
        cli_global_ctx, cli_global_ctx.database, cli_global_ctx.db_path
    )


def test_load_credentials_for_mcp_startup_unset_global_env_restores_unset(isolated_env, monkeypatch):
    """When global .env has no DEFAULT_DATABASE, per-repo startup must not leave DEFAULT_DATABASE set."""
    (isolated_env.config_dir / ".env").write_text("", encoding="utf-8")
    (isolated_env.config_dir / "config.yaml").write_text("version: 1\nmode: per-repo\n", encoding="utf-8")
    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    monkeypatch.chdir(repo_a)

    with cli_main._preserve_global_default_database():
        cli_main._load_credentials()

    assert "DEFAULT_DATABASE" not in cli_main.os.environ


def test_load_credentials_for_mcp_startup_preserves_shell_default_database(isolated_env, monkeypatch):
    """Explicit shell DEFAULT_DATABASE must survive per-repo startup for later global switch."""
    monkeypatch.setenv("DEFAULT_DATABASE", "neo4j")
    (isolated_env.config_dir / "config.yaml").write_text("version: 1\nmode: per-repo\n", encoding="utf-8")
    repo_a = _make_per_repo(isolated_env.tmp_path, "repo_a", database="kuzudb")
    (repo_a / ".codegraphcontext" / ".env").write_text("DEFAULT_DATABASE=kuzudb\n", encoding="utf-8")
    monkeypatch.chdir(repo_a)

    with cli_main._preserve_global_default_database():
        cli_main._load_credentials()

    assert cli_main.os.environ.get("DEFAULT_DATABASE") == "neo4j"


def test_mcp_start_compatible_with_zero_arg_load_credentials_patch(monkeypatch):
    """mcp_start must keep calling _load_credentials with zero args for test doubles."""
    monkeypatch.setattr(cli_main, "_load_credentials", lambda: None)
    server = MagicMock()
    server.run = AsyncMock()
    server.shutdown_async = AsyncMock()
    monkeypatch.setattr(cli_main, "MCPServer", lambda **_kwargs: server)

    cli_main.mcp_start()
    server.run.assert_called_once()
