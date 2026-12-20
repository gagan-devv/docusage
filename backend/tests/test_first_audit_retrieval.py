import uuid
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import MemorySaver

from src.backend.agents.analyzer import ContractAnalysisEngine
from src.backend.app.config import settings
from src.backend.app.services.crag import (
    CRAGCitation,
    CRAGEvaluationResult,
    CRAGFinding,
)


def _sample_rules():
    return [
        {"name": "Liability Cap", "query": "limitation of liability cap", "threshold": 0.8},
        {"name": "Termination Notice", "query": "termination for convenience notice", "threshold": 0.8},
    ]


def test_single_retrieval_per_rule_when_enable_multi_vector_is_true():
    """Verify retriever_node + execute_crag_audit_pipeline only retrieve ONCE per rule when enable_multi_vector=True."""
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = f"test-single-retrieval-mv-{cid}"
    rules = _sample_rules()

    mock_mv = AsyncMock()
    mock_mv.retrieve_clauses.return_value = [
        {
            "id": str(uuid.uuid4()),
            "text": "Total liability shall not exceed 1x annual fees.",
            "section_header": "Section 8",
        }
    ]

    async def fake_grade(rule, chunks, org_id=None):
        return CRAGEvaluationResult(
            rule_name=rule["name"],
            retrieval_grade="CORRECT",
            confidence=0.95,
            relevant_chunk_indices=[0],
        )

    async def fake_audit(rule, chunks, eval_result, contract_metadata=None, org_id=None):
        return CRAGFinding(
            rule_name=rule["name"],
            status="SATISFIED",
            confidence_score=0.95,
            citations=[
                CRAGCitation(
                    chunk_index=0,
                    exact_quote="Total liability shall not exceed 1x annual fees.",
                )
            ],
            rationale="Compliant.",
        )

    with patch.object(settings, "enable_multi_vector", True), \
         patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=rules), \
         patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}), \
         patch("src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata") as mock_rag, \
         patch("src.backend.app.services.multi_vector_retriever.multi_vector_retriever", mock_mv), \
         patch("src.backend.app.services.crag.grade_retrieval_quality", side_effect=fake_grade), \
         patch("src.backend.app.services.crag.audit_covenant_crag", side_effect=fake_audit), \
         patch("src.backend.agents.analyzer.persist_eval_metric"), \
         patch("src.backend.agents.analyzer.track_contract_evaluation"), \
         patch("src.backend.agents.analyzer.persist_thread_state"):
        result = engine.start_review(contract_id=cid, policy_id=42, thread_id=thread_id)

    assert len(result["state"]["crag_findings"]) == len(rules)
    mock_rag.assert_not_called()
    assert mock_mv.retrieve_clauses.await_count == len(rules)


def test_single_retrieval_per_rule_when_enable_multi_vector_is_false():
    """Verify single-vector retrieval runs once per rule and multi_vector_retriever is skipped when enable_multi_vector=False."""
    engine = ContractAnalysisEngine(checkpointer=MemorySaver())
    cid = str(uuid.uuid4())
    thread_id = f"test-single-retrieval-sv-{cid}"
    rules = _sample_rules()

    mock_mv = AsyncMock()

    async def fake_grade(rule, chunks, org_id=None):
        return CRAGEvaluationResult(
            rule_name=rule["name"],
            retrieval_grade="CORRECT",
            confidence=0.95,
            relevant_chunk_indices=[0],
        )

    async def fake_audit(rule, chunks, eval_result, contract_metadata=None, org_id=None):
        return CRAGFinding(
            rule_name=rule["name"],
            status="SATISFIED",
            confidence_score=0.95,
            citations=[
                CRAGCitation(
                    chunk_index=0,
                    exact_quote="Total liability shall not exceed 1x annual fees.",
                )
            ],
            rationale="Compliant.",
        )

    with patch.object(settings, "enable_multi_vector", False), \
         patch("src.backend.agents.analyzer.fetch_policy_rules", return_value=rules), \
         patch("src.backend.agents.analyzer.fetch_contract_metadata", return_value={"contract_id": cid, "name": "MSA.pdf", "metadata": {}}), \
         patch(
             "src.backend.agents.analyzer.retrieve_relevant_chunks_with_metadata",
             return_value=[{"id": 1, "text": "Total liability shall not exceed 1x annual fees."}],
         ) as mock_rag, \
         patch("src.backend.app.services.multi_vector_retriever.multi_vector_retriever", mock_mv), \
         patch("src.backend.app.services.crag.grade_retrieval_quality", side_effect=fake_grade), \
         patch("src.backend.app.services.crag.audit_covenant_crag", side_effect=fake_audit), \
         patch("src.backend.agents.analyzer.persist_eval_metric"), \
         patch("src.backend.agents.analyzer.track_contract_evaluation"), \
         patch("src.backend.agents.analyzer.persist_thread_state"):
        result = engine.start_review(contract_id=cid, policy_id=42, thread_id=thread_id)

    assert len(result["state"]["crag_findings"]) == len(rules)
    assert mock_rag.call_count == len(rules)
    mock_mv.retrieve_clauses.assert_not_awaited()
