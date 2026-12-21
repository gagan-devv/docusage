"""Tests for DB pool hardening, pgvector registration, health readiness, and schema alignment."""

from pathlib import Path
from unittest.mock import MagicMock

import psycopg2
import pytest
from fastapi.testclient import TestClient

from src.backend.app.utils import db as db_module


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_release_calls_rollback_preventing_transaction_poisoning(monkeypatch):
    """Releasing a connection must rollback first; broken connections are closed and discarded."""
    fake_pool = MagicMock()
    monkeypatch.setattr(db_module, "connection_pool", fake_pool)

    # Healthy connection: rollback() is called before putconn(conn)
    healthy_conn = MagicMock()
    healthy_conn.closed = 0
    call_order = []
    healthy_conn.rollback.side_effect = lambda: call_order.append("rollback")
    fake_pool.putconn.side_effect = lambda conn, **kwargs: call_order.append(("putconn", kwargs))

    db_module.release_db_connection(healthy_conn)

    assert call_order == ["rollback", ("putconn", {})]
    fake_pool.putconn.assert_called_once_with(healthy_conn)

    # Broken connection: rollback() raises -> connection is closed & discarded via putconn(..., close=True)
    fake_pool.reset_mock()
    broken_conn = MagicMock()
    broken_conn.closed = 0
    broken_conn.rollback.side_effect = psycopg2.InterfaceError("connection already closed")

    db_module.release_db_connection(broken_conn)

    fake_pool.putconn.assert_called_once_with(broken_conn, close=True)


def test_init_pool_fails_closed_without_localhost_fallback(monkeypatch):
    """Pool initialization must use ThreadedConnectionPool and fail closed with DatabaseUnavailableError."""
    monkeypatch.setattr(db_module, "connection_pool", None)
    monkeypatch.setattr(db_module.settings, "db_host", "postgres-prod-missing")

    calls = []

    def failing_threaded_pool(*args, **kwargs):
        calls.append(kwargs.get("host"))
        raise psycopg2.OperationalError("could not translate host name")

    monkeypatch.setattr(psycopg2.pool, "ThreadedConnectionPool", failing_threaded_pool)

    with pytest.raises(db_module.DatabaseUnavailableError):
        db_module.init_db_pool()

    # Must NOT retry with localhost fallback
    assert calls == ["postgres-prod-missing"]


def test_init_pool_uses_bumped_maxconn(monkeypatch):
    """ThreadedConnectionPool should be initialized with maxconn >= 20."""
    monkeypatch.setattr(db_module, "connection_pool", None)
    captured_kwargs = {}

    def fake_threaded_pool(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return MagicMock()

    monkeypatch.setattr(psycopg2.pool, "ThreadedConnectionPool", fake_threaded_pool)
    db_module.init_db_pool()
    assert captured_kwargs["maxconn"] == 20


def test_pgvector_register_vector_called_on_checkout(monkeypatch):
    """Checking out a connection must register the pgvector adapter on that connection."""
    fake_conn = MagicMock()
    fake_conn.closed = 0
    fake_pool = MagicMock()
    fake_pool.getconn.return_value = fake_conn

    monkeypatch.setattr(db_module, "connection_pool", fake_pool)
    mock_register = MagicMock()
    monkeypatch.setattr(db_module, "register_vector", mock_register)

    conn = db_module.get_db_connection()

    assert isinstance(conn, db_module.CircuitBreakerConnection)
    assert conn._conn is fake_conn
    mock_register.assert_called_once_with(fake_conn)


def test_get_db_connection_discards_stale_ssl_connection_and_retries(monkeypatch):
    """Stale pooled connections raising OperationalError on checkout must be closed and replaced."""
    stale_conn = MagicMock()
    stale_conn.closed = 0
    fresh_conn = MagicMock()
    fresh_conn.closed = 0

    fake_pool = MagicMock()
    fake_pool.getconn.side_effect = [stale_conn, fresh_conn]
    monkeypatch.setattr(db_module, "connection_pool", fake_pool)

    def fake_register(conn):
        if conn is stale_conn:
            raise psycopg2.OperationalError("SSL connection has been closed unexpectedly")

    monkeypatch.setattr(db_module, "register_vector", fake_register)

    conn = db_module.get_db_connection()

    assert isinstance(conn, db_module.CircuitBreakerConnection)
    assert conn._conn is fresh_conn
    fake_pool.putconn.assert_called_once_with(stale_conn, close=True)
    assert fake_pool.getconn.call_count == 2


def test_health_ready_returns_503_when_db_or_redis_down(monkeypatch):
    """GET /health/ready returns 503 when DB or Redis is down, and 200 when both are healthy."""
    from src.backend.app import main as main_module

    client = TestClient(main_module.app)

    # Case 1: DB down, Redis up -> 503
    monkeypatch.setattr(main_module, "_check_postgres", lambda: False)
    monkeypatch.setattr(main_module, "_check_redis", lambda: True)
    resp_db_down = client.get("/health/ready")
    assert resp_db_down.status_code == 503
    assert resp_db_down.json()["status"] == "unhealthy"

    # Case 2: DB up, Redis down -> 503
    monkeypatch.setattr(main_module, "_check_postgres", lambda: True)
    monkeypatch.setattr(main_module, "_check_redis", lambda: False)
    resp_redis_down = client.get("/health/ready")
    assert resp_redis_down.status_code == 503
    assert resp_redis_down.json()["status"] == "unhealthy"

    # Case 3: Both healthy -> 200
    monkeypatch.setattr(main_module, "_check_postgres", lambda: True)
    monkeypatch.setattr(main_module, "_check_redis", lambda: True)
    resp_ok = client.get("/health/ready")
    assert resp_ok.status_code == 200
    assert resp_ok.json()["status"] == "ready"


def test_setup_db_sql_contains_required_schema_contracts():
    """scripts/setup_db.sql must define required tables, columns, TIMESTAMPTZ, and indexes."""
    sql = (REPO_ROOT / "scripts" / "setup_db.sql").read_text(encoding="utf-8")

    # contracts ingestion_status & task_id
    assert "ingestion_status VARCHAR(32) NOT NULL DEFAULT 'pending'" in sql
    assert "task_id VARCHAR(128)" in sql

    # TIMESTAMPTZ on expiring/session/token tables
    assert "expires_at TIMESTAMPTZ NULL" in sql
    assert "expires_at TIMESTAMPTZ NOT NULL" in sql

    # org_id on policies & user_settings
    assert "CREATE TABLE IF NOT EXISTS policies" in sql
    assert "UNIQUE(org_id, name)" in sql
    assert "CREATE TABLE IF NOT EXISTS user_settings" in sql
    assert "ALTER TABLE policies ADD COLUMN IF NOT EXISTS org_id" in sql
    assert "ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS org_id" in sql

    # contract_analysis_threads table & index
    assert "CREATE TABLE IF NOT EXISTS contract_analysis_threads" in sql
    assert "thread_id VARCHAR(128) PRIMARY KEY" in sql
    assert "idx_analysis_threads_contract" in sql

    # clauses vector index & embedding_model provenance
    assert "idx_clauses_embedding" in sql
    assert "ALTER TABLE parent_documents ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(255)" in sql
    assert "ALTER TABLE clauses ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(255)" in sql
    assert "idx_parent_documents_embedding_model" in sql
    assert "idx_clauses_embedding_model" in sql


@pytest.mark.asyncio
async def test_migrate_to_multi_vector_handles_db_failure_and_ingestion_failure(monkeypatch, tmp_path):
    """migrate_to_multi_vector must not raise UnboundLocalError on early DB failure or delete clauses before ingestion succeeds."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "migrate_to_multi_vector",
        REPO_ROOT / "scripts" / "migrate_to_multi_vector.py",
    )
    migrate_mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(migrate_mod)

    # 1. Early DB connection failure must not raise UnboundLocalError
    monkeypatch.setattr(migrate_mod, "get_db_connection", MagicMock(side_effect=RuntimeError("db down")))
    monkeypatch.setattr(migrate_mod, "release_db_connection", MagicMock())
    await migrate_mod.migrate()  # Should log error and return cleanly without UnboundLocalError

    # 2. Failed ingestion must NOT delete existing clauses
    dummy_file = tmp_path / "contract.pdf"
    dummy_file.write_text("dummy")

    fake_cursor = MagicMock()
    # First fetchall -> contracts; second fetchone -> parent_documents count (0); third fetchall -> existing clause ids
    fake_cursor.fetchall.side_effect = [
        [("contract-1", str(dummy_file))],
        [(101,), (102,)],
    ]
    fake_cursor.fetchone.return_value = (0,)

    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor

    monkeypatch.setattr(migrate_mod, "get_db_connection", lambda: fake_conn)
    monkeypatch.setattr(migrate_mod, "release_db_connection", MagicMock())
    monkeypatch.setattr(
        migrate_mod,
        "ingest_contract_with_parents",
        MagicMock(side_effect=RuntimeError("embedding service down")),
    )

    await migrate_mod.migrate()

    executed_sql = " ".join(str(call.args[0]) for call in fake_cursor.execute.call_args_list)
    assert "DELETE FROM clauses" not in executed_sql


def test_backend_dockerfile_hardening():
    """backend/Dockerfile must set PYTHONPATH=/app and run as non-root appuser."""
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "PYTHONPATH=/app" in dockerfile
    assert "appuser" in dockerfile
    assert "USER appuser" in dockerfile

