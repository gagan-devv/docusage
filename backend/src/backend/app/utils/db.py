import logging
import threading
from typing import Optional

import psycopg2
from pgvector.psycopg2 import register_vector
from psycopg2 import pool

from src.backend.app.config import settings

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


def get_db_connection():
    """Check out a pooled connection and register the pgvector adapter."""
    conn = get_connection_pool().getconn()
    try:
        register_vector(conn)
    except (ValueError, psycopg2.ProgrammingError) as exc:
        logger.debug("pgvector registration skipped (extension may not exist yet): %s", exc)
    return conn


def release_db_connection(conn) -> None:
    """Rollback any open/failed transaction and return or discard the pooled connection."""
    global connection_pool
    if connection_pool is None or conn is None:
        return

    if getattr(conn, "closed", 0):
        try:
            connection_pool.putconn(conn, close=True)
        except Exception:
            pass
        return

    try:
        conn.rollback()
    except Exception:
        try:
            connection_pool.putconn(conn, close=True)
        except Exception:
            pass
        return

    connection_pool.putconn(conn)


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
