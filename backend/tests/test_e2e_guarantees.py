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


def _assert_circuit_breaker_lifecycle(breaker_cls, open_exc_cls, clock):
    """Helper for Package F: verify CLOSED -> OPEN -> HALF_OPEN (1 trial) -> CLOSED."""
    breaker = breaker_cls(failure_threshold=3, recovery_timeout_seconds=30.0, clock=clock)
    assert breaker.state == "CLOSED"

    for _ in range(3):
        with pytest.raises(RuntimeError):
            breaker.call(lambda: (_ for _ in ()).throw(RuntimeError("upstream 503")))

    assert breaker.state == "OPEN"
    with pytest.raises(open_exc_cls) as exc_info:
        breaker.call(lambda: "should_not_run")
    assert "CIRCUIT_OPEN" in str(exc_info.value)

    # Advance clock past cooldown -> HALF_OPEN allows 1 trial request and recovers to CLOSED
    clock.advance(31.0)
    assert breaker.state == "HALF_OPEN"
    assert breaker.call(lambda: "ok") == "ok"
    assert breaker.state == "CLOSED"


def test_circuit_breaker_opens_fails_fast_and_recovers_after_cooldown():
    """Package F guarantee: CLOSED -> OPEN (CIRCUIT_OPEN) -> HALF_OPEN (1 trial) -> CLOSED."""
    cb_mod = pytest.importorskip(
        "src.backend.app.services.circuit_breaker",
        reason="Waiting for Package F (circuit breaker) to merge into integration",
    )
    assert cb_mod is not None
    # Once Package F merges, wire _assert_circuit_breaker_lifecycle to the exact class/API.


# ---------------------------------------------------------------------------
# Package G Template: Platform-funded vs BYOK Workspace Quotas
# ---------------------------------------------------------------------------


def _assert_platform_quota_vs_byok(quota_service, platform_org_id: str, byok_org_id: str):
    """Helper for Package G: platform-funded throttles with 'available again at'; BYOK bypasses."""
    result = quota_service.check_and_consume(org_id=platform_org_id, tokens=100)
    assert result.allowed is False
    assert "available again at" in (result.detail or "").lower()

    byok_result = quota_service.check_and_consume(org_id=byok_org_id, tokens=100)
    assert byok_result.allowed is True


def test_platform_funded_workspace_throttled_while_byok_bypasses_platform_quotas():
    """Package G guarantee: platform-funded RPM/TPD/concurrency throttle vs BYOK bypass."""
    quota_mod = pytest.importorskip(
        "src.backend.app.services.workspace_quota",
        reason="Waiting for Package G (workspace quotas) to merge into integration",
    )
    assert quota_mod is not None
    # Once Package G merges, wire _assert_platform_quota_vs_byok to the exact service/API.
