import logging
import threading
from typing import Optional

import psycopg2
from pgvector.psycopg2 import register_vector
from psycopg2 import pool

from src.backend.app.config import settings
from src.backend.app.services.circuit_breaker import get_circuit_breaker

logger = logging.getLogger(__name__)


class DatabaseUnavailableError(Exception):
    """Raised when the PostgreSQL connection pool cannot be initialized."""


connection_pool: Optional[psycopg2.pool.ThreadedConnectionPool] = None
_pool_lock = threading.Lock()


def get_connection_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Return the thread-safe PostgreSQL connection pool, initializing it once on demand."""
    global connection_pool
    if connection_pool is None:
        with _pool_lock:
            if connection_pool is None:
                try:
                    connection_pool = psycopg2.pool.ThreadedConnectionPool(
                        minconn=1,
                        maxconn=10,
                        host=settings.db_host,
                        port=settings.db_port,
                        dbname=settings.db_name,
                        user=settings.db_user,
                        password=settings.db_password,
                    )
                except psycopg2.OperationalError as exc:
                    raise DatabaseUnavailableError(
                        f"Database connection pool initialization failed for host={settings.db_host}: {exc}"
                    ) from exc
    return connection_pool


def init_db_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """Explicitly initialize the global database connection pool."""
    return get_connection_pool()


class CircuitBreakerCursor:
    """Cursor proxy that routes SQL execution through the 'database' circuit breaker."""

    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, *args, **kwargs):
        return execute_db_operation(self._cursor.execute, *args, **kwargs)

    def executemany(self, *args, **kwargs):
        return execute_db_operation(self._cursor.executemany, *args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class CircuitBreakerConnection:
    """Connection proxy whose cursors and commits run through the 'database' circuit breaker."""

    def __init__(self, conn):
        self._conn = conn

    def cursor(self, *args, **kwargs):
        return CircuitBreakerCursor(self._conn.cursor(*args, **kwargs))

    def commit(self):
        return execute_db_operation(self._conn.commit)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return self._conn.__exit__(exc_type, exc_val, exc_tb)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def get_guarded_cursor(conn, *args, **kwargs) -> CircuitBreakerCursor:
    """Return a cursor wrapped with the 'database' circuit breaker."""
    cursor = conn.cursor(*args, **kwargs)
    if isinstance(cursor, CircuitBreakerCursor):
        return cursor
    return CircuitBreakerCursor(cursor)


def get_db_connection():
    """Check out a pooled connection, discard stale ones, and register pgvector."""

    def _checkout():
        pool_inst = get_connection_pool()
        last_exc: Optional[Exception] = None
        for _ in range(3):
            conn = pool_inst.getconn()
            closed_val = getattr(conn, "closed", 0)
            if isinstance(closed_val, int) and closed_val != 0:
                try:
                    pool_inst.putconn(conn, close=True)
                except Exception:
                    pass
                continue
            try:
                register_vector(conn)
                return CircuitBreakerConnection(conn)
            except (ValueError, psycopg2.ProgrammingError) as exc:
                logger.debug("pgvector registration skipped (extension may not exist yet): %s", exc)
                return CircuitBreakerConnection(conn)
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
                last_exc = exc
                logger.warning("Discarding stale pooled DB connection: %s", exc)
                try:
                    pool_inst.putconn(conn, close=True)
                except Exception:
                    pass
        raise DatabaseUnavailableError(
            f"Failed to acquire a live database connection: {last_exc}"
        )

    return get_circuit_breaker("database").call(_checkout)


def execute_db_operation(fn, *args, **kwargs):
    """Execute a database operation through the 'database' circuit breaker."""
    return get_circuit_breaker("database").call(fn, *args, **kwargs)


def release_db_connection(conn) -> None:
    """Rollback any open/failed transaction and return or discard the pooled connection."""
    global connection_pool
    if connection_pool is None or conn is None:
        return

    raw_conn = conn._conn if isinstance(conn, CircuitBreakerConnection) else conn

    if getattr(raw_conn, "closed", 0):
        try:
            connection_pool.putconn(raw_conn, close=True)
        except Exception:
            pass
        return

    try:
        raw_conn.rollback()
    except Exception:
        try:
            connection_pool.putconn(raw_conn, close=True)
        except Exception:
            pass
        return

    connection_pool.putconn(raw_conn)


def close_db_pool() -> None:
    """Close all connections in the global pool."""
    global connection_pool
    with _pool_lock:
        if connection_pool is not None:
            connection_pool.closeall()
            connection_pool = None


def close_db_connection() -> None:
    """Backward-compatible alias for close_db_pool()."""
    close_db_pool()
