"""Open a KuzuDB or LadybugDB store again that an interruption has damaged.

Whether a store is damaged is for its engine to say, when it opens the files. LadybugDB refuses a log that ends in the
middle of a record, as a process that was killed leaves it, unless it is told to read it up to there. KuzuDB always does
that. Neither opens a store whose main file is damaged.
"""

import importlib
import inspect
import re
import shutil
import time
from pathlib import Path
from typing import Any, List, NamedTuple

_NOT_A_STORE = re.compile(r"not a valid (kuzu|lbug) database file", re.I)
_DAMAGED = re.compile(
    r"corrupted wal file|wal file is corrupted|checksum verification failed|database is corrupted"
    r"|reading past the end of the file|outside the database file|cannot open file .*\.shadow"
    # an empty main file beside a log
    r"|unordered_map::at|please delete this file",
    re.I,
)
_LOGS = (".wal", ".wal.checkpoint", ".shadow", ".tmp")
HINT = "Run 'cgc doctor --recover' to keep a copy of its files and open what can still be read of them."


class DamagedDatabaseError(RuntimeError):
    def __init__(self, name: str, path: Any, reason: Exception):
        if _NOT_A_STORE.search(str(reason)):
            what = f"{path} is not a {name} database, or its beginning is damaged"
        else:
            what = f"The {name} database {path} is damaged, probably since a process that wrote to it was interrupted"
        super().__init__(f"{what} ({reason}). {HINT}")


class Recovery(NamedTuple):
    kept: Path  # the folder with the damaged files
    repositories: List[str]  # what the database still has


def is_damage(error: Exception) -> bool:
    return bool(_DAMAGED.search(str(error)) or _NOT_A_STORE.search(str(error)))


def recover(manager: Any) -> Recovery:
    """Copies the files of a damaged store to a folder beside it, then opens what its engine can still read of them: the
    log up to the damage, or the main file alone, or an empty store. Raises what the engine raises if the store cannot be
    opened for another reason, as when it is in use."""
    path = Path(manager.db_path)
    files = [file for file in (path, *(Path(f"{path}{suffix}") for suffix in _LOGS)) if file.exists()]
    kept = path.with_name(f"{path.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
    kept.mkdir()
    try:
        for file in files:
            (shutil.copytree if file.is_dir() else shutil.copy2)(file, kept / file.name)
    except BaseException:
        shutil.rmtree(kept, ignore_errors=True)  # half a copy, of files that are still in their place
        raise

    try:
        # Without its log the main file may still open, with all that the last checkpoint wrote to it.
        for unreadable in (files[1:] if path in files else files, files):
            try:
                _read_log_up_to_the_damage(manager)
                break
            except Exception as error:
                if not is_damage(error):
                    raise
                _remove(unreadable)
        with manager.get_driver().session() as session:
            rows = session.run("MATCH (r:Repository) RETURN r.path AS path").data()
    except Exception as error:
        raise RuntimeError(f"{error} (a copy of the files is in {kept})") from error
    return Recovery(kept, sorted(row["path"] for row in rows))


def _remove(files: List[Path]) -> None:
    for file in files:
        if file.is_dir():
            shutil.rmtree(file)
        else:
            file.unlink(missing_ok=True)


def _read_log_up_to_the_damage(manager: Any) -> None:
    engine = importlib.import_module(manager.BACKEND_SPEC.python_module)
    option = "throw_on_wal_replay_failure"
    options = {option: False} if option in inspect.signature(engine.Database.__init__).parameters else {}
    database = engine.Database(str(manager.db_path), **options)
    try:
        connection = engine.Connection(database)
        connection.execute("CHECKPOINT")  # what was read is now in the main file, and the log is empty
        connection.close()
    finally:
        database.close()
