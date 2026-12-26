"""Whether the graph of a repository is still that of the files on disk.

A finished index leaves the hash of each file on its `File` node, and on the `Repository` node one hash over all that
the graph depends on: the files, the project files that name packages or describe a build, the settings, and the
installed code. The latter is emptied before anything is written or deleted, so a run that was interrupted, or an
update of a single file, never looks complete.

`indexed_by` on the `Repository` names only the code and the settings that all its nodes were written with. An index
into an empty graph sets it when it begins, and an update of a single file leaves it: a watcher that starts can still
tell a graph of another version from its own. While an index runs, `index_state` names the process, so one that was
interrupted differs from one that is under way.

Of two indexes of a repository at one time the last one to begin stops the other one, see `Ownership`.
"""

from __future__ import annotations

import os
import platform
import re
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import blake2b
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional
from uuid import uuid4

from ...cli.config_manager import get_config_value
from ...utils.debug_log import debug_log, info_logger
from .parse_cache import CODE
from .persistence.utils import execute_read_operation, execute_write_operation, get_backend_type
from .persistence.writer import _normalize_path, _normalize_prefix
from .resolution.project_config import project_config_facts

_SETTINGS = (
    "INDEX_SOURCE", "REDACT_SECRETS", "SCIP_INDEXER", "SCIP_LANGUAGES", "SKIP_EXTERNAL_RESOLUTION",
    "ENABLE_INHERIT_RESOLVE", "ENABLE_VECTOR_RESOLVE",
)
_SOLIDITY_FILES = ("foundry.toml", "remappings.txt")
_ROWS = 5000  # of one query, which bounds the memory that it takes
UNFINISHED = "unfinished "
FAILED = UNFINISHED + "and failed"
_STOPPING = "stopping "
_LINKS = " links "  # behind it, in the state that an index in a KuzuDB leaves, their number: see `lost_links`
_SERVERS = frozenset({"falkordb", "falkordb-remote", "neo4j", "nornic", "relate"})  # to which other processes may write
_PATIENCE = 60.0  # seconds that a new index waits for one that does not answer
_ASKING = 1.0  # seconds between two looks at whether another index wants to begin


class IndexTakenOver(RuntimeError):
    """Another index of a repository, or its deletion, began while this index was under way."""


class Ownership:
    """A full index that is under way.

    An index reads the files first and writes for a while afterwards. If another one of the repository begins meanwhile,
    their rows would mix. So the new one stops the old one first, see `claim`, and begins when nothing is written any
    more: in this process it calls `let_go`, and in another one a thread finds the wish in the database.
    """

    def __init__(self, driver: Any, root: Path, run: str, stop: Callable[[Exception], None]) -> None:
        self.driver, self.root, self.run, self._stop = driver, _normalize_path(root), run, stop
        self.indexed_by = ""  # what writes all the nodes of the repository, "" if others stay
        self.files: List[str] = []
        self.is_whole = False  # whether it indexes a repository, not a file of one
        self.found_files = False  # whether the graph had some of the repository when its node was made
        self._error: Optional[IndexTakenOver] = None
        self._is_late = False  # whether the other one waited in vain
        self._successor: Optional[str] = None  # the wish of another process that was answered, see `has_successor`
        self._sessions, self._change, self._over = 0, threading.Condition(), threading.Event()
        _RUNS[run] = self

    def check(self) -> None:
        if self._error:
            raise self._error

    @contextmanager
    def session(self, open_session: Callable[[], Any]) -> Iterator[Any]:
        """Around everything that this index asks or writes."""
        with self._change:
            self.check()
            self._sessions += 1
        try:
            with open_session() as session:
                yield _OwnedSession(session, self)
        finally:
            with self._change:
                self._sessions -= 1
                self._change.notify_all()
                is_late = self._is_late and not self._sessions
            if is_late:
                self._empty_state()

    def let_go(self, timeout: Optional[float] = None) -> None:
        """Lets the index write nothing any more, and waits until it does not."""
        self._over.set()
        with self._change:
            if not self._error:
                self._error = IndexTakenOver(f"This index of {self.root} stopped, because a newer one began")
                self._stop(self._error)
            self._is_late = not self._change.wait_for(lambda: not self._sessions, timeout)

    def _empty_state(self) -> None:
        """What was written too late is in the graph of the index that waited in vain: it is not to be taken for complete."""
        state = read_state(self.driver, self.root)
        if state and _STOPPING not in state:
            change_state(self.driver, self.root, state, "")

    def watch(self) -> None:
        """From now on the repository has the name of the run: look whether another process wants to have it."""
        if get_backend_type(self.driver) in _SERVERS:
            threading.Thread(target=self._watch, name="index-ownership", daemon=True).start()

    def _watch(self) -> None:
        while not self._over.wait(_ASKING):
            try:
                state = read_state(self.driver, self.root)
                if state in ("", self.run) or self._over.is_set():  # "" after the update of a single file
                    continue
                self.let_go()
                if not self.answer():
                    self._empty_state()
            except Exception as e:  # noqa: BLE001 - the index itself finds out if the database is gone
                debug_log(f"Could not look at the state of {self.root}: {e}")

    def answer(self) -> bool:
        """Tells another process that waits for the end of this index that it may begin."""
        while (state := read_state(self.driver, self.root)) and state.startswith(_wish_to(self.run)):
            if change_state(self.driver, self.root, state, ""):
                self._successor = state
                return True
        return False

    @property
    def has_successor(self) -> bool:
        return self._successor is not None

    def wait_for_successor(self) -> None:
        """Until the index of the other process is over, before the database ends with this one."""
        until, has_begun = time.monotonic() + _PATIENCE / 2, False
        info_logger(f"The database runs in this process, which waits for another one to index {self.root}")
        while not was_interrupted(self._successor) and (has_begun or time.monotonic() < until):
            state = read_state(self.driver, self.root)
            if has_begun and state is not None and not _is_running(state):
                return
            has_begun = has_begun or _is_running(state)
            time.sleep(_ASKING / 5)

    def end(self) -> None:
        self._over.set()


# those of this process, None for a deletion
_RUNS: Dict[str, Optional[Ownership]] = {}
# the index under way in this task and in the threads that work for it
OWNERSHIP: "ContextVar[Optional[Ownership]]" = ContextVar("ownership", default=None)


class _OwnedSession:
    def __init__(self, session: Any, ownership: Ownership) -> None:
        self._inner, self._ownership = session, ownership

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def run(self, *args: Any, **kwargs: Any) -> Any:
        self._ownership.check()  # a session may have many queries
        return self._inner.run(*args, **kwargs)


class OwnedDriver:
    """The driver of an index under way."""

    def __init__(self, driver: Any, ownership: Ownership) -> None:
        self._inner, self._ownership = driver, ownership

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def session(self, *args: Any, **kwargs: Any) -> Any:
        return self._ownership.session(lambda: self._inner.session(*args, **kwargs))


def new_run(kind: str = "") -> str:
    """The `index_state` of a repository while this process writes or deletes its graph."""
    run = f"{UNFINISHED}{kind}{uuid4().hex} {platform.node() or '?'} {os.getpid()}"
    _RUNS[run] = None
    return run


def end_run(run: str) -> None:
    """The run is over. What still has it for its `index_state` was not written or deleted to the end."""
    ownership = _RUNS.pop(run, None)
    if ownership:
        ownership.end()


def _rows(result: Any) -> List[Dict[str, Any]]:
    return result.data() if hasattr(result, "data") else list(result)


def read_state(driver: Any, path: str) -> Optional[str]:
    """The `index_state` of a repository, None if the graph does not have it."""
    query = "MATCH (r:Repository {path: $path}) RETURN r.index_state AS state"
    rows = execute_read_operation(driver, get_backend_type(driver), lambda session: _rows(session.run(query, path=path)))
    state = rows[0].get("state") if rows else None
    return state if isinstance(state, str) else "" if rows else None


def change_state(driver: Any, path: str, old: str, new: str) -> bool:
    """Gives a repository the `index_state` *new* if it still has *old*."""
    query = (
        "MATCH (r:Repository {path: $path}) WHERE coalesce(r.index_state, '') = $old SET r.index_state = $new "
        "RETURN count(r) AS count"
    )

    def write(session):
        return _rows(session.run(query, path=path, old=old, new=new))

    rows = execute_write_operation(driver, get_backend_type(driver), write)
    return bool(rows) and rows[0].get("count") == 1


def _wish_to(state: str) -> str:
    """What the `index_state` begins with if somebody wants the run *state* to stop, or the one that *state* is a wish to."""
    run = state.removeprefix(UNFINISHED).removeprefix(_STOPPING)
    return f"{UNFINISHED}{_STOPPING}{re.split('[ +]', run)[0]}+"


def _is_running(state: Optional[str]) -> bool:
    return bool(state) and state.startswith(UNFINISHED) and not was_interrupted(state)


def stop_run(driver: Any, path: str) -> None:
    """Stops the index of a repository that is under way, if there is one, and waits until it writes no more."""
    until = time.monotonic() + _PATIENCE
    while _is_running(state := read_state(driver, path)) and time.monotonic() < until:
        ownership = _RUNS.get(state)
        if ownership:
            ownership.let_go(_PATIENCE)
            return
        if state in _RUNS:  # a deletion, which comes to its end
            time.sleep(_ASKING / 5)
            continue
        wish = new_run(_wish_to(state).removeprefix(UNFINISHED))
        if change_state(driver, path, state, wish):
            info_logger(f"Waiting for the process {state.rsplit(' ', 1)[-1]} to stop its index of {path}")
            while read_state(driver, path) == wish and not was_interrupted(state) and time.monotonic() < until:
                time.sleep(_ASKING / 5)
        end_run(wish)


def running_around(driver: Any, path: str) -> List[str]:
    """The repositories above *path* of which an index is under way that covers it, or may do so: its files are known in
    this process only, and the graph does not have them yet."""
    query = "MATCH (r:Repository) WHERE $path STARTS WITH (r.path + '/') RETURN r.path AS path, r.index_state AS state"
    rows = execute_read_operation(driver, get_backend_type(driver), lambda session: _rows(session.run(query, path=path)))
    found = [(row.get("path"), row.get("state")) for row in rows if isinstance(row.get("state"), str)]
    return [
        above
        for above, state in found
        if _is_running(state)
        and (not (ownership := _RUNS.get(state)) or any(file.startswith(path + "/") for file in ownership.files))
    ]


def claim(driver: Any, path: str, run: str) -> None:
    """Gives a repository of the graph to *run* once no other index of it is under way."""
    until = time.monotonic() + 2 * _PATIENCE
    while (state := read_state(driver, path)) is not None and state != run:
        if _is_running(state) and time.monotonic() < until:
            stop_run(driver, path)
            if state not in _RUNS:
                continue
        # another one may have changed it in between, and then this one stops that
        if change_state(driver, path, state, run) or read_state(driver, path) == state:
            return


def was_interrupted(state: Optional[str]) -> bool:
    """Whether *state* is that of a run whose process is gone. False also if that cannot be told: another machine may
    have written it."""
    if state == FAILED:
        return True
    parts = (state or "").removeprefix(UNFINISHED).rsplit(" ", 2)
    if not (state or "").startswith(UNFINISHED) or len(parts) != 3 or parts[1] != (platform.node() or "?"):
        return False
    if parts[2] == str(os.getpid()):
        return state not in _RUNS  # the number was given out again, as after the restart of a container
    if os.name != "posix" or not parts[2].isdigit():
        return False
    try:
        os.kill(int(parts[2]), 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return False


@dataclass
class Changes:
    """What differs from the last index. False if nothing does."""

    changed: List[str] = field(default_factory=list)
    added: List[str] = field(default_factory=list)
    deleted: List[str] = field(default_factory=list)
    other: bool = False
    lost_links: int = 0  # see `lost_links`

    def __bool__(self) -> bool:
        return self.other or bool(self.changed or self.added or self.deleted or self.lost_links)

    def __str__(self) -> str:
        if self.lost_links:
            return f"KuzuDB lost {self.lost_links} links when it deleted those of another repository"
        counts = [(self.changed, "changed"), (self.added, "added"), (self.deleted, "deleted")]
        files = ", ".join(f"{len(paths)} {what}" for paths, what in counts if paths)
        return f"files: {files}" if files else "the settings, the project files, or the version of CodeGraphContext"


def _links_of(session: Any, path: str) -> int:
    """The number of links from the nodes of the repository *path*, without those of repositories inside of it."""
    prefix = path.rstrip("/") + "/"
    query = "MATCH (r:Repository) WHERE r.path STARTS WITH $prefix RETURN r.path AS path"
    inner = {f"inner{i}": row["path"].rstrip("/") + "/" for i, row in enumerate(session.run(query, prefix=prefix).data())}
    but_inner = "".join(f" AND NOT a.path STARTS WITH ${name}" for name in inner)
    query = f"MATCH (a)-[r]->() WHERE a.path STARTS WITH $prefix{but_inner} RETURN count(r) AS count"
    return session.run(query, prefix=prefix, **inner).single()["count"]


def lost_links(session: Any, path: str, state: Optional[str]) -> int:
    """How many links KuzuDB dropped since the index of *path* left *state*.

    When its version 0.11 deletes the last links of a table, the next checkpoint may drop links of other nodes with them,
    those of another repository in the database. Neither the order of the deletion, nor one transaction, nor one thread
    avoids it. Every change that CGC makes empties the state, so nothing else explains a smaller number.

    It would be found at once if the deletion ended with a `CHECKPOINT`. That must not be done: in the same process, one
    of the next queries that write then crashes in the engine, not as an exception but as a segmentation fault. So
    the engine makes its checkpoint when it wants to, and the links are counted when somebody asks for the repository.
    """
    links = (state or "").partition(_LINKS)[2]
    return max(int(links) - _links_of(session, path), 0) if links.isdigit() else 0


def _hash(content: bytes) -> str:
    return blake2b(content, digest_size=16).hexdigest()


def _file_hash(path: Path) -> str:
    try:
        return _hash(path.read_bytes())
    except OSError:
        return "unreadable"


def _stamp(path: str) -> Any:
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size


def _installed() -> Any:
    """What tells one build from another."""
    if CODE is not None:
        return CODE
    binary = os.stat(sys.executable)
    return binary.st_size, binary.st_mtime_ns


def _settings() -> List[Any]:
    return [get_config_value(name) for name in _SETTINGS] + [os.environ.get("CGC_EMBEDDING_MODEL")]


def writer_of_index() -> str:
    """Names the installed code and the settings, which an index would be written with now."""
    return _hash(repr((_installed(), _settings())).encode("utf-8", "surrogateescape"))


def _project_files(root: Path, files: Iterable[Path]) -> List[Path]:
    """Files that an index reads besides *files* and what `project_config_facts` tells of: builds, MyBatis mappers, the
    settings of Solidity, and what makes the directories above the repository a Python package."""
    found = [path for name in ("build.gradle*", "settings.gradle*", "pom.xml") for path in sorted(root.rglob(name))]
    for path in sorted(root.rglob("*.xml")):
        try:
            if path.is_file() and b"<mapper" in path.read_bytes():
                found.append(path)
        except OSError:
            continue
    of_solidity = {parent for file in files if file.suffix == ".sol" for parent in file.resolve().parents}
    found += [directory / name for directory in of_solidity for name in _SOLIDITY_FILES]
    found += [directory / "__init__.py" for directory in root.resolve().parents]
    return sorted({path for path in found if path.is_file()})


def _scip(root: Path) -> Any:
    if (get_config_value("SCIP_INDEXER") or "false").lower() != "true":
        return None
    from ..scip_indexer import EXTENSION_TO_SCIP, ScipIndexer, is_scip_available

    database = ScipIndexer._find_compdb(root)
    languages = sorted({entry[0] for entry in EXTENSION_TO_SCIP.values()})
    return [is_scip_available(language) for language in languages], _file_hash(Path(database)) if database else None


class IndexState:
    """The state of the *files* of a repository as they are now."""

    def __init__(self, root: Path, files: Iterable[Path]) -> None:
        self.root = _normalize_path(root)
        self.prefix = _normalize_prefix(root)
        files = list(files)
        self._stamps = {str(file): _stamp(str(file)) for file in files}
        self.files: Dict[str, str] = {_normalize_path(file): _file_hash(Path(file)) for file in files}
        facts = project_config_facts(root.resolve(), files)
        self.whole = _hash(
            repr(
                (_installed(), _settings(), _scip(root), sorted(facts.items()),
                 [(str(path), _file_hash(path)) for path in _project_files(root, map(Path, files))], sorted(self.files.items()))
            ).encode("utf-8", "surrogateescape")
        )

    def was_edited(self) -> bool:
        """Whether a file was written since. An index may have read it before, after or in between."""
        return any(_stamp(file) != stamp for file, stamp in self._stamps.items())

    def changes(self, driver: Any) -> Optional[Changes]:
        """What changed since the graph was written, None if that is not known."""

        def read(session):
            whole = session.run("MATCH (r:Repository {path: $path}) RETURN r.index_state AS state", path=self.root).data()
            if not whole or not whole[0]["state"] or whole[0]["state"].startswith(UNFINISHED):
                return None, [], 0
            state = whole[0]["state"].partition(_LINKS)[0]
            if state == self.whole:
                return state, [], lost_links(session, self.root, whole[0]["state"])
            query = "MATCH (r:Repository) WHERE r.path STARTS WITH $prefix RETURN r.path AS path"
            inner = [row["path"].rstrip("/") + "/" for row in session.run(query, prefix=self.prefix).data()]
            query = "MATCH (f:File) WHERE f.path STARTS WITH $prefix RETURN f.path AS path, f.content_hash AS hash"
            files = session.run(query, prefix=self.prefix).data()
            # one inside of it that its index does not cover is not a part of it
            apart = tuple(path for path in inner if not any(file.startswith(path) for file in self.files))
            return state, [row for row in files if not row["path"].startswith(apart)], 0

        whole, rows, lost = execute_read_operation(driver, get_backend_type(driver), read)
        if whole is None:
            return None
        if whole == self.whole:
            return Changes(lost_links=lost)
        before = {row["path"]: row["hash"] for row in rows if row["hash"]}
        return Changes(
            sorted(path for path, value in self.files.items() if before.get(path, value) != value),
            sorted(self.files.keys() - before.keys()),
            sorted(before.keys() - self.files.keys()),
            other=True,
        )

    def record(self, driver: Any, run: str) -> None:
        """The full index *run* is complete. Nothing happens if another run or a change began after it."""
        rows = [{"path": path, "hash": value} for path, value in sorted(self.files.items())]
        backend = get_backend_type(driver)

        def write(session):
            for start in range(0, len(rows), _ROWS):
                session.run(
                    "UNWIND $batch AS row MATCH (f:File {path: row.path}) SET f.content_hash = row.hash",
                    batch=rows[start:start + _ROWS],
                )
            state = f"{self.whole}{_LINKS}{_links_of(session, self.root)}" if backend == "kuzudb" else self.whole
            session.run(
                "MATCH (r:Repository {path: $path}) WHERE r.index_state = $run SET r.index_state = $state",
                path=self.root, run=run, state=state,
            )

        execute_write_operation(driver, backend, write)
