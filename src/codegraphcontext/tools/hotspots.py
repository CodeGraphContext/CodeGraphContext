"""Bounded degree centrality in the repository's resolved CALLS graph."""

from collections import defaultdict
from pathlib import Path

from ..utils.repo_path import repository_directory_prefix


MAX_CALLS = 50_000


def _symbol(row, side, group):
    path = row[side + "_path"]
    if group == "file":
        return (path, 0, "", 0)
    owner = row[side + "_class"]
    if group == "class":
        return (path, row[side + "_class_line"] or 0, owner, 0) if owner else None
    name = row[side + "_name"]
    return (
        path, row[side + "_line"] or 0,
        f"{owner}.{name}" if owner else name,
        row[side + "_occurrence"] or 0,
    )


def rank_hotspots(driver, root: Path, group: str, limit: int):
    """Count unique neighbors in either direction. Exclude self and parallel edges."""
    if group not in ("function", "class", "file"):
        raise ValueError("Group must be function, class or file")
    if not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100")
    prefix = repository_directory_prefix(root.resolve().as_posix())
    with driver.session() as session:
        rows = session.run(
            f"""
            MATCH (a:Function)-[:CALLS]->(b:Function)
            WHERE a.path STARTS WITH $prefix AND b.path STARTS WITH $prefix
            RETURN a.path AS a_path, a.name AS a_name, a.line_number AS a_line,
                   a.class_context AS a_class, a.class_context_line AS a_class_line,
                   a.occurrence_index AS a_occurrence,
                   b.path AS b_path, b.name AS b_name, b.line_number AS b_line,
                   b.class_context AS b_class, b.class_context_line AS b_class_line,
                   b.occurrence_index AS b_occurrence
            LIMIT {MAX_CALLS + 1}
            """, prefix=prefix,
        ).data()
    if len(rows) > MAX_CALLS:
        raise ValueError(f"More than {MAX_CALLS} calls. Narrow --repo-path to a subdirectory.")

    neighbors = defaultdict(set)
    for row in rows:
        a, b = _symbol(row, "a", group), _symbol(row, "b", group)
        if a is None or b is None or a == b:
            continue
        neighbors[a].add(b)
        neighbors[b].add(a)

    ordered = sorted(neighbors, key=lambda key: (-len(neighbors[key]), key))
    return [
        {"path": key[0], "line": key[1], "name": key[2], "occurrence": key[3],
         "degree": len(neighbors[key]), "centrality": len(neighbors[key]) / (len(neighbors) - 1)}
        for key in ordered[:limit]
    ]
