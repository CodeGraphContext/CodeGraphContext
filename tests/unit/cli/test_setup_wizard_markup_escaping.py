import io
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

from codegraphcontext.cli import setup_wizard


def _make_console() -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    return Console(file=buf, force_terminal=False, color_system=None, width=200), buf


def test_validate_neo4j_credentials_escapes_validation_and_connection_errors(monkeypatch):
    console, buf = _make_console()
    monkeypatch.setattr(setup_wizard, "console", console)

    with patch.object(
        setup_wizard.DatabaseManager,
        "validate_config",
        return_value=(False, "bad uri [/red] [tag]"),
    ):
        assert setup_wizard._validate_neo4j_credentials({"uri": "bad", "username": "u", "password": "p"}) is False

    out = buf.getvalue()
    assert "bad uri [/red] [tag]" in out

    buf.truncate(0)
    buf.seek(0)
    with (
        patch.object(setup_wizard.DatabaseManager, "validate_config", return_value=(True, None)),
        patch.object(
            setup_wizard.DatabaseManager,
            "test_connection",
            return_value=(False, "auth failed [/green] [secret]"),
        ),
    ):
        assert setup_wizard._validate_neo4j_credentials({"uri": "neo4j://x", "username": "u", "password": "p"}) is False

    out = buf.getvalue()
    assert "auth failed [/green] [secret]" in out


def test_generate_mcp_json_and_opencode_escape_markup(monkeypatch, tmp_path):
    console, buf = _make_console()
    monkeypatch.setattr(setup_wizard, "console", console)

    work_dir = tmp_path / "dir[/cyan][tag]"
    work_dir.mkdir(parents=True)
    monkeypatch.chdir(work_dir)
    monkeypatch.setattr(setup_wizard, "_save_neo4j_credentials", lambda creds: None)
    monkeypatch.setattr(setup_wizard, "_configure_ide", lambda cfg: None)

    creds = {
        "uri": "neo4j://localhost:7687",
        "username": "user[/red]",
        "password": "pass[/bold green][secret]",
    }
    setup_wizard._generate_mcp_json(creds)

    out = buf.getvalue()
    assert "pass[/bold green][secret]" in out
    assert "dir[/cyan][tag]" in out

    buf.truncate(0)
    buf.seek(0)
    setup_wizard._print_opencode_mcp_instructions({"mcpServers": {"CodeGraphContext": {"env": creds}}})
    assert "pass[/bold green][secret]" in buf.getvalue()


def test_convert_mcp_json_to_yaml_escapes_path(monkeypatch, tmp_path):
    console, buf = _make_console()
    monkeypatch.setattr(setup_wizard, "console", console)

    work_dir = tmp_path / "proj[/green][tag]"
    work_dir.mkdir(parents=True)
    (work_dir / "mcp.json").write_text(json.dumps({"mcpServers": {}}))
    monkeypatch.chdir(work_dir)

    setup_wizard.convert_mcp_json_to_yaml()
    assert "proj[/green][tag]" in buf.getvalue()


def test_configure_goose_escapes_paths_and_errors(monkeypatch, tmp_path):
    console, buf = _make_console()
    monkeypatch.setattr(setup_wizard, "console", console)

    home_dir = tmp_path / "home[/red][tag]"
    goose_dir = home_dir / ".config" / "goose"
    goose_dir.mkdir(parents=True)
    config_file = goose_dir / "config.yaml"
    config_file.write_text("extensions: [unclosed [/red]\n")

    monkeypatch.setattr(Path, "home", lambda: home_dir)

    setup_wizard._configure_goose({"mcpServers": {"CodeGraphContext": {"command": "cgc", "args": ["mcp", "start"]}}})
    out = buf.getvalue()
    assert "home[/red][tag]" in out
    assert "Error parsing existing Goose configuration:" in out


def test_configure_ide_escapes_paths_and_errors(monkeypatch, tmp_path):
    console, buf = _make_console()
    monkeypatch.setattr(setup_wizard, "console", console)

    home_dir = tmp_path / "home[/bold red][tag]"
    copilot_dir = home_dir / ".copilot"
    copilot_dir.mkdir(parents=True)
    settings_file = copilot_dir / "mcp-config.json"
    settings_file.write_text("{invalid json")

    monkeypatch.setattr(Path, "home", lambda: home_dir)
    monkeypatch.delenv("COPILOT_HOME", raising=False)
    answers = iter([{"configure_ide": True}, {"ide_choice": "VS Code"}])
    monkeypatch.setattr(setup_wizard, "prompt", lambda _q: next(answers))

    setup_wizard._configure_ide({"mcpServers": {"CodeGraphContext": {"command": "cgc"}}})
    out = buf.getvalue()
    assert "home[/bold red][tag]" in out
    assert "Could not parse" in out


def test_run_command_escapes_cmd_stdout_and_stderr():
    console, buf = _make_console()

    err = subprocess.CalledProcessError(
        returncode=1,
        cmd="echo [signed-by=/etc/apt] [/cyan]",
        output="stdout [/red] [tag]",
        stderr="stderr [/red] [tag]",
    )
    with patch.object(setup_wizard.subprocess, "run", side_effect=err):
        result = setup_wizard.run_command("echo [signed-by=/etc/apt] [/cyan]", console)

    assert result is None
    out = buf.getvalue()
    assert "echo [signed-by=/etc/apt] [/cyan]" in out
    assert "stdout [/red] [tag]" in out
    assert "stderr [/red] [tag]" in out


def test_configure_mcp_client_escapes_load_error_and_path(monkeypatch, tmp_path):
    console, buf = _make_console()
    monkeypatch.setattr(setup_wizard, "console", console)

    work_dir = tmp_path / "mcp[/cyan][tag]"
    work_dir.mkdir(parents=True)
    monkeypatch.chdir(work_dir)
    monkeypatch.setattr(setup_wizard, "_configure_ide", lambda cfg: None)

    def _boom():
        raise RuntimeError("bad config [/yellow]")

    with patch("codegraphcontext.cli.config_manager.load_config", side_effect=_boom):
        setup_wizard.configure_mcp_client()

    out = buf.getvalue()
    assert "bad config [/yellow]" in out
    assert "mcp[/cyan][tag]" in out
