from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.watcher import RepositoryEventHandler
from codegraphcontext.tools.indexing.discovery import discover_files_to_index


@pytest.mark.parametrize("enabled", [False, True])
def test_discovery_and_watcher_agree_on_test_paths(tmp_path, monkeypatch, enabled):
    monkeypatch.setenv("IGNORE_TEST_FILES", str(enabled).lower())
    normal = {"src/app.py", "src/contest.py", "src/latest.py", "src/testament.py"}
    tests = {
        "tests/helpers.py",
        "src/test/helpers.py",
        "src/__tests__/helpers.ts",
        "src/test_app.py",
        "src/app_test.go",
        "src/app.test.ts",
        "src/app.spec.ts",
        "src/UPPER.Spec.ts",
    }
    for name in normal | tests:
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("", encoding="utf-8")

    builder = MagicMock()
    builder.parsers = {ext: object() for ext in (".py", ".go", ".ts")}
    handler = RepositoryEventHandler(builder, tmp_path, perform_initial_scan=False)
    expected = normal if enabled else normal | tests

    discovered, _ = discover_files_to_index(tmp_path, supported_extensions=set(builder.parsers))
    assert {path.relative_to(tmp_path).as_posix() for path in discovered} == expected
    assert {path.relative_to(tmp_path).as_posix() for path in handler._iter_supported_files()} == expected
    assert {name for name in normal | tests if handler._is_supported_code_file(tmp_path / name)} == expected

    single_file, _ = discover_files_to_index(tmp_path / "src/test_app.py")
    assert single_file == ([] if enabled else [(tmp_path / "src/test_app.py").resolve()])
