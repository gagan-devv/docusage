from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from pydantic import SecretStr

from src.backend.agents.analyzer import auditor_node, retriever_node
from src.backend.app.config import settings
from src.backend.app.services import embeddings, storage
from src.backend.app.services.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    get_circuit_breaker,
)
from src.backend.app.services.llm import HFInferenceService
from src.backend.app.utils import db as db_utils


class FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class RateLimitExceededError(RuntimeError):
    """Simulated Package G exception matched by class name."""


class CustomQuotaError(RuntimeError):
    """Simulated Package G exception matched by error_code attribute."""

    def __init__(self, message: str = "Rate limit exceeded") -> None:
        super().__init__(message)
        self.error_code = "RATE_LIMIT_EXCEEDED"


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://api.example.com/v1/test")
    resp = httpx.Response(status_code, request=req)
    return httpx.HTTPStatusError(f"HTTP {status_code}", request=req, response=resp)


def test_closed_to_open_to_half_open_to_closed_and_reopen_on_trial_failure():
    clock = FakeClock()
    sleeps: list[float] = []
    breaker = CircuitBreaker(
        "llm",
        failure_threshold=3,
        cooldown_seconds=30.0,
        max_retries=1,
        base_backoff_seconds=0.5,
        max_backoff_seconds=4.0,
        clock_fn=clock,
        sleep_fn=sleeps.append,
        random_fn=lambda: 0.5,
    )

    assert breaker.state == CircuitState.CLOSED

    def fail_transient():
        raise ConnectionError("upstream down")

    # 3 logical failures (each with 1 retry = 2 attempts) trip CLOSED -> OPEN
    for _ in range(3):
        with pytest.raises(ConnectionError):
            breaker.call(fail_transient)

    assert breaker.state == CircuitState.OPEN
    assert breaker.failure_count == 3

    # While in cooldown, calls fast-fail with CircuitOpenError
    clock.advance(10.0)
    with pytest.raises(CircuitOpenError) as exc_info:
        breaker.call(lambda: "should not run")

    err = exc_info.value
    assert err.dependency == "llm"
    assert err.error_code == "CIRCUIT_OPEN"
    assert pytest.approx(err.retry_after_seconds, rel=1e-3) == 20.0
    assert "llm" in str(err)
    assert "20.0s" in str(err)

    # After cooldown expires, a single trial failure transitions HALF_OPEN -> OPEN
    clock.advance(20.0)
    with pytest.raises(ConnectionError):
        breaker.call(fail_transient)
    assert breaker.state == CircuitState.OPEN

    # After another cooldown, a successful trial transitions HALF_OPEN -> CLOSED
    clock.advance(30.0)
    assert breaker.call(lambda: "recovered") == "recovered"
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


@pytest.mark.asyncio
async def test_half_open_allows_only_one_concurrent_trial_request():
    clock = FakeClock()
    breaker = CircuitBreaker(
        "llm",
        failure_threshold=1,
        cooldown_seconds=10.0,
        max_retries=0,
        clock_fn=clock,
        async_sleep_fn=AsyncMock(),
    )

    async def fail_once():
        raise TimeoutError("timed out")

    with pytest.raises(TimeoutError):
        await breaker.acall(fail_once)
    assert breaker.state == CircuitState.OPEN

    clock.advance(10.0)

    trial_entered = asyncio.Event()
    release_trial = asyncio.Event()

    async def slow_trial():
        trial_entered.set()
        await release_trial.wait()
        return "trial-ok"

    trial_task = asyncio.create_task(breaker.acall(slow_trial))
    await trial_entered.wait()
    assert breaker.state == CircuitState.HALF_OPEN

    # Concurrent caller while trial is in flight must fail fast with CircuitOpenError
    with pytest.raises(CircuitOpenError) as exc_info:
        await breaker.acall(slow_trial)
    assert exc_info.value.dependency == "llm"
    assert exc_info.value.error_code == "CIRCUIT_OPEN"

    release_trial.set()
    assert await trial_task == "trial-ok"
    assert breaker.state == CircuitState.CLOSED


def test_half_open_allows_only_one_concurrent_trial_sync():
    clock = FakeClock()
    breaker = CircuitBreaker(
        "storage",
        failure_threshold=1,
        cooldown_seconds=5.0,
        max_retries=0,
        clock_fn=clock,
    )

    with pytest.raises(ConnectionError):
        breaker.call(lambda: (_ for _ in ()).throw(ConnectionError("down")))
    assert breaker.state == CircuitState.OPEN

    clock.advance(5.0)
    entered = threading.Event()
    release = threading.Event()
    results: list[object] = []

    def trial_fn():
        entered.set()
        release.wait(timeout=2.0)
        return "ok"

    t = threading.Thread(target=lambda: results.append(breaker.call(trial_fn)))
    t.start()
    assert entered.wait(timeout=2.0)

    with pytest.raises(CircuitOpenError):
        breaker.call(lambda: "blocked")

    release.set()
    t.join(timeout=2.0)
    assert results == ["ok"]
    assert breaker.state == CircuitState.CLOSED


def test_jittered_exponential_backoff_bounds():
    sleeps: list[float] = []
    # random_fn=0.0 -> 0.5 * cap; random_fn=1.0 -> 1.0 * cap
    rand_vals = iter([0.0, 1.0, 0.5])
    breaker = CircuitBreaker(
        "embedding",
        failure_threshold=5,
        max_retries=3,
        base_backoff_seconds=1.0,
        max_backoff_seconds=3.0,
        sleep_fn=sleeps.append,
        random_fn=lambda: next(rand_vals),
    )

    calls = 0

    def always_429():
        nonlocal calls
        calls += 1
        raise _http_status_error(429)

    with pytest.raises(httpx.HTTPStatusError):
        breaker.call(always_429)

    assert calls == 4  # 1 initial + 3 retries
    # Attempt 0: cap=min(3, 1*1)=1.0, rand=0.0 -> 0.5
    # Attempt 1: cap=min(3, 1*2)=2.0, rand=1.0 -> 2.0
    # Attempt 2: cap=min(3, 1*4)=3.0, rand=0.5 -> 2.25
    assert sleeps == [0.5, 2.0, 2.25]


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: _http_status_error(400),
        lambda: _http_status_error(401),
        lambda: _http_status_error(403),
        lambda: _http_status_error(404),
        lambda: _http_status_error(422),
        lambda: ValueError("bad request payload"),
    ],
)
def test_no_retry_and_no_trip_on_4xx_or_value_error(exc_factory):
    sleeps: list[float] = []
    breaker = CircuitBreaker(
        "llm",
        failure_threshold=2,
        max_retries=3,
        sleep_fn=sleeps.append,
    )

    calls = 0

    def bad_request():
        nonlocal calls
        calls += 1
        raise exc_factory()

    for _ in range(5):
        with pytest.raises(Exception):
            breaker.call(bad_request)

    # Never retried (1 call per invocation * 5 invocations = 5) and never tripped
    assert calls == 5
    assert sleeps == []
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: RateLimitExceededError("Platform key rate limit hit"),
        lambda: CustomQuotaError("Quota exceeded"),
    ],
)
@pytest.mark.asyncio
async def test_rate_limit_exceeded_never_retried_or_swallowed_or_trips_breaker(exc_factory):
    sleeps: list[float] = []
    async_sleeps: list[float] = []
    breaker = CircuitBreaker(
        "llm",
        failure_threshold=1,
        max_retries=3,
        sleep_fn=sleeps.append,
        async_sleep_fn=lambda d: async_sleeps.append(d) or asyncio.sleep(0),
    )

    sync_calls = 0

    def sync_rate_limited():
        nonlocal sync_calls
        sync_calls += 1
        raise exc_factory()

    with pytest.raises(RuntimeError):
        breaker.call(sync_rate_limited)

    assert sync_calls == 1
    assert sleeps == []
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0

    async_calls = 0

    async def async_rate_limited():
        nonlocal async_calls
        async_calls += 1
        raise exc_factory()

    with pytest.raises(RuntimeError):
        await breaker.acall(async_rate_limited)

    assert async_calls == 1
    assert async_sleeps == []
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


def test_per_dependency_isolation_and_config_settings(monkeypatch):
    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 0)
    monkeypatch.setattr(settings, "circuit_breaker_cooldown_seconds", 15.0)

    llm_breaker = get_circuit_breaker("llm")
    storage_breaker = get_circuit_breaker("storage")
    emb_breaker = get_circuit_breaker("embedding")
    db_breaker = get_circuit_breaker("database")

    for _ in range(2):
        with pytest.raises(ConnectionError):
            llm_breaker.call(lambda: (_ for _ in ()).throw(ConnectionError("llm down")))

    assert llm_breaker.state == CircuitState.OPEN
    assert storage_breaker.state == CircuitState.CLOSED
    assert emb_breaker.state == CircuitState.CLOSED
    assert db_breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_llm_service_wired_to_llm_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 0)
    monkeypatch.setattr(settings, "circuit_breaker_cooldown_seconds", 30.0)

    service = HFInferenceService(token="hf_test_token")
    failing_client = MagicMock()
    failing_client.chat_completion.side_effect = ConnectionError("HF 503")
    service._client = failing_client

    with patch(
        "src.backend.app.services.llm.get_active_setting",
        new_callable=AsyncMock,
        return_value={"provider": "local", "selected_llm": "meta-llama/Llama-3.1-8B-Instruct"},
    ):
        # First call iterates fallback models (3 models) -> trips threshold=2 on model 2, then model 3 raises CircuitOpenError
        # Wait: let's pass explicit model so each generate_json is 1 call
        with pytest.raises(Exception):
            await service.generate_json("sys", "usr", model="meta-llama/Llama-3.1-8B-Instruct")
        with pytest.raises(Exception):
            await service.generate_json("sys", "usr", model="meta-llama/Llama-3.1-8B-Instruct")

        # 3rd call must fast-fail with CircuitOpenError
        with pytest.raises(CircuitOpenError) as exc_info:
            await service.generate_json("sys", "usr", model="meta-llama/Llama-3.1-8B-Instruct")
        assert exc_info.value.dependency == "llm"
        assert exc_info.value.error_code == "CIRCUIT_OPEN"


def test_embeddings_wired_to_embedding_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 0)

    bad_model = MagicMock()
    bad_model.encode.side_effect = TimeoutError("embedding timeout")

    with patch.object(
        embeddings,
        "resolve_embedding_config",
        return_value={"provider": "local", "model": "sentence-transformers/all-mpnet-base-v2", "api_key": ""},
    ):
        for _ in range(2):
            with pytest.raises(embeddings.EmbeddingError):
                embeddings.embed_query("test query", local_model_fn=lambda: bad_model)

        with pytest.raises(CircuitOpenError) as exc_info:
            embeddings.embed_query("test query", local_model_fn=lambda: bad_model)
        assert exc_info.value.dependency == "embedding"
        assert exc_info.value.error_code == "CIRCUIT_OPEN"


def test_storage_wired_to_storage_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 0)
    monkeypatch.setattr(settings, "storage_backend", "r2")
    monkeypatch.setattr(settings, "r2_account_id", "acct-1")
    monkeypatch.setattr(settings, "r2_access_key_id", SecretStr("ak"))
    monkeypatch.setattr(settings, "r2_secret_access_key", SecretStr("sk"))
    monkeypatch.setattr(settings, "r2_bucket_name", "bucket")

    mock_client = MagicMock()
    mock_client.get_object.side_effect = ConnectionError("R2 unreachable")

    with patch.object(storage, "get_r2_client", return_value=mock_client):
        for _ in range(2):
            with pytest.raises(storage.StorageTransientError):
                storage.open_contract_stream("r2://contracts/doc.pdf")

        with pytest.raises(CircuitOpenError) as exc_info:
            storage.open_contract_stream("r2://contracts/doc.pdf")
        assert exc_info.value.dependency == "storage"
        assert exc_info.value.error_code == "CIRCUIT_OPEN"


def test_db_wired_to_database_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 0)

    with patch.object(
        db_utils,
        "get_connection_pool",
        side_effect=db_utils.DatabaseUnavailableError("db down"),
    ):
        for _ in range(2):
            with pytest.raises(db_utils.DatabaseUnavailableError):
                db_utils.get_db_connection()

        with pytest.raises(CircuitOpenError) as exc_info:
            db_utils.get_db_connection()
        assert exc_info.value.dependency == "database"
        assert exc_info.value.error_code == "CIRCUIT_OPEN"


def test_db_query_execution_uses_and_trips_database_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 1)
    monkeypatch.setattr(settings, "circuit_breaker_base_backoff_seconds", 0.0)

    raw_cursor = MagicMock()
    raw_cursor.execute.side_effect = ConnectionError("query connection reset")
    raw_conn = MagicMock()
    raw_conn.closed = 0
    raw_conn.cursor.return_value = raw_cursor

    mock_pool = MagicMock()
    mock_pool.getconn.return_value = raw_conn

    with patch.object(db_utils, "get_connection_pool", return_value=mock_pool), \
         patch.object(db_utils, "register_vector"), \
         patch.object(db_utils, "connection_pool", mock_pool):
        conn = db_utils.get_db_connection()
        cursor = conn.cursor()

        for _ in range(2):
            with pytest.raises(ConnectionError):
                cursor.execute("SELECT 1")

        # 2 logical failures * (1 initial + 1 retry) = 4 raw execute calls
        assert raw_cursor.execute.call_count == 4

        with pytest.raises(CircuitOpenError) as exc_info:
            cursor.execute("SELECT 1")
        assert exc_info.value.dependency == "database"
        assert exc_info.value.error_code == "CIRCUIT_OPEN"
        assert raw_cursor.execute.call_count == 4

        db_utils.release_db_connection(conn)
        mock_pool.putconn.assert_called_once_with(raw_conn)


@pytest.mark.asyncio
async def test_services_query_execution_trips_database_circuit_breaker(monkeypatch):
    from src.backend.app.services import contracts as contracts_svc
    from src.backend.app.services import rag as rag_svc

    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 0)

    broken_cursor = MagicMock()
    broken_cursor.execute.side_effect = TimeoutError("db query timeout")
    broken_conn = MagicMock()
    broken_conn.cursor.return_value = broken_cursor

    with patch.object(contracts_svc, "get_db_connection", return_value=broken_conn), \
         patch.object(contracts_svc, "release_db_connection"):
        for _ in range(2):
            with pytest.raises(TimeoutError):
                await contracts_svc.get_contract("00000000-0000-0000-0000-000000000001")

        with pytest.raises(CircuitOpenError) as exc_info:
            await contracts_svc.get_contract("00000000-0000-0000-0000-000000000001")
        assert exc_info.value.dependency == "database"

    # Reset breaker and verify rag.py query path also routes through database breaker
    from src.backend.app.services.circuit_breaker import reset_all_circuit_breakers
    reset_all_circuit_breakers()

    with patch.object(rag_svc, "get_db_connection", return_value=broken_conn), \
         patch.object(rag_svc, "release_db_connection"), \
         patch.object(rag_svc, "get_active_embedding_model", return_value="local:all-mpnet-base-v2"), \
         patch.object(rag_svc, "embed_query", return_value=[0.1, 0.2]):
        for _ in range(2):
            with pytest.raises(rag_svc.RetrievalError):
                rag_svc.retrieve_relevant_chunks_with_metadata(
                    "liability",
                    "00000000-0000-0000-0000-000000000001",
                    org_id="00000000-0000-0000-0000-000000000002",
                )

        with pytest.raises(CircuitOpenError) as exc_info:
            rag_svc.retrieve_relevant_chunks_with_metadata(
                "liability",
                "00000000-0000-0000-0000-000000000001",
                org_id="00000000-0000-0000-0000-000000000002",
            )
        assert exc_info.value.dependency == "database"


@pytest.mark.asyncio
async def test_analyzer_returns_canonical_failed_shape_on_circuit_open(monkeypatch):
    monkeypatch.setattr(settings, "enable_multi_vector", False)

    base_state = {
        "contract_id": "00000000-0000-0000-0000-000000000001",
        "policy_id": 1,
        "thread_id": "thread-cb-1",
        "org_id": "00000000-0000-0000-0000-000000000002",
        "initiated_by_user_id": None,
        "audit_mode": "standard",
        "rules": [{"name": "Limitation of Liability", "query": "liability cap"}],
        "retrieved_clauses": {},
        "candidate_chunks": {},
        "crag_findings": [],
        "citations": [],
        "deviations": [],
        "risk_score": None,
        "compliance_score": None,
        "counsel_notes": None,
        "status": "started",
        "error": None,
        "failure_reason": None,
        "error_code": None,
        "awaiting_human_decision": False,
        "errors": [],
        "human_action": None,
        "human_feedback": None,
        "iteration_count": 0,
        "max_iterations": 3,
    }

    # 1. CircuitOpenError during retrieval
    with (
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": base_state["contract_id"], "name": "MSA.pdf", "metadata": {}}),
        patch(
            "src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata",
            side_effect=CircuitOpenError("embedding", 12.5),
        ),
    ):
        ret_res = await retriever_node(base_state)

    assert ret_res["status"] == "FAILED"
    assert ret_res["error_code"] == "CIRCUIT_OPEN"
    assert "embedding" in ret_res["failure_reason"]
    assert ret_res["risk_score"] is None
    assert ret_res["compliance_score"] is None
    assert ret_res["awaiting_human_decision"] is False

    # 2. CircuitOpenError during audit
    with (
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": base_state["contract_id"], "name": "MSA.pdf", "metadata": {}}),
        patch(
            "src.backend.agents.analyzer.execute_crag_audit_pipeline",
            new_callable=AsyncMock,
            side_effect=CircuitOpenError("llm", 25.0),
        ),
    ):
        aud_res = await auditor_node(base_state)

    assert aud_res["status"] == "FAILED"
    assert aud_res["error_code"] == "CIRCUIT_OPEN"
    assert "llm" in aud_res["failure_reason"]
    assert aud_res["risk_score"] is None
    assert aud_res["compliance_score"] is None
    assert aud_res["awaiting_human_decision"] is False
    assert aud_res["crag_findings"] == []


def test_pool_error_never_retries_or_trips_database_circuit_breaker(monkeypatch):
    import psycopg2.pool

    monkeypatch.setattr(settings, "circuit_breaker_failure_threshold", 2)
    monkeypatch.setattr(settings, "circuit_breaker_max_retries", 2)
    monkeypatch.setattr(settings, "circuit_breaker_base_backoff_seconds", 0.0)

    mock_pool = MagicMock()
    mock_pool.getconn.side_effect = psycopg2.pool.PoolError("connection pool exhausted")

    db_breaker = get_circuit_breaker("database")
    with patch.object(db_utils, "get_connection_pool", return_value=mock_pool):
        for _ in range(5):
            with pytest.raises(psycopg2.pool.PoolError):
                db_utils.get_db_connection()

    assert mock_pool.getconn.call_count == 5
    assert db_breaker.state == CircuitState.CLOSED
    assert db_breaker.failure_count == 0


@pytest.mark.asyncio
async def test_circuit_breaker_call_does_not_block_event_loop_with_sleep():
    sleeps: list[float] = []
    breaker = CircuitBreaker(
        "database",
        failure_threshold=5,
        max_retries=2,
        base_backoff_seconds=1.0,
        max_backoff_seconds=2.0,
        sleep_fn=sleeps.append,
    )

    attempts = 0

    def flaky_sync():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionError("transient")
        return "ok"

    assert breaker.call(flaky_sync) == "ok"
    assert attempts == 3
    assert sleeps == []


def test_app_circuit_open_handler_and_auth_routes_return_503(monkeypatch):
    from fastapi.testclient import TestClient

    from src.backend.app import main as main_module
    from src.backend.app.routes import auth as auth_routes

    client = TestClient(main_module.app)

    monkeypatch.setenv("DOCUSAGE_ENV", "test")
    monkeypatch.setenv("QA_AUTH_BYPASS", "true")

    with patch.object(
        auth_routes,
        "resolve_or_provision_clerk_user",
        new_callable=AsyncMock,
        side_effect=CircuitOpenError("database", 12.2),
    ):
        resp = client.get("/auth/me", headers={"Authorization": f"Bearer {auth_routes.QA_BYPASS_TOKEN}"})

    assert resp.status_code == 503
    assert resp.headers.get("Retry-After") == "13"
    body = resp.json()
    assert body["error_code"] == "CIRCUIT_OPEN"
    assert body["dependency"] == "database"
    assert body["retry_after_seconds"] == pytest.approx(12.2)
    assert "database" in body["detail"]

    fake_user = SimpleNamespace(
        id="user-1",
        email="u@example.com",
        name="User",
        org_id="org-1",
        role="admin",
        priority=100,
        is_admin=True,
        is_personal_workspace=False,
    )
    with (
        patch.object(auth_routes, "resolve_or_provision_clerk_user", new_callable=AsyncMock, return_value=fake_user),
        patch.object(
            auth_routes,
            "fetch_user_full_profile",
            new_callable=AsyncMock,
            side_effect=CircuitOpenError("database", 5.0),
        ),
    ):
        resp_profile = client.get(
            "/auth/profile",
            headers={"Authorization": f"Bearer {auth_routes.QA_BYPASS_TOKEN}"},
        )

    assert resp_profile.status_code == 503
    assert resp_profile.headers.get("Retry-After") == "5"
    assert resp_profile.json()["error_code"] == "CIRCUIT_OPEN"


def test_circuit_breaker_cursor_does_not_retry_or_trip_on_unique_violation():
    import psycopg2
    from src.backend.app.utils.db import CircuitBreakerCursor

    breaker = get_circuit_breaker("database")
    breaker.reset()

    raw_cursor = MagicMock()
    raw_cursor.execute.side_effect = [
        psycopg2.errors.UniqueViolation("duplicate key value violates unique constraint"),
        psycopg2.errors.InFailedSqlTransaction("current transaction is aborted"),
    ]
    guarded = CircuitBreakerCursor(raw_cursor)

    with pytest.raises(psycopg2.errors.UniqueViolation):
        guarded.execute("INSERT INTO policies (org_id, name) VALUES (%s, %s)", ("org-1", "Dup"))

    assert raw_cursor.execute.call_count == 1
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0
