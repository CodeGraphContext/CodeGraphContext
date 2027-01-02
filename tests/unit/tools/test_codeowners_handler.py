"""Unit tests for the CODEOWNERS MCP handler."""

from pathlib import Path

import pytest

from codegraphcontext.tools.handlers.codeowners_handlers import get_code_owners


def test_handler_ownerless(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".github").mkdir()
    (repo / ".github" / "CODEOWNERS").write_text("/apps/ @team\n/apps/internal\n")
    r = get_code_owners(path="apps/internal/x.py", repo_path=str(repo))
    assert r["owned"] is False
    assert r["owners"] == []
    assert r["matched_pattern"] == "/apps/internal"


def test_handler_owned(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".github").mkdir()
    (repo / ".github" / "CODEOWNERS").write_text("*.py @team\n")
    (repo / "a.py").write_text("x")
    r = get_code_owners(path="a.py", repo_path=str(repo))
    assert r["owned"] is True
    assert r["owners"] == ["@team"]
    assert r["file_exists"] is True


def test_handler_missing_path(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    r = get_code_owners(path="", repo_path=str(repo))
    assert "error" in r


def test_handler_traversal(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    r = get_code_owners(path="../etc/passwd", repo_path=str(repo))
    assert "error" in r