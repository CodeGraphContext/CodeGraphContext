"""File discovery without opening a graph, even with --force."""

import pytest
from typer.testing import CliRunner

from codegraphcontext.cli import config_manager, main


@pytest.mark.parametrize("command", ["index", "i"])
def test_preview_respects_ignores_without_writing(tmp_path, monkeypatch, command):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / "dist").mkdir()
    for name in ("[id].py", "ignore.py", "dist/app.js", "server.key", ".env"):
        (repo / name).write_text("sensitive_value", encoding="utf-8")
    (repo / ".gitignore").write_text("ignore.py\n", encoding="utf-8")
    monkeypatch.setattr(config_manager, "_load_context_config",
                        lambda: config_manager.ContextConfig(mode="per-repo"))
    monkeypatch.setenv("IGNORE_HIDDEN", "false")
    for helper in ("_load_credentials", "index_helper", "reindex_helper"):
        monkeypatch.setattr(main, helper, lambda *a, **k: pytest.fail("opened graph"))
    before = set(repo.rglob("*"))
    result = CliRunner().invoke(main.app, [command, str(repo), "--dry-run", "--force"])
    assert result.exit_code == 0, result.output
    selected, skipped = result.output.split("Skip (")
    assert "'[id].py'" in selected
    assert "ignore.py" in skipped and "dist/app.js" in skipped
    assert "'server.key' [review sensitive path]" in skipped
    assert "'.env' [review sensitive path]" in result.output
    assert "sensitive_value" not in result.output
    assert set(repo.rglob("*")) == before


def test_preview_uses_named_context_ignore(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / "other.py").touch()
    ignore = tmp_path / "ignore"
    ignore.write_text("other.py\n", encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"contexts:\n  sample:\n    cgcignore_path: '{ignore.as_posix()}'\n", encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONTEXT_CONFIG_FILE", cfg)
    result = CliRunner().invoke(main.app, ["index", str(repo), "--dry-run", "-c", "sample"])
    assert result.exit_code == 0, result.output
    assert "Index (0)" in result.output and "'other.py'" in result.output
    assert not (repo / ".cgcignore").exists()


def test_preview_fails_for_missing_path(tmp_path):
    result = CliRunner().invoke(main.app, ["index", str(tmp_path / "absent"), "--dry-run"])
    assert result.exit_code == 1
    assert "absent" in result.output
