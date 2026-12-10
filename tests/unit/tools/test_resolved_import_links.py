"""Resolved imports follow import bindings and re-exports, never namesakes."""

from codegraphcontext.tools.indexing.resolution.imports import build_resolved_import_links
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


TREE = {
    "pkg/__init__.py": "from .impl import helper\n",
    "pkg/impl.py": "def helper(): pass\nVALUE = 42\nclass Service: pass\n",
    "pkg/use.py": (
        "import pkg.impl as mod\nfrom . import impl\nfrom .impl import helper as h, VALUE, Service\n"
        "from pkg import helper\nfrom .impl import missing\nfrom external import helper as ext\n"
        "def run():\n    from .impl import helper as local\n    return local()\n"
    ),
    "decoy.py": "def missing(): pass\ndef helper(): pass\n",
    "cycle_a.py": "from cycle_b import nope\n",
    "cycle_b.py": "from cycle_a import nope\n",
}


def parse_tree(root, tree=TREE):
    parser = TreeSitterParser("python")
    out = []
    for name, source in tree.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        fd = parser.parse(path)
        fd["repo_path"] = str(root)
        out.append(fd)
    return out


def test_resolves_modules_symbols_reexports_and_scoped_imports(tmp_path):
    file_links, symbol_links = build_resolved_import_links(parse_tree(tmp_path))
    use = str(tmp_path / "pkg/use.py")
    assert {r["target_path"] for r in file_links if r["source_path"] == use} == {
        str(tmp_path / "pkg/impl.py"), str(tmp_path / "pkg/__init__.py")}
    symbols = [r for r in symbol_links if r["source_path"] == use]
    assert {(r["target_label"], r["target_name"], r["target_path"]) for r in symbols} == {
        ("Function", "helper", str(tmp_path / "pkg/impl.py")),
        ("Variable", "VALUE", str(tmp_path / "pkg/impl.py")),
        ("Class", "Service", str(tmp_path / "pkg/impl.py")),
    }
    assert {r["alias"] for r in symbols if r["target_name"] == "helper"} == {"h", "", "local"}
    assert not any(r["target_path"] == str(tmp_path / "decoy.py") for r in file_links + symbol_links)
    assert not any(r["target_name"] == "nope" for r in symbol_links)


def test_ambiguous_import_roots_do_not_pick_the_first_definition(tmp_path):
    data = parse_tree(tmp_path, {"one/lib.py": "def helper(): pass\n",
                                 "two/lib.py": "def helper(): pass\n",
                                 "use.py": "from lib import helper\n"})
    file_links, symbol_links = build_resolved_import_links(data)
    assert not file_links
    assert not symbol_links


def test_targets_disappear_when_a_definition_or_module_is_removed(tmp_path):
    data = parse_tree(tmp_path)
    _, before = build_resolved_import_links(data)
    assert any(r["target_name"] == "helper" for r in before)
    # No filesystem fallback to an old definition: current parsed files are authoritative.
    data = [fd for fd in data if fd["path"] != str(tmp_path / "pkg/impl.py")]
    file_links, after = build_resolved_import_links(data)
    assert not any(r.get("target_path") == str(tmp_path / "pkg/impl.py") for r in file_links + after)
