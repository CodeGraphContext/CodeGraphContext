"""A tree-sitter query is compiled once, not for every file."""

import tree_sitter

from codegraphcontext.utils import tree_sitter_manager
from codegraphcontext.utils.tree_sitter_manager import execute_query, get_tree_sitter_manager

QUERY = "(identifier) @name"


def _names(language, source, query=QUERY):
    manager = get_tree_sitter_manager()
    tree = manager.create_parser(language).parse(source)
    return [node.text.decode() for node, _ in execute_query(manager.get_language_safe(language), query, tree.root_node)]


def test_a_query_is_compiled_once_for_a_language(monkeypatch):
    compiled = []

    real = tree_sitter.Query

    def query(language, source):
        compiled.append(source)
        return real(language, source)

    monkeypatch.setattr(tree_sitter, "Query", query)
    tree_sitter_manager._compiled_query.cache_clear()
    assert _names("python", b"a = b") == ["a", "b"]
    assert _names("python", b"c = d") == ["c", "d"]
    assert compiled == [QUERY]
    # the same text is another query in another grammar
    assert _names("go", b"package e\nvar f = 1") == ["f"]
    assert _names("python", b"g") == ["g"]
    assert compiled == [QUERY, QUERY]


def test_a_query_that_does_not_compile_fails_every_time():
    for _ in range(2):
        try:
            _names("python", b"a", "(no_such_node) @x")
        except Exception as error:
            assert "Failed to create query" in str(error)
        else:
            raise AssertionError("no error")
