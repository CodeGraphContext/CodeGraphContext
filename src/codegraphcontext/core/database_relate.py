"""Embedded Relate backend, with one thread owning each connection.

Relate connections are thread-affine and a persistent store permits one writer.
Materialize every result on the owner before returning it to CGC's workers.
Managed transaction callbacks run as a single queue item, so their statements
cannot interleave with another caller's transaction.
"""

from __future__ import annotations

import atexit
from concurrent.futures import Future
from contextvars import copy_context
from importlib import import_module
import os
from pathlib import Path
from queue import Queue
import threading
from typing import Callable

from .graph_query import GraphQueryInterface


class RelateUnavailableError(ValueError):
    """Relate could not be installed or opened; never select another backend."""


class RelateNode(dict):
    """Detached node with the mapping and identity interface used by CGC."""

    def __init__(self, node_id, labels=(), properties=None):
        super().__init__(properties or {})
        self.id = node_id
        self.element_id = f"4:rl-id:n{node_id}"
        self.labels = frozenset(labels)

    @property
    def properties(self):
        return dict(self)


class RelateRelationship(dict):
    """Detached relationship; endpoint identities match detached nodes."""

    def __init__(self, relationship_id, relationship_type, start, end, properties=None):
        super().__init__(properties or {})
        self.id = relationship_id
        self.element_id = f"5:rl-id:r{relationship_id}"
        self.type = relationship_type
        self.start_node = start
        self.end_node = end

    @property
    def properties(self):
        return dict(self)


class RelatePath(dict):
    def __init__(self, nodes, relationships):
        self.nodes = tuple(nodes)
        self.relationships = tuple(relationships)
        super().__init__(nodes=list(self.nodes), relationships=list(self.relationships))

    def __iter__(self):
        return iter(self.relationships)

    def __len__(self):
        return len(self.relationships)


def _detach(value, relate, nodes=None):
    """Copy graph values, including those nested in lists/maps and paths."""
    nodes = {} if nodes is None else nodes
    if isinstance(value, relate.Node):
        node = RelateNode(value.id, value.labels, _detach(value.properties, relate, nodes))
        nodes[value.id] = node
        return node
    if isinstance(value, relate.Relationship):
        return RelateRelationship(
            value.id,
            value.type,
            nodes.get(value.start_node, RelateNode(value.start_node)),
            nodes.get(value.end_node, RelateNode(value.end_node)),
            _detach(value.properties, relate, nodes),
        )
    if isinstance(value, relate.Path):
        path_nodes = [_detach(node, relate, nodes) for node in value.nodes]
        return RelatePath(path_nodes, [_detach(rel, relate, nodes) for rel in value.relationships])
    if isinstance(value, dict):
        return {key: _detach(item, relate, nodes) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_detach(item, relate, nodes) for item in value]
    return value


class RelateRecord(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)

    def data(self):
        return dict(self)


class RelateResult:
    def __init__(self, rows, summary, keys):
        self._rows = [RelateRecord(row) for row in rows]
        self._summary = summary
        self._keys = keys

    def __iter__(self):
        return iter(self._rows)

    def single(self):
        return self._rows[0] if self._rows else None

    def data(self):
        return self._rows

    def keys(self):
        return list(self._keys)

    def consume(self):
        return self._summary


class _ConnectionOwner:
    def __init__(self, path: str, read_only: bool):
        self._queue = Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._ready = Future()
        self._thread = threading.Thread(target=self._work, args=(path, read_only), daemon=True, name="cgc-relate")
        self._thread.start()
        self._ready.result()

    def _work(self, path, read_only):
        connection = None
        try:
            self.relate = import_module("relate")
            connection = self.relate.connect(path, read_only=read_only)
            self.connection = connection
            self._ready.set_result(None)
            while True:
                item = self._queue.get()
                if item is None:
                    break
                future, context, function = item
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(context.run(function))
                except BaseException as exc:
                    future.set_exception(exc)
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
        finally:
            if connection is not None:
                connection.close()

    def call(self, function: Callable):
        if threading.current_thread() is self._thread:
            return function()
        future = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("Relate connection is closed")
            self._queue.put((future, copy_context(), function))
        return future.result()

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._queue.put(None)
        if threading.current_thread() is not self._thread:
            self._thread.join()


class RelateDBManager(GraphQueryInterface):
    """Manage one context's directory store; the default on Windows and Python 3.10/3.11."""

    name = "Relate"

    def __init__(self, db_path=None, *, read_only=False):
        if db_path is None:
            from ..cli.config_manager import get_config_value

            db_path = os.getenv("CGC_RUNTIME_DB_PATH") or os.getenv("RELATE_PATH") or get_config_value("RELATE_PATH")
        self.db_path = str(Path(db_path or Path.home() / ".codegraphcontext/global/db/relate").expanduser().resolve())
        self.read_only = read_only
        self._owner = None
        self._lock = threading.Lock()
        atexit.register(self.close_driver)

    def get_driver(self, graph_name=None):
        if graph_name not in (None, "", "codegraph", "neo4j"):
            raise ValueError("Relate uses one store per CGC context; select a context instead of graph_name")
        with self._lock:
            if self._owner is None:
                try:
                    if not self.read_only:
                        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
                    self._owner = _ConnectionOwner(self.db_path, self.read_only)
                except ImportError as exc:
                    raise RelateUnavailableError(
                        "Relate is not installed or its native library cannot load. "
                        "Run: pip install 'codegraphcontext[relate]'"
                    ) from exc
                except Exception as exc:
                    message = f"Cannot open Relate store at {self.db_path}: {exc}."
                    if "storage locked" in str(exc):
                        message += (
                            " Another CGC process already has this embedded database open. "
                            "A persistent store allows one writer. Use read-only CLI commands, "
                            "the running CGC gateway/MCP server, or stop the other writer."
                        )
                    raise RelateUnavailableError(message) from exc
            return RelateDriver(self._owner, read_only=self.read_only)

    def get_read_driver(self, graph_name=None, *, timeout_s=None, tool=None):
        driver = self.get_driver(graph_name)
        return RelateDriver(driver._owner, read_only=True, timeout_s=timeout_s, tool=tool)

    def close_driver(self):
        with self._lock:
            if self._owner is not None:
                self._owner.close()
                self._owner = None

    def is_connected(self):
        try:
            with self.get_driver().session() as session:
                return session.run("RETURN 1 AS ok").single()["ok"] == 1
        except Exception:
            return False

    def get_backend_type(self):
        return "relate"

    @classmethod
    def validate_config(cls, db_path=None):
        if db_path is not None and not str(db_path).strip():
            return False, "Relate database path cannot be empty"
        return True, None

    @classmethod
    def test_connection(cls, db_path=None):
        import tempfile

        with tempfile.TemporaryDirectory(prefix="cgc-relate-probe-") as directory:
            manager = cls(db_path or str(Path(directory) / "graph"))
            try:
                with manager.get_driver().session() as session:
                    session.run("RETURN 1 AS ok").single()
                return True, None
            except Exception as exc:
                return False, str(exc)
            finally:
                manager.close_driver()


class RelateDriver:
    def __init__(self, owner, *, read_only=False, timeout_s=None, tool=None):
        self._owner = owner
        self.read_only = read_only
        self.timeout_s = timeout_s
        self.tool = tool

    def get_backend_type(self):
        return "relate"

    def session(self, **kwargs):
        return RelateSession(
            self._owner,
            read_only=self.read_only or kwargs.get("default_access_mode") == "READ",
            timeout_s=self.timeout_s,
            tool=self.tool,
        )

    def close(self):
        self._owner.close()


class RelateSession:
    def __init__(self, owner, *, read_only=False, timeout_s=None, tool=None):
        self._owner = owner
        self.read_only = read_only
        self.timeout_s = timeout_s
        self.tool = tool
        self._closed = False

    def __enter__(self):
        if self._closed:
            raise RuntimeError("Relate session is closed")
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._closed = True

    def run(self, query, parameters=None, **kwargs):
        if self._closed:
            raise RuntimeError("Relate session is closed")
        params = dict(parameters or {})
        params.update(kwargs)
        statement = str(query)
        if self.read_only:
            from ..utils.cypher_readonly import is_read_only_cypher, read_only_rejection_message

            if not is_read_only_cypher(statement):
                raise ValueError(read_only_rejection_message())
        timeout_s = getattr(query, "timeout", self.timeout_s)

        def execute():
            connection = self._owner.connection
            previous_timeout = connection.statement_timeout
            try:
                connection.statement_timeout = timeout_s or None
                cursor = connection.execute(statement, params)
                rows = _detach(cursor.fetchall(), self._owner.relate)
                return RelateResult(rows, cursor.consume(), [item[0] for item in cursor.description or []])
            finally:
                connection.statement_timeout = previous_timeout

        try:
            return self._owner.call(execute)
        except self._owner.relate.OperationalError as exc:
            if timeout_s and getattr(exc, "kind", None) == "StatementTimeout":
                from .read_timeout import _timeout

                raise _timeout(self.tool, timeout_s, exc) from exc
            raise

    def _transaction(self, work, args, kwargs, *, read_only):
        def execute():
            connection = self._owner.connection
            if not connection.autocommit:
                raise RuntimeError("Nested Relate transactions are not supported")
            transaction = RelateSession(
                self._owner, read_only=read_only or self.read_only, timeout_s=self.timeout_s, tool=self.tool
            )
            connection.autocommit = False
            try:
                value = work(transaction, *args, **kwargs)
                connection.commit()
                return value
            except BaseException:
                connection.rollback()
                raise
            finally:
                transaction.close()
                connection.autocommit = True

        return self._owner.call(execute)

    def execute_write(self, work, *args, **kwargs):
        if self.read_only:
            raise ValueError("Cannot start a write transaction in a read-only Relate session")
        return self._transaction(work, args, kwargs, read_only=False)

    def execute_read(self, work, *args, **kwargs):
        return self._transaction(work, args, kwargs, read_only=True)
