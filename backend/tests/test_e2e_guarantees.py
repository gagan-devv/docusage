"""End-to-end guarantee tests for DocuSage.

Covers:
1. Failed audit cannot be approved (active on current integration branch):
   - Retrieval failure -> FAILED, risk_score=None, compliance_score=None,
     awaiting_human_decision=False, failure_reason populated, and
     POST /contracts/graph/{thread_id}/review (proxied as /api/contracts/...)
     with action='approve' is rejected with 409.
   - Missing provider / audit error -> same fail-closed guarantees and 409 on approve.
   - Zero findings -> same fail-closed guarantees and 409 on approve.
2. Package F (Circuit Breaker) test template (skipped via pytest.importorskip until F merges).
3. Package G (Platform-funded vs BYOK Workspace Quotas) test template (skipped via pytest.importorskip until G merges).
"""

import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from src.backend.agents.analyzer import ContractAnalysisEngine
from src.backend.agents.checkpointer import PostgresCheckpointSaver
from src.backend.app.main import app
from src.backend.app.routes.auth import get_current_user
from src.backend.app.services.rbac import CurrentUser

client = TestClient(app)

ORG_A = "11111111-1111-1111-1111-111111111111"
USER_ORG_A = CurrentUser(
    id="00000000-0000-0000-0000-000000000001",
    email="counsel@docusage.ai",
    name="Counsel A",
    org_id=ORG_A,
    role="Partner",
    priority=100,
    is_admin=True,
)


def _start_failed_audit_and_assert_cannot_approve(
    *,
    contract_id: str,
    expected_error_code: str,
    expected_reason_substr: str,
    retrieve_side_effect=None,
    crag_side_effect=None,
    crag_return_value=None,
):
    """Run a failing audit through FastAPI routes and verify fail-closed + 409 on approve."""
    engine = ContractAnalysisEngine(checkpointer=PostgresCheckpointSaver(MemorySaver()))
    prev_engine = getattr(app.state, "analysis_engine", None)
    app.state.analysis_engine = engine
    app.dependency_overrides[get_current_user] = lambda: USER_ORG_A

    retrieve_kwargs = (
        {"side_effect": retrieve_side_effect}
        if retrieve_side_effect is not None
        else {"return_value": [{"id": 1, "text": "Limitation of liability clause."}]}
    )
    if crag_side_effect is not None:
        crag_patch = patch(
            "src.backend.agents.analyzer.execute_crag_audit_pipeline",
            new_callable=AsyncMock,
            side_effect=crag_side_effect,
        )
    else:
        crag_patch = patch(
            "src.backend.agents.analyzer.execute_crag_audit_pipeline",
            new_callable=AsyncMock,
            return_value=crag_return_value if crag_return_value is not None else [],
        )

    try:
        with (
            patch("src.backend.agents.analyzer.settings.enable_multi_vector", False),
            patch(
                "src.backend.agents.analyzer.fetch_policy_rules",
                return_value=[{"name": "Liability Cap", "query": "liability", "threshold": 0.5}],
            ),
            patch(
                "src.backend.agents.analyzer.fetch_contract_metadata",
                return_value={"contract_id": contract_id, "name": "MSA.pdf", "metadata": {}},
            ),
            patch(
                "src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata",
                **retrieve_kwargs,
            ),
            crag_patch,
            patch("src.backend.agents.analyzer.persist_eval_metric"),
            patch("src.backend.agents.analyzer.track_contract_evaluation"),
            patch("src.backend.agents.analyzer.persist_thread_state"),
            patch(
                "src.backend.app.routes.auth.check_contract_access",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch(
                "src.backend.app.routes.contracts.check_contract_access",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch("src.backend.app.routes.contracts._lookup_thread_record", return_value=None),
        ):
            start_resp = client.post(f"/contracts/{contract_id}/graph/start/1")
            assert start_resp.status_code == 200
            data = start_resp.json()
            thread_id = data["thread_id"]

            assert data["status"] == "FAILED"
            assert data["is_interrupted"] is False
            assert data["awaiting_human_decision"] is False
            assert data["error_code"] == expected_error_code
            assert expected_reason_substr in (data["failure_reason"] or "")

            state = data["state"]
            assert state["status"] == "FAILED"
            assert state["risk_score"] is None
            assert state["compliance_score"] is None
            assert state["awaiting_human_decision"] is False
            assert expected_reason_substr in (state["failure_reason"] or "")

            # Attempting to approve when DB record is absent (checkpointer fallback) -> 409
            with patch(
                "src.backend.app.routes.contracts._lock_and_fetch_thread_for_review",
                return_value=None,
            ):
                approve_resp = client.post(
                    f"/contracts/graph/{thread_id}/review",
                    json={"action": "approve", "feedback": "Force approve"},
                )
            assert approve_resp.status_code in (400, 409)
            assert approve_resp.status_code == 409

            # Attempting to approve when DB record reflects FAILED -> 409
            with patch(
                "src.backend.app.routes.contracts._lock_and_fetch_thread_for_review",
                return_value={
                    "contract_id": contract_id,
                    "org_id": ORG_A,
                    "status": "FAILED",
                },
            ):
                approve_db_resp = client.post(
                    f"/contracts/graph/{thread_id}/review",
                    json={"action": "approve", "feedback": "Force approve"},
                )
            assert approve_db_resp.status_code in (400, 409)
            assert approve_db_resp.status_code == 409

            # Thread state must remain FAILED and never transition to APPROVED_BY_LEGAL
            status_resp = client.get(f"/contracts/graph/{thread_id}")
            assert status_resp.status_code == 200
            assert status_resp.json()["status"] == "FAILED"
            assert status_resp.json()["state"]["status"] == "FAILED"
    finally:
        app.state.analysis_engine = prev_engine
        app.dependency_overrides.clear()


def test_failed_audit_retrieval_error_cannot_be_approved():
    """Retrieval failure marks audit FAILED with null scores and rejects approve with 409."""
    _start_failed_audit_and_assert_cannot_approve(
        contract_id=str(uuid.uuid4()),
        expected_error_code="RETRIEVAL_ERROR",
        expected_reason_substr="pgvector unavailable",
        retrieve_side_effect=RuntimeError("pgvector unavailable"),
    )


def test_failed_audit_missing_provider_cannot_be_approved():
    """Missing LLM provider marks audit FAILED with null scores and rejects approve with 409."""
    _start_failed_audit_and_assert_cannot_approve(
        contract_id=str(uuid.uuid4()),
        expected_error_code="AUDIT_ERROR",
        expected_reason_substr="Missing LLM provider",
        crag_side_effect=ValueError("Missing LLM provider API key"),
    )


def test_failed_audit_zero_findings_cannot_be_approved():
    """Empty findings from CRAG pipeline fails closed as FAILED and rejects approve with 409."""
    _start_failed_audit_and_assert_cannot_approve(
        contract_id=str(uuid.uuid4()),
        expected_error_code="AUDIT_ERROR",
        expected_reason_substr="produced no findings",
        crag_return_value=[],
    )


# ---------------------------------------------------------------------------
# Package F Template: Circuit Breaker (enabled once Package F merges)
# ---------------------------------------------------------------------------


def test_circuit_breaker_opens_fails_fast_and_recovers_after_cooldown():
    """Package F guarantee: CLOSED -> OPEN (CIRCUIT_OPEN) -> HALF_OPEN (1 trial) -> CLOSED."""
    from src.backend.app.services.circuit_breaker import (
        CircuitBreaker,
        CircuitOpenError,
        CircuitState,
    )

    now = [100.0]
    breaker = CircuitBreaker(
        "llm",
        failure_threshold=3,
        cooldown_seconds=30.0,
        max_retries=0,
        clock_fn=lambda: now[0],
        sleep_fn=lambda _: None,
    )
    assert breaker.state == CircuitState.CLOSED

    def _boom():
        raise RuntimeError("upstream 503")

    for _ in range(3):
        with pytest.raises(RuntimeError):
            breaker.call(_boom)

    assert breaker.state == CircuitState.OPEN
    with pytest.raises(CircuitOpenError) as exc_info:
        breaker.call(lambda: "should_not_run")
    assert exc_info.value.error_code == "CIRCUIT_OPEN"

    now[0] += 31.0
    observed_state_during_trial = []

    def _trial():
        observed_state_during_trial.append(breaker.state)
        return "ok"

    assert breaker.call(_trial) == "ok"
    assert observed_state_during_trial == [CircuitState.HALF_OPEN]
    assert breaker.state == CircuitState.CLOSED


def test_platform_funded_workspace_throttled_while_byok_bypasses_platform_quotas(monkeypatch):
    """Package G guarantee: platform-funded RPM/TPD/concurrency throttle vs BYOK bypass."""
    from src.backend.app.config import settings
    from src.backend.app.services.rate_limiter import (
        FundingMode,
        RateLimitExceededError,
        RateLimiter,
    )

    monkeypatch.setattr(settings, "platform_rpm_limit_workspace", 1)
    monkeypatch.setattr(settings, "platform_rpm_limit_user", 10)
    limiter = RateLimiter()
    limiter._use_redis = False

    # Platform-funded workspace is throttled after 1 RPM with 'available again at'
    limiter.check_and_consume_request(
        funding_mode=FundingMode.PLATFORM,
        workspace_id="ws-platform",
        user_id="user-1",
    )
    with pytest.raises(RateLimitExceededError) as exc_info:
        limiter.check_and_consume_request(
            funding_mode=FundingMode.PLATFORM,
            workspace_id="ws-platform",
            user_id="user-1",
        )
    assert exc_info.value.error_code == "RATE_LIMIT_EXCEEDED"
    assert "available again at" in str(exc_info.value).lower()

    # BYOK workspace is not subject to platform RPM/TPD quotas
    for _ in range(5):
        limiter.check_and_consume_request(
            funding_mode=FundingMode.BYOK,
            workspace_id="ws-byok",
            user_id="user-1",
        )


def test_platform_funded_workspace_with_platform_key_not_blocked_as_unconfigured(monkeypatch):
    """Platform-funded workspace with platform env key passes readiness and runs audit."""
    from src.backend.app.services.crag import CRAGFinding
    from src.backend.app.services.provider_manager import evaluate_provider_readiness

    monkeypatch.setenv("OPENAI_API_KEY", "sk-platform-e2e")
    readiness = evaluate_provider_readiness(
        provider="openai",
        has_api_key=False,
        funding_mode="platform",
    )
    assert readiness["is_configured"] is True
    assert readiness["missing_credentials"] is False

    engine = ContractAnalysisEngine(checkpointer=PostgresCheckpointSaver(MemorySaver()))
    cid = str(uuid.uuid4())
    thread_id = "test-platform-ready-e2e"

    with (
        patch("src.backend.agents.analyzer.settings.enable_multi_vector", False),
        patch(
            "src.backend.agents.analyzer.fetch_policy_rules",
            return_value=[{"name": "Liability Cap", "query": "liability", "threshold": 0.5}],
        ),
        patch(
            "src.backend.agents.analyzer.fetch_contract_metadata",
            return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}},
        ),
        patch(
            "src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata",
            return_value=[{"id": 1, "text": "Liability is capped at 12 months fees."}],
        ),
        patch(
            "src.backend.agents.analyzer.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "openai",
                "selected_llm": "gpt-4o",
                "has_api_key": False,
                "funding_mode": "platform",
                **readiness,
            },
        ),
        patch(
            "src.backend.agents.analyzer.execute_crag_audit_pipeline",
            new_callable=AsyncMock,
            return_value=[
                CRAGFinding(
                    rule_name="Liability Cap",
                    status="SATISFIED",
                    rationale="Liability is capped.",
                    confidence_score=0.95,
                    citations=[],
                )
            ],
        ) as mock_crag,
        patch("src.backend.agents.analyzer.persist_eval_metric"),
        patch("src.backend.agents.analyzer.track_contract_evaluation"),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        result = engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id, org_id=ORG_A)

    mock_crag.assert_awaited_once()
    assert result["status"] != "FAILED"
    assert result["error_code"] is None
