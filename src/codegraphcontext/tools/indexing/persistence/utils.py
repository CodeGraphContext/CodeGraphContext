"""Utility functions for database transactions and backend detection."""

from typing import Any


def get_backend_type(driver: Any, db_manager: Any = None) -> str:
    """Determine the database backend type dynamically."""
    if db_manager is not None and hasattr(db_manager, "get_backend_type"):
        return getattr(db_manager, "get_backend_type", None)()
    return getattr(driver, "get_backend_type", lambda: "neo4j")()


def execute_write_operation(driver: Any, backend: str, work_fn: callable) -> Any:
    """Execute a database write operation with full transaction and retry support.
    
    Neo4j/Nornic use managed transactions with their driver's retry policy.
    Relate groups the callback atomically on its connection-owning thread.
    For other backends (e.g. KuzuDB, FalkorDB), passes through the standard session.
    """
    if backend in ("neo4j", "nornic", "relate"):
        with driver.session() as session:
            # Prefer execute_write (Neo4j driver 5+), fallback to write_transaction (<5)
            if hasattr(session, "execute_write"):
                return session.execute_write(work_fn)
            elif hasattr(session, "write_transaction"):
                return session.write_transaction(work_fn)
            else:
                return work_fn(session)
    else:
        with driver.session() as session:
            return work_fn(session)


def execute_read_operation(driver: Any, backend: str, work_fn: callable) -> Any:
    """Execute a database read operation utilizing managed read transactions where supported."""
    if backend in ("neo4j", "nornic", "relate"):
        with driver.session() as session:
            if hasattr(session, "execute_read"):
                return session.execute_read(work_fn)
            elif hasattr(session, "read_transaction"):
                return session.read_transaction(work_fn)
            else:
                return work_fn(session)
    else:
        with driver.session() as session:
            return work_fn(session)
