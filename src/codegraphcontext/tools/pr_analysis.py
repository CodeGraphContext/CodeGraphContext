"""Evidence-based PR reports from two real CGC bundles and an immutable git diff.

This is an offline analysis adapter, not an automatic merge gate. It does not
execute the repository, publish graphs, or claim that a static call is reachable.
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile


CALL_TYPES = {"CALLS", "HEURISTIC_CALLS"}
SYMBOL_TYPES = {"Function", "Class", "Interface", "Method"}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True,
        encoding="utf-8", errors="replace",
    ).stdout


def resolve_ref(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()


def load_bundle(path: Path) -> dict:
    """Read graph payloads without extracting archive paths or importing code."""
    with zipfile.ZipFile(path) as archive:
        if sum(i.file_size for i in archive.infolist()) > 1024 ** 3:
            raise ValueError("Bundle exceeds the 1 GiB uncompressed analysis limit")
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate bundle members")
        nodes = [json.loads(line) for line in archive.read("nodes.jsonl").splitlines() if line.strip()]
        edges = [json.loads(line) for line in archive.read("edges.jsonl").splitlines() if line.strip()]
        return {"nodes": nodes, "edges": edges,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def relative_path(path: str) -> str:
    path = str(path or "").replace("\\", "/")
    return path[2:] if path.startswith("./") else path


def normalize_graph(bundle: dict, renames: dict | None = None, source_scopes: dict | None = None) -> dict:
    """Match symbols across DBs/worktrees without treating moved lines as new IDs.

    Same-name occurrences within the same scope use source order. Ambiguous
    groups are reported because an insertion in such a group can change pairing.
    """
    renames = renames or {}
    source_scopes = source_scopes or {}

    def kind_of(node):
        return next((x for x in node.get("_labels", []) if x in SYMBOL_TYPES),
                    next(iter(node.get("_labels", [])), "Unknown"))

    def scope_of(node):
        path = relative_path(node.get("path", ""))
        path = renames.get(path, path)
        fallback = node.get("context") or node.get("class_context") or node.get("module_context") or ""
        return source_scopes.get((path, kind_of(node), node.get("name", ""), node.get("line_number")), fallback)

    def raw_id(value):
        return json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else str(value)

    raw_nodes = {raw_id(n["_id"]): n for n in bundle["nodes"]}
    parameter_owners = defaultdict(set)
    for edge in bundle["edges"]:
        if edge["type"] == "HAS_PARAMETER":
            owner = raw_nodes.get(raw_id(edge["from"]))
            if owner:
                path = relative_path(owner.get("path", ""))
                scope = scope_of(owner)
                parameter_owners[raw_id(edge["to"])].add(
                    json.dumps([renames.get(path, path), scope, owner.get("name", "")], sort_keys=True)
                )
    grouped = defaultdict(list)
    for raw in bundle["nodes"]:
        n = dict(raw)
        n["file"] = renames.get(relative_path(n.get("path", "")), relative_path(n.get("path", "")))
        n["kind"] = kind_of(n)
        context = scope_of(n)
        if n["kind"] == "Parameter":
            # Parameter row order varies between backend exports. Pair it with
            # its containing function, not the order of every `self` in a file.
            context = sorted(parameter_owners.get(raw_id(n["_id"]), ()))
        key = json.dumps([n["file"], n["kind"], context, n.get("name", "")], separators=(",", ":"))
        grouped[key].append(n)
    nodes, id_map, ambiguities = {}, {}, []
    for key, group in sorted(grouped.items()):
        group.sort(key=lambda n: (n.get("line_number") or n.get("function_line_number") or 0,
                                  n.get("occurrence_index") or 0))
        if len(group) > 1 and group[0]["kind"] in SYMBOL_TYPES:
            ambiguities.append({"key": key, "count": len(group)})
        for ordinal, node in enumerate(group):
            stable = key + f"#{ordinal}"
            node["id"] = stable
            nodes[stable] = node
            id_map[raw_id(node["_id"])] = stable
    edges, dangling = [], 0
    for raw in bundle["edges"]:
        source, target = id_map.get(raw_id(raw["from"])), id_map.get(raw_id(raw["to"]))
        if source is None or target is None:
            dangling += 1
            continue
        edges.append({"source": source, "target": target, "type": raw["type"],
                      "properties": raw.get("properties", {})})
    return {"nodes": nodes, "edges": edges, "ambiguous_groups": ambiguities,
            "dangling_edges": dangling}


def changed_files(repo: Path, base: str, head: str) -> list[dict]:
    fields = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--name-status", "-z", "--find-renames", base, head).split("\0")
    result = []
    i = 0
    while i < len(fields) and fields[i]:
        status, old = fields[i:i + 2]
        i += 2
        new = old
        if status.startswith(("R", "C")):
            new = fields[i]
            i += 1
        # A rename is compared with its own source, not another file at old path.
        before = "" if status == "A" else git(repo, "show", "--no-ext-diff", "--no-textconv", f"{base}:{old}")
        after = "" if status == "D" else git(repo, "show", "--no-ext-diff", "--no-textconv", f"{head}:{new}")
        import difflib
        patch = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), n=0))
        added, removed = set(), set()
        old_line = new_line = 0
        for line in patch.splitlines():
            match = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if match:
                old_line, new_line = map(int, match.groups())
            elif line.startswith("+") and not line.startswith("+++"):
                added.add(new_line)
                new_line += 1
            elif line.startswith("-") and not line.startswith("---"):
                removed.add(old_line)
                old_line += 1
            elif line.startswith(" "):
                old_line += 1
                new_line += 1
        result.append({"path": new, "old_path": old, "status": status, "added_lines": sorted(added),
                       "removed_lines": sorted(removed), "patch": patch, "before": before, "after": after})
    return result


def python_symbols(source: str) -> tuple[list[dict], str | None]:
    """Supplement CGC metadata with exact Python signatures and AST comparisons."""
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return [], str(error)
    result = []

    def visit(node, scope=()):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                signature = ast.dump(child.args, include_attributes=False) if hasattr(child, "args") else ""
                returns = ast.dump(child.returns, include_attributes=False) if getattr(child, "returns", None) else ""
                result.append({"name": child.name, "scope": ".".join(scope), "line": child.lineno,
                               "kind": "Class" if isinstance(child, ast.ClassDef) else "Function",
                               "end": child.end_lineno, "signature": signature + returns,
                               "ast": ast.dump(child, include_attributes=False)})
                visit(child, (*scope, child.name))
            else:
                visit(child, scope)
    visit(tree)
    return result, None


def reverse_impact(edges: list[dict], seeds: set[str], depth: int = 3, limit: int = 10000) -> dict:
    """Cycle-safe, bounded reverse CALLS traversal; always disclose truncation."""
    incoming = defaultdict(set)
    for edge in edges:
        if edge["type"] in CALL_TYPES:
            incoming[edge["target"]].add(edge["source"])
    distances = {seed: 0 for seed in seeds}
    queue = deque(sorted(seeds))
    truncated = False
    while queue:
        current = queue.popleft()
        if distances[current] >= depth:
            truncated |= bool(incoming[current] - distances.keys())
            continue
        for caller in sorted(incoming[current]):
            if caller not in distances:
                if len(distances) >= limit:
                    truncated = True
                    continue
                distances[caller] = distances[current] + 1
                queue.append(caller)
    return {"distances": distances, "truncated": truncated, "depth": depth, "limit": limit}


def _test_file(path: str) -> bool:
    return path.startswith("tests/") or "/tests/" in path or Path(path).name.startswith("test_")


def analyze(repo: Path, base: str, head: str, base_bundle: dict, head_bundle: dict,
            *, depth: int = 3) -> dict:
    base, head = resolve_ref(repo, base), resolve_ref(repo, head)
    merge_base = git(repo, "merge-base", base, head).strip()
    if merge_base != base:
        raise ValueError("Base must be the merge base; index that commit to analyze the PR delta")
    for expected, bundle in ((base, base_bundle), (head, head_bundle)):
        commits = {n.get("commit_hash") for n in bundle["nodes"] if "Repository" in n.get("_labels", [])}
        if commits != {expected}:
            raise ValueError(f"Bundle commit mismatch: expected {expected}, found {sorted(str(c) for c in commits)}")
    files = changed_files(repo, base, head)
    renames = {f["old_path"]: f["path"] for f in files if f["status"].startswith("R")}
    file_map = {f["path"]: f for f in files}
    source_map, parse_errors = {}, []
    for f in files:
        if f["path"].endswith(".py"):
            b, be = python_symbols(f["before"])
            h, he = python_symbols(f["after"])
            source_map[f["path"]] = (b, h)
            if be or he:
                parse_errors.append({"file": f["path"], "base": be, "head": he})

    # The graph parser can flatten a class nested in a function. Reconstruct
    # the scope from immutable Python source at the exact indexed symbol span.
    # Node/edge provenance is retained; only cross-snapshot identity is refined.
    scopes = [{(path, s["kind"], s["name"], s["line"]): s["scope"]
               for path, pair in source_map.items() for s in pair[side]} for side in (0, 1)]
    bg = normalize_graph(base_bundle, renames, scopes[0])
    hg = normalize_graph(head_bundle, source_scopes=scopes[1])
    bn, hn = bg["nodes"], hg["nodes"]

    changes, signatures, complexities = [], [], []
    for key in sorted(bn.keys() | hn.keys()):
        old, new = bn.get(key), hn.get(key)
        node = new or old
        if node["kind"] not in SYMBOL_TYPES or node["file"] not in file_map:
            continue
        f = file_map[node["file"]]
        overlap = False
        ast_pair = []
        for side, n, lines in ((0, old, f["removed_lines"]), (1, new, f["added_lines"])):
            match = next((s for s in source_map.get(node["file"], ([], []))[side]
                          if n and s["name"] == n.get("name") and s["line"] == n.get("line_number")), None)
            ast_pair.append(match)
            if n:
                start = n.get("line_number") or 0
                end = n.get("end_line") or start
                if match:
                    end = match["end"]
                overlap |= any(start <= line <= end for line in lines)
        if old and new and all(ast_pair) and ast_pair[0]["ast"] == ast_pair[1]["ast"]:
            continue  # moved lines / formatting alone are not changed Python symbols
        status = "added" if old is None else "deleted" if new is None else "modified"
        if status == "modified" and not overlap:
            continue
        change = {"id": key, "name": node.get("name"), "file": node["file"], "kind": node["kind"],
                  "status": status, "line": node.get("line_number"), "old_line": (old or {}).get("line_number")}
        changes.append(change)
        if old and new and all(ast_pair) and ast_pair[0]["signature"] != ast_pair[1]["signature"]:
            signatures.append(change)
        oc, nc = (old or {}).get("cyclomatic_complexity"), (new or {}).get("cyclomatic_complexity")
        if isinstance(oc, (int, float)) and isinstance(nc, (int, float)) and oc != nc:
            complexities.append({**change, "before": oc, "after": nc, "delta": nc - oc})

    # Keep both snapshots' call edges: removed calls remain relevant to a deletion.
    merged = {}
    for edge in bg["edges"] + hg["edges"]:
        merged[(edge["source"], edge["target"], edge["type"])] = edge
    edges = list(merged.values())
    nodes = {**bn, **hn}
    seeds = {c["id"] for c in changes}
    production_seeds = {c["id"] for c in changes if not _test_file(c["file"])}
    impact = reverse_impact(edges, production_seeds, depth)
    distances = impact["distances"]
    callers = sorted(k for k, d in distances.items() if d > 0 and k not in seeds)
    primary = [k for k in callers if distances[k] == 1]
    secondary = [k for k in callers if distances[k] > 1]
    impacted_tests = [k for k in callers if _test_file(nodes[k]["file"])]
    def edge_set(graph):
        return {(e["source"], e["target"], e["type"]) for e in graph["edges"]}
    be, he = edge_set(bg), edge_set(hg)
    added_edges, removed_edges = he - be, be - he
    # Only report lost-caller candidates when a changed extant symbol lost
    # incoming calls between snapshots. No source-level reachability claim.
    def callers_of(graph, target):
        return {e["source"] for e in graph["edges"] if e["target"] == target and e["type"] in CALL_TYPES}
    lost = [c for c in changes if c["status"] == "modified" and not _test_file(c["file"])
            and callers_of(bg, c["id"]) and not callers_of(hg, c["id"])]
    production = [c for c in changes if not _test_file(c["file"])]
    test_changes = [c for c in changes if _test_file(c["file"])]
    missing_from_index = [f["path"] for f in files if f["path"].endswith(".py")
                          and not any(n["file"] == f["path"] for n in nodes.values())]
    check = []
    def add(name, status, evidence):
        check.append({"id": len(check) + 1, "analysis": name, "status": status, "evidence": evidence})
    total_added = sum(len(f["added_lines"]) for f in files)
    total_removed = sum(len(f["removed_lines"]) for f in files)
    add("Immutable revision provenance", "measured", f"BASE {base}; HEAD {head}; merge base verified")
    add("Bundle provenance", "measured", "Both Repository.commit_hash values match the requested revisions")
    add("Changed files", "measured", f"{len(files)} files")
    add("Line churn", "measured", f"+{total_added} / -{total_removed}; text diff, not complexity")
    add("File additions, deletions and renames", "measured", dict(Counter(f["status"][0] for f in files)))
    add("Language/file-type scope", "measured", dict(Counter(Path(f["path"]).suffix or '(no extension)' for f in files)))
    add("Base graph size", "measured", f"{len(bn)} nodes; {len(bg['edges'])} edges")
    add("Head graph size", "measured", f"{len(hn)} nodes; {len(hg['edges'])} edges")
    add("Changed production symbols", "measured", f"{len(production)}; nested containers may overlap methods")
    add("Added symbols", "measured", [c["name"] for c in changes if c["status"] == "added"])
    add("Removed symbols", "measured", [c["name"] for c in changes if c["status"] == "deleted"])
    add("Modified symbols", "measured", [c["name"] for c in changes if c["status"] == "modified"])
    add("Python signature changes", "measured" if not parse_errors else "incomplete", signatures)
    add("Cyclomatic complexity delta", "measured", complexities)
    add("High complexity among changed symbols", "measured", [c["name"] for c in changes
        if (hn.get(c["id"], {}).get("cyclomatic_complexity") or 0) >= 10])
    add("Direct upstream callers", "measured", f"{len(primary)} distinct unchanged callers in BASE/HEAD union; edited symbols are in the direct-change zone")
    add("Transitive upstream callers", "bounded", f"{len(secondary)} distinct callers at depths 2..{depth}")
    add("Impact traversal completeness", "incomplete" if impact["truncated"] else "measured",
        f"depth={depth}; max nodes={impact['limit']}; truncated={impact['truncated']}")
    add("Affected production files", "measured", sorted({nodes[k]["file"] for k in callers if not _test_file(nodes[k]["file"])}))
    add("Affected indexed tests", "static", sorted({nodes[k]["file"] for k in impacted_tests}))
    add("Changed tests", "measured", f"{len(test_changes)} test/container symbols in {sum(_test_file(f['path']) for f in files)} files")
    add("Added graph relationships", "measured", dict(Counter(e[2] for e in added_edges)))
    add("Removed graph relationships", "measured", dict(Counter(e[2] for e in removed_edges)))
    add("Changed import relationships", "measured", f"+{sum(e[2] == 'IMPORTS' for e in added_edges)} / -{sum(e[2] == 'IMPORTS' for e in removed_edges)}")
    add("Changed inheritance relationships", "measured", [list(e) for e in added_edges | removed_edges if e[2] in {"INHERITS", "IMPLEMENTS"}])
    add("Lost-caller candidates", "candidate", lost)
    add("Heuristic call provenance", "measured", dict(Counter(e["type"] for e in edges if e["type"] in CALL_TYPES)))
    add("Graph endpoint integrity", "measured", f"base dangling={bg['dangling_edges']}; head dangling={hg['dangling_edges']}")
    add("Symbol pairing ambiguity", "incomplete" if bg["ambiguous_groups"] or hg["ambiguous_groups"] else "measured",
        f"base groups={len(bg['ambiguous_groups'])}; head groups={len(hg['ambiguous_groups'])}")
    add("Changed Python file index coverage", "incomplete" if missing_from_index or parse_errors else "measured",
        {"missing": missing_from_index, "parse_errors": parse_errors})
    for name, pattern in [("Configuration changes", r"config|\.env|\.ya?ml$|\.toml$|(^|/)vercel\.json$|(^|/)(?:ts|js)config(?:\.[^/]*)?\.json$"),
                          ("Documentation changes", r"(^docs/|\.md$)"),
                          ("Dependency manifests", r"(^|/)(pyproject\.toml|package(-lock)?\.json|requirements[^/]*\.txt|uv\.lock)$"),
                          ("CI/workflow changes", r"^\.github/workflows/"),
                          ("Persistence/schema surface", r"database|schema|migration")]:
        add(name, "file-scope", [f["path"] for f in files if re.search(pattern, f["path"])])
    added_text = "\n".join(line[1:] for f in files for line in f["patch"].splitlines()
                           if line.startswith("+") and not line.startswith("+++"))
    for name, pattern in [("Process execution indicators", r"\b(subprocess|os\.system|eval|exec)\b"),
                          ("Network indicators", r"\b(requests\.|httpx\.|urlopen|fetch\()"),
                          ("Credential/auth indicators", r"\b(token|secret|password|authorization|api_key)\b")]:
        add(name, "manual-review" if re.search(pattern, added_text, re.I) else "no-added-indicator",
            "Added-text pattern only; neither a vulnerability scan nor a safety verdict")
    add("Runtime test results", "not-run-by-analyzer", "Attach pytest/CI evidence separately; static call links are not coverage")
    add("Architectural rule violations", "not-configured", "Requires explicit repository-specific boundary rules")

    view_nodes = []
    visible = seeds | set(callers)
    by_id = {c["id"]: c for c in changes}
    for key in sorted(visible):
        n, c = nodes[key], by_id.get(key)
        view_nodes.append({"id": key, "name": n.get("name", "?"), "type": n["kind"], "file": n["file"],
                           "prZone": "direct" if c else "primary" if distances.get(key) == 1 else "secondary",
                           "status": c["status"] if c else "unchanged", "line_number": n.get("line_number"),
                           "signatureChanged": key in {s['id'] for s in signatures},
                           "complexityDelta": next((x['delta'] for x in complexities if x['id'] == key), 0),
                           "isOrphan": key in {s['id'] for s in lost}, "val": 5 if c else 3})
    view_edges = [{"id": str(i), **e,
                   "snapshot": "both" if (e['source'], e['target'], e['type']) in be & he
                   else "head" if (e['source'], e['target'], e['type']) in he else "base"}
                  for i, e in enumerate(edges)
                  if e["source"] in visible and e["target"] in visible and e["type"] in CALL_TYPES]
    return {"schema_version": 1, "base": base, "head": head, "checks": check, "changes": changes,
            "review_scope": {
                "symbol_changes_detected": any(c["name"] != "<module>" for c in changes),
                "assessment": "Review the changed symbols and file-level behavior; static evidence does not grant merge approval."
                if any(c["name"] != "<module>" for c in changes) else "No changed callable/class symbols were detected. Review the file diff directly; an empty symbol graph cannot establish low behavioral risk.",
            },
            "complexity_changes": complexities, "signature_changes": signatures,
            "file_changes": [{k: v for k, v in f.items() if k not in {"before", "after"}} for f in files],
            "impact": {"primary": primary, "secondary": secondary, "test_symbols": impacted_tests,
                       "truncated": impact["truncated"], "depth": depth},
            "graph": {"nodes": view_nodes, "links": view_edges, "files": [f["path"] for f in files], "fileContents": {},
                      "metadata": {"prTitle": "PR graph analysis", "prNumber": 0, "author": "", "sourceBranch": head,
                                   "targetBranch": base, "repo": "", "commit": head, "timestamp": "",
                                   "directChanges": len(changes), "impactedCount": len(callers),
                                   "violationsCount": 0, "orphansCount": len(lost)}},
            "bundle_sha256": {"base": base_bundle.get("sha256"), "head": head_bundle.get("sha256")},
            "limitations": ["Static graph, not runtime reachability or test coverage.",
                            "Impact uses both snapshots, so removed paths remain visible.",
                            "Relationship deltas compare distinct endpoint/type topology; callsite/property-only changes are not counted.",
                            "Caller traversal is depth bounded and may be incomplete.",
                            "Python signatures supplement CGC; other languages require adapters.",
                            "No configured architecture rules; no automatic security or merge approval."]}


def markdown_report(report: dict) -> str:
    def cell(value):
        text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        return text.replace("|", "\\|").replace("\n", " ")
    lines = ["# CodeGraphContext PR analysis", "", f"Base: `{report['base']}`", f"Head: `{report['head']}`", ""]
    if report.get("pr_url"):
        lines += [f"Pull request: {report['pr_url']}", ""]
    if report.get("review_scope"):
        lines += ["## Review scope", "", report["review_scope"]["assessment"], ""]
    evidence = report.get("external_evidence", {})
    if evidence:
        lines += ["## Executed checks and review findings", "", "These are supplied runtime/manual evidence, separate from static graph calculations.", ""]
        for name, value in evidence.items():
            lines += [f"### {name}", "", "```json", json.dumps(value, indent=2, ensure_ascii=False), "```", ""]
    if report.get("legacy_insights"):
        legacy = report["legacy_insights"]
        lines += ["## Existing insight engine", "", f"Original heuristic risk: **{legacy['riskLevel']} ({legacy['riskScore']}/100)**.", "",
                  report["legacy_insights_note"], ""]
    lines += ["## Analysis inventory", "", "| # | Analysis | Evidence type | Result |", "|---|---|---|---|"]
    for c in report["checks"]:
        lines.append(f"| {c['id']} | {c['analysis']} | {c['status']} | {cell(c['evidence'])} |")
    lines += ["", "## Changed symbols", "", "| Symbol | File | Line | Change |", "|---|---|---|---|"]
    for c in report["changes"]:
        lines.append(f"| {cell(c['name'])} | {cell(c['file'])} | {c['line']} | {c['status']} |")
    lines += ["", "## Limits", ""] + [f"- {x}" for x in report["limitations"]]
    return "\n".join(lines) + "\n"
