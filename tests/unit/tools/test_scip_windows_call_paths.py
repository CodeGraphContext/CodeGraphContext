"""SCIP CALLS edges must use the same path form as stored nodes.

Nodes go through ``_normalize_path`` (``Path.resolve().as_posix()``).
``str(Path.resolve())`` is backslash-separated on Windows, so the MATCH
in ``write_scip_call_edges`` finds nothing (#2001).
"""

from pathlib import Path

from codegraphcontext.tools import scip_pb2
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter, _normalize_path
from codegraphcontext.tools.scip_indexer import ScipIndexParser

RANK = "scip-python python . . reranker/rank()."
SCORE = "scip-python python . . reranker/score()."
SOURCE = "def rank():\n    score()\n\ndef score():\n    return 1\n"


def _index_bytes() -> bytes:
    index = scip_pb2.Index()
    doc = index.documents.add()
    doc.relative_path = "reranker.py"
    doc.language = "python"

    rank = doc.occurrences.add()
    rank.symbol = RANK
    rank.symbol_roles = 1
    rank.range.extend([0, 4, 8])
    rank.enclosing_range.extend([0, 0, 2, 0])

    score = doc.occurrences.add()
    score.symbol = SCORE
    score.symbol_roles = 1
    score.range.extend([3, 4, 9])
    score.enclosing_range.extend([3, 0, 4, 0])

    call = doc.occurrences.add()
    call.symbol = SCORE
    call.symbol_roles = 0
    call.range.extend([1, 4, 9])

    for symbol in (RANK, SCORE):
        info = doc.symbols.add()
        info.symbol = symbol
        info.kind = scip_pb2.SymbolInformation.Function
        info.display_name = symbol.rsplit("/", 1)[-1]

    return index.SerializeToString()


def test_scip_call_paths_match_stored_node_paths(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    source = repo / "reranker.py"
    source.write_text(SOURCE, encoding="utf-8")
    (repo / "index.scip").write_bytes(_index_bytes())
    stored = _normalize_path(source)

    import codegraphcontext.tools.scip_indexer as scip_mod

    real_resolve = Path.resolve

    def windows_resolve(self, *args, **kwargs):
        resolved = real_resolve(self, *args, **kwargs)

        class _WindowsPath:
            def __str__(self) -> str:
                return str(resolved).replace("/", "\\")

            def as_posix(self) -> str:
                return resolved.as_posix()

        return _WindowsPath()

    monkeypatch.setattr(scip_mod.Path, "resolve", windows_resolve)

    result = ScipIndexParser().parse(repo / "index.scip", repo)
    file_data = next(iter(result["files"].values()))
    assert file_data["function_calls_scip"], "expected a SCIP call edge"
    for edge in file_data["function_calls_scip"]:
        assert edge["caller_file"] == stored
        assert edge["callee_file"] == stored
        assert "\\" not in edge["caller_file"]
        assert "\\" not in edge["callee_file"]


class _Session:
    def __init__(self) -> None:
        self.calls = []

    def run(self, _query, **kwargs):
        self.calls.append(kwargs)


class _Driver:
    def __init__(self) -> None:
        self.session_obj = _Session()

    def get_backend_type(self) -> str:
        return "neo4j"

    def session(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> bool:
        return False

    def execute_write(self, work):
        return work(self.session_obj)


def test_write_scip_call_edges_queries_normalized_paths(tmp_path: Path) -> None:
    repo = tmp_path / "proj"
    repo.mkdir()
    source = repo / "reranker.py"
    source.write_text(SOURCE, encoding="utf-8")
    stored = _normalize_path(source)
    raw = str(repo / "nested" / ".." / "reranker.py")
    assert raw != stored

    driver = _Driver()
    writer = GraphWriter(driver)
    edge = {
        "caller_symbol": RANK,
        "caller_file": raw,
        "caller_line": 1,
        "callee_name": "score",
        "callee_file": raw,
        "ref_line": 2,
    }
    writer.write_scip_call_edges(
        {
            "reranker.py": {
                "path": raw,
                "functions": [{"name": "rank", "line_number": 1}, {"name": "score", "line_number": 4}],
                "function_calls_scip": [edge],
                "module_level_calls_scip": [{**edge, "caller_symbol": None, "caller_line": 0}],
            }
        },
        lambda symbol: "rank",
    )

    rows = [row for call in driver.session_obj.calls for row in call["batch"]]
    assert len(rows) == 2
    assert {row["caller_file"] for row in rows} == {stored}
    assert {row["callee_file"] for row in rows} == {stored}
