from pathlib import Path
from unittest.mock import patch

from rich.console import Console

from codegraphcontext.cli import config_manager


def _make_console() -> Console:
    return Console(record=True, force_terminal=False, width=200)


def test_set_config_value_escapes_key_value_and_error_message(tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    cfg_file = cfg_dir / ".env"
    monkeypatch.setattr(config_manager, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    rec = _make_console()
    monkeypatch.setattr(config_manager, "console", rec)

    # Invalid key containing closing Rich markup tag
    assert config_manager.set_config_value("BAD[/red]KEY", "val[/red]") is False
    # Valid key with value containing closing Rich markup tag
    assert config_manager.set_config_value("IGNORE_DIRS", "a,[/green]b,[tag]") is True

    out = rec.export_text()
    assert "BAD[/red]KEY" in out
    assert "a,[/green]b,[tag]" in out


def test_show_config_escapes_values_credentials_and_path(tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "dir[/cyan]name"
    cfg_file = cfg_dir / ".env"
    monkeypatch.setattr(config_manager, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONTEXT_CONFIG_FILE", cfg_dir / "config.yaml")
    rec = _make_console()
    monkeypatch.setattr(config_manager, "console", rec)

    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        "IGNORE_DIRS=x[/bold yellow]y\nNEO4J_URI=bolt://[/green]host:7687\n",
        encoding="utf-8",
    )

    config_manager.show_config()

    out = rec.export_text()
    assert "x[/bold yellow]y" in out
    assert "bolt://[/green]host:7687" in out
    assert "dir[/cyan]name" in out


def test_context_crud_escapes_names_paths_and_mode(tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setattr(config_manager, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_dir / ".env")
    monkeypatch.setattr(config_manager, "CONTEXT_CONFIG_FILE", cfg_dir / "config.yaml")
    monkeypatch.setattr(config_manager, "_LEGACY_CONTEXT_CONFIG_FILE", cfg_dir / "cgc_config.yaml")
    rec = _make_console()
    monkeypatch.setattr(config_manager, "console", rec)

    ctx_name = "proj[/green][/yellow][/red]"
    db_path = str(tmp_path / "db[/dim]path" / "falkordb")

    assert config_manager.create_context(ctx_name, database="falkordb", db_path=db_path) is True
    # Duplicate creation warning
    assert config_manager.create_context(ctx_name, database="falkordb", db_path=db_path) is False
    # Set default context
    assert config_manager.set_default_context(ctx_name) is True
    # Missing context errors
    assert config_manager.set_default_context("missing[/red]") is False
    assert config_manager.register_repo_in_context("missing[/red]", str(tmp_path)) is False
    assert config_manager.delete_context("missing[/red]") is False
    # Invalid mode error
    assert config_manager.set_context_mode("bad[/red]mode") is False
    # Delete existing context
    assert config_manager.delete_context(ctx_name) is True

    out = rec.export_text()
    assert ctx_name in out
    assert "db[/dim]path" in out
    assert "missing[/red]" in out
    assert "bad[/red]mode" in out


def test_error_messages_and_backup_path_escape_markup(tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "cfg[/dim]dir"
    cfg_file = cfg_dir / ".env"
    monkeypatch.setattr(config_manager, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONTEXT_CONFIG_FILE", cfg_dir / "config.yaml")
    monkeypatch.setattr(config_manager, "_LEGACY_CONTEXT_CONFIG_FILE", cfg_dir / "cgc_config.yaml")
    rec = _make_console()
    monkeypatch.setattr(config_manager, "console", rec)

    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("DEFAULT_DATABASE=falkordb\n", encoding="utf-8")

    config_manager.reset_config()

    with patch("builtins.open", side_effect=OSError("boom [/red] [/yellow]")):
        config_manager.load_config()

    with patch.object(config_manager, "_atomic_write_text", side_effect=OSError("write [/red] fail")):
        config_manager.save_config(config_manager.DEFAULT_CONFIG.copy())
        config_manager.save_context_config(config_manager.ContextConfig())
        config_manager._save_workspace_mappings({})

    out = rec.export_text()
    assert "cfg[/dim]dir" in out
    assert "boom [/red] [/yellow]" in out
    assert "write [/red] fail" in out


def test_resolve_context_per_repo_auto_init_escapes_path(tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "cfg"
    monkeypatch.setattr(config_manager, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_dir / ".env")
    monkeypatch.setattr(config_manager, "CONTEXT_CONFIG_FILE", cfg_dir / "config.yaml")
    monkeypatch.setattr(config_manager, "_LEGACY_CONTEXT_CONFIG_FILE", cfg_dir / "cgc_config.yaml")
    rec = _make_console()
    monkeypatch.setattr(config_manager, "console", rec)

    assert config_manager.set_context_mode("per-repo") is True

    repo_dir = tmp_path / "repo[/dim]name"
    repo_dir.mkdir(parents=True, exist_ok=True)
    resolved = config_manager.resolve_context(cwd=repo_dir)
    assert resolved.mode == "per-repo"
    assert "repo[/dim]name" in rec.export_text()
