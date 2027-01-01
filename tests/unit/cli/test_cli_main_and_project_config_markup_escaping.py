"""Unit tests verifying Rich markup escaping in CLI main.py and project_config.py."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from rich.console import Console

from codegraphcontext.cli import main as cli_main
from codegraphcontext.cli import project_config


def _recording_console() -> tuple[Console, StringIO]:
    buf = StringIO()
    return Console(file=buf, force_terminal=False, color_system=None, width=200), buf


def test_project_config_load_and_save_escape_markup(tmp_path: Path, monkeypatch):
    console, buf = _recording_console()
    monkeypatch.setattr(project_config, "console", console)

    # Invalid JSON in a path containing Rich closing tag
    bad_root = tmp_path / "proj[/yellow]dir"
    cfg_dir = bad_root / ".cgc"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.json").write_text("{not valid json", encoding="utf-8")

    result = project_config.load_project_config(bad_root)
    assert result == {"prompts": []}
    assert "proj[/yellow]dir" in buf.getvalue()

    # Generic load error containing Rich closing tag
    buf.truncate(0)
    buf.seek(0)
    with patch("builtins.open", side_effect=OSError("boom [/yellow] load")):
        result = project_config.load_project_config(bad_root)
    assert result == {"prompts": []}
    assert "boom [/yellow] load" in buf.getvalue()

    # Save error containing Rich closing tag
    buf.truncate(0)
    buf.seek(0)
    with patch("builtins.open", side_effect=OSError("boom [/red] save")):
        with pytest.raises(OSError):
            project_config.save_project_config({"prompts": []}, bad_root)
    assert "boom [/red] save" in buf.getvalue()


def test_project_config_add_and_remove_prompt_escape_markup(tmp_path: Path, monkeypatch):
    console, buf = _recording_console()
    monkeypatch.setattr(project_config, "console", console)

    # Not found with [/red]
    assert project_config.add_prompt_file(str(tmp_path / "missing[/red].md"), tmp_path) is False
    assert "missing[/red].md" in buf.getvalue()

    # Not a file (directory) with [/red]
    buf.truncate(0)
    buf.seek(0)
    dir_path = tmp_path / "notfile[/red]"
    dir_path.mkdir(parents=True)
    assert project_config.add_prompt_file(str(dir_path), tmp_path) is False
    assert "notfile[/red]" in buf.getvalue()

    # Valid file with [id] and [/green] and [/yellow]
    buf.truncate(0)
    buf.seek(0)
    prompt_file = tmp_path / "routes" / "[id]" / "prompt[/green][/yellow].md"
    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_text("hello", encoding="utf-8")

    assert project_config.add_prompt_file(str(prompt_file), tmp_path) is True
    assert "routes/[id]/prompt[/green][/yellow].md" in buf.getvalue()

    # Duplicate registration
    buf.truncate(0)
    buf.seek(0)
    assert project_config.add_prompt_file(str(prompt_file), tmp_path) is False
    assert "routes/[id]/prompt[/green][/yellow].md" in buf.getvalue()

    # Remove missing prompt with [/yellow]
    buf.truncate(0)
    buf.seek(0)
    assert project_config.remove_prompt_file("absent[/yellow].md", tmp_path) is False
    assert "absent[/yellow].md" in buf.getvalue()

    # Remove existing prompt with [/green]
    buf.truncate(0)
    buf.seek(0)
    assert project_config.remove_prompt_file(str(prompt_file), tmp_path) is True
    assert "prompt[/green][/yellow].md" in buf.getvalue()


def test_mcp_start_and_tools_escape_errors(monkeypatch):
    console, buf = _recording_console()
    monkeypatch.setattr(cli_main, "console", console)
    monkeypatch.setattr(cli_main, "_load_credentials", lambda *a, **k: None)

    with patch.object(cli_main, "MCPServer", side_effect=ValueError("bad cfg [/bold red] tag")):
        with pytest.raises(typer.Exit) as exc:
            cli_main.mcp_start()
    assert exc.value.exit_code == 1
    assert "bad cfg [/bold red] tag" in buf.getvalue()

    buf.truncate(0)
    buf.seek(0)
    with patch.object(cli_main, "MCPServer", side_effect=ValueError("tools err [/bold red] tag")):
        with pytest.raises(typer.Exit) as exc:
            cli_main.mcp_tools()
    assert exc.value.exit_code == 1
    assert "tools err [/bold red] tag" in buf.getvalue()

    buf.truncate(0)
    buf.seek(0)
    with patch.object(cli_main, "MCPServer", side_effect=RuntimeError("unexpected [/bold red] tag")):
        with pytest.raises(typer.Exit) as exc:
            cli_main.mcp_tools()
    assert exc.value.exit_code == 1
    assert "unexpected [/bold red] tag" in buf.getvalue()


def test_config_db_escapes_invalid_backend(monkeypatch):
    console, buf = _recording_console()
    monkeypatch.setattr(cli_main, "console", console)

    with pytest.raises(typer.Exit) as exc:
        cli_main.config_db("bad[/bold red]db")
    assert exc.value.exit_code == 1
    assert "bad[/bold red]db" in buf.getvalue()


def test_prompt_commands_escape_paths_and_errors(tmp_path: Path, monkeypatch):
    console, buf = _recording_console()
    monkeypatch.setattr(cli_main, "console", console)

    with patch.object(project_config, "add_prompt_file", side_effect=RuntimeError("add [/red] boom")):
        with pytest.raises(typer.Exit) as exc:
            cli_main.prompt_add("x.md")
    assert exc.value.exit_code == 1
    assert "add [/red] boom" in buf.getvalue()

    buf.truncate(0)
    buf.seek(0)
    cfg_root = tmp_path / "proj[/dim]"
    prompt_rel = "routes/[id]/p[/green].md"
    (cfg_root / prompt_rel).parent.mkdir(parents=True, exist_ok=True)
    (cfg_root / prompt_rel).write_text("hi", encoding="utf-8")
    with (
        patch.object(project_config, "list_prompt_files", return_value=[prompt_rel]),
        patch.object(project_config, "get_project_root", return_value=cfg_root),
        patch.object(project_config, "get_project_config_file", return_value=cfg_root / ".cgc" / "config.json"),
    ):
        cli_main.prompt_list()
    out = buf.getvalue()
    assert "[id]" in out
    assert "proj[/dim]" in out

    buf.truncate(0)
    buf.seek(0)
    with patch.object(project_config, "remove_prompt_file", side_effect=RuntimeError("rm [/red] boom")):
        with pytest.raises(typer.Exit) as exc:
            cli_main.prompt_remove("x.md")
    assert exc.value.exit_code == 1
    assert "rm [/red] boom" in buf.getvalue()


def test_bundle_commands_escape_paths_and_messages(tmp_path: Path, monkeypatch):
    console, buf = _recording_console()
    monkeypatch.setattr(cli_main, "console", console)
    monkeypatch.setattr(cli_main, "_load_credentials", lambda *a, **k: None)

    fake_db = MagicMock()
    monkeypatch.setattr(cli_main, "_initialize_services", lambda *a, **k: (fake_db, MagicMock(), MagicMock()))

    # bundle_import: missing file with [/bold red]
    missing = tmp_path / "missing[/bold red].cgc"
    with pytest.raises(typer.Exit) as exc:
        cli_main.bundle_import(str(missing), clear=False, password=None, verify_key=None, yes=False, context=None)
    assert exc.value.exit_code == 1
    assert "missing[/bold red].cgc" in buf.getvalue()

    # bundle_import: existing file with [/cyan] and message with [/bold green]
    buf.truncate(0)
    buf.seek(0)
    existing = tmp_path / "snap[/cyan].cgc"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"")
    fake_bundle = MagicMock()
    fake_bundle.import_from_bundle.return_value = (True, "imported [/bold green] ok")
    with patch("codegraphcontext.core.cgc_bundle.CGCBundle", return_value=fake_bundle):
        cli_main.bundle_import(str(existing), clear=False, password=None, verify_key=None, yes=False, context=None)
    out = buf.getvalue()
    assert "snap[/cyan].cgc" in out
    assert "imported [/bold green] ok" in out

    # bundle_import: failure message with [/bold red]
    buf.truncate(0)
    buf.seek(0)
    fake_bundle.import_from_bundle.return_value = (False, "bad [/bold red] bundle")
    with patch("codegraphcontext.core.cgc_bundle.CGCBundle", return_value=fake_bundle):
        with pytest.raises(typer.Exit) as exc:
            cli_main.bundle_import(str(existing), clear=False, password=None, verify_key=None, yes=False, context=None)
    assert exc.value.exit_code == 1
    assert "bad [/bold red] bundle" in buf.getvalue()

    # bundle_verify: success and failure with closing tags
    buf.truncate(0)
    buf.seek(0)
    fake_bundle.verify_bundle.return_value = (True, "ok [/bold green] verified")
    with patch("codegraphcontext.core.cgc_bundle.CGCBundle", return_value=fake_bundle):
        cli_main.bundle_verify(str(existing), password=None, verify_key=None)
    assert "ok [/bold green] verified" in buf.getvalue()

    buf.truncate(0)
    buf.seek(0)
    fake_bundle.verify_bundle.return_value = (False, "err [/bold red] checksum")
    with patch("codegraphcontext.core.cgc_bundle.CGCBundle", return_value=fake_bundle):
        with pytest.raises(typer.Exit) as exc:
            cli_main.bundle_verify(str(existing), password=None, verify_key=None)
    assert exc.value.exit_code == 1
    assert "err [/bold red] checksum" in buf.getvalue()

    # bundle_inspect: error with [/bold red] and metadata with [id]
    buf.truncate(0)
    buf.seek(0)
    fake_bundle.inspect_bundle.return_value = (False, {"error": "corrupt [/bold red] header"})
    with patch("codegraphcontext.core.cgc_bundle.CGCBundle", return_value=fake_bundle):
        with pytest.raises(typer.Exit) as exc:
            cli_main.bundle_inspect(str(existing), password=None, verify_key=None, json_output=False)
    assert exc.value.exit_code == 1
    assert "corrupt [/bold red] header" in buf.getvalue()
