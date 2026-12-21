import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from src.backend.agents.analyzer import (
    ContractAnalysisEngine,
    ContractNotFoundError,
    PolicyNotFoundError,
    ThreadAlreadyFinalizedError,
    fetch_contract_metadata,
    fetch_policy_rules,
)
from src.backend.agents.checkpointer import PostgresCheckpointSaver
from src.backend.app.main import app
from src.backend.app.routes.auth import get_current_user
from src.backend.app.services.crag import CRAGCitation, CRAGFinding, CRAGAuditError
from src.backend.app.services.rbac import CurrentUser

client = TestClient(app)

ORG_A = "11111111-1111-1111-1111-111111111111"
ORG_B = "22222222-2222-2222-2222-222222222222"

USER_ORG_A = CurrentUser(
    id="00000000-0000-0000-0000-000000000001",
    email="admin@docusage.ai",
    name="Admin A",
    org_id=ORG_A,
    role="Partner",
    priority=100,
    is_admin=True,
)
USER_ORG_B = CurrentUser(
    id="00000000-0000-0000-0000-000000000002",
    email="counsel@other.ai",
    name="Counsel B",
    org_id=ORG_B,
    role="Associate",
    priority=40,
    is_admin=False,
)


def _deviation_finding(rule_name="Liability Cap", quote="Liability is unlimited."):
    return CRAGFinding(
        rule_name=rule_name,
        status="DEVIATION",
        confidence_score=0.92,
        retrieval_grade="CORRECT",
        citations=[
            CRAGCitation(
                chunk_id=1,
                chunk_index=0,
                exact_quote=quote,
                section_reference="Section 8.1",
                relevance_score=0.95,
            )
        ],
        rationale="Uncapped liability exceeds policy threshold.",
        suggested_redline="Cap liability at 12 months fees.",
    )


def _waived_finding(rule_name="Liability Cap", quote="Waived Section 8.1 quote"):
    return CRAGFinding(
        rule_name=rule_name,
        status="WAIVED_BY_COUNSEL",
        confidence_score=0.95,
        retrieval_grade="CORRECT",
        citations=[
            CRAGCitation(
                chunk_id=1,
                chunk_index=0,
                exact_quote=quote,
                section_reference="Section 8.1",
                relevance_score=0.98,
            )
        ],
        rationale="Waived by legal counsel.",
        suggested_redline=None,
    )


def _mock_graph_io(contract_id, findings=None):
    if findings is None:
        findings = [_deviation_finding()]
    return (
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[{"name": "Liability Cap", "query": "liability", "threshold": 0.5}]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": str(contract_id), "name": "Contract.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=[{"id": 1, "text": "Liability is unlimited."}]),
        patch("src.backend.agents.analyzer.execute_crag_audit_pipeline", new_callable=AsyncMock, return_value=findings),
        patch("src.backend.agents.analyzer.persist_eval_metric"),
        patch("src.backend.agents.analyzer.track_contract_evaluation"),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    )


def test_graph_pauses_at_human_review_when_deviations_detected():
    """Verify that detected contract risk causes graph to interrupt before human_review."""
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = "test-thread-pause-001"

    p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid)
    with p1, p2, p3, p4, p5, p6, p7:
        result = engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id)

    assert result["is_interrupted"] is True
    assert "human_review" in result["next_step"]
    assert result["state"]["status"] == "audited"
    assert result["state"]["iteration_count"] == 1


def test_graph_resumes_on_human_approval():
    """Verify that human approval routes through finalize to approved state."""
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = "test-thread-approve-002"

    p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid)
    with p1, p2, p3, p4, p5, p6, p7:
        engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id)
        resume_result = engine.submit_human_decision(
            thread_id=thread_id,
            action="approve",
            feedback="Risk accepted by legal counsel",
        )

    assert resume_result["is_interrupted"] is False
    assert len(resume_result["next_step"]) == 0
    assert resume_result["state"]["status"] == "APPROVED_BY_LEGAL"
    assert resume_result["state"]["human_action"] == "approve"


def test_graph_resumes_on_human_rejection():
    """Verify that human rejection routes through finalize to rejected state."""
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = "test-thread-reject-003"

    p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid)
    with p1, p2, p3, p4, p5, p6, p7:
        engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id)
        resume_result = engine.submit_human_decision(
            thread_id=thread_id,
            action="reject",
            feedback="Indemnity clause unacceptable",
        )

    assert resume_result["is_interrupted"] is False
    assert resume_result["state"]["status"] == "REJECTED_BY_LEGAL"
    assert resume_result["state"]["human_action"] == "reject"


def test_graph_iterative_refinement_loop():
    """Verify that 'revise' triggers the refinement loop back to auditor."""
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = "test-thread-revise-004"

    p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid)
    refine_out = {
        "findings": [_deviation_finding(quote="Updated quote")],
        "risk_score": 0.5,
        "counsel_notes": "Partially revised, still requires review.",
    }
    with p1, p2, p3, p4, p5, p6, p7, patch(
        "src.backend.agents.analyzer.refine_findings_with_feedback",
        new_callable=AsyncMock,
        return_value=refine_out,
    ):
        step1 = engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id)
        assert step1["is_interrupted"] is True
        initial_iter = step1["state"]["iteration_count"]

        step2 = engine.submit_human_decision(
            thread_id=thread_id,
            action="revise",
            feedback="Waived liability clause to 1x contract value",
        )

    assert step2["state"]["iteration_count"] > initial_iter
    assert step2["state"]["counsel_notes"] == "Partially revised, still requires review."


def test_graph_api_endpoints_full_lifecycle():
    """Verify FastAPI endpoints for starting review, querying status, and posting review."""
    cid = "00000000-0000-0000-0000-000000000500"
    engine = ContractAnalysisEngine(checkpointer=PostgresCheckpointSaver(MemorySaver()))
    prev_engine = getattr(app.state, "analysis_engine", None)
    app.state.analysis_engine = engine

    try:
        # Unauthenticated rejected
        assert client.post(f"/contracts/{cid}/graph/start/1").status_code == 401

        app.dependency_overrides[get_current_user] = lambda: USER_ORG_A
        p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid)
        with (
            p1, p2, p3, p4, p5, p6, p7,
            patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True),
            patch("src.backend.app.routes.contracts.check_contract_access", new_callable=AsyncMock, return_value=True),
            patch("src.backend.app.routes.contracts._lookup_thread_record", return_value=None),
            patch("src.backend.app.routes.contracts._lock_and_fetch_thread_for_review", return_value=None),
        ):
            start_resp = client.post(f"/contracts/{cid}/graph/start/1")
            assert start_resp.status_code == 200
            data = start_resp.json()
            thread_id = data["thread_id"]
            assert data["is_interrupted"] is True

            # Unauthenticated GET rejected
            app.dependency_overrides.clear()
            assert client.get(f"/contracts/graph/{thread_id}").status_code == 401

            app.dependency_overrides[get_current_user] = lambda: USER_ORG_A
            status_resp = client.get(f"/contracts/graph/{thread_id}")
            assert status_resp.status_code == 200
            status_data = status_resp.json()
            assert status_data["thread_id"] == thread_id
            assert status_data["is_interrupted"] is True

            review_payload = {"action": "approve", "feedback": "Approved via REST API test"}
            app.dependency_overrides.clear()
            assert client.post(f"/contracts/graph/{thread_id}/review", json=review_payload).status_code == 401

            app.dependency_overrides[get_current_user] = lambda: USER_ORG_A
            review_resp = client.post(f"/contracts/graph/{thread_id}/review", json=review_payload)
            assert review_resp.status_code == 200
            review_data = review_resp.json()
            assert review_data["is_interrupted"] is False
            assert review_data["state"]["status"] == "APPROVED_BY_LEGAL"
    finally:
        app.state.analysis_engine = prev_engine
        app.dependency_overrides.clear()


def test_graph_routes_enforce_rbac_and_reject_cross_tenant_thread_collision():
    """Verify RBAC on graph routes, thread_id validation, UUID generation, cross-tenant 409, and export errors."""
    cid_1 = "00000000-0000-0000-0000-000000000601"
    cid_2 = "00000000-0000-0000-0000-000000000602"
    engine = ContractAnalysisEngine(checkpointer=PostgresCheckpointSaver(MemorySaver()))
    prev_engine = getattr(app.state, "analysis_engine", None)
    app.state.analysis_engine = engine

    try:
        app.dependency_overrides[get_current_user] = lambda: USER_ORG_A
        with (
            patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True),
            patch("src.backend.app.routes.contracts.check_contract_access", new_callable=AsyncMock, return_value=True),
            patch("src.backend.app.routes.contracts._lookup_thread_record", return_value=None),
        ):
            # Invalid thread_id format -> 400
            bad_resp = client.post(f"/contracts/{cid_1}/graph/start/1?thread_id=bad%20thread!")
            assert bad_resp.status_code == 400

            # Omitted thread_id generates 128-bit UUID
            p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid_1)
            with p1, p2, p3, p4, p5, p6, p7:
                gen_resp = client.post(f"/contracts/{cid_1}/graph/start/1")
            assert gen_resp.status_code == 200
            generated_tid = gen_resp.json()["thread_id"]
            assert str(uuid.UUID(generated_tid)) == generated_tid

            # Start named thread on cid_1 / ORG_A
            with p1, p2, p3, p4, p5, p6, p7:
                named_resp = client.post(f"/contracts/{cid_1}/graph/start/1?thread_id=shared-thread-1")
            assert named_resp.status_code == 200

            # Cross-contract collision on same thread_id -> 409
            collision_resp = client.post(f"/contracts/{cid_2}/graph/start/1?thread_id=shared-thread-1")
            assert collision_resp.status_code == 409

        # Cross-tenant user denied RBAC on GET /graph/{thread_id} and POST /review -> 403
        app.dependency_overrides[get_current_user] = lambda: USER_ORG_B
        with (
            patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=False),
            patch("src.backend.app.routes.contracts.check_contract_access", new_callable=AsyncMock, return_value=False),
            patch("src.backend.app.routes.contracts._lookup_thread_record", return_value={"contract_id": cid_1, "org_id": ORG_A, "status": "audited"}),
            patch("src.backend.app.routes.contracts._lock_and_fetch_thread_for_review", return_value={"contract_id": cid_1, "org_id": ORG_A, "status": "audited"}),
        ):
            assert client.get("/contracts/graph/shared-thread-1").status_code == 403
            assert client.post("/contracts/graph/shared-thread-1/review", json={"action": "approve"}).status_code == 403
            assert client.post(f"/contracts/{cid_1}/analyze/1").status_code == 403

        # Export error mappings: ContractNotFoundError / PolicyNotFoundError -> 404, AuditIncompleteError -> 422
        app.dependency_overrides[get_current_user] = lambda: USER_ORG_A

        class AuditIncompleteError(Exception):
            pass

        with patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True):
            with patch("src.backend.app.services.export.generate_audit_json_data", new_callable=AsyncMock, side_effect=ContractNotFoundError("no contract")):
                assert client.get(f"/contracts/{cid_1}/export").status_code == 404
            with patch("src.backend.app.services.export.generate_audit_json_data", new_callable=AsyncMock, side_effect=PolicyNotFoundError("no policy")):
                assert client.get(f"/contracts/{cid_1}/export").status_code == 404
            with patch("src.backend.app.services.export.generate_audit_json_data", new_callable=AsyncMock, side_effect=AuditIncompleteError("pending")):
                assert client.get(f"/contracts/{cid_1}/export").status_code == 422
    finally:
        app.state.analysis_engine = prev_engine
        app.dependency_overrides.clear()


def test_submit_decision_rejects_already_finalized_thread_with_409_and_executes_human_review():
    """Verify already-finalized threads return 409 and human_review_node executes during resume."""
    cid = str(uuid.uuid4())
    thread_id = f"finalize-check-{uuid.uuid4()}"

    p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid)
    with p1, p2, p3, p4, p5, p6, p7, patch("src.backend.agents.analyzer.human_review_node", wraps=__import__("src.backend.agents.analyzer", fromlist=["human_review_node"]).human_review_node) as hr_spy:
        engine = ContractAnalysisEngine(checkpointer=PostgresCheckpointSaver(MemorySaver()))
        engine.start_review(contract_id=cid, policy_id=1, thread_id=thread_id)
        res = engine.submit_human_decision(thread_id=thread_id, action="approve", feedback="LGTM")
        assert res["state"]["status"] == "APPROVED_BY_LEGAL"
        assert hr_spy.call_count == 1

    # Second submission on finalized thread must raise ThreadAlreadyFinalizedError
    with pytest.raises(ThreadAlreadyFinalizedError):
        engine.submit_human_decision(thread_id=thread_id, action="reject", feedback="Too late")

    # Route-level 409 check with FOR UPDATE lock
    prev_engine = getattr(app.state, "analysis_engine", None)
    app.state.analysis_engine = engine
    app.dependency_overrides[get_current_user] = lambda: USER_ORG_A
    try:
        with (
            patch("src.backend.app.routes.contracts.check_contract_access", new_callable=AsyncMock, return_value=True),
            patch("src.backend.app.routes.contracts._lock_and_fetch_thread_for_review", return_value={"contract_id": cid, "org_id": ORG_A, "status": "APPROVED_BY_LEGAL"}),
        ):
            resp = client.post(f"/contracts/graph/{thread_id}/review", json={"action": "reject"})
            assert resp.status_code == 409
    finally:
        app.state.analysis_engine = prev_engine
        app.dependency_overrides.clear()


def test_refinement_preserves_prior_waivers_updates_citations_handles_max_iterations_and_sets_waived_status():
    """Verify missing policy/contract errors, FAILED terminal state, waiver preservation, citations, max_iterations=3, and WAIVED_BY_COUNSEL."""
    # 1. Missing policy raises PolicyNotFoundError (no hardcoded fallback)
    fake_cursor = MagicMock()
    fake_cursor.fetchone.return_value = None
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    with (
        patch("src.backend.agents.analyzer.get_db_connection", return_value=fake_conn),
        patch("src.backend.agents.analyzer.release_db_connection"),
    ):
        with pytest.raises(PolicyNotFoundError):
            fetch_policy_rules(9999)

    # 2. Missing contract raises ContractNotFoundError; valid contract includes contract_id
    cid = str(uuid.uuid4())
    with (
        patch("src.backend.agents.analyzer.get_db_connection", return_value=fake_conn),
        patch("src.backend.agents.analyzer.release_db_connection"),
    ):
        with pytest.raises(ContractNotFoundError):
            fetch_contract_metadata(cid)

    fake_cursor.fetchone.return_value = ("Master Services Agreement.pdf", {"region": "US"})
    with (
        patch("src.backend.agents.analyzer.get_db_connection", return_value=fake_conn),
        patch("src.backend.agents.analyzer.release_db_connection"),
    ):
        meta = fetch_contract_metadata(cid)
        assert meta["contract_id"] == cid
        assert meta["name"] == "Master Services Agreement.pdf"

    # 3. CRAG error transitions to terminal status="FAILED" with error populated
    engine_fail = ContractAnalysisEngine(checkpointer=MemorySaver())
    with (
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[{"name": "Liability Cap", "query": "liability", "threshold": 0.5}]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=[{"id": 1, "text": "Clause"}]),
        patch("src.backend.agents.analyzer.execute_crag_audit_pipeline", new_callable=AsyncMock, side_effect=CRAGAuditError("LLM timeout")),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        fail_res = engine_fail.start_review(contract_id=cid, policy_id=1, thread_id="fail-thread-1")
        assert fail_res["is_interrupted"] is False
        assert fail_res["state"]["status"] == "FAILED"
        assert "LLM timeout" in (fail_res["state"].get("error") or "")

    # 4. Multi-iteration refinement: preserves prior waivers, updates citations, doesn't inflate deviations,
    #    handles 3rd revise (iteration_count == 3 when max_iterations == 3), and finalizes as WAIVED_BY_COUNSEL
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    two_findings = [
        _deviation_finding(rule_name="Liability Cap", quote="Initial Liability Quote"),
        _deviation_finding(rule_name="Governing Law", quote="Initial Law Quote"),
    ]
    iter2_refine = {
        "findings": [
            _waived_finding(rule_name="Liability Cap", quote="Waived Liability Citation"),
            _deviation_finding(rule_name="Governing Law", quote="Initial Law Quote"),
        ],
        "risk_score": 0.5,
        "counsel_notes": "Waived liability cap.",
    }
    iter3_refine = {
        "findings": [
            _waived_finding(rule_name="Liability Cap", quote="Waived Liability Citation"),
            _deviation_finding(rule_name="Governing Law", quote="Revised Law Citation"),
        ],
        "risk_score": 0.5,
        "counsel_notes": "Clarified governing law.",
    }
    iter4_refine = {
        "findings": [
            _waived_finding(rule_name="Liability Cap", quote="Waived Liability Citation"),
            _waived_finding(rule_name="Governing Law", quote="Waived Law Citation"),
        ],
        "risk_score": 0.0,
        "counsel_notes": "All deviations waived.",
    }

    with (
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[
            {"name": "Liability Cap", "query": "liability", "threshold": 0.5},
            {"name": "Governing Law", "query": "governing law", "threshold": 0.5},
        ]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=[{"id": 1, "text": "Clause"}]),
        patch("src.backend.agents.analyzer.execute_crag_audit_pipeline", new_callable=AsyncMock, return_value=two_findings),
        patch("src.backend.agents.analyzer.refine_findings_with_feedback", new_callable=AsyncMock, side_effect=[iter2_refine, iter3_refine, iter4_refine]),
        patch("src.backend.agents.analyzer.persist_eval_metric"),
        patch("src.backend.agents.analyzer.track_contract_evaluation"),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        s1 = engine.start_review(contract_id=cid, policy_id=1, thread_id="refine-3x-thread")
        assert s1["state"]["iteration_count"] == 1
        assert s1["is_interrupted"] is True

        # 1st revise (iteration_count == 1 -> 2)
        s2 = engine.submit_human_decision("refine-3x-thread", action="revise", feedback="Waive liability cap")
        assert s2["state"]["iteration_count"] == 2
        assert s2["is_interrupted"] is True
        # WAIVED_BY_COUNSEL must NOT inflate deviations
        assert all(d["status"] != "WAIVED_BY_COUNSEL" for d in s2["state"]["deviations"])
        assert len(s2["state"]["deviations"]) == 1
        # Citations updated after refinement
        assert any(c["exact_quote"] == "Waived Liability Citation" for c in s2["state"]["citations"])
        # human_action / human_feedback cleared after consumption
        assert s2["state"]["human_action"] is None
        assert s2["state"]["human_feedback"] is None

        # 2nd revise (iteration_count == 2 -> 3)
        s3 = engine.submit_human_decision("refine-3x-thread", action="revise", feedback="Update governing law")
        assert s3["state"]["iteration_count"] == 3
        assert s3["is_interrupted"] is True
        # Prior waiver preserved
        assert any(f["rule_name"] == "Liability Cap" and f["status"] == "WAIVED_BY_COUNSEL" for f in s3["state"]["crag_findings"])

        # 3rd revise (iteration_count == 3 == max_iterations) must NOT be dropped!
        s4 = engine.submit_human_decision("refine-3x-thread", action="revise", feedback="Waive governing law too")
        assert s4["state"]["iteration_count"] == 4
        assert s4["is_interrupted"] is False
        assert s4["state"]["status"] == "WAIVED_BY_COUNSEL"
        assert s4["state"]["counsel_notes"] == "All deviations waived."


def test_canonical_status_shape_and_fail_closed_error_propagation():
    """Verify canonical status/error shape on retrieval failure, empty findings, and human review."""
    cid = str(uuid.uuid4())
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())

    # 1. Retrieval failure -> FAILED, risk_score=None, compliance_score=None, RETRIEVAL_ERROR, awaiting_human_decision=False
    with (
        patch("src.backend.agents.analyzer.settings.enable_multi_vector", False),
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[{"name": "Cap", "query": "cap", "threshold": 0.5}]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", side_effect=RuntimeError("pgvector down")),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        res = engine.start_review(contract_id=cid, policy_id=1, thread_id="fail-retrieval-1")

    assert res["status"] == "FAILED"
    assert res["is_interrupted"] is False
    assert res["awaiting_human_decision"] is False
    assert res["error_code"] == "RETRIEVAL_ERROR"
    assert "pgvector down" in (res["failure_reason"] or "")
    assert res["state"]["status"] == "FAILED"
    assert res["state"]["risk_score"] is None
    assert res["state"]["compliance_score"] is None
    assert res["state"]["awaiting_human_decision"] is False
    assert res["state"]["error_code"] == "RETRIEVAL_ERROR"
    assert "pgvector down" in (res["state"]["failure_reason"] or "")

    # 2. Empty findings (0 findings) must fail closed, never report compliance 100%
    with (
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[{"name": "Cap", "query": "cap", "threshold": 0.5}]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=[{"id": 1, "text": "Clause"}]),
        patch("src.backend.agents.analyzer.execute_crag_audit_pipeline", new_callable=AsyncMock, return_value=[]),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        empty_res = engine.start_review(contract_id=cid, policy_id=1, thread_id="empty-findings-1")

    assert empty_res["status"] == "FAILED"
    assert empty_res["awaiting_human_decision"] is False
    assert empty_res["state"]["risk_score"] is None
    assert empty_res["state"]["compliance_score"] is None
    assert empty_res["error_code"] == "AUDIT_ERROR"

    # 3. Valid deviation -> AWAITING_HUMAN_DECISION with awaiting_human_decision=True
    p1, p2, p3, p4, p5, p6, p7 = _mock_graph_io(cid)
    with p1, p2, p3, p4, p5, p6, p7:
        pause_res = engine.start_review(contract_id=cid, policy_id=1, thread_id="awaiting-human-1")

    assert pause_res["status"] == "AWAITING_HUMAN_DECISION"
    assert pause_res["is_interrupted"] is True
    assert pause_res["awaiting_human_decision"] is True
    assert pause_res["failure_reason"] is None
    assert pause_res["error_code"] is None
    assert pause_res["state"]["awaiting_human_decision"] is True
    assert pause_res["state"]["risk_score"] is not None
    assert pause_res["state"]["compliance_score"] is not None
