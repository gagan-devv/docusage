import pytest
from unittest.mock import AsyncMock, patch
from src.backend.app.services.crag import (
    grade_retrieval_quality,
    filter_and_recompose_chunks,
    sanitize_citations,
    audit_covenant_crag,
    execute_crag_audit_pipeline,
    CRAGEvaluationResult,
    CRAGCitation,
    CRAGFinding,
)


@pytest.mark.anyio
async def test_crag_grader_correct_when_chunks_match():
    rule = {
        "name": "Limitation of Liability Cap",
        "query": "limitation of liability cap aggregate damages",
        "threshold": 0.8
    }
    chunks = [
        {"id": 1, "text": "Section 8.2: The total aggregate liability under this Agreement shall not exceed two times the fees paid."},
        {"id": 2, "text": "Section 8.3: Neither party shall be liable for indirect or punitive damages."}
    ]

    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock) as mock_hf:
        mock_hf.return_value = {
            "rule_name": "Limitation of Liability Cap",
            "retrieval_grade": "CORRECT",
            "confidence": 0.94,
            "relevant_chunk_indices": [0],
            "reasoning": "Chunk 0 directly defines the total aggregate liability cap."
        }

        res = await grade_retrieval_quality(rule, chunks)
        assert res.retrieval_grade == "CORRECT"
        assert res.confidence == 0.94
        assert res.relevant_chunk_indices == [0]


@pytest.mark.anyio
async def test_crag_grader_incorrect_when_document_unrelated():
    rule = {
        "name": "Limitation of Liability Cap",
        "query": "limitation of liability cap aggregate damages",
        "threshold": 0.8
    }
    # Unrelated document: permission letter
    chunks = [
        {"id": 1, "text": "Subject: Request for Permission to Use Convention Centre for Decoration and Rehearsal."},
        {"id": 2, "text": "Yours sincerely, Prakhar Srivastava, SAC Cultural Secretary, ABV-IIITM Gwalior."}
    ]

    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock) as mock_hf:
        mock_hf.return_value = {
            "rule_name": "Limitation of Liability Cap",
            "retrieval_grade": "INCORRECT",
            "confidence": 0.98,
            "relevant_chunk_indices": [],
            "reasoning": "The chunks belong to an institutional facility permission letter and contain zero liability terms."
        }

        res = await grade_retrieval_quality(rule, chunks)
        assert res.retrieval_grade == "INCORRECT"
        assert res.confidence >= 0.90
        assert res.relevant_chunk_indices == []


def test_crag_filter_and_recompose():
    chunks = [
        {"id": 1, "text": "Noise chunk before agreement"},
        {"id": 2, "text": "Relevant clause: Governing law of Delaware"},
        {"id": 3, "text": "Another noise chunk"}
    ]
    eval_res = CRAGEvaluationResult(
        rule_name="Governing Law",
        retrieval_grade="CORRECT",
        confidence=0.92,
        relevant_chunk_indices=[1],
        reasoning="Only chunk 1 contains governing law"
    )

    filtered = filter_and_recompose_chunks(chunks, eval_res)
    assert len(filtered) == 1
    assert filtered[0]["id"] == 2


def test_sanitize_citations_verbatim_grounding():
    chunks = [
        {"id": 10, "text": "The aggregate liability under this agreement shall be uncapped for data breaches and willful misconduct."}
    ]
    raw_citations = [
        {
            "chunk_id": 10,
            "chunk_index": 0,
            "exact_quote": "uncapped for data breaches",
            "section_reference": "Section 8.2",
            "relevance_score": 0.95
        },
        {
            "chunk_id": 10,
            "chunk_index": 0,
            "exact_quote": "THIS PHRASE DOES NOT EXIST IN DOCUMENT",
            "section_reference": "Section Fake",
            "relevance_score": 0.95
        }
    ]

    verified = sanitize_citations(raw_citations, chunks)
    assert len(verified) == 1
    assert verified[0].exact_quote == "uncapped for data breaches"


@pytest.mark.anyio
async def test_crag_audit_missing_covenant_zero_fake_citations():
    rule = {"name": "Governing Law (New York)", "query": "governing law jurisdiction New York"}
    chunks = [{"id": 1, "text": "Permission request for teachers day decoration"}]
    eval_res = CRAGEvaluationResult(
        rule_name="Governing Law (New York)",
        retrieval_grade="INCORRECT",
        confidence=0.98,
        relevant_chunk_indices=[],
        reasoning="No governing law clauses exist"
    )

    finding = await audit_covenant_crag(
        rule=rule,
        chunks=chunks,
        eval_result=eval_res,
        contract_metadata={"name": "Permission_Letter.pdf"}
    )

    assert finding.status == "MISSING_COVENANT"
    assert finding.retrieval_grade == "INCORRECT"
    assert len(finding.citations) == 0
    assert "No 'Governing Law (New York)' covenants were found" in finding.rationale


@pytest.mark.anyio
async def test_crag_execution_pipeline_full_lifecycle():
    rules = [
        {"name": "Limitation of Liability Cap", "query": "limitation of liability cap"},
        {"name": "Governing Law (New York)", "query": "governing law jurisdiction"}
    ]
    candidate_chunks = {
        "Limitation of Liability Cap": [
            {"id": 1, "text": "The total aggregate liability under this Agreement shall be uncapped for data breaches."}
        ],
        "Governing Law (New York)": [
            {"id": 2, "text": "This Agreement shall be governed by the laws of the State of New York."}
        ]
    }

    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock) as mock_hf:
        def mock_llm_side_effect(system_prompt, user_prompt, *args, **kwargs):
            if "Retrieval Grader" in system_prompt:
                return {
                    "rule_name": "Test Rule",
                    "retrieval_grade": "CORRECT",
                    "confidence": 0.95,
                    "relevant_chunk_indices": [0],
                    "reasoning": "Valid relevant chunk"
                }
            elif "Auditor" in system_prompt:
                if "uncapped" in user_prompt:
                    return {
                        "rule_name": "Limitation of Liability Cap",
                        "status": "DEVIATION",
                        "confidence_score": 0.92,
                        "retrieval_grade": "CORRECT",
                        "citations": [
                            {
                                "chunk_id": 1,
                                "chunk_index": 0,
                                "exact_quote": "uncapped for data breaches",
                                "section_reference": "Section 8.2",
                                "relevance_score": 0.94
                            }
                        ],
                        "rationale": "Uncapped liability for data breaches violates policy.",
                        "suggested_redline": "Limit liability to 2x annual contract fees."
                    }
                else:
                    return {
                        "rule_name": "Governing Law (New York)",
                        "status": "SATISFIED",
                        "confidence_score": 0.96,
                        "retrieval_grade": "CORRECT",
                        "citations": [
                            {
                                "chunk_id": 2,
                                "chunk_index": 0,
                                "exact_quote": "governed by the laws of the State of New York",
                                "section_reference": "Section 14.1",
                                "relevance_score": 0.98
                            }
                        ],
                        "rationale": "Governing law is New York.",
                        "suggested_redline": None
                    }
            return {}

        mock_hf.side_effect = mock_llm_side_effect

        findings = await execute_crag_audit_pipeline(rules, candidate_chunks)
        assert len(findings) == 2
        assert findings[0].status == "DEVIATION"
        assert len(findings[0].citations) == 1
        assert findings[0].citations[0].exact_quote == "uncapped for data breaches"
        assert findings[1].status == "SATISFIED"
        assert findings[1].citations[0].exact_quote == "governed by the laws of the State of New York"


@pytest.mark.anyio
async def test_classify_contract_type_institutional_mou():
    from src.backend.app.services.crag import classify_contract_type

    sample_text = (
        "MEMORANDUM OF UNDERSTANDING\n"
        "This Memorandum of Understanding is entered into by and between ABV-IIITM Gwalior "
        "and Choke The Band for artist performance at Mridang 2026."
    )
    available_policies = [
        {"id": 1, "name": "Corporate Commercial MSA Policy", "rules": []},
        {"id": 2, "name": "Institutional MoU & Event Policy", "rules": []},
        {"id": 3, "name": "Budget & Financial Allocation Policy", "rules": []},
    ]

    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock) as mock_hf:
        mock_hf.return_value = {
            "document_type": "Institutional MoU",
            "recommended_policy_id": 2,
            "confidence": 0.95,
            "summary": "Memorandum of Understanding for institutional artist performance."
        }

        res = await classify_contract_type(sample_text, available_policies)
        assert res["document_type"] == "Institutional MoU"
        assert res["recommended_policy_id"] == 2
        assert res["confidence"] >= 0.90


@pytest.mark.anyio
async def test_refine_findings_with_counsel_waivers():
    from src.backend.app.services.crag import refine_findings_with_feedback

    findings = [
        CRAGFinding(
            rule_name="Governing Law (New York)",
            status="DEVIATION",
            confidence_score=0.92,
            retrieval_grade="CORRECT",
            citations=[
                CRAGCitation(
                    chunk_id=1,
                    chunk_index=0,
                    exact_quote="courts in Gwalior shall have exclusive jurisdiction",
                    section_reference="Section 7"
                )
            ],
            rationale="Agreement specifies Gwalior jurisdiction instead of New York.",
            suggested_redline="Change to New York."
        )
    ]

    feedback = "Waive New York governing law requirement. Accept Gwalior jurisdiction for this event."

    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock) as mock_hf:
        mock_hf.return_value = {
            "refined_findings": [
                {
                    "rule_name": "Governing Law (New York)",
                    "status": "WAIVED_BY_COUNSEL",
                    "confidence_score": 0.95,
                    "retrieval_grade": "CORRECT",
                    "rationale": "Jurisdiction in Gwalior explicitly waived and approved by legal counsel for this local event.",
                    "suggested_redline": None
                }
            ],
            "recalculated_risk_score": 0.0,
            "counsel_notes": "Gwalior jurisdiction accepted per counsel instruction."
        }

        res = await refine_findings_with_feedback(feedback, findings, "CTB_MoU.pdf")
        assert len(res["findings"]) == 1
        assert res["findings"][0].status == "WAIVED_BY_COUNSEL"
        assert res["risk_score"] == 0.0
        assert len(res["findings"][0].citations) == 1
        assert res["findings"][0].citations[0].exact_quote == "courts in Gwalior shall have exclusive jurisdiction"


def test_hierarchical_chunk_document_detects_sections():
    from src.backend.app.utils.helpers import hierarchical_chunk_document

    sample_doc = (
        "MEMORANDUM OF UNDERSTANDING\n\n"
        "1. DEFINITIONS\n"
        "Agreement means this document.\n\n"
        "7. TERMS OF AGREEMENT\n"
        "7.1 The Institution shall disburse 70% advance payment.\n"
        "7.2 All disputes shall be settled in Gwalior courts.\n\n"
        "SCHEDULE A - PRICING\n"
        "Total Fee: Rs. 1,00,000"
    )

    chunks = hierarchical_chunk_document(sample_doc, max_chunk_size=300)
    assert len(chunks) >= 3
    section_headers = [c["section_header"] for c in chunks]
    assert any("7. TERMS OF AGREEMENT" in h for h in section_headers)
    assert any("1. DEFINITIONS" in h for h in section_headers)
    assert any("SCHEDULE A" in h for h in section_headers)


def test_compute_bm25_sparse_scores_numeric_boosting():
    from src.backend.app.services.rag import compute_bm25_sparse_scores

    chunks = [
        {"id": 1, "text": "We request a general budget allocation for events."},
        {"id": 2, "text": "We request 70% of the amount to be released in advance."},
        {"id": 3, "text": "The total fee is $50,000 for production."},
    ]

    scores_70 = compute_bm25_sparse_scores("advance payment cap 70%", chunks)
    assert scores_70[1] > scores_70[0]
    assert scores_70[1] > scores_70[2]

    scores_50k = compute_bm25_sparse_scores("production fee $50,000", chunks)
    assert scores_50k[2] > scores_50k[0]


@pytest.mark.anyio
async def test_execute_crag_audit_pipeline_concurrent():
    rules = [
        {"name": "Rule 1", "query": "q1", "threshold": 0.5},
        {"name": "Rule 2", "query": "q2", "threshold": 0.5},
        {"name": "Rule 3", "query": "q3", "threshold": 0.5},
    ]
    candidate_chunks = {
        "Rule 1": [{"id": 1, "text": "Clause 1"}],
        "Rule 2": [{"id": 2, "text": "Clause 2"}],
        "Rule 3": [{"id": 3, "text": "Clause 3"}],
    }

    with patch("src.backend.app.services.crag.grade_retrieval_quality", new_callable=AsyncMock) as mock_grade, \
         patch("src.backend.app.services.crag.audit_covenant_crag", new_callable=AsyncMock) as mock_audit:

        mock_grade.return_value = CRAGEvaluationResult(
            rule_name="Mock", retrieval_grade="CORRECT", confidence=0.95, relevant_chunk_indices=[0]
        )
        mock_audit.return_value = CRAGFinding(
            rule_name="Mock", status="SATISFIED", confidence_score=0.95, citations=[], rationale="Mock covenant satisfied"
        )

        findings = await execute_crag_audit_pipeline(rules, candidate_chunks, concurrency_limit=3)
        assert len(findings) == 3
        assert mock_grade.call_count == 3
        assert mock_audit.call_count == 3


def test_sanitize_citations_rejects_4_word_prefix_hallucination_and_normalizes_whitespace():
    from src.backend.app.services.crag import normalize_citation_whitespace

    assert normalize_citation_whitespace("  hello\xa0\u200bworld\n\t test  ") == "hello world test"

    chunks = [
        {
            "id": "550e8400-e29b-41d4-a716-446655440000",
            "text": "The aggregate\xa0liability\n\tunder this\u200b agreement shall not exceed fees.",
            "section_header": "Section 8.2 Liability",
        },
        {
            "id": "550e8400-e29b-41d4-a716-446655440001",
            "text": "Neither party shall be liable for indirect damages.",
            "section_header": "Section 8.3 Exclusions",
        },
        {
            "id": "550e8400-e29b-41d4-a716-446655440002",
            "text": "OK",
        },
    ]

    raw_citations = [
        # 4-word prefix matches chunk 0, but remainder is hallucinated -> MUST be rejected
        {
            "chunk_id": "550e8400-e29b-41d4-a716-446655440000",
            "chunk_index": 0,
            "exact_quote": "The aggregate liability under completely fabricated terms",
            "section_reference": "Section 8.2",
            "relevance_score": 0.95,
        },
        # Cross-chunk boundary quote -> MUST be rejected
        {
            "chunk_index": 0,
            "exact_quote": "shall not exceed fees. Neither party shall be liable",
        },
        # Whitespace normalized match on chunk 0 (with wrong chunk_index hint, should bind to 0)
        {
            "chunk_index": 1,
            "exact_quote": "aggregate liability   under this agreement",
            "section_reference": "",
            "relevance_score": 1.5,
        },
        # Duplicate of above (different casing/whitespace) -> MUST be deduplicated
        {
            "chunk_index": 0,
            "exact_quote": "Aggregate\nliability under\xa0this agreement",
        },
        # Trivial quote (< 8 chars and < 2 tokens) -> MUST be rejected
        {
            "chunk_index": 0,
            "exact_quote": "fees.",
        },
        # Short chunk exact match (< 8 chars chunk) -> allowed
        {
            "chunk_index": 2,
            "exact_quote": "OK",
        },
        # Malformed entries -> safely skipped
        None,
        "not a dict",
        {"chunk_index": 0, "exact_quote": None},
    ]

    verified = sanitize_citations(raw_citations, chunks)
    assert len(verified) == 2

    c0 = verified[0]
    assert c0.chunk_index == 0
    assert c0.chunk_id == "550e8400-e29b-41d4-a716-446655440000"
    assert c0.section_reference == "Section 8.2 Liability"
    assert c0.relevance_score == 1.0

    c1 = verified[1]
    assert c1.chunk_index == 2
    assert c1.exact_quote == "OK"
    assert c1.section_reference == "Contract Section"


@pytest.mark.anyio
async def test_crag_grader_and_auditor_fail_closed_on_errors_and_unverified_satisfied():
    from src.backend.app.services.crag import CRAGGradingError

    rule = {"name": "Liability Cap", "query": "liability cap"}
    chunks = [{"id": 1, "text": "Total liability is capped at 1x fees."}]

    # 1. Grader raises CRAGGradingError on LLM error (never returns CORRECT)
    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, side_effect=RuntimeError("LLM down")):
        with pytest.raises(CRAGGradingError):
            await grade_retrieval_quality(rule, chunks)

    # 2. Grader rejects unknown retrieval_grade
    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, return_value={
             "retrieval_grade": "UNKNOWN_GRADE",
             "confidence": 0.9,
             "relevant_chunk_indices": [0],
         }):
        with pytest.raises(CRAGGradingError):
            await grade_retrieval_quality(rule, chunks)

    # 3. Grader preserves conf <= 0.0 (does not replace with 0.85/0.95) and does not force [0] on empty AMBIGUOUS
    with patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None), \
         patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, return_value={
             "retrieval_grade": "AMBIGUOUS",
             "confidence": 0.0,
             "relevant_chunk_indices": [],
             "reasoning": "Peripheral only",
         }):
        res = await grade_retrieval_quality(rule, chunks)
        assert res.confidence == 0.0
        assert res.relevant_chunk_indices == []

    # 4. filter_and_recompose_chunks deduplicates and raises CRAGGradingError if non-empty indices are all out of bounds
    dedup_eval = CRAGEvaluationResult(
        rule_name="Liability Cap",
        retrieval_grade="CORRECT",
        confidence=0.9,
        relevant_chunk_indices=[0, 0],
    )
    assert len(filter_and_recompose_chunks(chunks, dedup_eval)) == 1

    oob_eval = CRAGEvaluationResult(
        rule_name="Liability Cap",
        retrieval_grade="CORRECT",
        confidence=0.9,
        relevant_chunk_indices=[99],
    )
    with pytest.raises(CRAGGradingError):
        filter_and_recompose_chunks(chunks, oob_eval)

    # 5. Auditor downgrades SATISFIED with 0 verified citations to UNVERIFIED_COVENANT
    good_eval = CRAGEvaluationResult(
        rule_name="Liability Cap",
        retrieval_grade="CORRECT",
        confidence=0.95,
        relevant_chunk_indices=[0],
    )
    with patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, return_value={
        "rule_name": "Liability Cap",
        "status": "SATISFIED",
        "confidence_score": 0.95,
        "citations": [{"chunk_index": 0, "exact_quote": "This quote is completely fabricated and absent"}],
        "rationale": "Looks fine",
    }):
        finding = await audit_covenant_crag(rule, chunks, good_eval)
        assert finding.status == "UNVERIFIED_COVENANT"
        assert finding.citations == []

    # 6. Auditor fails closed with AUDIT_ERROR on LLM exception (never SATISFIED)
    with patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, side_effect=RuntimeError("LLM down")):
        finding = await audit_covenant_crag(rule, chunks, good_eval)
        assert finding.status == "AUDIT_ERROR"

    # 7. Auditor fails closed with AUDIT_ERROR on unknown status
    with patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, return_value={
        "rule_name": "Liability Cap",
        "status": "PROBABLY_OK",
        "confidence_score": 0.9,
        "citations": [],
        "rationale": "Unknown",
    }):
        finding = await audit_covenant_crag(rule, chunks, good_eval)
        assert finding.status == "AUDIT_ERROR"


@pytest.mark.anyio
async def test_refiner_does_not_auto_waive_on_do_not_waive_and_preserves_omitted_rules():
    from src.backend.app.services.crag import (
        classify_contract_type,
        refine_findings_with_feedback,
        PolicyClassificationError,
        RefinementError,
    )

    findings = [
        CRAGFinding(
            rule_name="Liability Cap",
            status="DEVIATION",
            confidence_score=0.9,
            retrieval_grade="CORRECT",
            citations=[CRAGCitation(chunk_id=1, chunk_index=0, exact_quote="uncapped liability for all claims")],
            rationale="Uncapped liability.",
        ),
        CRAGFinding(
            rule_name="Governing Law",
            status="DEVIATION",
            confidence_score=0.88,
            retrieval_grade="CORRECT",
            citations=[CRAGCitation(chunk_id=2, chunk_index=0, exact_quote="governed by laws of Mars")],
            rationale="Wrong jurisdiction.",
        ),
    ]

    # 1. LLM error with "Do NOT waive" must raise RefinementError (never auto-waive!)
    with patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, side_effect=RuntimeError("LLM down")):
        with pytest.raises(RefinementError):
            await refine_findings_with_feedback("Do NOT waive Liability Cap", findings, "MSA.pdf")

    # 2. Omitted rules in LLM response must be preserved
    with patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, return_value={
        "refined_findings": [
            {
                "rule_name": "Governing Law",
                "status": "WAIVED_BY_COUNSEL",
                "confidence_score": 0.95,
                "retrieval_grade": "CORRECT",
                "rationale": "Waived by counsel.",
            }
        ],
        "recalculated_risk_score": 0.4,
        "counsel_notes": "Waived Governing Law only.",
    }):
        res = await refine_findings_with_feedback("Waive Governing Law only", findings, "MSA.pdf")
        assert len(res["findings"]) == 2
        by_name = {f.rule_name: f for f in res["findings"]}
        assert by_name["Governing Law"].status == "WAIVED_BY_COUNSEL"
        assert by_name["Liability Cap"].status == "DEVIATION"

    # 3. classify_contract_type wraps sample_text in <contract_sample> and raises PolicyClassificationError on invalid policy
    policies = [{"id": 10, "name": "MSA Policy", "rules": []}]
    with patch("src.backend.app.services.crag.hf_service.generate_json", new_callable=AsyncMock, return_value={
        "document_type": "Commercial MSA",
        "recommended_policy_id": 999,
        "confidence": 0.9,
        "summary": "MSA",
    }) as mock_hf:
        with pytest.raises(PolicyClassificationError):
            await classify_contract_type("Master Services Agreement text", policies)
        sent_user_prompt = mock_hf.call_args.kwargs["user_prompt"]
        assert "<contract_sample>" in sent_user_prompt
        assert "</contract_sample>" in sent_user_prompt


@pytest.mark.anyio
async def test_execute_crag_uses_rule_query_and_multi_vector_when_contract_id_present():
    from src.backend.app.config import settings

    rules = [
        {"name": "Cap Rule", "query": "aggregate limitation of liability cap two times fees", "threshold": 0.8}
    ]
    contract_id = "11111111-1111-1111-1111-111111111111"
    mock_mv = AsyncMock()
    mock_mv.retrieve_clauses.return_value = [
        {"id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "text": "Total liability shall not exceed 2x annual fees."}
    ]

    with patch.object(settings, "enable_multi_vector", True), \
         patch("src.backend.app.services.multi_vector_retriever.multi_vector_retriever", mock_mv), \
         patch("src.backend.app.services.crag.grade_retrieval_quality", new_callable=AsyncMock) as mock_grade, \
         patch("src.backend.app.services.crag.audit_covenant_crag", new_callable=AsyncMock) as mock_audit:

        mock_grade.return_value = CRAGEvaluationResult(
            rule_name="Cap Rule", retrieval_grade="CORRECT", confidence=0.95, relevant_chunk_indices=[0]
        )
        mock_audit.return_value = CRAGFinding(
            rule_name="Cap Rule",
            status="SATISFIED",
            confidence_score=0.95,
            citations=[CRAGCitation(chunk_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", chunk_index=0, exact_quote="Total liability shall not exceed 2x annual fees.")],
            rationale="Satisfied",
        )

        findings = await execute_crag_audit_pipeline(
            rules=rules,
            candidate_chunks_by_rule={},
            contract_metadata={"contract_id": contract_id, "name": "MSA.pdf"},
        )
        assert len(findings) == 1
        mock_mv.retrieve_clauses.assert_awaited_once_with(
            query="aggregate limitation of liability cap two times fees",
            contract_id=contract_id,
            top_k=5,
        )


