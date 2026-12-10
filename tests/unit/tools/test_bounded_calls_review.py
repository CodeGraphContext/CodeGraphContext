"""Review regressions for the public cut contract and indexed anchoring."""

import importlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from codegraphcontext.tools.bounded_calls import (
    CallRows,
    CallTraversal,
)


@pytest.mark.parametrize("reverse", [False, True])
def test_each_expansion_uses_label_and_property_anchor(reverse):
    # Explicit schema endpoints also pin the non-Function hop types.
    labels = (
        [
            "Class",
            "Enum",
            "Extension",
            "File",
            "Function",
            "Interface",
            "Mixin",
            "Object",
            "Parameter",
            "Record",
            "Struct",
            "Trait",
            "Union",
        ]
        if reverse
        else [
            "Class",
            "Extension",
            "File",
            "Function",
            "Interface",
            "Macro",
            "Mixin",
            "Object",
            "Trait",
            "Union",
            "Variable",
        ]
    )
    session = Mock()
    session.run.return_value.data.return_value = []
    CallTraversal(session, None).expand({("work", "/repo/a.py", 1, 0)}, reverse, 10)
    queries = [c.args[0] for c in session.run.call_args_list]
    anchor = "b" if reverse else "a"
    assert len(queries) == len(labels)
    for label, query in zip(labels, queries):
        assert f"({anchor}:`{label}` {{name:k.name, path:k.path}})" in query
        assert "coalesce(a.name" not in query and "coalesce(b.name" not in query
        assert "*1.." not in query


@pytest.mark.parametrize("search_cut,page_cut", [(True, False), (False, True)])
def test_cli_prints_cuts_before_empty_result(monkeypatch, capsys, search_cut, page_cut):
    cli = importlib.import_module("codegraphcontext.cli.main")
    finder = Mock()
    finder.find_function_call_chain.return_value = CallRows(
        [], search_truncated=search_cut, page_truncated=page_cut
    )
    manager = Mock()
    monkeypatch.setattr(cli, "_load_credentials", lambda: None)
    monkeypatch.setattr(
        cli, "_initialize_services", lambda context: (manager, object(), finder)
    )
    cli.analyze_chain(
        SimpleNamespace(),
        "a",
        "b",
        max_depth=2,
        from_file=None,
        to_file=None,
        visual=False,
        context=None,
    )
    out = capsys.readouterr().out
    assert ("Search budget reached" if search_cut else "Result page truncated") in out
    manager.close_driver.assert_called_once()


def test_cut_fields_survive_json_serialization():
    rows = CallRows([], search_truncated=True, page_truncated=False)
    envelope = dict(results=rows, **rows.metadata)
    assert json.loads(json.dumps(envelope)) == {
        "results": [],
        "search_truncated": True,
        "page_truncated": False,
    }
