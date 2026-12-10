"""MAX_DEPTH is accepted by config but must limit which files indexing discovers."""

from pathlib import Path

from codegraphcontext.tools.indexing.discovery import discover_files_to_index


def _tree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "root.py").write_text("def root():\n    pass\n", encoding="utf-8")
    (repo / "a").mkdir()
    (repo / "a" / "one.py").write_text("def one():\n    pass\n", encoding="utf-8")
    (repo / "a" / "b").mkdir()
    (repo / "a" / "b" / "two.py").write_text("def two():\n    pass\n", encoding="utf-8")
    return repo


def _indexed(repo: Path, max_depth, monkeypatch) -> list[str]:
    values = {"MAX_DEPTH": max_depth, "IGNORE_DIRS": ""}

    def get_config_value(key):
        return values.get(key)

    monkeypatch.setattr(
        "codegraphcontext.cli.config_manager.get_config_value",
        get_config_value,
    )
    files, _ = discover_files_to_index(repo, supported_extensions={".py"})
    return [path.relative_to(repo).as_posix() for path in files]


def test_max_depth_skips_files_below_the_limit(tmp_path, monkeypatch):
    repo = _tree(tmp_path)
    # 1 = files in the indexed directory only; 2 also includes immediate children.
    assert _indexed(repo, "1", monkeypatch) == ["root.py"]
    assert _indexed(repo, "2", monkeypatch) == ["a/one.py", "root.py"]


def test_unlimited_and_invalid_depth_keep_the_whole_tree(tmp_path, monkeypatch):
    repo = _tree(tmp_path)
    everything = ["a/b/two.py", "a/one.py", "root.py"]
    assert _indexed(repo, "unlimited", monkeypatch) == everything
    assert _indexed(repo, None, monkeypatch) == everything
    assert _indexed(repo, "0", monkeypatch) == everything
    assert _indexed(repo, "nope", monkeypatch) == everything
