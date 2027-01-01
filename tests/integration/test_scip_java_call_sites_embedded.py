"""A Java repository indexed with SCIP, down to the edges in a real embedded database.

Each call is stored once and reaches the definition the index names. Tree-sitter, which sees
the same calls and guesses by name, only adds what the index does not know.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("kuzu")

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.tools import scip_pb2
from codegraphcontext.tools.graph_builder import TreeSitterParser
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
from codegraphcontext.tools.indexing.scip_pipeline import run_scip_index_async
from codegraphcontext.tools.scip_indexer import ScipIndexParser

Info = scip_pb2.SymbolInformation
P = "scip-java maven . . p/"
JDK = "scip-java maven jdk 21 java/"

SOURCE = """\
package p;
class Text {
  static String strip(String s) { return s; }
}
class Group {
  java.util.List<Item> items() { return null; }
}
class Item {
  Item() { }
  Item(Item other) { }
  Item(String name) { }
  Item(Item other, int n) { this("no. " + other.key()); }
  Item copy() { return new Item(this); }
  String key() { return ""; }
  void type(Class<?> t) { }
  void type(Object t) { type((Class<?>) t); }
}
class Special extends Item {
  @Override
  public String key() { return null; }
}
class Store {
  java.util.List<Item> items() { return null; }
  Item find(int k) { return null; }
  void handle(Item i) { }
  void add(Group group) { final java.util.List<Item> all = group.items(); }
  void token(String s) { final String t = Text.strip(s); }
  void each(int k) { handle(this.find(k)); }
  void clear(java.util.List<Item> other) { other.items(); }
  void left(Item i) { i.key(); }
}
"""

# symbol, kind, text of the line up to and including the name
DEFINITIONS = [
    ("Text#", Info.Class, "class Text"),
    ("Text#strip().", Info.StaticMethod, "  static String strip"),
    ("Group#", Info.Class, "class Group"),
    ("Group#items().", Info.Method, None),
    ("Item#", Info.Class, "class Item"),
    ("Item#`<init>`().", Info.Constructor, "  Item() { }"),
    ("Item#`<init>`(+1).", Info.Constructor, "  Item(Item other) {"),
    ("Item#`<init>`(+2).", Info.Constructor, "  Item(String name)"),
    ("Item#`<init>`(+3).", Info.Constructor, "  Item(Item other, int n)"),
    ("Item#copy().", Info.Method, "  Item copy"),
    ("Item#key().", Info.Method, "  String key"),
    ("Item#type().", Info.Method, "  void type(Class"),
    ("Item#type(+1).", Info.Method, "  void type(Object"),
    ("Special#", Info.Class, "class Special"),
    ("Special#key().", Info.Method, "  public String key"),
    ("Store#", Info.Class, "class Store"),
    ("Store#items().", Info.Method, None),
    ("Store#find().", Info.Method, "  Item find"),
    ("Store#handle().", Info.Method, "  void handle"),
    ("Store#add().", Info.Method, "  void add"),
    ("Store#token().", Info.Method, "  void token"),
    ("Store#each().", Info.Method, "  void each"),
    ("Store#clear().", Info.Method, "  void clear"),
    ("Store#left().", Info.Method, "  void left"),
]
LINES = SOURCE.split("\n")


def _line(text: str) -> int:
    found = [i for i, line in enumerate(LINES) if text in line]
    assert len(found) == 1, text
    return found[0]


def _index() -> scip_pb2.Index:
    index = scip_pb2.Index()
    doc = index.documents.add(relative_path="Store.java")

    def occurrence(symbol: str, line: int, before: str, name: str, enclosing=None) -> None:
        column = LINES[line].index(before) + len(before)
        assert LINES[line].startswith(name, column)
        occ = doc.occurrences.add(symbol=symbol, range=[line, column, column + len(name)])
        if enclosing is not None:
            occ.symbol_roles = 1
            occ.enclosing_range.extend(enclosing)

    items = [i for i, line in enumerate(LINES) if "> items()" in line]
    for symbol, kind, text in DEFINITIONS:
        owner, _, rest = symbol.partition("#")
        name = "items" if text is None else owner if not rest or "<init>" in rest else rest.split("(")[0]
        line = _line(text) if text else items.pop(0)
        end = [i for i, x in enumerate(LINES) if x == "}" and i > line][0] if not rest else line
        before = LINES[line][:LINES[line].index(name, 3 if rest else 0) if "<init>" not in symbol else 2]
        occurrence(P + symbol, line, before, name, [line, 0, end, len(LINES[end])])
        doc.symbols.add(symbol=P + symbol, kind=kind, display_name=name)

    # The locals have an enclosing range too: the declaration, with the call inside.
    for number, (text, before, name) in enumerate([
        ("void add(", "final java.util.List<Item> ", "all"), ("void token(", "final String ", "t"),
    ]):
        line = _line(text)
        start = LINES[line].index("final")
        occurrence(f"local {number}", line, before, name, [line, start, LINES[line].index(";") + 1])
        doc.symbols.add(symbol=f"local {number}", kind=Info.Variable, display_name=name)

    for symbol, text, before, name in [
        (P + "Group#items().", "void add(", "group.", "items"),
        (P + "Text#strip().", "void token(", "Text.", "strip"),
        (P + "Item#type().", "void type(Object", "{ ", "type"),
        (P + "Item#key().", "int n)", "other.", "key"),
        (P + "Item#`<init>`(+2).", "int n)", "{ ", "this"),
        (P + "Store#handle().", "void each(", "{ ", "handle"),
        (P + "Store#find().", "void each(", "this.", "find"),
        (P + "Item#`<init>`(+1).", "Item copy(", "new ", "Item"),
        (JDK + "util/List#items().", "void clear(", "other.", "items"),
        # Nothing for `i.key()` in left(): the index does not know that call.
    ]:
        occurrence(symbol, _line(text), before, name)
    return index


class _Indexer:
    def run(self, _path, _lang, output_dir):
        target = Path(output_dir) / "index.scip"
        target.write_bytes(_index().SerializeToString())
        return target


@pytest.fixture(scope="module")
def graph(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("scip")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Store.java").write_text(SOURCE, encoding="utf-8")
    parser = TreeSitterParser("java")
    KuzuDBManager._instance = KuzuDBManager._db = KuzuDBManager._pool = KuzuDBManager._conn = None
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DEFAULT_DATABASE", "kuzudb")
        patch.setenv("CGC_RUNTIME_DB_TYPE", "kuzudb")
        manager = KuzuDBManager(db_path=str(tmp_path / "kuzu-db"))
        summary: dict = {}
        asyncio.run(run_scip_index_async(
            repo, False, None, "java", GraphWriter(manager.get_driver(), manager), MagicMock(), [".java"],
            lambda ext: parser if ext == ".java" else None,
            SimpleNamespace(ScipIndexer=_Indexer, ScipIndexParser=ScipIndexParser), index_summary=summary,
        ))
        with manager.get_driver().session() as session:
            rows = session.run(
                "MATCH (a)-[r:CALLS]->(b) RETURN a.name AS caller, a.line_number AS caller_line, b.name AS callee, "
                "b.line_number AS callee_line, r.source AS source, r.full_call_name AS text, r.args_key AS args"
            ).data()
        yield SimpleNamespace(rows=rows, summary=summary)
        manager.close_driver()


def _edges(graph, caller: str) -> list:
    """(caller, its text up to the body, callee, its text up to the body, source) of the calls *caller* makes."""
    line = _line(caller) + 1
    return sorted(
        (r["callee"], LINES[r["callee_line"] - 1].split("{")[0].strip(), r["source"])
        for r in graph.rows if r["caller_line"] == line
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "caller, expected",
    [
        # The receiver's type decides, not the method of that name in the caller's own class.
        ("void add(", [("items", "java.util.List<Item> items()", "scip")]),
        # The local that holds the result is not the caller.
        ("void token(", [("strip", "static String strip(String s)", "scip")]),
        # The caller is an overload, and calls another one.
        ("void type(Object", [("type", "void type(Class<?> t)", "scip")]),
        # The caller is a constructor. SCIP names the method called; an override may run instead.
        ("int n)", [
            ("<init>", "Item(String name)", "scip"), ("key", "String key()", "scip"), ("key", "public String key()", None)]),
        # Both passes find these calls: one edge each.
        ("void each(", [("find", "Item find(int k)", "scip"), ("handle", "void handle(Item i)", "scip")]),
        # One constructor of four.
        ("Item copy(", [("<init>", "Item(Item other)", "scip")]),
        # The index says the call leaves the repository.
        ("void clear(", []),
    ],
    ids=["receiver", "local", "overload", "constructor", "once", "new", "external"],
)
def test_a_call_reaches_what_the_index_names_and_nothing_else(graph, caller: str, expected: list) -> None:
    assert _edges(graph, caller) == expected


@pytest.mark.integration
def test_the_receiver_decides_which_class_is_reached(graph) -> None:
    assert [r["callee_line"] for r in graph.rows if r["callee"] == "items"] == [6]  # Group's, not Store's


@pytest.mark.integration
def test_a_call_the_index_does_not_know_keeps_its_tree_sitter_edge(graph) -> None:
    assert _edges(graph, "void left(") == [
        ("key", "String key()", None), ("key", "public String key()", None)]


@pytest.mark.integration
def test_scip_edges_carry_the_text_of_the_call(graph) -> None:
    texts = {(r["callee"], r["text"], tuple(json.loads(r["args"]))) for r in graph.rows if r["source"] == "scip"}
    assert ("items", "group.items", ()) in texts
    assert ("find", "this.find", ("k",)) in texts


@pytest.mark.integration
def test_the_summary_counts_the_edges_of_both_passes(graph) -> None:
    assert graph.summary["call_edges"] == len(graph.rows) == 11
