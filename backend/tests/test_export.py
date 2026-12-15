from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
import pytest

from src.backend.app.models.contracts import ContractResponse
from src.backend.app.models.policies import PolicyResponse
from src.backend.app.services.crag import CRAGCitation, CRAGFinding
from src.backend.app.services.export import (
    AuditIncompleteError,
    ContractNotFoundError,
    PolicyNotFoundError,
    generate_audit_json_data,
    generate_audit_pdf_bytes,
)
from src.backend.app.utils.metrics import audit_exports_total, contract_evaluations_total


def _sample_contract(name: str = "MSA_2026.pdf") -> ContractResponse:
    return ContractResponse(
        id="11111111-1111-1111-1111-111111111111",
        name=name,
        file_path="data/contracts/msa_2026.pdf",
        metadata={},
        created_at=datetime.now(timezone.utc),
    )


def _sample_policy(policy_id: int = 1, num_rules: int = 1) -> PolicyResponse:
    rules = [
        {"name": f"Rule {i + 1}", "query": f"query {i + 1}", "threshold": 0.7}
        for i in range(num_rules)
    ]
    return PolicyResponse(id=policy_id, name="Standard Commercial Policy", rules=rules)


@pytest.mark.anyio
async def test_generate_audit_json_data():
    persisted = {
        "status": "AUTO_COMPLETED",
        "crag_findings": [
            CRAGFinding(
                rule_name="Limitation of Liability Cap",
                status="SATISFIED",
                confidence_score=0.95,
                retrieval_grade="CORRECT",
                citations=[
                    CRAGCitation(
                        chunk_id=1,
                        chunk_index=0,
                        exact_quote="Limitation of liability aggregate cap 2x fees.",
                        section_reference="Page 1",
                    )
                ],
                rationale="Clause satisfies cap requirement.",
            ).model_dump()
        ],
    }

    with patch("src.backend.app.services.export.get_contract", new_callable=AsyncMock) as mock_contract, \
         patch("src.backend.app.services.export.get_policy", new_callable=AsyncMock) as mock_policy, \
         patch("src.backend.app.services.export.get_contract_clauses_list", new_callable=AsyncMock) as mock_clauses, \
         patch("src.backend.app.services.export.get_persisted_audit_result", new_callable=AsyncMock) as mock_persisted:

        mock_contract.return_value = _sample_contract()
        mock_policy.return_value = _sample_policy(1, num_rules=1)
        mock_clauses.return_value = [{"id": 1, "text": "Limitation of liability aggregate cap 2x fees."}]
        mock_persisted.return_value = persisted

        data = await generate_audit_json_data("11111111-1111-1111-1111-111111111111", policy_id=1)
        assert data["contract"]["id"] == "11111111-1111-1111-1111-111111111111"
        assert data["compliance_summary"]["covenants_satisfied"] == 1
        assert data["compliance_summary"]["overall_risk_score"] == 0.0
        assert data["compliance_summary"]["compliance_status"] == "APPROVED"
        assert len(data["findings"]) == 1
        assert data["findings"][0]["citations"][0]["exact_quote"] == "Limitation of liability aggregate cap 2x fees."


@pytest.mark.anyio
async def test_generate_audit_pdf_bytes():
    persisted = {
        "status": "AUTO_COMPLETED",
        "crag_findings": [
            CRAGFinding(
                rule_name="Rule 1",
                status="SATISFIED",
                confidence_score=0.9,
                retrieval_grade="CORRECT",
                citations=[],
                rationale="Compliant.",
            ).model_dump()
        ],
    }

    with patch("src.backend.app.services.export.get_contract", new_callable=AsyncMock) as mock_contract, \
         patch("src.backend.app.services.export.get_policy", new_callable=AsyncMock) as mock_policy, \
         patch("src.backend.app.services.export.get_contract_clauses_list", new_callable=AsyncMock) as mock_clauses, \
         patch("src.backend.app.services.export.get_persisted_audit_result", new_callable=AsyncMock) as mock_persisted:

        mock_contract.return_value = _sample_contract()
        mock_policy.return_value = _sample_policy(1, num_rules=1)
        mock_clauses.return_value = [{"id": 1, "text": "Sample clause"}]
        mock_persisted.return_value = persisted

        pdf_bytes = await generate_audit_pdf_bytes("11111111-1111-1111-1111-111111111111", policy_id=1)
        assert pdf_bytes.startswith(b"%PDF-")
        assert len(pdf_bytes) > 500


@pytest.mark.anyio
async def test_generate_audit_pdf_bytes_with_xml_injection():
    """Verify that malicious XML/HTML markup in document names, findings, or quotes is safely escaped."""
    malicious_contract = _sample_contract(name="Contract <script>alert('xss')</script> & <evil_tag>")
    persisted = {
        "status": "REQUIRES_LEGAL_REVIEW",
        "crag_findings": [
            CRAGFinding(
                rule_name="<font color='red'>Malicious Rule & Injection</font>",
                status="DEVIATION",
                confidence_score=0.99,
                retrieval_grade="CORRECT",
                citations=[
                    CRAGCitation(
                        chunk_id=1,
                        chunk_index=0,
                        exact_quote="<unclosed_tag> This is text with < & > and \"quotes\"",
                        section_reference="<Section & 1>",
                    )
                ],
                rationale="Rationale with <b unclosed and & entities",
                suggested_redline="<b>Delete</b> this & replace with <script>evil()</script>",
            ).model_dump()
        ],
    }

    with patch("src.backend.app.services.export.get_contract", new_callable=AsyncMock) as mock_contract, \
         patch("src.backend.app.services.export.get_policy", new_callable=AsyncMock) as mock_policy, \
         patch("src.backend.app.services.export.get_contract_clauses_list", new_callable=AsyncMock) as mock_clauses, \
         patch("src.backend.app.services.export.get_persisted_audit_result", new_callable=AsyncMock) as mock_persisted:

        mock_contract.return_value = malicious_contract
        mock_policy.return_value = _sample_policy(1, num_rules=1)
        mock_clauses.return_value = [{"id": 1, "text": "Sample clause"}]
        mock_persisted.return_value = persisted

        # Must not raise ReportLab XML parsing errors
        pdf_bytes = await generate_audit_pdf_bytes("11111111-1111-1111-1111-111111111111", policy_id=1)
        assert pdf_bytes.startswith(b"%PDF-")
        assert len(pdf_bytes) > 500


@pytest.mark.anyio
async def test_export_fails_closed_on_missing_contract_missing_policy_or_zero_clauses():
    """Audit export must fail closed instead of fabricating contracts/policies or stamping APPROVED on 0 clauses."""
    with patch("src.backend.app.services.export.get_contract", new_callable=AsyncMock) as mock_contract, \
         patch("src.backend.app.services.export.get_policy", new_callable=AsyncMock) as mock_policy, \
         patch("src.backend.app.services.export.get_contract_clauses_list", new_callable=AsyncMock) as mock_clauses, \
         patch("src.backend.app.services.export.get_persisted_audit_result", new_callable=AsyncMock) as mock_persisted:

        # 1. Missing contract -> ContractNotFoundError
        mock_contract.return_value = None
        with pytest.raises(ContractNotFoundError):
            await generate_audit_json_data("missing-contract-id", policy_id=1)

        # 2. Missing policy -> PolicyNotFoundError
        mock_contract.return_value = _sample_contract()
        mock_policy.return_value = None
        with pytest.raises(PolicyNotFoundError):
            await generate_audit_json_data("11111111-1111-1111-1111-111111111111", policy_id=999)

        # 3. Zero ingested clauses -> AuditIncompleteError
        mock_policy.return_value = _sample_policy(1, num_rules=1)
        mock_clauses.return_value = []
        with pytest.raises(AuditIncompleteError):
            await generate_audit_json_data("11111111-1111-1111-1111-111111111111", policy_id=1)

        # 4. Clauses present, but no persisted audit/thread result -> AuditIncompleteError
        mock_clauses.return_value = [{"id": 1, "text": "Clause 1"}]
        mock_persisted.return_value = None
        with pytest.raises(AuditIncompleteError):
            await generate_audit_json_data("11111111-1111-1111-1111-111111111111", policy_id=1)


@pytest.mark.anyio
async def test_export_includes_missing_covenants_in_risk_score_and_uses_persisted_hitl_state():
    """Verify MISSING_COVENANT/UNVERIFIED_COVENANT/AUDIT_ERROR contribute to risk_score and HitL state is respected."""
    with patch("src.backend.app.services.export.get_contract", new_callable=AsyncMock) as mock_contract, \
         patch("src.backend.app.services.export.get_policy", new_callable=AsyncMock) as mock_policy, \
         patch("src.backend.app.services.export.get_contract_clauses_list", new_callable=AsyncMock) as mock_clauses, \
         patch("src.backend.app.services.export.get_persisted_audit_result", new_callable=AsyncMock) as mock_persisted, \
         patch("src.backend.app.services.export.execute_crag_audit_pipeline", new_callable=AsyncMock) as mock_crag:

        mock_contract.return_value = _sample_contract()
        mock_policy.return_value = _sample_policy(1, num_rules=4)
        mock_clauses.return_value = [{"id": 1, "text": "Governing law clause"}]

        # Case A: MISSING_COVENANT, UNVERIFIED_COVENANT, AUDIT_ERROR must raise risk_score > 0 and block APPROVED
        mock_persisted.return_value = {
            "status": "AUTO_COMPLETED",
            "crag_findings": [
                {"rule_name": "R1", "status": "SATISFIED", "confidence_score": 0.9, "retrieval_grade": "CORRECT", "rationale": "ok", "citations": []},
                {"rule_name": "R2", "status": "MISSING_COVENANT", "confidence_score": 0.8, "retrieval_grade": "INCORRECT", "rationale": "missing", "citations": []},
                {"rule_name": "R3", "status": "UNVERIFIED_COVENANT", "confidence_score": 0.5, "retrieval_grade": "AMBIGUOUS", "rationale": "unverified", "citations": []},
                {"rule_name": "R4", "status": "AUDIT_ERROR", "confidence_score": 0.0, "retrieval_grade": "INCORRECT", "rationale": "err", "citations": []},
            ],
        }
        data = await generate_audit_json_data("11111111-1111-1111-1111-111111111111", policy_id=1)
        assert data["compliance_summary"]["overall_risk_score"] == 0.75
        assert data["compliance_summary"]["compliance_status"] == "REQUIRES_LEGAL_REVIEW"
        mock_crag.assert_not_called()

        # Case B: Persisted HitL approval (APPROVED_BY_LEGAL) is preserved
        mock_persisted.return_value = {
            "status": "APPROVED_BY_LEGAL",
            "human_action": "approve",
            "crag_findings": [
                {"rule_name": "R1", "status": "WAIVED_BY_COUNSEL", "confidence_score": 0.9, "retrieval_grade": "CORRECT", "rationale": "waived", "citations": []},
                {"rule_name": "R2", "status": "SATISFIED", "confidence_score": 0.9, "retrieval_grade": "CORRECT", "rationale": "ok", "citations": []},
                {"rule_name": "R3", "status": "SATISFIED", "confidence_score": 0.9, "retrieval_grade": "CORRECT", "rationale": "ok", "citations": []},
                {"rule_name": "R4", "status": "SATISFIED", "confidence_score": 0.9, "retrieval_grade": "CORRECT", "rationale": "ok", "citations": []},
            ],
        }
        approved_data = await generate_audit_json_data("11111111-1111-1111-1111-111111111111", policy_id=1)
        assert approved_data["compliance_summary"]["overall_risk_score"] == 0.0
        assert approved_data["compliance_summary"]["compliance_status"] == "APPROVED_BY_LEGAL"
        assert approved_data["compliance_summary"]["covenants_satisfied"] == 4
        mock_crag.assert_not_called()

        # Case C: Persisted HitL rejection (REJECTED_BY_LEGAL) is preserved even if findings look low risk
        mock_persisted.return_value = {
            "status": "REJECTED_BY_LEGAL",
            "human_action": "reject",
            "crag_findings": [
                {"rule_name": "R1", "status": "SATISFIED", "confidence_score": 0.9, "retrieval_grade": "CORRECT", "rationale": "ok", "citations": []},
            ],
        }
        rejected_data = await generate_audit_json_data("11111111-1111-1111-1111-111111111111", policy_id=1)
        assert rejected_data["compliance_summary"]["compliance_status"] == "REJECTED_BY_LEGAL"
        mock_crag.assert_not_called()


@pytest.mark.anyio
async def test_export_no_double_counting():
    """PDF export must not double-count audit_exports_total(json) or contract_evaluations_total."""
    persisted = {
        "status": "AUTO_COMPLETED",
        "crag_findings": [
            {"rule_name": "R1", "status": "SATISFIED", "confidence_score": 0.9, "retrieval_grade": "CORRECT", "rationale": "ok", "citations": []},
        ],
    }

    with patch("src.backend.app.services.export.get_contract", new_callable=AsyncMock) as mock_contract, \
         patch("src.backend.app.services.export.get_policy", new_callable=AsyncMock) as mock_policy, \
         patch("src.backend.app.services.export.get_contract_clauses_list", new_callable=AsyncMock) as mock_clauses, \
         patch("src.backend.app.services.export.get_persisted_audit_result", new_callable=AsyncMock) as mock_persisted:

        mock_contract.return_value = _sample_contract()
        mock_policy.return_value = _sample_policy(1, num_rules=1)
        mock_clauses.return_value = [{"id": 1, "text": "Clause"}]
        mock_persisted.return_value = persisted

        json_before = audit_exports_total.labels(format="json")._value.get()
        pdf_before = audit_exports_total.labels(format="pdf")._value.get()
        eval_before = contract_evaluations_total.labels(status="APPROVED")._value.get()

        pdf_bytes = await generate_audit_pdf_bytes("11111111-1111-1111-1111-111111111111", policy_id=1)
        assert pdf_bytes.startswith(b"%PDF-")

        assert audit_exports_total.labels(format="pdf")._value.get() == pdf_before + 1
        assert audit_exports_total.labels(format="json")._value.get() == json_before
        assert contract_evaluations_total.labels(status="APPROVED")._value.get() == eval_before
