# src/codegraphcontext/tools/indexing/resolution/scip_calls.py
"""Combine the calls of a SCIP index with those of the Tree-sitter resolver.

Both see the same call sites. SCIP names the callee, Tree-sitter guesses it but knows the
text of the call. A site is identified by file, line and the callee's name as written.
"""

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ...scip_indexer import CALLS_OUTSIDE

Site = Tuple[str, int, str]
Callee = Tuple[str, str, int]  # file, name, line


def written_name(full_name: Optional[str]) -> str:
    """The callee's own name in a call text: `a.b(c).run` -> run, `new p.Foo<Bar<T>>` -> Foo."""
    text = (full_name or "").rstrip()
    if text.endswith(">"):
        depth = 0
        for i in range(len(text) - 1, -1, -1):
            depth += {">": 1, "<": -1}.get(text[i], 0)
            if depth == 0:
                text = text[:i]
                break
    match = re.search(r"([\w$]+)\W*$", text)
    return match.group(1) if match else ""


def attach_call_text(files_data: Dict[str, Any]) -> None:
    """Give each SCIP edge the call text and arguments Tree-sitter read at its site."""
    for file_data in files_data.values():
        parsed: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
        for call in file_data.get("function_calls") or []:
            key = (call.get("line_number"), written_name(call.get("full_name") or call.get("name")))
            parsed.setdefault(key, []).append(call)
        for key, targets in (file_data.get("call_sites_scip") or {}).items():
            calls = parsed.get(key, [])
            if len(calls) != len(targets):
                continue  # which text belongs to which call is not certain
            # Both lists are in source order.
            for target, call in zip(targets, calls):
                if isinstance(target, dict):
                    target["full_call_name"] = call.get("full_name") or call.get("name")
                    target["args"] = call.get("args") or []


def drop_answered_calls(
    groups: Sequence[List[Dict[str, Any]]], files_data: Dict[str, Any], written: Dict[Site, List[Callee]]
) -> List[List[Dict[str, Any]]]:
    """Remove the Tree-sitter rows of the call sites SCIP answered.

    *written* holds the SCIP edges that reached the graph. A call that SCIP says leaves the
    repository is answered too: a function found for it in a file the index covers is a wrong
    guess (another module of the repository may not be covered). A site with a reference SCIP
    could not place, or an edge that has no node to point at, only loses the rows that repeat
    a written edge. So does a row marked ``may_run_instead``: it is no guess at the callee but
    an override of it, which SCIP does not report.
    """
    covered = {fd["call_path_scip"] for fd in files_data.values() if "call_path_scip" in fd}
    answered: Dict[Site, bool] = {}  # -> whether a call at the site leaves the covered files
    for file_data in files_data.values():
        for (line, name), targets in (file_data.get("call_sites_scip") or {}).items():
            site = (file_data["call_path_scip"], line, name)
            callees = written.get(site, ())
            if all(
                (t["callee_file"], t["callee_name"], t["callee_line"]) in callees if isinstance(t, dict)
                else t == CALLS_OUTSIDE
                for t in targets
            ):
                answered[site] = CALLS_OUTSIDE in targets

    def stays(row: Dict[str, Any]) -> bool:
        site = (
            row.get("caller_file_path"), row.get("line_number"),
            written_name(row.get("full_call_name") or row.get("called_name")),
        )
        callee = (row.get("called_file_path"), row.get("called_name"), row.get("called_line_number"))
        if site in answered and not row.get("may_run_instead"):
            return answered[site] and callee[0] not in covered
        return callee not in written.get(site, ())

    return [[row for row in group if stays(row)] for group in groups]
