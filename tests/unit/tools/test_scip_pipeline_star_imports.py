"""SCIP pipeline: Tree-sitter's ``py_star_imports`` must reach inheritance resolution (#1953)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.indexing.scip_pipeline import run_scip_index_async


class _FakeScipIndexer:
    def run(self, _project_path: Path, _lang: str, output_dir: Path) -> Path:
        scip_file = output_dir / "index.scip"
        scip_file.write_bytes(b"fake")
        return scip_file


class _FakeScipIndexParser:
    files_data: dict[str, dict]

    def parse(self, _index_scip_path: Path, _project_path: Path) -> dict:
        return {"files": self.files_data}


class _StubPythonParser:
    """Returns the Python parser's output shape; ``from pkg.base import *`` yields no
    import record, only a ``py_star_imports`` entry."""

    def parse(self, path: Path, _is_dependency: bool, index_source: bool = False) -> dict:
        if path.name == "__init__.py":
            classes = []
            stars: list[str] = []
        elif path.name == "base.py":
            classes = [{"name": "Base", "line_number": 1, "bases": []}]
            stars = []
        else:
            classes = [{"name": "C", "line_number": 3, "bases": ["Base"]}]
            stars = ["pkg.base"]
        return {
            "path": str(path),
            "functions": [],
            "classes": classes,
            "variables": [],
            "imports": [],
            "py_star_imports": stars,
            "function_calls": [],
            "is_dependency": False,
            "lang": "python",
        }


@pytest.mark.asyncio
async def test_scip_star_imported_base_resolves_to_repo_class(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    base = repo / "pkg" / "base.py"
    base.write_text("class Base:\n    pass\n", encoding="utf-8")
    mod = repo / "mod.py"
    mod.write_text("from pkg.base import *\n\nclass C(Base):\n    pass\n", encoding="utf-8")

    _FakeScipIndexParser.files_data = {
        str(base.resolve()): {
            "path": str(base.resolve()),
            "lang": "python",
            "functions": [],
            "classes": [{"name": "Base", "line_number": 1, "bases": []}],
            "imports": [],
            "function_calls_scip": [],
            "module_level_calls_scip": [],
        },
        str(mod.resolve()): {
            "path": str(mod.resolve()),
            "lang": "python",
            "functions": [],
            "classes": [{"name": "C", "line_number": 3, "bases": []}],
            "imports": [],
            "function_calls_scip": [],
            "module_level_calls_scip": [],
        },
    }
    fake_scip_mod = SimpleNamespace(
        ScipIndexer=_FakeScipIndexer,
        ScipIndexParser=_FakeScipIndexParser,
    )

    writer = MagicMock()
    job_manager = MagicMock(wraps=JobManager())
    job_id = job_manager.create_job(str(repo))

    await run_scip_index_async(
            repo,
            is_dependency=False,
            job_id=job_id,
            lang="python",
            writer=writer,
            job_manager=job_manager,
            parsers_keys={".py"},
            get_parser=lambda _suffix: _StubPythonParser(),
            scip_indexer_mod=fake_scip_mod,
        )

    writer.write_inheritance_links.assert_called_once()
    rows = writer.write_inheritance_links.call_args[0][0]
    got = [
        (r["child_name"], r["parent_name"], r["resolved_parent_file_path"])
        for r in rows
        if r["child_name"] == "C"
    ]
    assert got == [("C", "Base", str(base.resolve()))], got
