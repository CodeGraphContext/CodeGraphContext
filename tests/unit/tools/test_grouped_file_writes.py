"""How files are grouped before they are written, and how many queries that takes."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.indexing.persistence.writer import GraphWriter, file_write_batches


def _file(index, functions=1, **extra):
    return {
        "path": f"/repo/src/pkg/f{index}.py", "lang": "python", "repo_path": "/repo",
        "functions": [
            {"name": f"f{n}", "line_number": n + 1, "args": ["x"], "class_context": "C"} for n in range(functions)
        ],
        "classes": [{"name": "C", "line_number": 1}],
        **extra,
    }


def _queries(files, backend="kuzudb"):
    session = MagicMock()
    driver = MagicMock()
    driver.get_backend_type.return_value = backend
    driver.session.return_value.__enter__.return_value = session
    manager = MagicMock()
    manager.get_backend_type.return_value = backend
    GraphWriter(driver, manager).add_files_to_graph(files, "repo", {}, repo_path_str="/repo")
    return [(" ".join(call.args[0].split()), call.kwargs) for call in session.run.call_args_list]


def test_groups_are_bounded_by_files_and_by_symbols():
    files = [_file(i, functions=9) for i in range(10)]
    assert [len(g) for g in file_write_batches(files, max_files=4)] == [4, 4, 2]
    assert [len(g) for g in file_write_batches(files, max_symbols=30)] == [3, 3, 3, 1]
    # A file over the limit still gets written, by itself.
    assert [len(g) for g in file_write_batches([_file(0), _file(1, 50), _file(2)], max_symbols=30)] == [1, 1, 1]
    assert [f for g in file_write_batches(files, max_files=3) for f in g] == files
    assert list(file_write_batches([])) == []


def test_more_files_take_no_more_queries():
    assert len(_queries([_file(i) for i in range(50)])) == len(_queries([_file(0)]))


def test_only_the_labels_a_file_declares_are_asked_for_its_methods():
    owners = [query for query, _ in _queries([_file(0)]) if "MERGE (c)-[:CONTAINS]->(fn)" in query]
    assert len(owners) == 1 and "(c:Class " in owners[0]


@pytest.mark.parametrize("backend, extra", [
    ("ladybugdb", {}),
    ("kuzudb", {"modules": [{"name": "Shared", "line_number": 1}]}),
])
def test_files_that_cannot_share_a_batch_are_written_in_turn(backend, extra):
    written = [
        [row["path"] for row in kwargs["batch"]]
        for query, kwargs in _queries([_file(i, **extra) for i in range(3)], backend) if "MERGE (f:File" in query
    ]
    assert written == [[f"/repo/src/pkg/f{i}.py"] for i in range(3)]


def test_rows_with_different_columns_are_not_mixed():
    files = [_file(0), _file(1)]
    files[1]["functions"][0]["return_type"] = "int"
    batches = [kwargs["batch"] for query, kwargs in _queries(files) if "MERGE (n:Function" in query]
    assert [len({tuple(row) for row in batch}) for batch in batches] == [1, 1]
