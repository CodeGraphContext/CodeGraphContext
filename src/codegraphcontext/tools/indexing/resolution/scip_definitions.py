# src/codegraphcontext/tools/indexing/resolution/scip_definitions.py
"""Complete a SCIP index that does not list every function, as scip-typescript's does not.

It records `const f = () => ...` as a variable, `module.exports = function ...` not at all,
and a call into a file that has a type declaration as a call of the declaration. Tree-sitter
sees all of these functions, so for a language with SCIP_OMITS_FUNCTIONS its definitions
decide which nodes exist and which one a call starts from.
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ...scip_indexer import _language_hook
from .scip_calls import call_site_name

#: What a type declaration file describes: the source file beside it.
_DECLARED_SOURCES = {".d.ts": (".js", ".jsx"), ".d.mts": (".mjs",), ".d.cts": (".cjs",)}


def _incomplete(file_data: Dict[str, Any]) -> bool:
    return bool(_language_hook(file_data.get("lang") or "", "SCIP_OMITS_FUNCTIONS"))


def add_parsed_definitions(file_data: Dict[str, Any], parsed: Dict[str, Any]) -> None:
    """Add the functions and classes of *parsed* that the index lacks, and what it knows of the others."""
    if not _incomplete(file_data):
        return
    for bucket in ("functions", "classes"):
        known = {(item["name"], item["line_number"]): item for item in file_data.get(bucket) or []}
        for item in parsed.get(bucket) or []:
            node = known.get((item["name"], item["line_number"]))
            if node is None:
                file_data.setdefault(bucket, []).append(item)
            elif bucket == "functions":
                node.update({key: value for key, value in item.items() if value not in (None, [], "")})


def follow_parsed_definitions(files_data: Dict[str, Any]) -> None:
    """Start and end the SCIP calls of such a language at the functions Tree-sitter found."""
    by_path = {Path(path).as_posix(): file_data for path, file_data in files_data.items()}
    for file_data in files_data.values():
        if "call_sites_scip" not in file_data or not _incomplete(file_data):
            continue
        callers = _callers(file_data)
        in_function: List[Dict[str, Any]] = []
        in_module: List[Dict[str, Any]] = []
        for (line, name), targets in file_data["call_sites_scip"].items():
            found = callers.get((line, name), [])
            for i, edge in enumerate(targets):
                if not isinstance(edge, dict) or not _leave_declaration(edge, by_path):
                    continue
                caller = found[i] if len(found) == len(targets) else _enclosing(file_data, line)
                if caller:
                    edge.update(caller_symbol=caller[0], caller_name=caller[0], caller_line=caller[1])
                    in_function.append(edge)
                else:
                    edge.update(caller_symbol=None, caller_line=0)
                    in_module.append(edge)
        file_data["function_calls_scip"] = in_function
        file_data["module_level_calls_scip"] = in_module


Caller = Optional[Tuple[str, int]]


def _callers(file_data: Dict[str, Any]) -> Dict[Tuple[int, str], List[Caller]]:
    """The function each call Tree-sitter read is in, per call site and in source order."""
    functions = {(item["name"], item["line_number"]) for item in file_data.get("functions") or []}
    callers: Dict[Tuple[int, str], List[Caller]] = {}
    for call in file_data.get("function_calls") or []:
        context = call.get("context") or (None, None, None)
        caller = (context[0], context[2])
        callers.setdefault((call["line_number"], call_site_name(call)), []).append(
            caller if caller in functions else _enclosing(file_data, call["line_number"])
        )
    return callers


def _enclosing(file_data: Dict[str, Any], line: int) -> Caller:
    around = [
        (item["line_number"], item["name"]) for item in file_data.get("functions") or []
        if item["line_number"] <= line <= (item.get("end_line") or item["line_number"])
    ]
    if not around:
        return None
    start, name = max(around)
    return name, start


def _leave_declaration(edge: Dict[str, Any], by_path: Dict[str, Dict[str, Any]]) -> bool:
    """Point an edge at the function its target declares. False if that function is not certain."""
    path = edge["callee_file"]
    for suffix, sources in _DECLARED_SOURCES.items():
        if not path.endswith(suffix):
            continue
        declared = [by_path[source] for ext in sources if (source := path.removesuffix(suffix) + ext) in by_path]
        if not declared:
            return True  # nothing but the declaration is known
        found = [
            (file_data, item) for file_data in declared for bucket in ("functions", "classes")
            for item in file_data.get(bucket) or [] if item["name"] == edge["callee_name"]
        ]
        if len(found) != 1:
            return False
        file_data, item = found[0]
        edge.update(callee_file=Path(file_data["path"]).as_posix(), callee_line=item["line_number"])
    return True
