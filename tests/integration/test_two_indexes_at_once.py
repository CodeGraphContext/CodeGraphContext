"""An index that begins while another one of the repository is under way stops it and waits until it writes no more. So the
graph never has the rows of both, whatever moment that is. Indexes of other repositories go on."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPT = """
import asyncio, json, sys, threading
from contextlib import contextmanager
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools import graph_builder as module
from codegraphcontext.tools.indexing import index_state

outer, manager = Path(sys.argv[1]), get_database_manager()
repo, driver, step = outer / "repo", manager.get_driver(), int(sys.argv[3])
assert manager.get_backend_type() == sys.argv[2], manager.get_backend_type()
session, wrong, points = index_state.Ownership.session, [], 0


class Paused:
    # the first index stops before or in the session number *at* until the second one has begun or waits for it
    def __init__(self, at, inside):
        self.at, self.inside, self.count = at, inside, 0
        self.reached, self.go_on, self.thread = threading.Event(), threading.Event(), None

    def pause(self, inside):
        if threading.current_thread() is self.thread or self.count != self.at or inside != self.inside or self.reached.is_set():
            return
        self.reached.set()
        self.go_on.wait(60)


@contextmanager
def paused_session(self, open_session):
    if self is owned[0]:
        pause.count += 1
        pause.pause(False)
    with session(self, open_session) as opened:
        if self is owned[0]:
            pause.pause(True)
        yield opened


begin, owned = index_state.Ownership.__init__, [None]


def begin_owned(self, *args):
    begin(self, *args)
    owned[0] = owned[0] or self


index_state.Ownership.session, index_state.Ownership.__init__ = paused_session, begin_owned


def index(builder, path, ended, delete=True):
    try:
        if delete:
            builder.delete_repository_from_graph(str(path))
        asyncio.run(builder.build_graph_from_path_async(path))
        ended.append("finished")
    except index_state.IndexTakenOver:
        ended.append("stopped")


def functions(path):
    with driver.session() as opened:
        rows = opened.run("MATCH (f:Function) WHERE f.path STARTS WITH $path RETURN f.name AS name", path=f"{path}/").data()
    return sorted(row["name"] for row in rows)


def is_taken_for_complete(builder, path):
    changes = builder.changes_since_index(path)
    return changes is not None and not changes


KINDS = {
    "again": lambda builder, ended: index(builder, repo, ended),
    "over it": lambda builder, ended: index(builder, repo, ended, delete=False),
    "around it": lambda builder, ended: index(builder, outer, ended),
    "inside": lambda builder, ended: index(builder, repo / "inner", ended),
    "deleted": lambda builder, ended: builder.delete_repository_from_graph(str(repo)),
    "after one file": lambda builder, ended: index(builder, repo, ended),
    "of another one": lambda builder, ended: index(builder, outer.parent / "other", ended),
}
RIGHT = {
    repo: ["After", "B", "New"], repo / "inner": ["New"], outer: ["After", "B", "New", "O"], outer.parent / "other": ["X"]
}
for kind, second in KINDS.items():
    for inside in (False, True):
        at = 1
        while True:
            builder = module.GraphBuilder(manager, JobManager(), None)
            for path in (outer, repo, repo / "inner", outer.parent / "other"):
                builder.delete_repository_from_graph(str(path))
            (repo / "a.go").write_text("package a\\nfunc Before() { B() }\\n")
            (repo / "inner" / "i.go").write_text("package inner\\nfunc Old() {}\\n")
            owned[0], pause, ended, others = None, Paused(at, inside), [], []
            path = repo / "a.go" if kind == "after one file" else repo
            first = threading.Thread(target=index, args=(builder, path, ended, False))
            first.start()
            while first.is_alive() and not pause.reached.wait(0.01):
                pass
            if not pause.reached.is_set():
                break  # the first index has fewer sessions
            points += 1
            (repo / "a.go").write_text("package a\\nfunc After() { B() }\\n")
            (repo / "inner" / "i.go").write_text("package inner\\nfunc New() {}\\n")
            pause.thread = threading.Thread(target=second, args=(builder, others))
            pause.thread.start()
            pause.thread.join(0.2 if inside else 60)
            waits = pause.thread.is_alive()
            pause.go_on.set()
            first.join(60), pause.thread.join(60)
            found = {str(path): functions(path) for path in RIGHT}
            bad = [str(p) for p, right in RIGHT.items() if is_taken_for_complete(builder, p) and found[str(p)] != right]
            if kind == "again" and ended == ["stopped"] and not is_taken_for_complete(builder, repo):
                bad.append("the last one is not complete")
            if kind == "deleted" and "finished" not in ended and found[str(repo)]:
                bad.append("something is left")
            if kind == "of another one" and not (ended == others == ["finished"] and is_taken_for_complete(builder, outer.parent / "other")):
                bad.append("one of them did not come to its end")
            if first.is_alive() or pause.thread.is_alive():
                bad.append("one waits for ever")
            if bad:
                wrong.append([kind, inside, at, ended, others, waits, bad, found[str(repo)]])
            at += step
print("SEEN", json.dumps([points, wrong]))
"""


PROCESS = """
import asyncio, json, sys, time
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.indexing import index_state

root, is_first = Path(sys.argv[1]), sys.argv[2] == "first"
repo, manager = root / "outer" / "repo", get_database_manager()
assert manager.get_backend_type() == "falkordb", manager.get_backend_type()
builder, driver = GraphBuilder(manager, JobManager(), None), manager.get_driver()
if is_first:
    run = index_state._OwnedSession.run

    def slowly(self, query, *args, **kwargs):  # the other process has to begin while this one writes the files
        if "MERGE (f:File" in query:
            (root / "first").touch()
            until = time.monotonic() + 60
            while not (root / "second").exists() and time.monotonic() < until:
                time.sleep(0.05)
        time.sleep(0.2)
        return run(self, query, *args, **kwargs)

    index_state._OwnedSession.run = slowly
else:
    (repo / "b.go").write_text("package a\\nfunc After() {}\\n")
    (root / "second").touch()
    builder.delete_repository_from_graph(str(repo))
try:
    asyncio.run(builder.build_graph_from_path_async(repo))
    ended = "finished"
except index_state.IndexTakenOver:
    ended = "stopped"
if is_first:
    print("SEEN", json.dumps([ended]))
else:
    changes = builder.changes_since_index(repo)
    with driver.session() as session:
        names = [row["name"] for row in session.run("MATCH (f:Function) RETURN f.name AS name").data()]
    print("SEEN", json.dumps([ended, names, changes is not None and not changes]))
"""


@pytest.mark.integration
@pytest.mark.parametrize("backend, library", [("falkordb", "redislite"), ("kuzudb", "kuzu"), ("ladybugdb", "ladybug")])
def test_a_second_index_at_any_moment(backend, library):
    if importlib.util.find_spec(library) is None:
        pytest.skip(f"{library} unavailable")
    with _project(backend) as (root, environment):
        step = os.environ.get("CGC_TEST_EVERY_MOMENT", "9")  # 1 for all of them
        done = subprocess.run(
            [sys.executable, "-c", SCRIPT, str(root / "outer"), backend, step],
            env=environment, capture_output=True, text=True, timeout=900,
        )
        points, wrong = _seen(done.stdout, done.stderr)
        assert points > 10 and not wrong, (points, wrong)


@pytest.mark.integration
def test_a_second_process_with_a_server_that_belongs_to_the_first():
    """The server of FalkorDB Lite ends with the process that started it: the stopped index has to outlive the other one."""
    if importlib.util.find_spec("redislite") is None:
        pytest.skip("redislite unavailable")
    with _project("falkordb") as (root, environment):
        def start(role):
            return subprocess.Popen(
                [sys.executable, "-c", PROCESS, str(root), role], env=environment, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )

        first = start("first")
        try:
            until = time.monotonic() + 60
            while not (root / "first").exists() and first.poll() is None and time.monotonic() < until:
                time.sleep(0.05)
            second = start("second")
            try:
                assert _seen(*second.communicate(timeout=120)) == ["finished", ["After"], True]
                assert _seen(*first.communicate(timeout=120)) == ["stopped"]
            finally:
                second.kill()
        finally:
            first.kill()


def _seen(output, errors):
    lines = [line for line in output.splitlines() if line.startswith("SEEN ")]
    assert lines, output[-1500:] + errors[-1500:]
    return json.loads(lines[0][5:])


@contextmanager
def _project(backend):
    """(a directory with repositories, the environment of a process that indexes them)"""
    root = Path(tempfile.mkdtemp(prefix="cgc")).resolve()  # short: the path of a socket has a limit
    try:
        inner = root / "outer" / "repo" / "inner"
        inner.mkdir(parents=True)
        (inner.parent / "b.go").write_text("package a\nfunc B() {}\n", encoding="utf-8")
        (inner.parent.parent / "o.go").write_text("package o\nfunc O() {}\n", encoding="utf-8")
        (root / "other").mkdir()
        (root / "other" / "x.go").write_text("package x\nfunc X() {}\n", encoding="utf-8")
        grammars = Path.home() / ".cache" / "tree-sitter-language-pack"
        if grammars.is_dir():
            (root / ".cache").mkdir()
            (root / ".cache" / "tree-sitter-language-pack").symlink_to(grammars)
        yield root, dict(
            os.environ, HOME=str(root), SCIP_INDEXER="false", PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
            DEFAULT_DATABASE=backend, CGC_RUNTIME_DB_TYPE=backend,
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)
