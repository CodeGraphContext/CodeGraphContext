"""Tests for git-diff / PR blast-radius analysis."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from codegraphcontext.tool_definitions import TOOLS
from codegraphcontext.tools import diff_impact
from codegraphcontext.tools.handlers import analysis_handlers


SAMPLE_DIFF = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -10,0 +11,3 @@ def helper():
@@ -30,2 +33,0 @@ def deleted_only():
diff --git a/src/removed.py b/src/removed.py
deleted file mode 100644
--- a/src/removed.py
+++ /dev/null
@@ -1,5 +0,0 @@
"""


def test_parse_unified_diff_extracts_hunks_and_skips_deleted_files():
    hunks = diff_impact.parse_unified_diff(SAMPLE_DIFF)
    assert list(hunks.keys()) == ["src/app.py"]
    assert hunks["src/app.py"] == [(11, 13), (33, 33)]


def test_get_git_diff_hunks_rejects_flag_like_base_ref(tmp_path):
    with pytest.raises(ValueError, match="must not start with '-'"):
        diff_impact.get_git_diff_hunks(tmp_path, base_ref="--output=/tmp/x")


def test_analyze_diff_impact_maps_symbols_callers_and_tests(tmp_path):
    app_abs = (tmp_path / "src/app.py").resolve().as_posix()

    mock_session = MagicMock()
    mock_result = MagicMock()
    mock_result.data.return_value = [
        {"kind": "Function", "name": "helper", "line_number": 8, "end_line": 15},
        {"kind": "Function", "name": "untouched", "line_number": 50, "end_line": 60},
    ]
    mock_session.run.return_value = mock_result

    mock_driver = MagicMock()
    mock_driver.session.return_value.__enter__.return_value = mock_session
    mock_driver.session.return_value.__exit__.return_value = False

    mock_finder = MagicMock()
    mock_finder.driver = mock_driver
    mock_finder.find_all_callers.return_value = [
        {
            "caller_name": "main",
            "caller_path": (tmp_path / "src/main.py").as_posix(),
            "callee_name": "helper",
            "callee_path": app_abs,
            "line": 20,
        },
        {
            "caller_name": "test_helper_works",
            "caller_path": (tmp_path / "tests/test_app.py").as_posix(),
            "callee_name": "main",
            "callee_path": (tmp_path / "src/main.py").as_posix(),
            "line": 5,
        },
    ]

    with patch.object(diff_impact, "get_git_diff_hunks", return_value={"src/app.py": [(11, 13)]}):
        res = diff_impact.analyze_diff_impact(mock_finder, repo_path=str(tmp_path), base_ref="main", depth=3)

    assert res["success"] is True
    assert res["changed_files"] == ["src/app.py"]
    assert [s["name"] for s in res["impacted_symbols"]] == ["helper"]
    assert len(res["impacted_callers"]) == 2
    assert [t["caller_name"] for t in res["affected_tests"]] == ["test_helper_works"]
    assert res["summary"] == {
        "changed_files_count": 1,
        "impacted_symbols_count": 1,
        "impacted_callers_count": 2,
        "affected_tests_count": 1,
    }
    assert res["impacted_callers"][0]["caller_file_path"] == (tmp_path / "src/main.py").as_posix()
    assert res["impacted_callers"][0]["caller_line_number"] == 20


def test_analyze_diff_impact_handler_enforces_path_sandbox(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CGC_ALLOW_ALL_PATHS", raising=False)
    monkeypatch.delenv("CGC_ALLOWED_ROOTS", raising=False)

    outside = tmp_path.parent / "outside_repo"
    res = analysis_handlers.analyze_diff_impact(MagicMock(), repo_path=str(outside))
    assert "error" in res
    assert "outside allowed roots" in res["error"]


def test_analyze_diff_impact_tool_registered():
    assert "analyze_diff_impact" in TOOLS
    props = TOOLS["analyze_diff_impact"]["inputSchema"]["properties"]
    assert {"repo_path", "base_ref", "staged", "depth", "graph_name"}.issubset(props.keys())
