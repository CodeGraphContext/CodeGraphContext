"""C++ source files are indexed whatever suffix a project gives them."""

from unittest.mock import MagicMock

import pytest

from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.indexing.pre_scan import pre_scan_for_imports
from codegraphcontext.tools.indexing.resolution.calls import build_function_call_groups
from codegraphcontext.tools.scip_indexer import EXTENSION_TO_SCIP
from codegraphcontext.tools.tree_sitter_parser import TreeSitterParser


@pytest.mark.parametrize("suffix", [".cpp", ".cc", ".cxx"])
def test_a_call_between_two_source_files(tmp_path, suffix):
    files = {f"engine{suffix}": "void start() {}\n", f"main{suffix}": "void start();\nint main() { start(); }\n"}
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    paths = sorted(tmp_path.iterdir())
    parser = TreeSitterParser("cpp")
    imports_map = pre_scan_for_imports(paths, {suffix}, lambda _suffix: parser)
    assert [path.rsplit("/", 1)[-1] for path in imports_map["start"]] == [f"engine{suffix}"]
    edges = build_function_call_groups([parser.parse(path, False, index_source=False) for path in paths], imports_map, None)[0]
    assert [(edge["caller_name"], edge["called_file_path"].rsplit("/", 1)[-1]) for edge in edges] == [("main", f"engine{suffix}")]


def test_both_pipelines_know_the_suffixes():
    builder = GraphBuilder(MagicMock(), MagicMock(), None)
    for suffix in (".cpp", ".cc", ".cxx"):
        assert builder.parsers[suffix] == "cpp"
        assert EXTENSION_TO_SCIP[suffix][0] == "cpp"
