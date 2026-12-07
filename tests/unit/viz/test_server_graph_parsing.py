"""Regression tests for viz/server.py's driver-shape parsing.

KùzuDB and LadybugDB share the same embedded-graph wire format (plain dict
records), but LadybugDB spells its internal metadata fields uppercase
(``_ID``/``_LABEL``/``_SRC``/``_DST``) where KùzuDB spells them lowercase
(``_id``/``_label``/``_src``/``_dst``). Confirmed by querying each backend's
real Python package directly — this is not a guess:

    >>> # real ladybug package, MATCH (n)-[r]->(m) RETURN n, r, m
    >>> list(node_row.keys())
    ['_ID', '_LABEL', 'name', 'path']
    >>> list(rel_row.keys())
    ['_SRC', '_DST', '_LABEL', '_ID']

    >>> # real kuzu package, same query
    >>> list(node_row.keys())
    ['_id', '_label', 'name', 'path']
    >>> list(rel_row.keys())
    ['_src', '_dst', '_label', '_id']

`_get_eid`/`parse_node`/`parse_rel`/`parse_element` only checked the
lowercase spelling, so every LadybugDB row was silently dropped and the
live web graph rendered empty (issue #1458).
"""
import asyncio
from pathlib import PureWindowsPath
from unittest.mock import MagicMock

import pytest

from codegraphcontext.viz import server
from codegraphcontext.core.database_relate import RelateDBManager, RelateNode, RelateRelationship


# --- KùzuDB shape: lowercase internal keys -----------------------------------

KUZU_NODE_A = {"_id": "0:1", "_label": "File", "path": "/repo/a.py", "name": "a.py"}
KUZU_NODE_B = {"_id": "0:2", "_label": "Function", "name": "alpha", "path": "/repo/a.py"}
KUZU_REL = {"_src": "0:1", "_dst": "0:2", "_label": "CONTAINS", "_id": "1:0"}

# --- LadybugDB shape: uppercase internal keys, everything else identical -----

LADYBUG_NODE_A = {"_ID": "0:1", "_LABEL": "File", "path": "/repo/a.py", "name": "a.py"}
LADYBUG_NODE_B = {"_ID": "0:2", "_LABEL": "Function", "name": "alpha", "path": "/repo/a.py"}
LADYBUG_REL = {"_SRC": "0:1", "_DST": "0:2", "_LABEL": "CONTAINS", "_ID": "1:0"}


def test_meta_reads_both_casings():
    assert server._meta(KUZU_NODE_A, "label") == "File"
    assert server._meta(LADYBUG_NODE_A, "label") == "File"
    assert server._meta({}, "label") is None


def test_get_eid_handles_both_casings():
    assert server._get_eid(KUZU_NODE_A) == "0:1"
    assert server._get_eid(LADYBUG_NODE_A) == "0:1"


def test_parse_element_classifies_ladybug_node_and_rel():
    """Before the fix, a LadybugDB node/rel dict matched neither branch in
    `parse_element` (both checks were lowercase-only), so nothing was ever
    routed to `parse_node`/`parse_rel`."""
    nodes_dict, edges = {}, []
    server.parse_element(LADYBUG_NODE_A, nodes_dict, edges)
    server.parse_element(LADYBUG_REL, nodes_dict, edges)
    server.parse_element(LADYBUG_NODE_B, nodes_dict, edges)

    assert "0:1" in nodes_dict and "0:2" in nodes_dict
    assert nodes_dict["0:1"]["type"] == "File"
    assert len(edges) == 1
    assert edges[0] == {"id": "1:0", "source": "0:1", "target": "0:2", "type": "CONTAINS"}


def test_parse_element_classifies_kuzu_node_and_rel():
    nodes_dict, edges = {}, []
    server.parse_element(KUZU_NODE_A, nodes_dict, edges)
    server.parse_element(KUZU_REL, nodes_dict, edges)
    server.parse_element(KUZU_NODE_B, nodes_dict, edges)

    assert "0:1" in nodes_dict and "0:2" in nodes_dict
    assert len(edges) == 1
    assert edges[0] == {"id": "1:0", "source": "0:1", "target": "0:2", "type": "CONTAINS"}


def test_parse_node_extracts_ladybug_properties():
    nodes_dict = {}
    server.parse_node(LADYBUG_NODE_A, nodes_dict)
    node = nodes_dict["0:1"]
    assert node["type"] == "File"
    assert node["name"] == "a.py"
    assert node["file"] == "/repo/a.py"


def test_parse_rel_resolves_ladybug_src_dst():
    edges = []
    server.parse_rel(LADYBUG_REL, edges)
    assert edges == [{"id": "1:0", "source": "0:1", "target": "0:2", "type": "CONTAINS"}]


def test_get_graph_normalizes_windows_repo_path_for_index_lookup(monkeypatch):
    """Repository paths passed to the graph query use the indexed POSIX form."""
    manager = MagicMock()
    manager.get_backend_type.return_value = "kuzudb"
    session = manager.get_driver.return_value.session.return_value.__enter__.return_value
    session.run.return_value = []
    path_factory = MagicMock()
    path_factory.return_value.resolve.return_value = PureWindowsPath(r"D:\work\repo")

    monkeypatch.setattr(server, "db_manager", manager)
    monkeypatch.setattr(server, "Path", path_factory)

    asyncio.run(server.get_graph(repo_path=r"D:\work\repo"))

    assert session.run.call_args.kwargs["repo_path"] == "D:/work/repo"


def test_relate_mapping_values_keep_driver_ids_labels_and_endpoints():
    source = RelateNode(1, ("Function",), {"name": "alpha", "id": "user-property"})
    target = RelateNode(2, ("Function",), {"name": "beta"})
    relationship = RelateRelationship(3, "CALLS", source, target)
    nodes, edges = {}, []

    server.parse_element([source, relationship, target], nodes, edges)
    # A second detached instance of the same graph node must not duplicate it.
    server.parse_element(RelateNode(1, ("Function",), {"name": "alpha"}), nodes, edges)

    assert set(nodes) == {source.element_id, target.element_id}
    assert nodes[source.element_id]["type"] == "Function"
    assert nodes[source.element_id]["properties"]["id"] == "user-property"
    assert edges == [{
        "id": relationship.element_id,
        "source": source.element_id,
        "target": target.element_id,
        "type": "CALLS",
    }]


@pytest.mark.parametrize("with_properties", [False, True])
def test_get_graph_keeps_native_relate_nodes_and_edges(tmp_path, monkeypatch, with_properties):
    pytest.importorskip("relate")
    manager = RelateDBManager(tmp_path / "graph")
    monkeypatch.setattr(server, "db_manager", manager)
    try:
        props = "{name:'alpha', id:'user-property'}" if with_properties else ""
        with manager.get_driver().session() as session:
            session.run(f"CREATE (a:Function {props})-[:CALLS]->(:Function), (a)-[:CALLS]->(:Function)")

        result = asyncio.run(server.get_graph(cypher_query="MATCH (n)-[rel]->(m) RETURN n, rel, m"))

        assert len(result["nodes"]) == 3
        assert len(result["links"]) == 2
        ids = {node["id"] for node in result["nodes"]}
        assert all(node["type"] == "Function" for node in result["nodes"])
        assert all(identity.startswith("4:rl-id:n") for identity in ids)
        assert len({edge["source"] for edge in result["links"]}) == 1
        assert all(edge["source"] in ids and edge["target"] in ids for edge in result["links"])
        assert all(edge["type"] == "CALLS" for edge in result["links"])
    finally:
        manager.close_driver()
