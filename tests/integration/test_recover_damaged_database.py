"""An index is interrupted and its database damaged, then recovered, with the commands a user runs. Each command has its
own process: two of the embedded databases cannot be loaded into one."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

INTERRUPTED = """
import os, runpy, sys
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter
GraphWriter.write_function_call_groups = lambda *args, **options: os._exit(9)
sys.argv = ["cgc", "index", sys.argv[1]]
runpy.run_module("codegraphcontext", run_name="__main__")
"""
TWO_IN_ONE_PROCESS = """
import asyncio, os, sys
from pathlib import Path
from codegraphcontext.core import get_database_manager
from codegraphcontext.core.jobs import JobManager
from codegraphcontext.tools.graph_builder import GraphBuilder
from codegraphcontext.tools.indexing.persistence.writer import GraphWriter

loop = asyncio.new_event_loop()
builder = GraphBuilder(get_database_manager(db_path=os.environ["CGC_RUNTIME_DB_PATH"]), JobManager(), loop)
loop.run_until_complete(builder.build_graph_from_path_async(Path(sys.argv[1])))
GraphWriter.write_function_call_groups = lambda *args, **options: os._exit(9)
loop.run_until_complete(builder.build_graph_from_path_async(Path(sys.argv[2])))
"""
CALLS = "MATCH (:Function {name: 'caller'})-[r:CALLS]->(:Function {name: 'callee'}) RETURN count(r) AS calls"


class Commands:
    def __init__(self, home, backend):
        self.project, self.home = home / "project", home / "home"
        self.project.mkdir()
        self.home.mkdir()
        (self.project / "a.py").write_text("def callee():\n    pass\n\n\ndef caller():\n    callee()\n", encoding="utf-8")
        self.store = self.home / "store"
        grammars = Path.home() / ".cache" / "tree-sitter-language-pack"
        if grammars.is_dir():
            (self.home / ".cache").mkdir()
            (self.home / ".cache" / "tree-sitter-language-pack").symlink_to(grammars)
        self.environment = dict(
            os.environ, HOME=str(self.home), PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"), COLUMNS="300",
            DEFAULT_DATABASE=backend, CGC_RUNTIME_DB_TYPE=backend, CGC_RUNTIME_DB_PATH=str(self.store), SCIP_INDEXER="false",
        )

    def python(self, *arguments):
        done = subprocess.run([sys.executable, *map(str, arguments)], env=self.environment, cwd=self.home, text=True,
                              capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr

    def cgc(self, *arguments):
        return self.python("-m", "codegraphcontext", *arguments)

    def interrupt(self):
        code, output = self.python("-c", INTERRUPTED, self.project)
        assert code == 9, output

    def calls(self):
        return '"calls": 1' in self.cgc("query", CALLS)[1]


@pytest.fixture(params=[("kuzudb", "kuzu"), ("ladybugdb", "ladybug")], ids=["kuzudb", "ladybugdb"])
def commands(tmp_path, request):
    backend, library = request.param
    if importlib.util.find_spec(library) is None:
        pytest.skip(f"{library} unavailable")
    return Commands(tmp_path, backend)


def _kept(commands):
    return sorted(commands.home.glob("store.damaged-*"))


@pytest.mark.integration
def test_a_log_that_ends_in_the_middle_of_a_record(commands):
    commands.interrupt()
    log = Path(f"{commands.store}.wal")
    os.truncate(log, log.stat().st_size - 7)
    damaged = log.read_bytes()

    code, output = commands.cgc("index", commands.project)
    if commands.environment["DEFAULT_DATABASE"] == "ladybugdb":  # KuzuDB reads its log up to the damage by itself
        assert code and "is damaged" in output and "cgc doctor --recover" in output, output
        assert log.read_bytes() == damaged and not _kept(commands)  # nothing happens before it is asked for
        code, output = commands.cgc("doctor", "--recover")
        assert not code and str(commands.project) in output.split("still has these projects")[1], output
        [folder] = _kept(commands)
        assert (folder / log.name).read_bytes() == damaged
        code, output = commands.cgc("index", commands.project)
    assert not code and "Successfully finished indexing" in output, output
    assert commands.calls()


@pytest.mark.integration
def test_a_finished_project_outlives_the_interruption_of_another_in_a_new_database(commands):
    other = commands.home / "other"
    other.mkdir()
    (other / "b.py").write_text("def alone():\n    pass\n", encoding="utf-8")
    code, output = commands.python("-c", TWO_IN_ONE_PROCESS, other, commands.project)
    assert code == 9, output
    commands.cgc("doctor", "--recover")
    for project, state in ((other, "has not changed"), (commands.project, "Successfully finished indexing")):
        output = commands.cgc("index", project)[1]
        assert state in output, output


@pytest.mark.integration
def test_a_log_that_cannot_be_read_at_all_costs_only_what_is_in_it(commands):
    other = commands.home / "other"
    other.mkdir()
    (other / "b.py").write_text("def alone():\n    pass\n", encoding="utf-8")
    assert not commands.cgc("index", other)[0]  # closed as it should be, so it is in the main file
    commands.interrupt()
    log = Path(f"{commands.store}.wal")
    log.write_bytes(b"\xfe" + log.read_bytes()[1:])  # to KuzuDB the end of a checkpoint, whose file is not there

    assert "is damaged" in commands.cgc("index", commands.project)[1]
    code, output = commands.cgc("doctor", "--recover")
    assert not code and str(other) in output.split("still has these projects")[1], output
    assert "has not changed" in commands.cgc("index", other)[1]
    assert not commands.cgc("index", commands.project)[0] and commands.calls()


@pytest.mark.integration
def test_a_file_the_engine_does_not_know(commands):
    assert not commands.cgc("index", commands.project)[0]
    commands.store.write_bytes(b"\xa5" * 8192)

    code, output = commands.cgc("index", commands.project)
    assert code and "is damaged" in output and not _kept(commands), output
    code, output = commands.cgc("doctor", "--recover")
    assert not code and "the database is empty now" in output, output
    [folder] = _kept(commands)
    assert (folder / "store").read_bytes() == b"\xa5" * 8192
    assert not commands.cgc("index", commands.project)[0] and commands.calls()


@pytest.mark.integration
def test_a_database_that_is_not_damaged_is_left_as_it_is(commands):
    assert not commands.cgc("index", commands.project)[0]
    code, output = commands.cgc("doctor", "--recover")
    assert not code and "The database can be opened" in output and not _kept(commands), output
    assert commands.calls()
