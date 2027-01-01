"""End-to-end live watcher: real watchdog events → debounce → graph updates.

The startup-sync and handler internals are unit-tested; this covers the one
path nothing exercised — actual filesystem events driving incremental
updates on a real embedded database.
"""
import asyncio
import time
from pathlib import Path

import pytest

from codegraphcontext.core.database_kuzu import KuzuDBManager
from codegraphcontext.core.watcher import CodeWatcher
from codegraphcontext.tools.graph_builder import GraphBuilder

kuzu = pytest.importorskip("kuzu")


class _DBM:
    def __init__(self, d): self._d = d
    def get_driver(self, graph_name=None): return self._d
    def get_backend_type(self): return "kuzudb"


class _JM:
    def update_job(self, *a, **k): pass


def _wait_until(predicate, timeout=30.0, interval=0.5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_watcher_applies_modify_create_and_delete(tmp_path: Path):
    repo = tmp_path / "repo"; repo.mkdir()
    (repo / "a.py").write_text("def one():\n    pass\n", encoding="utf-8")

    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    gb = GraphBuilder(_DBM(driver), _JM(), asyncio.new_event_loop())
    asyncio.new_event_loop().run_until_complete(
        gb.build_graph_from_path_async(repo, is_dependency=False)
    )

    def funcs():
        with driver.session() as s:
            return sorted(
                r["n"] for r in s.run(
                    "MATCH (f:Function) WHERE f.name <> '<module>' RETURN f.name AS n"
                ).data()
            )

    assert funcs() == ["one"]

    watcher = CodeWatcher(gb)
    watcher.watch_directory(str(repo), perform_initial_scan=False)
    watcher.start()
    try:
        (repo / "a.py").write_text(
            "def one():\n    pass\n\ndef two():\n    return 1\n", encoding="utf-8"
        )
        assert _wait_until(lambda: "two" in funcs()), (
            f"modify event never reached the graph: {funcs()}"
        )

        (repo / "b.py").write_text("def three():\n    return 3\n", encoding="utf-8")
        assert _wait_until(lambda: "three" in funcs()), (
            f"create event never reached the graph: {funcs()}"
        )

        (repo / "b.py").unlink()
        assert _wait_until(lambda: "three" not in funcs()), (
            f"delete event never reached the graph: {funcs()}"
        )

        assert funcs() == ["one", "two"]
    finally:
        watcher.stop()
        manager.close_driver()


def test_watcher_removes_files_of_a_directory_moved_out_of_the_repo(tmp_path: Path):
    """`mv pkg ..` and moving a folder to the trash report only the folder."""
    repo = tmp_path / "repo"
    (repo / "pkg" / "sub").mkdir(parents=True)
    (repo / "keep.py").write_text("def keep():\n    pass\n", encoding="utf-8")
    (repo / "pkg" / "a.py").write_text("def one():\n    pass\n", encoding="utf-8")
    (repo / "pkg" / "sub" / "b.py").write_text("def two():\n    pass\n", encoding="utf-8")

    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    gb = GraphBuilder(_DBM(driver), _JM(), asyncio.new_event_loop())
    asyncio.new_event_loop().run_until_complete(
        gb.build_graph_from_path_async(repo, is_dependency=False)
    )

    def names(label):
        with driver.session() as s:
            return sorted(
                r["n"] for r in s.run(f"MATCH (x:{label}) RETURN x.name AS n").data()
                if r["n"] != "<module>"
            )

    assert names("Function") == ["keep", "one", "two"]

    watcher = CodeWatcher(gb)
    watcher.watch_directory(str(repo), perform_initial_scan=False)
    watcher.start()
    try:
        (repo / "pkg").rename(tmp_path / "moved-out")
        assert _wait_until(lambda: names("Function") == ["keep"]), (
            f"files of the moved directory are still in the graph: {names('Function')}"
        )
        assert _wait_until(lambda: names("File") == ["keep.py"]), names("File")
        assert names("Directory") == []
    finally:
        watcher.stop()
        manager.close_driver()


def test_watcher_relinks_go_files_moved_into_a_new_parent(tmp_path: Path):
    repo = tmp_path / "repo"
    blue = repo / "blue"
    (blue / "shades").mkdir(parents=True)
    (repo / "go.mod").write_text("module palette.test\n", encoding="utf-8")
    (blue / "hue.go").write_text("package hue\nfunc Shade() string { return \"blue\" }\n", encoding="utf-8")
    (blue / "shades" / "other.go").write_text("package shades\nfunc More() string { return \"cyan\" }\n", encoding="utf-8")
    caller = repo / "caller.go"
    caller.write_text('package palette\nimport "palette.test/blue"\nfunc Sample() string { return hue.Shade() }\n',
                      encoding="utf-8")

    manager = KuzuDBManager(str(tmp_path / "db"))
    driver = manager.get_driver()
    gb = GraphBuilder(_DBM(driver), _JM(), asyncio.new_event_loop())
    asyncio.new_event_loop().run_until_complete(gb.build_graph_from_path_async(repo, is_dependency=False))

    def paths_and_targets():
        with driver.session() as session:
            files = session.run("MATCH (f:File) RETURN f.path AS p").data()
            targets = session.run(
                "MATCH (a:Function)-[:CALLS]->(b:Function) WHERE a.name = 'Sample' RETURN b.path AS p"
            ).data()
            return tuple({Path(row["p"]).relative_to(repo).as_posix() for row in rows} for rows in (files, targets))

    assert paths_and_targets() == ({"caller.go", "blue/hue.go", "blue/shades/other.go"}, {"blue/hue.go"})

    watcher = CodeWatcher(gb, use_polling=False)
    watcher.watch_directory(str(repo), perform_initial_scan=False)
    watcher.start()
    try:
        stacks = repo / "stacks"
        stacks.mkdir()
        indigo = stacks / "indigo"
        blue.rename(indigo)
        (indigo / "hue.go").write_text(
            'package hue\nimport "strings"\nfunc Shade() string { return strings.TrimSpace(" indigo ") }\n',
            encoding="utf-8",
        )
        caller.write_text(
            'package palette\nimport "palette.test/stacks/indigo"\nfunc Sample() string { return hue.Shade() }\n',
            encoding="utf-8",
        )
        expected = (
            {"caller.go", "stacks/indigo/hue.go", "stacks/indigo/shades/other.go"},
            {"stacks/indigo/hue.go"},
        )
        assert _wait_until(lambda: paths_and_targets() == expected), paths_and_targets()
    finally:
        watcher.stop()
        manager.close_driver()
