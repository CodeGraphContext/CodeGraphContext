"""CALLS edges from a scip-java style index: who the caller is, which references are calls,
and which definitions get a node.
"""

from pathlib import Path

import pytest

from codegraphcontext.tools import scip_pb2
from codegraphcontext.tools.scip_indexer import ScipIndexParser

Info = scip_pb2.SymbolInformation
P = "scip-java maven . . p/"


def _at(source: str, needle: str, name: str) -> list:
    """Range of `name` inside the only occurrence of `needle`."""
    assert source.count(needle) == 1, needle
    offset = source.index(needle) + needle.index(name)
    line = source.count("\n", 0, offset)
    column = offset - (source.rfind("\n", 0, offset) + 1)
    return [line, column, column + len(name)]


def _span(source: str, text: str) -> list:
    start = _at(source, text, text.split("\n")[0])[:2]
    end = source.index(text) + len(text)
    return [*start, source.count("\n", 0, end), end - (source.rfind("\n", 0, end) + 1)]


def _parse(tmp_path: Path, source: str, definitions: list, references: list, name: str = "A.java") -> dict:
    """definitions: (symbol, kind, needle, name, enclosing text or None); references: (symbol, needle, name)."""
    index = scip_pb2.Index()
    doc = index.documents.add(relative_path=name)
    for symbol, kind, needle, token, enclosing in definitions:
        occ = doc.occurrences.add(symbol=symbol, symbol_roles=1, range=_at(source, needle, token))
        if enclosing:
            occ.enclosing_range.extend(_span(source, enclosing))
        doc.symbols.add(symbol=symbol, kind=kind, display_name=token)
    for symbol, needle, token in references:
        doc.occurrences.add(symbol=symbol, range=_at(source, needle, token))
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    (tmp_path / name).write_text(source)
    return ScipIndexParser().parse(tmp_path / "index.scip", tmp_path)["files"][str((tmp_path / name).resolve())]


def _calls(file_data: dict) -> list:
    return [(e["caller_name"], e["caller_line"], e["callee_name"], e["ref_line"]) for e in file_data["function_calls_scip"]]


HELPER = (P + "A#help().", Info.StaticMethod, "int help()", "help", "static int help() { return 1; }")


@pytest.mark.parametrize(
    "symbol, kind",
    [("local 0", Info.Variable), ("local 0", Info.UnspecifiedKind), (P + "A#run().[T]", Info.TypeParameter)],
    ids=["local-variable", "local-without-kind", "type-parameter"],
)
def test_the_caller_is_the_method_not_what_is_declared_in_it(tmp_path: Path, symbol: str, kind: int) -> None:
    source = "class A {\n  static int help() { return 1; }\n  void run() {\n    int x = help();\n  }\n}\n"
    fd = _parse(tmp_path, source, [
        HELPER,
        (P + "A#run().", Info.Method, "void run()", "run", "void run() {\n    int x = help();\n  }"),
        (symbol, kind, "int x", "x", "int x = help()"),
    ], [(P + "A#help().", "= help()", "help")])
    assert _calls(fd) == [("run", 3, "help", 4)]


def test_a_field_initialiser_is_the_caller_outside_methods(tmp_path: Path) -> None:
    source = "class A {\n  static int help() { return 1; }\n  int f = help();\n}\n"
    fd = _parse(tmp_path, source, [
        (P + "A#", Info.Class, "class A", "A", source.rstrip("\n")),
        HELPER,
        (P + "A#f.", Info.Field, "int f", "f", "int f = help();"),
    ], [(P + "A#help().", "= help()", "help")])
    assert _calls(fd) == [("f", 3, "help", 3)]


def test_a_field_assigned_inside_a_method_does_not_hide_the_method(tmp_path: Path) -> None:
    """scip-python reports `self.x = f()` as a definition of the attribute x."""
    source = "class A {\n  static int help() { return 1; }\n  void run() { x = help(); }\n}\n"
    fd = _parse(tmp_path, source, [
        HELPER,
        (P + "A#run().", Info.Method, "void run()", "run", "void run() { x = help(); }"),
        (P + "A#x.", Info.Field, "x = help()", "x", "x = help()"),
    ], [(P + "A#help().", "= help()", "help")])
    assert _calls(fd) == [("run", 3, "help", 3)]


def test_a_static_block_belongs_to_the_class_and_an_enum_to_the_file(tmp_path: Path) -> None:
    source = "class A {\n  static int help() { return 1; }\n  static { help(); }\n}\nenum E {\n  X(A.help());\n}\n"
    fd = _parse(tmp_path, source, [
        (P + "A#", Info.Class, "class A", "A", source[:source.index("enum")].rstrip("\n")),
        HELPER,
        (P + "E#", Info.Enum, "enum E", "E", "enum E {\n  X(A.help());\n}"),
        (P + "E#X.", Info.UnspecifiedKind, "X(", "X", "X(A.help())"),
    ], [(P + "A#help().", "{ help()", "help"), (P + "A#help().", "A.help()", "help")])
    assert _calls(fd) == [("A", 1, "help", 3)]
    assert [(e["callee_name"], e["ref_line"]) for e in fd["module_level_calls_scip"]] == [("help", 6)]


def test_methods_sharing_a_line_keep_their_own_calls(tmp_path: Path) -> None:
    source = "class A { void a() { b(); } void b() { } void c() { a(); } }\n"
    fd = _parse(tmp_path, source, [
        (P + "A#a().", Info.Method, "void a()", "a", "void a() { b(); }"),
        (P + "A#b().", Info.Method, "void b()", "b", "void b() { }"),
        (P + "A#c().", Info.Method, "void c()", "c", "void c() { a(); }"),
    ], [(P + "A#b().", "{ b()", "b"), (P + "A#a().", "{ a()", "a")])
    assert _calls(fd) == [("a", 1, "b", 1), ("c", 1, "a", 1)]


def test_a_method_of_an_anonymous_class_is_a_node_and_a_caller(tmp_path: Path) -> None:
    source = (
        "class A {\n  static int help() { return 1; }\n  Object make() {\n    return new Object() {\n"
        "      public int size() { return help(); }\n    };\n  }\n}\n"
    )
    size = "public int size() { return help(); }"
    fd = _parse(tmp_path, source, [
        HELPER,
        (P + "A#make().", Info.Method, "Object make()", "make", source[source.index("Object make"):source.rindex("\n}")]),
        ("local 0", Info.UnspecifiedKind, "new Object()", "Object", "new Object() {\n      " + size + "\n    }"),
        ("local 1", Info.Method, "int size()", "size", size),
    ], [(P + "A#help().", "return help()", "help")])
    assert [(f["name"], f["line_number"]) for f in fd["functions"]] == [("help", 2), ("make", 3), ("size", 5)]
    assert _calls(fd) == [("size", 5, "help", 5)]


def test_diamond_constructors_and_method_references_are_calls(tmp_path: Path) -> None:
    source = (
        "class A<T> {\n  A() { }\n  static int help() { return 1; }\n"
        "  void run() {\n    new A<>();\n    new A<String>();\n    use(A::help);\n  }\n}\n"
    )
    init = P + "A#`<init>`()."
    fd = _parse(tmp_path, source, [
        (init, Info.Constructor, "  A() { }", "A", "A() { }"),
        HELPER,
        (P + "A#run().", Info.Method, "void run()", "run", source[source.index("void run"):source.rindex("\n}")]),
    ], [(init, "new A<>", "A"), (init, "new A<String>", "A"), (P + "A#help().", "A::help", "help")])
    assert _calls(fd) == [("run", 4, "<init>", 5), ("run", 4, "<init>", 6), ("run", 4, "help", 7)]


@pytest.mark.parametrize(
    "rest, is_callable, lang, expected",
    [
        ("(x)", True, "python", True),
        ("(x)", False, "python", True),  # Foo(x) refers to the class
        (", xs)", True, "python", False),  # map(f, xs)
        ("<number>(x)", True, "typescript", True),
        ("<Map<string, X>>(x)", True, "typescript", True),
        ("::<u8>(x)", True, "rust", True),
        ("::new)", True, "rust", False),
        (" < n && m > (k)", True, "cpp", False),
        ("<int> v;", False, "cpp", False),
        ("<T>(x)", False, "typescript", True),  # new Box<T>(x)
        ("<", True, "cpp", False),
        ("", True, "cpp", False),
        ("<> x;", False, "java", False),  # a type, not a constructor
    ],
)
def test_what_follows_a_name_decides_whether_it_is_called(rest: str, is_callable: bool, lang: str, expected: bool) -> None:
    assert ScipIndexParser._is_call(rest, is_callable, lang) is expected


def test_an_interface_method_is_a_node_that_calls_can_reach(tmp_path: Path) -> None:
    source = "interface A {\n  int size();\n  default int twice() { return size() * 2; }\n}\n"
    fd = _parse(tmp_path, source, [
        (P + "A#", Info.Interface, "interface A", "A", source.rstrip("\n")),
        (P + "A#size().", Info.AbstractMethod, "int size()", "size", "int size();"),
        (P + "A#twice().", Info.Method, "int twice()", "twice", "default int twice() { return size() * 2; }"),
    ], [(P + "A#size().", "return size()", "size")])
    assert [(f["name"], f["line_number"]) for f in fd["functions"]] == [("size", 2), ("twice", 3)]
    assert _calls(fd) == [("twice", 3, "size", 3)]


def test_call_sites_tell_repository_external_and_unknown_calls_apart(tmp_path: Path) -> None:
    source = (
        "class A {\n  static int help() { return 1; }\n  void run(Runnable f) {\n    help();\n    of();\n"
        "    lost();\n    f();\n    new R() { };\n    new Box<String>();\n  }\n}\ninterface R { }\nclass Box<T> { }\n"
    )
    fd = _parse(tmp_path, source, [
        HELPER,
        (P + "A#run().", Info.Method, "void run(", "run", source[source.index("void run"):source.index("\n}\n")]),
        (P + "A#run().(f)", Info.Parameter, "Runnable f", "f", None),
        (P + "R#", Info.Interface, "interface R", "R", None),
        (P + "Box#", Info.Class, "class Box", "Box", None),
    ], [
        (P + "A#help().", "    help()", "help"),
        ("scip-java maven jdk 21 java/util/List#of().", " of()", "of"),
        (P + "Gone#lost().", "lost()", "lost"),
        (P + "A#run().(f)", " f()", "f"),
        (P + "R#", "new R()", "R"),
        (P + "Box#", "new Box<", "Box"),
    ])
    sites = {name: [t if isinstance(t, str) else t["callee_name"] for t in targets]
             for (_, name), targets in fd["call_sites_scip"].items()}
    assert sites == {
        "help": ["help"], "of": ["outside"],
        "lost": ["unknown"],  # of this repository, but in a file the index left out
        "f": ["unknown"],  # whatever the caller passed
        "R": ["outside"],  # an interface has no constructor
        "Box": ["Box"],
    }
    assert _calls(fd) == [("run", 3, "help", 4), ("run", 3, "Box", 9)]
