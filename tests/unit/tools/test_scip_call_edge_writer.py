"""write_scip_call_edges reads the endpoint labels from the parsed files, so it needs one
query per label pair that occurs, and it pins the callee's line, so a call reaches the
overload it names and not every function of that name.
"""

from pathlib import Path

import pytest

from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.scip_indexer import name_from_symbol

SYMBOL = "scip-java maven . . p/A#run()."


class _Session:
    def __init__(self) -> None:
        self.calls = []
        self.error = None

    def run(self, query, **kwargs):
        self.calls.append((query, kwargs))
        if self.error:
            raise self.error


class _Driver:
    def __init__(self) -> None:
        self.session_obj = _Session()

    def get_backend_type(self) -> str:
        return "kuzudb"

    def session(self):
        return self

    def __enter__(self):
        return self.session_obj

    def __exit__(self, *_args) -> bool:
        return False


def _node(name: str, line: int) -> dict:
    return {"name": name, "line_number": line}


def _edge(path: str, callee: str, callee_line, ref_line: int, symbol=SYMBOL, caller_line: int = 3, **extra) -> dict:
    return {"caller_symbol": symbol, "caller_file": path, "caller_line": caller_line, "callee_name": callee,
            "callee_file": path, "callee_line": callee_line, "ref_line": ref_line, **extra}


def _write(files_data: dict, error=None) -> list:
    driver = _Driver()
    driver.session_obj.error = error
    GraphWriter(driver).write_scip_call_edges(files_data, name_from_symbol)
    return driver.session_obj.calls


def _file(path: str, calls=(), module_calls=(), **nodes) -> dict:
    return {path: {"path": path, "function_calls_scip": list(calls), "module_level_calls_scip": list(module_calls), **nodes}}


def test_a_call_links_only_to_the_overload_on_the_callee_line(tmp_path: Path) -> None:
    path = str(tmp_path / "A.java")
    functions = [_node("run", 3), _node("set", 5), _node("set", 9)]
    [(_, params)] = _write(_file(path, [_edge(path, "set", 9, 4)], functions=functions))
    assert [(r["caller_name"], r["caller_line"], r["callee_name"], r["callee_line"], r["ref_line"]) for r in params["batch"]] == [
        ("run", 3, "set", 9, 4)
    ]


def test_without_a_callee_line_every_node_of_the_name_matches(tmp_path: Path) -> None:
    path = str(tmp_path / "A.java")
    functions = [_node("run", 3), _node("set", 5), _node("set", 9)]
    [(_, params)] = _write(_file(path, [_edge(path, "set", 0, 4)], functions=functions))
    assert [r["callee_line"] for r in params["batch"]] == [5, 9]


def test_one_query_per_label_pair_however_many_edges(tmp_path: Path) -> None:
    path = str(tmp_path / "A.java")
    calls = [_edge(path, "set", 5, line) for line in range(10, 510)]
    calls += [_edge(path, "B", 7, 600), _edge(path, "set", 5, 8, symbol="scip-java maven . . p/A#f.", caller_line=8)]
    queries = _write(_file(
        path, calls, [_edge(path, "set", 5, 1, symbol=None, caller_line=0)],
        functions=[_node("run", 3), _node("set", 5)], classes=[_node("B", 7)], variables=[_node("f", 8)],
    ))
    assert sorted(len(params["batch"]) for _, params in queries) == [1, 1, 1, 500]


def test_repeated_calls_on_one_line_are_one_row(tmp_path: Path) -> None:
    path = str(tmp_path / "A.java")
    [(_, params)] = _write(_file(path, [_edge(path, "set", 5, 4)] * 2, functions=[_node("run", 3), _node("set", 5)]))
    assert len(params["batch"]) == 1


def test_an_edge_without_a_node_on_either_end_is_skipped(tmp_path: Path) -> None:
    path = str(tmp_path / "A.java")
    calls = [_edge(path, "gone", 5, 4), _edge(path, "set", 5, 4, symbol="scip-java maven . . p/A#gone().")]
    assert _write(_file(path, calls, functions=[_node("run", 3), _node("set", 5)])) == []


def test_the_callers_own_name_wins_over_its_symbol(tmp_path: Path) -> None:
    """`local 4` says nothing about the name of an anonymous class's method."""
    path = str(tmp_path / "A.java")
    call = _edge(path, "set", 5, 4, symbol="local 4", caller_name="run")
    [(_, params)] = _write(_file(path, [call], functions=[_node("run", 3), _node("set", 5)]))
    assert params["batch"][0]["caller_name"] == "run"


@pytest.mark.parametrize("message", ["Binder exception: no such pair", "buffer pool is full"])
def test_a_failing_batch_does_not_abort_the_index(tmp_path: Path, message: str) -> None:
    path = str(tmp_path / "A.java")
    files = _file(path, [_edge(path, "set", 5, 4)], functions=[_node("run", 3), _node("set", 5)])
    assert len(_write(files, RuntimeError(message))) == 1


def test_the_written_callees_are_returned_per_call_site() -> None:
    files = _file("/r/A.java", [
        _edge("/r/A.java", "set", 5, 10, written_name="set"), _edge("/r/A.java", "set", 7, 10, written_name="set"),
        _edge("/r/A.java", "<init>", 2, 11, written_name="A"), _edge("/r/A.java", "gone", 99, 12, written_name="gone"),
    ], functions=[_node("run", 3), _node("set", 5), _node("set", 7), _node("<init>", 2)])
    assert GraphWriter(_Driver()).write_scip_call_edges(files, name_from_symbol) == {
        ("/r/A.java", 10, "set"): [("/r/A.java", "set", 5), ("/r/A.java", "set", 7)],
        ("/r/A.java", 11, "A"): [("/r/A.java", "<init>", 2)],
    }


def test_edges_of_a_failed_batch_are_not_returned() -> None:
    files = _file("/r/A.java", [_edge("/r/A.java", "set", 5, 10)], functions=[_node("run", 3), _node("set", 5)])
    driver = _Driver()
    driver.session_obj.error = RuntimeError("connection lost")
    assert GraphWriter(driver).write_scip_call_edges(files, name_from_symbol) == {}
    assert len(driver.session_obj.calls) == 1


def test_two_calls_of_one_callee_on_a_line_stay_apart_by_their_text() -> None:
    files = _file("/r/A.java", [
        _edge("/r/A.java", "set", 5, 10, full_call_name="a.set", args=["1"]),
        _edge("/r/A.java", "set", 5, 10, full_call_name="b.set", args=["2"]),
    ], functions=[_node("run", 3), _node("set", 5)])
    (_, params), = _write(files)
    assert [(r["full_call_name"], r["args"], r["args_key"]) for r in params["batch"]] == [
        ("a.set", ["1"], '["1"]'), ("b.set", ["2"], '["2"]'),
    ]
