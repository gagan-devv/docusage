import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from src.backend.agents.analyzer import (
    ContractAnalysisEngine,
    fetch_contract_metadata,
    fetch_policy_rules,
)
from src.backend.agents.checkpointer import (
    CheckpointCorruptedError,
    CheckpointStoreError,
    PostgresCheckpointSaver,
    StrictJsonPlusSerializer,
    create_postgres_checkpointer,
)
from src.backend.app.main import app
from src.backend.app.routes.auth import get_current_user
from src.backend.app.services.crag import CRAGCitation, CRAGFinding
from src.backend.app.services.rbac import CurrentUser

client = TestClient(app)

TEST_ORG_ID = "11111111-1111-1111-1111-111111111111"
TEST_USER = CurrentUser(
    id="00000000-0000-0000-0000-000000000001",
    email="admin@docusage.ai",
    name="Admin User",
    org_id=TEST_ORG_ID,
    role="Partner",
    priority=100,
    is_admin=True,
)


def _sample_findings():
    return [
        CRAGFinding(
            rule_name="Liability Cap",
            status="DEVIATION",
            confidence_score=0.92,
            retrieval_grade="CORRECT",
            citations=[
                CRAGCitation(
                    chunk_id=1,
                    chunk_index=0,
                    exact_quote="Liability is unlimited.",
                    section_reference="Section 8.1",
                    relevance_score=0.95,
                )
            ],
            rationale="Uncapped liability exceeds policy limit.",
            suggested_redline="Cap liability at 12 months fees.",
        )
    ]


def test_checkpointer_persists_hitl_pause_and_resumes_across_engine_restart():
    """Verify HITL pause state persists in checkpointer and resumes across a new engine instance."""
    shared_backing_store = MemorySaver()
    saver_1 = PostgresCheckpointSaver(shared_backing_store)
    saver_2 = PostgresCheckpointSaver(shared_backing_store)

    contract_id = str(uuid.uuid4())
    thread_id = f"persist-{uuid.uuid4()}"

    with (
        patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=[{"name": "Liability Cap", "query": "liability", "threshold": 0.5}]),
        patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": contract_id, "name": "MSA.pdf", "metadata": {}}),
        patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata", return_value=[{"id": 1, "text": "Liability is unlimited."}]),
        patch("src.backend.agents.analyzer.execute_crag_audit_pipeline", new_callable=AsyncMock, return_value=_sample_findings()),
        patch("src.backend.agents.analyzer.persist_eval_metric"),
        patch("src.backend.agents.analyzer.track_contract_evaluation"),
        patch("src.backend.agents.analyzer.persist_thread_state"),
    ):
        engine_1 = ContractAnalysisEngine(checkpointer=saver_1)
        pause_result = engine_1.start_review(contract_id=contract_id, policy_id=1, thread_id=thread_id)
        assert pause_result["is_interrupted"] is True
        assert "human_review" in pause_result["next_step"]

        # Simulate process restart: brand-new ContractAnalysisEngine with new wrapper over same persistent store
        engine_2 = ContractAnalysisEngine(checkpointer=saver_2)
        loaded = engine_2.get_state(thread_id)
        assert loaded is not None
        assert loaded["is_interrupted"] is True
        assert loaded["state"]["contract_id"] == contract_id

        resumed = engine_2.submit_human_decision(
            thread_id=thread_id,
            action="approve",
            feedback="Approved after restart",
        )
        assert resumed["is_interrupted"] is False
        assert resumed["state"]["status"] == "APPROVED_BY_LEGAL"


def test_checkpointer_outage_fails_closed_with_503_no_memory_fallback():
    """Verify checkpointer errors never fall back to MemorySaver and routes return 503 Retry-After: 5."""
    # 1. Engine without explicit checkpointer must fail closed
    with pytest.raises(CheckpointStoreError):
        ContractAnalysisEngine()

    # 2. create_postgres_checkpointer must fail closed on DB outage (no MemorySaver fallback)
    with patch("src.backend.agents.checkpointer.ConnectionPool", side_effect=OSError("postgres unreachable")):
        with pytest.raises(CheckpointStoreError):
            create_postgres_checkpointer("postgresql://docusage:pass@localhost:5432/docusage")

    # 3. Underlying saver DB failure must raise CheckpointStoreError
    broken_saver = MagicMock()
    broken_saver.get_tuple.side_effect = RuntimeError("connection reset by peer")
    wrapper = PostgresCheckpointSaver(broken_saver)
    with pytest.raises(CheckpointStoreError):
        wrapper.get_tuple({"configurable": {"thread_id": "t-1"}})

    # 4. Corrupt serialized payload must raise CheckpointCorruptedError (never return None)
    serde = StrictJsonPlusSerializer()
    assert serde.pickle_fallback is False
    with pytest.raises(CheckpointCorruptedError):
        serde.loads_typed(("json", b"{not-valid-json"))

    # 5. FastAPI routes must return 503 with Retry-After: 5 when checkpointer is unavailable
    prev_engine = getattr(app.state, "analysis_engine", None)
    app.state.analysis_engine = None
    app.dependency_overrides[get_current_user] = lambda: TEST_USER
    try:
        cid = str(uuid.uuid4())
        with patch("src.backend.app.routes.auth.check_contract_access", new_callable=AsyncMock, return_value=True):
            resp = client.post(f"/contracts/{cid}/graph/start/1")
            assert resp.status_code == 503
            assert resp.headers.get("Retry-After") == "5"

        failing_engine = MagicMock()
        failing_engine.aget_state = AsyncMock(side_effect=CheckpointStoreError("pool exhausted"))
        app.state.analysis_engine = failing_engine
        resp2 = client.get("/contracts/graph/thread-outage-1")
        assert resp2.status_code == 503
        assert resp2.headers.get("Retry-After") == "5"
    finally:
        app.state.analysis_engine = prev_engine
        app.dependency_overrides.clear()
