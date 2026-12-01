"""Bounded breadth-first CALLS expansion, independent of graph path enumeration."""

from collections import defaultdict, deque
from collections.abc import Mapping
import os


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

    def seeds(self, name, path=None, classes=False):
        labels = "(n:Function OR n:Class)" if classes else "n:Function"
        filters = ("AND n.path = $path " if path else "") + (
            "AND n.path STARTS WITH $repo " if self.repo else ""
        )
        params = {"function_name": name, "limit": self.budget + 1}
        if path:
            params["path"] = path
        if self.repo:
            params["repo"] = self.repo
        rows = self.session.run(
            f"MATCH (n) WHERE {labels} AND n.name = $function_name {filters}"
            "RETURN n ORDER BY n.path, n.line_number, n.occurrence_index LIMIT $limit",
            **params,
        ).data()
        for r in rows:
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
        rows = self.session.run(
            "UNWIND $frontier AS k "
            "MATCH (a)-[r:CALLS|HEURISTIC_CALLS]->(b) "
            "WHERE (a:Function OR a:Class OR a:File) AND (b:Function OR b:Class OR b:File) "
            f"AND {anchor}.name = k.name AND {anchor}.path = k.path "
            f"AND coalesce({anchor}.line_number, -1) = coalesce(k.line, -1) "
            f"AND coalesce({anchor}.occurrence_index, 0) = k.occurrence "
            f"{repo_filter}"
            "RETURN DISTINCT a, b, r "
            "ORDER BY a.path, a.name, a.line_number, a.occurrence_index, "
            "b.path, b.name, b.line_number, b.occurrence_index, r.line_number, "
            "r.args_key, r.full_call_name "
            "LIMIT $limit",
            **params,
        ).data()
        for r in rows:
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
                rel = props(r["r"])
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
                    cut = (
                        cut
                        or bool(queue)
                        or (
                            len(rels) < depth
                            and any(
                                (here, target, repr(sorted(rel.items()))) not in used
                                for target, rel in adjacency[here]
                            )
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
        return CallRows(rows, search_truncated=cut, edge_budget=self.budget)


def traversal_budget():
    try:
        return max(1, int(os.environ.get("CGC_CALL_TRAVERSAL_BUDGET", "10000")))
    except ValueError:
        return 10000
