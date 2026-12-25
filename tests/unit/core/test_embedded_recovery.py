"""When a damaged store is touched, and when it must not be."""

import sys
from types import ModuleType, SimpleNamespace

import pytest
import typer

from codegraphcontext.cli import cli_helpers
from codegraphcontext.core import embedded_recovery
from codegraphcontext.core.embedded_recovery import DamagedDatabaseError, Recovery, is_damage, recover


@pytest.mark.parametrize("text, damaged", [
    ("Runtime exception: Corrupted wal file. Read out invalid WAL record type.", True),
    ("Storage exception: Checksum verification failed, the WAL file is corrupted.", True),
    ("Runtime exception: Unable to open database. The file is not a valid Kuzu database file!", True),
    ("Runtime exception: Unable to open database. The file is not a valid Lbug database file!", True),
    ("Runtime exception: Reading past the end of the file /db with size 4096 at offset 8192", True),
    ("Storage exception: Cannot read checkpoint outside the database file", True),
    ("IO exception: Cannot open file /db.shadow: No such file or directory", True),
    ("Database ID for file '/db.wal' does not match. If it is safe to do so, please delete this file and restart.", True),
    ("unordered_map::at", True),
    ("IO exception: Cannot open file /db: Permission denied", False),
    ("IO exception: Could not set lock on file : /db", False),
    ("Runtime exception: Trying to read a database file with a different version.", False),
    ("Buffer manager exception: Unable to allocate memory!", False),
])
def test_the_engine_says_what_is_damage(text, damaged):
    assert is_damage(RuntimeError(text)) is damaged


def _manager(tmp_path, monkeypatch, error):
    engine = ModuleType("engine_of_the_test")

    class Database:
        def __init__(self, path):
            raise RuntimeError(error)

    engine.Database = Database
    monkeypatch.setitem(sys.modules, engine.__name__, engine)
    session = SimpleNamespace(run=lambda query: SimpleNamespace(data=lambda: []))

    class Session:
        def __enter__(self):
            return session

        def __exit__(self, *_):
            return None

    path = tmp_path / "db"
    path.write_text("the store")
    (tmp_path / "db.wal").write_text("the log")
    (tmp_path / "db.backup").write_text("of the user")
    return path, SimpleNamespace(
        db_path=str(path), BACKEND_SPEC=SimpleNamespace(python_module=engine.__name__),
        get_driver=lambda: SimpleNamespace(session=Session),
    )


def test_a_store_that_is_in_use_stays_in_its_place(tmp_path, monkeypatch):
    path, manager = _manager(tmp_path, monkeypatch, "IO exception: Could not set lock on file")
    with pytest.raises(RuntimeError, match="lock"):
        recover(manager)
    assert path.read_text() == "the store" and (tmp_path / "db.wal").read_text() == "the log"


def test_an_unreadable_store_is_moved_to_the_copy_with_its_log_only(tmp_path, monkeypatch):
    path, manager = _manager(tmp_path, monkeypatch, "The file is not a valid Kuzu database file!")
    recovery = recover(manager)
    assert not recovery.repositories and not path.exists() and not (tmp_path / "db.wal").exists()
    assert sorted(file.name for file in recovery.kept.iterdir()) == ["db", "db.wal"]
    assert (tmp_path / "db.backup").read_text() == "of the user"


def test_half_a_copy_is_not_kept(tmp_path, monkeypatch):
    path, manager = _manager(tmp_path, monkeypatch, "Corrupted wal file.")

    def copy(source, target):
        if source.name == "db.wal":
            raise OSError("no space left")
        target.write_text(source.read_text())

    monkeypatch.setattr(embedded_recovery.shutil, "copy2", copy)
    with pytest.raises(OSError, match="no space left"):
        recover(manager)
    assert sorted(file.name for file in tmp_path.iterdir()) == ["db", "db.backup", "db.wal"]


def test_an_error_after_the_copy_says_where_it_is(tmp_path, monkeypatch):
    _, manager = _manager(tmp_path, monkeypatch, "Corrupted wal file.")
    manager.get_driver = lambda: (_ for _ in ()).throw(RuntimeError("no space left"))
    with pytest.raises(RuntimeError, match=r"no space left \(a copy of the files is in .*db\.damaged-"):
        recover(manager)


def test_a_file_of_something_else_is_not_said_to_be_interrupted():
    error = DamagedDatabaseError("KuzuDB", "/notes.txt", RuntimeError("The file is not a valid Kuzu database file!"))
    assert "is not a KuzuDB database" in str(error) and "interrupted" not in str(error) and "--recover" in str(error)


@pytest.mark.parametrize("terminal, quiet, answer, recovered", [
    (True, False, True, True), (True, False, False, False), (False, False, True, False), (True, True, True, False),
])
def test_nothing_is_recovered_without_consent(monkeypatch, tmp_path, capsys, terminal, quiet, answer, recovered):
    calls = []
    recovery = Recovery(tmp_path, [])
    monkeypatch.setattr(cli_helpers, "recover_embedded_database", lambda manager: calls.append(1) or recovery)
    monkeypatch.setattr(cli_helpers, "sys", SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: terminal), stdout=SimpleNamespace(isatty=lambda: terminal)))
    monkeypatch.setattr(typer, "confirm", lambda question: answer)
    monkeypatch.setattr(cli_helpers.console, "quiet", quiet)
    error = DamagedDatabaseError("LadybugDB", tmp_path / "db", RuntimeError("Corrupted wal file."))
    if recovered:
        cli_helpers._recover_database(None, error, confirmed=False)
    else:
        with pytest.raises((SystemExit, typer.Exit)):
            cli_helpers._recover_database(None, error, confirmed=False)
    assert bool(calls) is recovered
    assert "--recover" in capsys.readouterr().err  # also in the quiet commands of the Git hooks


def test_the_folder_of_the_copy_is_named_after_the_store(tmp_path, monkeypatch):
    monkeypatch.setattr(embedded_recovery.time, "strftime", lambda form: "20261225-120000")
    _, manager = _manager(tmp_path, monkeypatch, "Corrupted wal file.")
    assert recover(manager).kept == tmp_path / "db.damaged-20261225-120000"
