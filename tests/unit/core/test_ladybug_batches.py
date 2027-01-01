"""Which rows of a batch are written again: those that the database does not show to be there or to have no node."""

from types import SimpleNamespace

import pytest

from codegraphcontext.core.ladybug_batches import changes_nodes, is_checked, rows_to_repeat

CONTAINS = """UNWIND $batch AS row
    MATCH (c:Class {name: row.class_name, path: $file_path}), (f:Function {name: row.name, path: $file_path})
    WHERE row.line < 0 OR c.line_number = row.line
    MERGE (c)-[:`CONTAINS`]->(f)"""
CALLS = """UNWIND $batch AS row MATCH (a:Function {name: row.a, path: row.path}), (b:Function {name: row.b, path: row.path})
    MERGE (a)-[r:CALLS {line_number: row.line}]->(b) SET r.tier = row.tier SET r.how = COALESCE(row.how, 'x, y'), r.n = row.n"""


class Database:
    def __init__(self, nodes, written):
        self.nodes, self.written, self.queries = nodes, written, []

    def __call__(self, query, parameters):
        self.queries.append((query, parameters))
        if "RETURN row.row_number" in query:
            rows = [row for row in parameters["batch"] if row["row_number"] in self.written]
            links = [[row["row_number"], *pair] for row in rows for pair in self.written[row["row_number"]]]
            return SimpleNamespace(get_all=lambda: links)
        label = query.split("(n:`")[1].split("`")[0]
        return SimpleNamespace(get_all=lambda: self.nodes.get(label, []))


def _contains(*names):
    return {"file_path": "/a", "batch": [{"class_name": "C", "name": name, "line": 1, "path": "/a"} for name in names]}


def _names(rows):
    return [row["name"] for row in rows]


def test_only_what_is_missing_is_repeated():
    database = Database({"Class": [["C", "/a", 1]], "Function": [["f", "/a"], ["g", "/a"]]}, {0: [(1, 2)]})
    assert _names(rows_to_repeat(database, CONTAINS, _contains("f", "g"), "batch")) == ["g"]


def test_a_row_whose_node_does_not_exist_is_left_out():
    database = Database({"Function": [["f", "/a"]]}, {})
    assert rows_to_repeat(database, CONTAINS, _contains("f", "g"), "batch") == []
    assert not any("row_number" in query for query, _ in database.queries)


def test_a_row_that_means_two_nodes_needs_both_links():
    nodes = {"Class": [["C", "/a", 1], ["C", "/a", 1]], "Function": [["f", "/a"]]}
    for one_is_linked in ([(1, 2)], [(1, 2), (1, 2)]):
        assert _names(rows_to_repeat(Database(nodes, {0: one_is_linked}), CONTAINS, _contains("f"), "batch")) == ["f"]
    assert rows_to_repeat(Database(nodes, {0: [(1, 2), (3, 2)]}), CONTAINS, _contains("f"), "batch") == []


def test_the_line_tells_nodes_of_one_name_apart():
    nodes = {"Class": [["C", "/a", 1], ["C", "/a", 9]], "Function": [["f", "/a"]]}
    known, unknown = _contains("f"), _contains("f")
    unknown["batch"][0]["line"] = -1
    assert rows_to_repeat(Database(nodes, {0: [(1, 2)]}), CONTAINS, known, "batch") == []
    assert rows_to_repeat(Database(nodes, {}), CONTAINS, known, "batch") == known["batch"]
    assert rows_to_repeat(Database(nodes, {0: [(1, 2)]}), CONTAINS, unknown, "batch") == unknown["batch"]
    assert rows_to_repeat(Database(nodes, {0: [(1, 2), (3, 2)]}), CONTAINS, unknown, "batch") == []


def test_a_condition_beside_another_one_still_tells_nodes_apart():
    query = CONTAINS.replace("row.line < 0 OR c.line_number = row.line", "f.x = 0 AND (row.line < 0 OR c.line_number = row.line)")
    nodes = {"Class": [["C", "/a", 1], ["C", "/a", 9]], "Function": [["f", "/a"]]}
    assert rows_to_repeat(Database(nodes, {0: [(1, 2)]}), query, _contains("f"), "batch") == []


@pytest.mark.parametrize("condition", [
    "row.line < 0 OR c.line_number = row.line OR c.name = 'x'", "NOT (row.line < 0 OR c.line_number = row.line)",
    "row.line < 0 OR c.line_number = row.other", "f.seen OR (row.line < 0 OR c.line_number = row.line)",
    "f.seen OR f.name = 'f' AND row.line < 0 OR c.line_number = row.line",
])
def test_another_condition_does_not_tell_nodes_apart(condition):
    nodes = {"Class": [["C", "/a"], ["C", "/a"]], "Function": [["f", "/a"]]}
    query = CONTAINS.replace("row.line < 0 OR c.line_number = row.line", condition)
    assert _names(rows_to_repeat(Database(nodes, {0: [(1, 2)]}), query, _contains("f"), "batch")) == ["f"]


def test_the_properties_of_the_link_are_compared_too():
    row = {"a": "f", "b": "g", "path": "/a", "line": 3, "tier": 1, "how": None, "n": 0}
    database = Database({"Function": [["f", "/a"], ["g", "/a"]]}, {0: [(1, 2)]})
    assert rows_to_repeat(database, CALLS, {"batch": [row]}, "batch") == []
    query = database.queries[-1][0]
    for left, right in (("r.tier", "row.tier"), ("r.how", "COALESCE(row.how, 'x, y')"), ("r.n", "row.n")):
        assert f"({left} = {right} OR ({left} IS NULL AND {right} IS NULL))" in query


def test_two_rows_for_one_link_are_both_repeated_in_their_order():
    first = {"a": "f", "b": "g", "path": "/a", "line": 3, "tier": 1, "how": None, "n": 0}
    rows = [first, {**first, "tier": 2}, {**first, "line": 4}]
    database = Database({"Function": [["f", "/a"], ["g", "/a"]]}, {n: [(1, 2)] for n in range(3)})
    assert rows_to_repeat(database, CALLS, {"batch": rows}, "batch") == rows[:2]
    condition = CALLS.replace("MERGE", "WHERE row.how <> 'z' MERGE")  # which says nothing about the link they are for
    rows = [first, {**first, "how": "x"}, {**first, "line": 4}]
    assert rows_to_repeat(database, condition, {"batch": rows}, "batch") == rows[:2]


@pytest.mark.parametrize("stored, wanted, unknown", [(2, 2.0, False), (2, "2", True), (True, "true", True), (1, True, True)])
def test_values_the_database_may_convert_are_not_compared(stored, wanted, unknown):
    query = "UNWIND $batch AS row MATCH (a:A {v: row.v}), (b:B {v: row.v}) MERGE (a)-[:L]->(b)"
    database = Database({"A": [[stored]], "B": [[stored]]}, {0: [(1, 2)]})
    rows = [{"v": wanted}]
    assert rows_to_repeat(database, query, {"batch": rows}, "batch") == (rows if unknown else [])


@pytest.mark.parametrize("query", [
    "UNWIND $batch AS row MATCH (a:File {path: row.path}) MERGE (a)<-[:CONTAINS]-(b)",
    "UNWIND $batch AS row MATCH (a:File {path: row.path}), (b:File) MERGE (a)-[:IMPORTS]->(b)",
    CONTAINS.replace("name: row.name", "name: lower(row.name)"),
    CONTAINS + " SET c.seen = true",
    CONTAINS.replace("MATCH ", "MATCH (d:Directory {path: row.path}), "),
    CONTAINS.replace("MATCH ", "MATCH (d), "),
    CONTAINS.replace("WHERE", "MATCH (c)-[:HAS]->(x:Tag) WHERE"),
    CONTAINS + " WITH c MATCH (c) DELETE c",
])
def test_a_query_of_another_form_is_repeated_as_a_whole(query):
    parameters = _contains("f", "g")
    assert rows_to_repeat(Database({}, {0: [(1, 2)], 1: [(1, 3)]}), query, parameters, "batch") == parameters["batch"]


def test_everything_is_repeated_if_the_check_fails_or_a_value_is_missing():
    def fail(query, parameters):
        raise RuntimeError("binder exception")

    parameters = _contains("f", "g")
    assert rows_to_repeat(fail, CONTAINS, parameters, "batch") == parameters["batch"]
    parameters["batch"][0]["name"] = None
    database = Database({"Class": [["C", "/a", 1]], "Function": [["g", "/a"]]}, {1: [(1, 2)]})
    assert rows_to_repeat(database, CONTAINS, parameters, "batch") == parameters["batch"]


MODULES = """UNWIND $batch AS row MATCH (f:File {path: row.path}) MERGE (m:Module {name: row.name})
    SET m.lang = COALESCE(m.lang, row.lang)"""


def test_many_batches_read_the_nodes_of_a_repository_once():
    nodes = [["f", f"/repo/{part}/{i}.py"] for part in ("a", "b") for i in range(200)]
    database, known = Database({"Function": nodes}, {}), {}

    def batch(part, start):
        rows = [{"a": "f", "b": "f", "path": f"/repo/{part}/{i}.py", "line": i} for i in range(start, start + 100)]
        rows_to_repeat(database, CALLS, {"batch": rows}, "batch", known)
        return [parameters for query, parameters in database.queries if "row_number" not in query]

    assert batch("a", 0) == [{"prefix": "/repo/a/"}]
    assert len(batch("a", 100)) == 1
    assert batch("b", 0)[1:] == [{"prefix": "/repo/"}]  # of both directories from now on
    assert len(batch("b", 100)) == len(batch("a", 50)) == 2


@pytest.mark.parametrize(
    "query, changes",
    [
        (CALLS, False),
        (CONTAINS, False),
        ("MATCH (f:Function) RETURN f.name", False),
        ("UNWIND $batch AS row MERGE (f:Function {uid: row.uid}) SET f.name = row.name", True),
        ("MATCH (f:File {path: $path}) MERGE (f)-[:CONTAINS]->(g:Function {uid: $uid})", True),
        ("MATCH (f:Function {path: $path}) DETACH DELETE f", True),
        ("MATCH (f:Function) SET f.line_number = 1", True),
        ("MATCH (a:Function)-[r:CALLS]->(b) DELETE r", True),  # more than it needs to be
    ],
)
def test_what_changes_nodes(query, changes):
    assert changes_nodes(query) is changes


def test_a_node_that_links_need_next_is_looked_for_too():
    assert is_checked(MODULES) and is_checked("UNWIND $batch AS row MERGE (p:Parameter {uid: row.uid}) SET p.name = row.name")
    assert not is_checked("UNWIND $batch AS row MERGE (n:Function {uid: row.uid}) SET n.name = row.name")
    modules = ("os", "py"), ("re", "py"), ("fmt", "go"), ("fmt", None)
    rows = [{"name": name, "path": "/a", "lang": lang} for name, lang in modules]
    database = Database({}, {0: [()], 2: [()], 3: [()]})
    assert rows_to_repeat(database, MODULES, {"batch": rows}, "batch") == rows[1:]  # not there, and two for one node
    assert "WHERE (m.lang IS NOT NULL OR row.lang IS NULL) RETURN" in database.queries[0][0]
