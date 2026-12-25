"""Write the nodes of many files with the queries of one.

`GraphWriter.add_file_to_graph` runs some 17 small queries per file. A `Recorder` takes them in place of a session.
`write_recorded` then runs each distinct query for the rows of all files at once, with `$file_path` turned into
`row.file_path`, so the text of the queries stays in one place. The rows are flat, the shape that every backend takes
from a single file already: nested in their file, FalkorDB copies the whole file for every row, and KuzuDB finds no
common type.
"""

from __future__ import annotations

import re
from collections import Counter
from contextlib import nullcontext
from graphlib import TopologicalSorter
from typing import Any, Callable, ContextManager, Dict, List, Tuple

_PARAMETER = re.compile(r"\$(\w+)")
_UNWIND = re.compile(r"\s*UNWIND \$batch AS row\s")
_Key = Tuple[str, int]  # the query, and how often the same file ran it before


class Recorder:
    """Stands in for a session that only writes."""

    def __init__(self) -> None:
        self.queries: List[Tuple[_Key, Dict[str, Any]]] = []
        self._runs: Counter = Counter()

    def run(self, query: str, **parameters: Any) -> None:
        # The same query again in one file needs what the first run wrote: a directory and the one inside it.
        self.queries.append(((query, self._runs[query]), parameters))
        self._runs[query] += 1

    @property
    def rows(self) -> int:
        return sum(len(parameters.get("batch", (1,))) for _, parameters in self.queries)


def write_recorded(
    session: Any,
    recorders: List[Recorder],
    shared: Dict[str, Callable[[list], list]],
    phase: Callable[[str], ContextManager] = lambda query: nullcontext(),
) -> None:
    """Run the queries of all files, each after those that any file ran before it.

    *shared* maps a query whose nodes belong to no single file to the function that merges its rows, *phase* gives what
    to time a query with.
    Raises `graphlib.CycleError` before the first write if the files disagree about the order.
    """
    order: TopologicalSorter = TopologicalSorter()
    files: Dict[_Key, List[Dict[str, Any]]] = {}
    for recorder in recorders:
        previous = None
        for key, parameters in recorder.queries:
            order.add(key, *([previous] if previous else []))
            previous = key
            written = files.setdefault(key, [])
            if "batch" in parameters or parameters not in written[-1:]:  # neighbours share their directories
                written.append(parameters)
    for key in list(order.static_order()):
        query, written = key[0], files[key]
        if query in shared:
            rows = shared[query]([row for parameters in written for row in parameters["batch"]])
            written = [{**written[0], "batch": rows}]
        body = _UNWIND.sub("", query, count=1)
        if "+= row" in query:  # each key of the row becomes a property, and it has the path of its file as one
            body = body.replace("$file_path", "$path")
            written = [{"path": p["file_path"], "batch": p["batch"]} for p in written]
        body = "UNWIND $batch AS row\n" + _PARAMETER.sub(r"row.\1", body)
        for rows in _alike(written):
            with phase(query):
                session.run(body, batch=rows)
            if getattr(session, "lost_rows", 0):  # KuzuDB and LadybugDB raise only if they lose all rows of a query
                raise RuntimeError(f"{session.lost_rows} rows were not written by: {body[:120]}")


def _alike(written: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """The rows of all files, those of files with other keys or lists apart. KuzuDB takes minutes to find a type for a
    list that some rows do not have, as `args` of a Go function and a CSS rule, and writes a missing `end_line` as -1."""
    groups: Dict[frozenset, List[Dict[str, Any]]] = {}
    for parameters in written:
        batch = parameters.get("batch", ({},))
        shape = frozenset((name, isinstance(value, list)) for row in batch for name, value in row.items())
        file = {name: value for name, value in parameters.items() if name != "batch"}
        groups.setdefault(shape, []).extend({**row, **file} for row in batch)
    return list(groups.values())
