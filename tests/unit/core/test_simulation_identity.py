import copy
from unittest.mock import MagicMock

import pytest

from codegraphcontext.core.simulator import CodeGraphTwin, resolve_node_id
from codegraphcontext.server import MCPServer


def twin():
    value = CodeGraphTwin("/repo")
    value.nodes = {
        "uid-1": {"name": "entry", "path": "/repo/app.py"},
        "uid-2": {"name": "helper", "path": "/repo/helpers.py"},
    }
    return value


@pytest.mark.parametrize("reverse", [False, True])
def test_simulation_preserves_uidless_nodes_in_one_file(reverse):
    path = "/repo/pair.go"
    file = dict(label="File", name="pair.go", path=path)
    alpha = dict(label="Function", name="Alpha", path=path, line_number=2)
    beta = dict(label="Function", name="Beta", path=path, line_number=3)
    nodes = [file, alpha, beta]
    if reverse:
        nodes.reverse()
    edge = {"rel_type": "CALLS", **{"source_" + k: v for k, v in alpha.items()},
            **{"target_" + k: v for k, v in beta.items()}}
    manager = MagicMock()
    session = manager.get_driver.return_value.session.return_value.__enter__.return_value
    session.run.return_value.data.side_effect = [nodes, [edge]]
    model = CodeGraphTwin("/repo").load_from_db(manager)

    assert len(model.nodes) == 3
    assert model.find_strongly_connected_components() == []
    assert model.edges == [{"source": resolve_node_id(alpha), "target": resolve_node_id(beta), "type": "CALLS"}]
    for removed, kept in (("Alpha", "Beta"), ("Beta", "Alpha")):
        changed = copy.deepcopy(model)
        assert changed.remove_node(removed) == 1
        assert {n["name"] for n in changed.nodes.values()} == {"pair.go", kept}
        assert not changed.edges


def test_symbol_identity_keeps_overloads_and_repeated_declarations_apart():
    symbol = dict(label="Function", path="/repo/f.ts", name="load", line_number=4)
    ids = {resolve_node_id({**symbol, **change}) for change in (
        {}, {"line_number": 5}, {"occurrence_index": 1}, {"label": "Class"},
    )}
    assert len(ids) == 4


@pytest.mark.parametrize("source,target", [("entry", "helper"), ("uid-1", "uid-2"), ("/repo/app.py", "/repo/helpers.py")])
def test_add_remove_dependency_resolve_supported_identities(source, target):
    value = twin()
    assert value.add_dependency(source, target, None) == 1
    assert value.edges == [{"source": "uid-1", "target": "uid-2", "type": "CALLS"}]
    assert value.add_dependency(source, target, "CALLS") == 0
    assert value.remove_dependency(source, target) == 1
    assert value.edges == []


def test_missing_and_ambiguous_names_are_explicit_errors():
    value = twin()
    before = copy.deepcopy(value.edges)
    with pytest.raises(ValueError, match="No node"):
        value.add_dependency("missing", "helper", "CALLS")
    value.nodes["uid-3"] = {"name": "helper", "path": "/repo/other.py"}
    with pytest.raises(ValueError, match="Ambiguous"):
        value.add_dependency("entry", "helper", "CALLS")
    assert value.edges == before


def test_remove_node_reports_match_and_drops_edges_and_service_mapping():
    value = twin()
    value.add_dependency("entry", "helper", "CALLS")
    value.service_mapping = {"uid-1": "Root", "uid-2": "Helpers"}
    assert value.remove_node("helper") == 1
    assert "uid-2" not in value.nodes and "uid-2" not in value.service_mapping
    assert value.edges == []
    with pytest.raises(ValueError, match="No node"): value.remove_node("missing")


@pytest.mark.parametrize("method", ["simulate_metrics_tool", "simulate_architectural_change_tool", "analyze_architectural_evolution_tool"])
def test_context_is_never_silently_ignored(method):
    value = MCPServer.__new__(MCPServer)
    result = getattr(value, method)(context="another-context")
    assert result["unsupported_argument"] == "context"
    assert "switch_context" in result["error"]
