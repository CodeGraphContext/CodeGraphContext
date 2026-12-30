import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from codegraphcontext.cli import main
from codegraphcontext.tools import hotspots


@pytest.fixture
def graph(tmp_path, monkeypatch):
    if os.getenv("CGC_TEST_EMBEDDED_BACKEND") == "ladybugdb":
        from codegraphcontext.core.database_ladybug import LadybugDBManager as Manager
    else:
        from codegraphcontext.core.database_kuzu import KuzuDBManager as Manager
    pytest.importorskip(Manager.BACKEND_SPEC.python_module)
    monkeypatch.setenv("CGC_EMBEDDED_BUFFER_POOL_MB", "512")
    manager = Manager(str(tmp_path / "graph"))
    driver = manager.get_driver()
    root = tmp_path / "repo"
    try:
        with driver.session() as session:
            for name, owner, path in [
                ("a", "A", root / "a.py"), ("[b]", "B", root / "b.py"),
                ("c", "C", root / "c.py"), ("d", "", root / "b.py"),
                ("outside", "Other", tmp_path / "repo-other" / "a.py"),
            ]:
                session.run(
                    "CREATE (:Function {uid: $name, name: $name, class_context: $owner, "
                    "path: $path, line_number: 5})",
                    name=name, owner=owner, path=path.as_posix(),
                )
            for a, b in [("a", "[b]"), ("[b]", "a"), ("[b]", "c"), ("[b]", "d"),
                         ("a", "a"), ("a", "outside"), ("outside", "c")]:
                session.run(
                    "MATCH (a:Function {uid: $a}), (b:Function {uid: $b}) CREATE (a)-[:CALLS]->(b)",
                    a=a, b=b,
                )
        yield driver, root
    finally:
        manager.close_driver()


def test_scoped_rank_and_groups(graph, monkeypatch):
    driver, root = graph
    rank = hotspots.rank_hotspots
    functions = rank(driver, root, "function", 20)
    assert [r["degree"] for r in functions] == [3, 1, 1, 1]
    assert functions[0]["name"] == "B.[b]"
    assert functions[0]["centrality"] == 1
    assert functions[1]["centrality"] == pytest.approx(1 / 3)
    assert rank(driver, root, "function", 1) == functions[:1]
    classes = rank(driver, root, "class", 20)
    assert [(r["name"], r["degree"]) for r in classes] == [("B", 2), ("A", 1), ("C", 1)]
    assert [r["degree"] for r in rank(driver, root, "file", 20)] == [2, 1, 1]
    assert rank(driver, root / "empty", "function", 5) == []
    monkeypatch.setattr(hotspots, "MAX_CALLS", 2)
    with pytest.raises(ValueError, match="Narrow"):
        rank(driver, root, "function", 1)


def test_cli_renders_literal_names_and_closes_driver(graph, monkeypatch):
    driver, root = graph
    manager = MagicMock()
    monkeypatch.setattr(main, "_load_credentials", lambda: None)
    monkeypatch.setattr(main, "_initialize_services",
                        lambda ctx: (manager, object(), SimpleNamespace(driver=driver)))
    result = CliRunner().invoke(main.app, ["analyze", "hotspots", "-r", str(root), "-n", "1"])
    assert result.exit_code == 0, result.output
    assert "B.[b]" in result.output
    manager.close_driver.assert_called_once()


@pytest.mark.parametrize("args", [["--limit", "0"], ["-n", "101"], ["--group", "other"]])
def test_invalid_options_fail_before_opening_db(args, monkeypatch):
    monkeypatch.setattr(main, "_load_credentials", lambda: pytest.fail("unexpected credentials"))
    assert CliRunner().invoke(main.app, ["analyze", "hotspots", *args]).exit_code == 2
