"""Which rows of a batch of links LadybugDB may have dropped.

It drops rows of such a batch now and then and raises no error (#1710), so the rows were all written once more, one by
one. Here a row is left out if the database shows that it is not needed:

- each pair of nodes it can mean is linked, with the properties of the row, or
- one of its two nodes does not exist. The writer tries a method with each kind of type, and one of them is right.

A row that the first query drops counts as not written, and the nodes are read without a batch, so the defect cannot hide
itself. This holds for a query that links two nodes, each named by its properties. Any other is written again as a whole.

The rows of one batch of calls name functions in many files, and a filter with many paths takes longer than reading all
of the repository. So the nodes that were read are kept for the next batches, until a query of any session changes nodes,
see `Known`: a thousand batches read them once.

A node that was dropped would look like one that does not exist, so the nodes that come just before their links, those of
modules and parameters, are looked for in the same way as links. Other nodes have always been written in batches alone.
"""

import re
from collections import Counter
from functools import lru_cache
from posixpath import commonprefix
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple

_BATCH = re.compile(r"\s*UNWIND\s+\$(\w+)\s+AS\s+(\w+)\s+(MATCH\b.*?)\s+MERGE\s+(.*)", re.S)
_LINK = re.compile(r"\((\w+)\)-\[(\w*):`?\w+`?\s*(?:\{[^{}]*\})?\s*\]->\((\w+)\)")
_NODES = re.compile(
    r"\s*UNWIND\s+\$(\w+)\s+AS\s+(\w+)\s+(?:MATCH\s[^\[\]]*?)?"
    r"MERGE\s+(\((\w+):`?(?:Module|Parameter)`?\s*\{([^{}]*)\}\))([^\[\]]*)"
)
_NODE = re.compile(r"\((\w+):`?(\w+)`?\s*\{([^{}]*)\}\)")
_FIELD = re.compile(r"\s*`?(\w+)`?\s*:\s*(?:(\w+)\.(\w+)|\$(\w+))\s*")
_ASSIGNMENT = re.compile(r"\s*(\w+)\.(\w+)\s*=\s*(.+?)\s*", re.S)
_OTHER_NODE = re.compile(r"\(\s*\w*\s*[:)]|\]-|-\[")
# `row.line <= 0 OR node.line_number = row.line`: which of the nodes with one name in a file is meant, if that is known
_WHICH = re.compile(r"\(?\s*(\w+)\.(\w+)\s*<=?\s*0\s+OR\s+(\w+)\.(\w+)\s*=\s*\1\.\2\s*\)?")
_FEW = 50  # paths, more are not worth a filter

_CHANGE = re.compile(r"\b(?:MERGE|CREATE|DELETE|SET|REMOVE|DROP|ALTER|COPY)\b", re.I)
_CHANGE_OF_NODES = re.compile(  # or `MERGE (a)-[r:X]->(b:Function {...})`
    r"\b(?:CREATE|DELETE|REMOVE|DROP|ALTER|COPY)\b|\bMERGE\b(?:(?!\b(?:MATCH|SET|WHERE|RETURN|WITH)\b).)*?\(\s*\w*\s*:",
    re.I | re.S,
)

Execute = Callable[[str, Dict[str, Any]], Any]


class Known(NamedTuple):
    """The nodes of a label whose path begins with *prefix*, as one query gave them."""

    prefix: str
    counts: Counter  # of the values that rows name, and without the last one
    kinds: List[Set[type]]  # of each value


Nodes = Dict[Tuple[str, ...], Known]


@lru_cache(maxsize=512)
def changes_nodes(query: str) -> bool:
    """Whether what is known of the nodes may be wrong after *query*. One that merges links leaves them."""
    return bool(_CHANGE.search(query)) and ("-[" not in query or bool(_CHANGE_OF_NODES.search(query)))


def is_checked(query: str) -> bool:
    """Whether the rows of a query that writes have to be looked for: it writes links, or nodes that links need next."""
    return "-[" in query or "]->" in query or bool(_NODES.fullmatch(query))


def rows_to_repeat(
    execute: Execute, query: str, parameters: Dict[str, Any], batch: str, known: Optional[Nodes] = None
) -> List[Dict[str, Any]]:
    """*known* keeps the nodes for the next batches; the caller empties it when nodes change."""
    rows = parameters[batch]
    try:
        nodes = _NODES.fullmatch(query)
        if nodes:
            return _nodes_not_there(execute, nodes, parameters, rows)
        return _not_written(execute, query, parameters, rows, {} if known is None else known)
    except Exception:  # noqa: BLE001 - a check that fails must not cost a link
        return rows


def _not_written(
    execute: Execute, query: str, parameters: Dict[str, Any], rows: List[Dict[str, Any]], known: Nodes
) -> List[Dict[str, Any]]:
    form = _BATCH.fullmatch(query)
    link = _LINK.match(form[4]) if form else None
    if not link:
        return rows
    row_name, body = form[2], form[3]
    changes = _assignments(form[4][link.end():], link[2])
    nodes = {name: (label, fields) for name, label, fields in _NODE.findall(body)}
    if changes is None or set(nodes) != {link[1], link[3]} or _OTHER_NODE.search(_NODE.sub("", body)):
        return rows

    pairs = [1] * len(rows)
    which = {
        form[3]: (form[4], form[2]) for clause in re.findall(r"\bWHERE\b(.*?)(?=\bMATCH\b|$)", body, re.S)
        for form in map(_WHICH.fullmatch, _conditions(clause)) if form and form[1] == row_name
    }
    for name in (link[1], link[3]):
        counts = _nodes_of_rows(execute, *nodes[name], row_name, parameters, rows, which.get(name), known)
        pairs = [pair * count for pair, count in zip(pairs, counts)]

    # Two rows for one link: which of them came last cannot be seen in its properties.
    named = " ".join(fields for _, fields in nodes.values()) + link[0]
    keys = _keys(named, row_name, rows)
    repeated = Counter(keys) if changes else Counter()

    numbered = [{**row, "row_number": number} for number, row in enumerate(rows) if pairs[number]]
    if not numbered:
        return []
    found = execute(
        f"UNWIND ${form[1]} AS {row_name} {body} MATCH {link[0]} {_where(changes)} "
        f"RETURN {row_name}.row_number, id({link[1]}), id({link[3]})",
        {**parameters, form[1]: numbered},
    ).get_all()
    written = Counter(number for number, *_ in {(number, str(source), str(target)) for number, source, target in found})
    return [
        row for number, row in enumerate(rows)
        if pairs[number] and (written[number] != pairs[number] or repeated[keys[number]] > 1)
    ]


def _nodes_not_there(
    execute: Execute, form: Any, parameters: Dict[str, Any], rows: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    batch, row_name, node, name, fields, rest = form.groups()
    changes = _assignments(rest, name)
    if changes is None:
        return rows
    keys = _keys(fields, row_name, rows)
    repeated = Counter(keys)
    found = execute(
        f"UNWIND ${batch} AS {row_name} MATCH {node} {_where(changes)} RETURN {row_name}.row_number",
        {**parameters, batch: [{**row, "row_number": number} for number, row in enumerate(rows)]},
    ).get_all()
    there = {number for number, *_ in found}
    return [row for number, row in enumerate(rows) if number not in there or repeated[keys[number]] > 1]


def _keys(text: str, row_name: str, rows: List[Dict[str, Any]]) -> List[str]:
    """What each row names in *text*, the same for two rows that name the same."""
    fields = sorted(set(re.findall(rf"\b{row_name}\.(\w+)", text)))
    return [repr([row.get(field) for field in fields]) for row in rows]


def _where(changes: List[Tuple[str, str]]) -> str:
    return "WHERE " + " AND ".join(_same(left, right) for left, right in changes) if changes else ""


def _same(left: str, right: str) -> str:
    """The condition that `SET left = right` would change nothing."""
    kept = re.fullmatch(rf"COALESCE\(\s*{re.escape(left)}\s*,\s*(\w+\.\w+)\s*\)", right, re.I)
    if kept:  # which LadybugDB evaluates wrongly in the condition of a batch
        return f"({left} IS NOT NULL OR {kept[1]} IS NULL)"
    return f"({left} = {right} OR ({left} IS NULL AND {right} IS NULL))"


def _assignments(text: str, link_name: str) -> Optional[List[Tuple[str, str]]]:
    """The two sides of each `SET link.property = value`, None if there is anything else."""
    first, *parts = re.split(r"\bSET\b", text)
    if first.strip():
        return None
    changes = []
    for part in parts:
        for text in _split(part, ","):
            change = _ASSIGNMENT.fullmatch(text)
            if not change or change[1] != link_name or not link_name:
                return None
            changes.append((f"{change[1]}.{change[2]}", change[3]))
    return changes


def _conditions(clause: str) -> List[str]:
    """What must all be true for *clause*, nothing if an OR outside brackets makes that uncertain."""
    parts = [part.strip() for part in _split(clause, " AND ")]
    return [] if len(parts) > 1 and any(len(_split(part, " OR ")) > 1 for part in parts) else parts


def _split(text: str, separator: str) -> List[str]:
    """The parts of *text* between separators that are not in brackets."""
    parts, depth, begin = [], 0, 0
    for at, char in enumerate(text):
        depth += (char in "([{") - (char in ")]}")
        if not depth and text.startswith(separator, at):
            parts.append(text[begin:at])
            begin = at + len(separator)
    return [*parts, text[begin:]]


def _nodes_of_rows(
    execute: Execute, label: str, fields: str, row_name: str, parameters: Dict[str, Any], rows: List[Dict[str, Any]],
    which: Optional[Tuple[str, str]], known: Nodes,
) -> List[int]:
    """How many nodes of *label* have the properties that each row names, and the one of *which*, a property and its field
    in the row, if that is above 0. More of them than the query means costs time, fewer would cost a link."""
    names, values = [], []
    for field in fields.split(","):
        form = _FIELD.fullmatch(field)
        if not form or form[2] not in (None, row_name):
            raise ValueError(field)
        names.append(form[1])
        values.append([row[form[3]] for row in rows] if form[2] else [parameters[form[4]]] * len(rows))
    if any(value is None for column in values for value in column):
        raise ValueError("a property without a value")

    if which:
        names.append(which[0])
        values.append([row[which[1]] for row in rows])
        if not all(_kind(value) is float for value in values[-1]):
            raise ValueError(which[1])
    paths = sorted({str(path) for name, column in zip(names, values) if name == "path" for path in column})
    if 0 < len(paths) <= _FEW:
        there = _read_nodes(execute, label, names, "WHERE n.path IN $paths ", {"paths": paths}, "", bool(which))
    else:
        key, prefix = (label, str(bool(which)), *names), commonprefix([paths[0], paths[-1]]) if paths else ""
        there = known.get(key)
        if there is None or not prefix.startswith(there.prefix):
            prefix = commonprefix([there.prefix, prefix]) if there else prefix
            condition = "WHERE n.path STARTS WITH $prefix " if prefix else ""
            filters = {"prefix": prefix} if prefix else {}
            there = known[key] = _read_nodes(execute, label, names, condition, filters, prefix, bool(which))
    for column, kinds in zip(values, there.kinds):
        if len(kinds | {_kind(value) for value in column}) > 1:
            raise ValueError("values that the database may convert")
    counts = there.counts
    if which:
        return [counts[wanted if wanted[-1] > 0 else wanted[:-1]] for wanted in zip(*values)]
    return [counts[wanted] for wanted in zip(*values)]


def _read_nodes(
    execute: Execute, label: str, names: List[str], condition: str, filters: Dict[str, Any], prefix: str, also_shorter: bool
) -> Known:
    returned = ", ".join(f"n.`{name}`" for name in names)
    nodes = execute(f"MATCH (n:`{label}`) {condition}RETURN {returned}", filters).get_all()
    counts = Counter(map(tuple, nodes))
    if also_shorter:
        counts.update(tuple(node[:-1]) for node in nodes)
    kinds = [{_kind(value) for value in column if value is not None} for column in zip(*nodes)] or [set() for _ in names]
    return Known(prefix, counts, kinds)


def _kind(value: Any) -> type:
    return float if isinstance(value, (int, float)) and not isinstance(value, bool) else type(value)
