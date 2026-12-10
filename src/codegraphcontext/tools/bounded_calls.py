"""Bounded breadth-first CALLS expansion, independent of graph path enumeration."""

from collections import defaultdict, deque
from collections.abc import Mapping
import os
import re

from codegraphcontext.core.embedded_schema import NODE_TABLES, REL_TABLES

# Derive the complete endpoint contract from the shared schema.
CALL_LABELS = tuple(
    sorted(
        {
            label
            for rel, ddl, _ in REL_TABLES
            if rel in {"CALLS", "HEURISTIC_CALLS"}
            for label in re.findall(r"(?:FROM|TO) `?(\w+)`?", ddl)
        }
    )
)
CALL_SOURCES = tuple(
    sorted(
        {
            label
            for rel, ddl, _ in REL_TABLES
            if rel in {"CALLS", "HEURISTIC_CALLS"}
            for label in re.findall(r"FROM `?(\w+)`?", ddl)
        }
    )
)
CALL_TARGETS = tuple(
    sorted(
        {
            label
            for rel, ddl, _ in REL_TABLES
            if rel in {"CALLS", "HEURISTIC_CALLS"}
            for label in re.findall(r"TO `?(\w+)`?", ddl)
        }
    )
)
_LINE_LABELS = {
    label for label, ddl in NODE_TABLES if re.search(r"\bline_number\s", ddl)
}
_OCCURRENCE_LABELS = {
    label for label, ddl in NODE_TABLES if re.search(r"\boccurrence_index\s", ddl)
}


class CallRows(list):
    def __init__(self, values=(), **metadata):
        super().__init__(values)
        self.metadata = metadata


def props(value):
    if isinstance(value, Mapping):
        return dict(value)
    getter = getattr(value, "get_properties", None)
    return getter() if getter else getattr(value, "properties", {})


def identity(node):
    node = props(node)
    return (
        node.get("name"),
        node.get("path"),
        node.get("line_number") if node.get("line_number") is not None else -1,
        node.get("occurrence_index") or 0,
    )


def binding(key):
    return dict(zip(("name", "path", "line", "occurrence"), key))


class CallTraversal:
    def __init__(self, session, repo_path, budget=500):
        self.session = session
        self.repo = repo_path
        self.budget = budget
        self.nodes = {}
        self.labels = {}

    def seeds(self, name, path=None, classes=False):
        params = {"function_name": name, "limit": self.budget + 1}
        filters = ""
        if path:
            filters += "AND n.path = $path "
            params["path"] = path
        if self.repo:
            filters += "AND n.path STARTS WITH $repo "
            params["repo"] = self.repo
        rows = []
        for label in (("Function", "Class") if classes else ("Function",)):
            batch = self.session.run(
                f"MATCH (n:{label} {{name: $function_name}}) WHERE 1=1 {filters}"
                "RETURN n ORDER BY n.path, n.line_number, n.occurrence_index LIMIT $limit",
                **params,
            ).data()
            for row in batch:
                self.labels.setdefault(identity(row["n"]), set()).add(label)
            rows += batch
        rows.sort(key=lambda r: repr(identity(r["n"])))
        for r in rows[: self.budget]:
            self.nodes[identity(r["n"])] = props(r["n"])
        return {identity(r["n"]) for r in rows[: self.budget]}, len(rows) > self.budget

    def expand(self, frontier, reverse, limit):
        anchor = "b" if reverse else "a"
        repo_filter = (
            "AND a.path STARTS WITH $repo AND b.path STARTS WITH $repo "
            if self.repo
            else ""
        )
        params = {
            "frontier": [binding(k) for k in sorted(frontier, key=repr)],
            "limit": limit + 1,
        }
        if self.repo:
            params["repo"] = self.repo
        rows = []
        for label in (CALL_TARGETS if reverse else CALL_SOURCES):
            keys = [k for k in frontier if label in self.labels.get(k, CALL_LABELS)]
            if not keys:
                continue
            params["frontier"] = [binding(k) for k in sorted(keys, key=repr)]
            # A labelled property equality anchor permits indexed seeks on Neo4j;
            # an unlabelled MATCH plus coalesce caused an all-node scan per key.
            pattern = (
                f"(a)-[r:CALLS|HEURISTIC_CALLS]->(b:`{label}` {{name:k.name, path:k.path}})"
                if reverse
                else f"(a:`{label}` {{name:k.name, path:k.path}})-[r:CALLS|HEURISTIC_CALLS]->(b)"
            )
            line_filter = (
                f"coalesce({anchor}.line_number, -1) = k.line "
                if label in _LINE_LABELS
                else "k.line = -1 "
            )
            occurrence_filter = (
                f"coalesce({anchor}.occurrence_index, 0) = k.occurrence "
                if label in _OCCURRENCE_LABELS
                else "k.occurrence = 0 "
            )
            # Per-label limits plus a global deterministic merge bound both
            # transferred rows and retained memory without backend subqueries.
            a_line = (
                "coalesce(a.line_number, -1)"
                if reverse or label in _LINE_LABELS
                else "-1"
            )
            b_line = (
                "coalesce(b.line_number, -1)"
                if not reverse or label in _LINE_LABELS
                else "-1"
            )
            a_occ = (
                "coalesce(a.occurrence_index, 0)"
                if reverse or label in _OCCURRENCE_LABELS
                else "0"
            )
            b_occ = (
                "coalesce(b.occurrence_index, 0)"
                if not reverse or label in _OCCURRENCE_LABELS
                else "0"
            )
            batch = self.session.run(
                f"UNWIND $frontier AS k MATCH {pattern} WHERE {line_filter}AND {occurrence_filter}"
                f"{repo_filter}"
                f"RETURN DISTINCT a, b, {a_line} AS al, {b_line} AS bl, {a_occ} AS ao, {b_occ} AS bo, "
                "r.line_number AS call_line, r.args AS call_args, "
                "r.args_key AS call_args_key, r.full_call_name AS call_name "
                "ORDER BY a.path, a.name, al, ao, b.path, b.name, bl, bo, "
                "coalesce(call_line, -1), coalesce(call_args_key, ''), coalesce(call_name, '') "
                "LIMIT $limit",
                **params,
            ).data()
            rows = sorted(
                rows + batch,
                key=lambda r: (
                    props(r["a"]).get("path") or "",
                    props(r["a"]).get("name") or "",
                    r["al"],
                    r["ao"],
                    props(r["b"]).get("path") or "",
                    props(r["b"]).get("name") or "",
                    r["bl"],
                    r["bo"],
                    r["call_line"] if r["call_line"] is not None else -1,
                    r["call_args_key"] or "",
                    r["call_name"] or "",
                ),
            )[: limit + 1]
        for r in rows[:limit]:
            for endpoint in ("a", "b"):
                node = r[endpoint]
                known = props(node).get("_label") or getattr(node, "labels", None)
                if known:
                    self.labels.setdefault(identity(node), set()).update(
                        [known] if isinstance(known, str) else known
                    )
            self.nodes[identity(r["a"])] = props(r["a"])
            self.nodes[identity(r["b"])] = props(r["b"])
        return rows[:limit], len(rows) > limit

    def walk(self, seeds, reverse, depth):
        visited = set(seeds)
        distances = {k: 0 for k in seeds}
        frontier, edges, seen = set(seeds), [], set()
        complete, truncated = 0, False
        for level in range(1, depth + 1):
            if not frontier:
                complete = depth
                break
            rows, cut = self.expand(frontier, reverse, self.budget - len(edges))
            following = set()
            for r in rows:
                a, b = identity(r["a"]), identity(r["b"])
                # Neo4j Result.data() drops properties from relationship objects.
                rel = {
                    "line_number": r["call_line"],
                    "args": r["call_args"],
                    "args_key": r["call_args_key"],
                    "full_call_name": r["call_name"],
                }
                key = a, b, repr(sorted(rel.items()))
                if key not in seen:
                    seen.add(key)
                    edges.append((a, b, rel))
                nxt = a if reverse else b
                distances.setdefault(nxt, level)
                if nxt not in visited:
                    following.add(nxt)
            if cut:
                truncated = True
                break
            complete = level
            visited.update(following)
            frontier = following
        return edges, distances, truncated, complete

    def transitive(self, name, path, reverse, depth):
        seeds, seed_cut = self.seeds(name, path, classes=reverse)
        edges, _, cut, complete = self.walk(seeds, reverse, depth)
        rows = [
            dict(
                caller_name=a[0],
                caller_path=a[1],
                callee_name=b[0],
                callee_path=b[1],
                line=r.get("line_number"),
            )
            for a, b, r in edges
        ]
        return CallRows(
            rows,
            truncated=cut or seed_cut,
            depth_completed=complete,
            edge_budget=self.budget,
        )

    def chains(self, start, end, depth, start_file, end_file, limit):
        starts, start_cut = self.seeds(start, start_file)
        ends, end_cut = self.seeds(end, end_file)
        forward, ds, fc, _ = self.walk(starts, False, depth)
        _, de, bc, _ = self.walk(ends, True, depth)
        adjacency = defaultdict(list)
        for a, b, rel in forward:
            if a in ds and b in de and ds[a] + 1 + de[b] <= depth:
                adjacency[a].append((b, rel))
        queue = deque(([s], [], frozenset()) for s in sorted(starts, key=repr))
        rows, steps = [], 0
        page_cut = False
        cut = fc or bc or start_cut or end_cut
        while queue:
            nodes, rels, used = queue.popleft()
            here = nodes[-1]
            if rels and here in ends:
                rows.append(
                    {
                        "function_chain": [
                            {
                                k: self.nodes[n].get(k)
                                for k in (
                                    "name",
                                    "path",
                                    "line_number",
                                    "is_dependency",
                                )
                            }
                            for n in nodes
                        ],
                        "call_details": [
                            {
                                "call_line": r.get("line_number"),
                                "args": r.get("args"),
                                "full_call_name": r.get("full_call_name"),
                            }
                            for r in rels
                        ],
                        "chain_length": len(rels),
                    }
                )
                if len(rows) >= limit:
                    page_cut = bool(queue) or (
                        len(rels) < depth
                        and any(
                            (here, target, repr(sorted(rel.items()))) not in used
                            for target, rel in adjacency[here]
                        )
                    )
                    break
            if len(rels) == depth:
                continue
            for target, rel in adjacency[here]:
                edge = here, target, repr(sorted(rel.items()))
                if edge not in used:
                    steps += 1
                    if steps > self.budget:
                        cut = True
                        queue.clear()
                        break
                    queue.append((nodes + [target], rels + [rel], used | {edge}))
        return CallRows(
            rows, search_truncated=cut, page_truncated=page_cut, edge_budget=self.budget
        )


def traversal_budget():
    try:
        return max(1, int(os.environ.get("CGC_CALL_TRAVERSAL_BUDGET", "10000")))
    except ValueError:
        return 10000
