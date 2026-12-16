"""PR evidence must survive moved lines, renames, deletions and incomplete graphs."""
import ast
import json
import subprocess
import zipfile

import pytest

from codegraphcontext.tools.pr_analysis import (
    analyze, changed_files, load_bundle, normalize_graph, python_symbols, reverse_impact,
)


def commit(repo, content, path="example.py"):
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--allow-empty", "-m", "fixture"], check=True, capture_output=True)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    return tmp_path


def bundle(source, revision, path="example.py"):
    symbols, error = python_symbols(source)
    assert not error
    nodes = [{"_id": "repo", "_labels": ["Repository"], "path": ".", "name": "fixture", "commit_hash": revision}]
    for i, symbol in enumerate(symbols):
        nodes.append({"_id": str(i), "_labels": [symbol["kind"]], "path": "./" + path, "name": symbol["name"],
                      "context": symbol["scope"], "line_number": symbol["line"], "end_line": symbol["end"]})
    return {"nodes": nodes, "edges": []}


def run(repo, before, after):
    base = commit(repo, before)
    head = commit(repo, after)
    return analyze(repo, base, head, bundle(before, base), bundle(after, head))


def test_line_shifts_and_formatting_do_not_create_changed_symbols(repo):
    result = run(repo, "def keep(x):\n    return x\n", "\n\ndef keep( x ):\n    return x\n")
    assert result["changes"] == []
    assert len(result["checks"]) == 40


def test_only_the_edited_function_is_direct(repo):
    result = run(repo, "def first():\n    return 1\n\ndef second():\n    return 2\n",
                 "def first():\n    return 9\n\ndef second():\n    return 2\n")
    assert [(c["name"], c["status"]) for c in result["changes"]] == [("first", "modified")]


def test_signature_defaults_and_annotations_are_compared(repo):
    result = run(repo, "def function(x=1) -> int:\n    return x\n",
                 "def function(x=2) -> str:\n    return str(x)\n")
    assert [c["name"] for c in result["signature_changes"]] == ["function"]


def test_added_and_deleted_symbols_are_reported(repo):
    result = run(repo, "def old():\n    return 1\n", "def new():\n    return 2\n")
    assert {(c["name"], c["status"]) for c in result["changes"]} == {("old", "deleted"), ("new", "added")}


def test_base_edges_preserve_impact_of_deleted_function(repo):
    before = "def gone():\n    return 1\n\ndef caller():\n    return gone()\n"
    after = "def caller():\n    return 2\n"
    base, head = commit(repo, before), commit(repo, after)
    b, h = bundle(before, base), bundle(after, head)
    b["edges"] = [{"from": "1", "to": "0", "type": "CALLS"}]
    result = analyze(repo, base, head, b, h)
    assert any(n["name"] == "gone" and n["status"] == "deleted" for n in result["graph"]["nodes"])
    assert len(result["graph"]["links"]) == 1


def test_same_named_methods_use_scope_not_just_name():
    nodes = [{"_id": "a", "_labels": ["Function"], "name": "save", "path": "./m.py", "context": "A", "line_number": 2},
             {"_id": "b", "_labels": ["Function"], "name": "save", "path": "./m.py", "context": "B", "line_number": 6}]
    graph = normalize_graph({"nodes": nodes, "edges": []})
    assert len(graph["nodes"]) == 2
    assert graph["ambiguous_groups"] == []


def test_same_scope_duplicates_are_disclosed():
    n = {"_labels": ["Function"], "name": "f", "path": "./m.py"}
    graph = normalize_graph({"nodes": [{**n, "_id": "1", "line_number": 1}, {**n, "_id": "2", "line_number": 4}], "edges": []})
    assert len(graph["nodes"]) == 2
    assert graph["ambiguous_groups"][0]["count"] == 2


def test_rename_does_not_reintroduce_unchanged_symbols(repo):
    source = "def function():\n    return 1\n"
    base = commit(repo, source)
    (repo / "example.py").rename(repo / "renamed.py")
    head = commit(repo, source, "renamed.py")
    result = analyze(repo, base, head, bundle(source, base), bundle(source, head, "renamed.py"))
    assert result["changes"] == []
    assert result["file_changes"][0]["status"].startswith("R")


def test_wrong_snapshot_commit_is_rejected(repo):
    source = "def function():\n    return 1\n"
    base, head = commit(repo, source), commit(repo, source + "\n")
    with pytest.raises(ValueError, match="commit mismatch"):
        analyze(repo, base, head, bundle(source, head), bundle(source, head))


def test_cycle_safe_reverse_impact_discloses_depth_bound():
    edges = [{"source": "b", "target": "a", "type": "CALLS"},
             {"source": "c", "target": "b", "type": "HEURISTIC_CALLS"},
             {"source": "a", "target": "c", "type": "CALLS"}]
    short = reverse_impact(edges, {"a"}, depth=1)
    assert short["distances"] == {"a": 0, "b": 1}
    assert short["truncated"]
    assert not reverse_impact(edges, {"a"}, depth=3)["truncated"]
    assert reverse_impact(edges, {"a"}, depth=3, limit=1)["truncated"]


def test_dangling_edges_are_not_invented():
    graph = normalize_graph({"nodes": [], "edges": [{"from": "1", "to": "2", "type": "CALLS"}]})
    assert graph["edges"] == []
    assert graph["dangling_edges"] == 1


def test_bundle_is_read_without_extracting_paths(tmp_path):
    path = tmp_path / "fixture.cgc"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("nodes.jsonl", json.dumps({"_id": "1"}) + "\n")
        archive.writestr("edges.jsonl", "")
        archive.writestr("../unexpected.txt", "do not extract")
    assert load_bundle(path)["nodes"] == [{"_id": "1"}]
    assert not (tmp_path.parent / "unexpected.txt").exists()


def test_python_syntax_error_is_visible():
    symbols, error = python_symbols("def invalid(:")
    assert symbols == []
    assert error


def test_unicode_paths_and_actual_diff_line_numbers(repo):
    base = commit(repo, "def f():\n    return 'a'\n", "módulo.py")
    head = commit(repo, "def f():\n    return 'b'\n", "módulo.py")
    files = changed_files(repo, base, head)
    assert files[0]["path"] == "módulo.py"
    assert files[0]["added_lines"] == files[0]["removed_lines"] == [2]


def test_python_ast_is_not_executed():
    symbols, error = python_symbols("raise RuntimeError('must never execute')\ndef safe():\n    pass\n")
    assert not error and symbols[0]["name"] == "safe"
    assert isinstance(ast.parse("pass"), ast.Module)


def test_non_merge_base_snapshots_are_rejected(repo):
    first = commit(repo, "x = 1\n")
    later = commit(repo, "x = 2\n")
    with pytest.raises(ValueError, match="merge base"):
        analyze(repo, later, first, bundle("", later), bundle("", first))


def test_parameter_identity_uses_owner_and_survives_export_order_and_line_shifts():
    nodes = [
        {"_id": "a", "_labels": ["Function"], "name": "a", "path": "./m.py", "line_number": 1},
        {"_id": "b", "_labels": ["Function"], "name": "b", "path": "./m.py", "line_number": 4},
        {"_id": "pa", "_labels": ["Parameter"], "name": "self", "path": "./m.py", "function_line_number": 1},
        {"_id": "pb", "_labels": ["Parameter"], "name": "self", "path": "./m.py", "function_line_number": 4},
    ]
    edges = [{"from": "a", "to": "pa", "type": "HAS_PARAMETER"},
             {"from": "b", "to": "pb", "type": "HAS_PARAMETER"}]
    first = normalize_graph({"nodes": nodes, "edges": edges})
    moved = [dict(n, line_number=(n.get("line_number") or 0) + 10,
                  function_line_number=(n.get("function_line_number") or 0) + 10) for n in reversed(nodes)]
    second = normalize_graph({"nodes": moved, "edges": list(reversed(edges))})
    assert first["nodes"].keys() == second["nodes"].keys()
    assert {(e["source"], e["target"]) for e in first["edges"]} == {
        (e["source"], e["target"]) for e in second["edges"]}


def test_backend_dictionary_ids_ignore_property_order():
    nodes = [{"_id": {"table": 1, "offset": 1}, "_labels": ["Function"], "name": "a", "path": "./m.py"},
             {"_id": {"table": 1, "offset": 2}, "_labels": ["Function"], "name": "b", "path": "./m.py"}]
    edges = [{"from": {"offset": 1, "table": 1}, "to": {"offset": 2, "table": 1}, "type": "CALLS"}]
    graph = normalize_graph({"nodes": nodes, "edges": edges})
    assert graph["dangling_edges"] == 0
    assert len(graph["edges"]) == 1


def test_class_nested_in_function_uses_source_scope_despite_flat_graph_context(repo):
    before = "def outer():\n    class Inner:\n        def load(self):\n            return 1\n    return Inner\n"
    after = before.replace("return 1", "return 2")
    base, head = commit(repo, before), commit(repo, after)
    b, h = bundle(before, base), bundle(after, head)
    for snapshot in [b, h]:
        for node in snapshot["nodes"]:
            if node.get("name") == "Inner":
                node["context"] = ""
            elif node.get("name") == "load":
                node["context"] = "Inner"
    result = analyze(repo, base, head, b, h)
    identities = [json.loads(c["id"].rsplit("#", 1)[0]) for c in result["changes"]]
    assert ["example.py", "Class", "outer", "Inner"] in identities
    assert ["example.py", "Function", "outer.Inner", "load"] in identities


def test_config_only_pr_is_file_review_not_a_safe_merge_decision(repo):
    base = commit(repo, '{"git": {}}\n', "website/vercel.json")
    head = commit(repo, '{"git": {"deploymentEnabled": {"**": false, "main": true}}}\n', "website/vercel.json")
    result = analyze(repo, base, head, bundle("", base), bundle("", head))
    config = next(c for c in result["checks"] if c["analysis"] == "Configuration changes")
    assert config["evidence"] == ["website/vercel.json"]
    assert not result["review_scope"]["symbol_changes_detected"]
    assert "empty symbol graph cannot establish low behavioral risk" in result["review_scope"]["assessment"]
