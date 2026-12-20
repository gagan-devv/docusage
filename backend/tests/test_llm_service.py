"""Unit tests for LLMProvider / HFInferenceService fail-closed inference and provider wiring."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from src.backend.app.services.llm import (
    HFInferenceService,
    LLMResponseError,
    LLMUnavailableError,
)


@pytest.mark.asyncio
async def test_llm_rejects_non_json_and_raises_when_unconfigured_or_failed(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    service = HFInferenceService(token="")

    # 1. _extract_json must reject Key: Value prose and non-dict JSON with LLMResponseError
    with pytest.raises(LLMResponseError, match="Non-JSON response"):
        service._extract_json("Status: SATISFIED\nRationale: Looks fine")

    with pytest.raises(LLMResponseError, match="Non-JSON response"):
        service._extract_json('["not", "an", "object"]')

    with pytest.raises(LLMResponseError, match="Non-JSON response"):
        service._extract_json("plain text with no json")

    # Valid JSON object (including fenced) still parses cleanly
    assert service._extract_json('```json\n{"status": "DEVIATION"}\n```') == {
        "status": "DEVIATION"
    }

    # 2. Unconfigured service (no HF_TOKEN and local/no active provider) must fail closed
    with patch(
        "src.backend.app.services.llm.get_active_setting",
        new_callable=AsyncMock,
        return_value={
            "provider": "local",
            "selected_llm": "rule-based-auditor",
            "has_api_key": False,
            "ollama_base_url": "http://localhost:11434",
        },
    ):
        with pytest.raises(LLMUnavailableError):
            await service.generate_json(
                system_prompt="Audit limitation of liability",
                user_prompt="The total aggregate liability shall not exceed the fees paid.",
            )

    # 3. Configured HF token whose client raises an inference error must raise LLMUnavailableError
    failing_client = MagicMock()
    failing_client.chat_completion.side_effect = RuntimeError("HF 503 Service Unavailable")
    hf_service = HFInferenceService(token="hf_test_token")
    hf_service._client = failing_client

    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "local",
                "selected_llm": "rule-based-auditor",
                "has_api_key": False,
                "ollama_base_url": "http://localhost:11434",
            },
        ),
        patch("src.backend.app.services.llm.asyncio.sleep", new_callable=AsyncMock),
    ):
        with pytest.raises(LLMUnavailableError):
            await hf_service.generate_json(
                system_prompt="Audit clause",
                user_prompt="Contract text",
            )

    # 4. HF client returning non-JSON must raise LLMResponseError (never heuristic fallback)
    bad_json_client = MagicMock()
    bad_json_client.chat_completion.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Status: SATISFIED"))]
    )
    hf_service._client = bad_json_client

    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "local",
                "selected_llm": "rule-based-auditor",
                "has_api_key": False,
                "ollama_base_url": "http://localhost:11434",
            },
        ),
        patch("src.backend.app.services.llm.asyncio.sleep", new_callable=AsyncMock),
    ):
        with pytest.raises(LLMResponseError, match="Non-JSON response"):
            await hf_service.generate_json(
                system_prompt="Audit clause",
                user_prompt="Contract text",
            )


@pytest.mark.asyncio
async def test_llm_uses_active_user_setting_provider(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    service = HFInferenceService(token="")

    # 1. OpenAI provider with decrypted API key
    captured_requests = []

    class FakeResponse:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
                raise httpx.HTTPStatusError("HTTP error", request=request, response=self)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None):
            captured_requests.append({"url": url, "headers": headers, "json": json})
            if "openai.com" in url:
                return FakeResponse(
                    200,
                    {
                        "choices": [
                            {"message": {"content": '{"status": "DEVIATION", "confidence_score": 0.91}'}}
                        ]
                    },
                )
            if "/api/chat" in url:
                return FakeResponse(
                    200,
                    {"message": {"content": '{"status": "SATISFIED", "confidence_score": 0.95}'}},
                )
            raise AssertionError(f"Unexpected URL: {url}")

    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "openai",
                "selected_llm": "gpt-4o",
                "has_api_key": True,
                "ollama_base_url": "http://localhost:11434",
            },
        ),
        patch(
            "src.backend.app.services.llm._get_active_decrypted_api_key",
            return_value="sk-test-openai-key",
        ),
        patch("src.backend.app.services.llm.is_safe_ollama_url", return_value=True),
        patch("src.backend.app.services.llm.httpx.AsyncClient", FakeAsyncClient),
    ):
        result = await service.generate_json(
            system_prompt="Audit SLA",
            user_prompt="Uptime is 99.0%.",
        )

    assert result == {"status": "DEVIATION", "confidence_score": 0.91}
    assert len(captured_requests) == 1
    assert captured_requests[0]["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured_requests[0]["headers"]["Authorization"] == "Bearer sk-test-openai-key"
    assert captured_requests[0]["json"]["model"] == "gpt-4o"

    # 2. OpenAI provider with missing decrypted API key must fail closed
    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "openai",
                "selected_llm": "gpt-4o",
                "has_api_key": False,
                "ollama_base_url": "http://localhost:11434",
            },
        ),
        patch(
            "src.backend.app.services.llm._get_active_decrypted_api_key",
            return_value="",
        ),
    ):
        with pytest.raises(LLMUnavailableError):
            await service.generate_json(
                system_prompt="Audit SLA",
                user_prompt="Uptime is 99.0%.",
            )

    # 3. Ollama provider uses configured ollama_base_url and selected_llm
    captured_requests.clear()
    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "ollama",
                "selected_llm": "llama3.2",
                "has_api_key": False,
                "ollama_base_url": "http://ollama.internal:11434",
            },
        ),
        patch("src.backend.app.services.llm.is_safe_ollama_url", return_value=True),
        patch("src.backend.app.services.llm.httpx.AsyncClient", FakeAsyncClient),
    ):
        ollama_result = await service.generate_json(
            system_prompt="Audit SLA",
            user_prompt="Uptime is 99.99%.",
        )

    assert ollama_result == {"status": "SATISFIED", "confidence_score": 0.95}
    assert len(captured_requests) == 1
    assert captured_requests[0]["url"] == "http://ollama.internal:11434/api/chat"
    assert captured_requests[0]["json"]["model"] == "llama3.2"


def test_supported_providers_gemini_uses_bare_model_ids():
    from src.backend.app.services.provider_manager import SUPPORTED_PROVIDERS

    gemini = next(p for p in SUPPORTED_PROVIDERS if p["id"] == "gemini")
    assert "gemini-3.8-flash" in gemini["llm_models"]
    assert "gemini-3.1-flash-lite" in gemini["llm_models"]
    assert "gemini-embedding-001" in gemini["embedding_models"]
    for model_id in gemini["llm_models"] + gemini["embedding_models"]:
        assert not model_id.startswith("models/"), f"Unexpected models/ prefix in {model_id}"


@pytest.mark.asyncio
async def test_gemini_url_strips_models_prefix_and_avoids_doubled_path(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    service = HFInferenceService(token="")
    captured_urls = []

    class FakeResponse:
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "candidates": [
                    {"content": {"parts": [{"text": '{"status": "SATISFIED"}'}]}}
                ]
            }

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, json=None):
            captured_urls.append(url)
            return FakeResponse()

    with (
        patch(
            "src.backend.app.services.llm.get_active_setting",
            new_callable=AsyncMock,
            return_value={
                "provider": "gemini",
                "selected_llm": "models/gemini-3.8-flash",
                "has_api_key": True,
                "ollama_base_url": "http://localhost:11434",
            },
        ),
        patch(
            "src.backend.app.services.llm._get_active_decrypted_api_key",
            return_value="gem-test-key",
        ),
        patch("src.backend.app.services.llm.httpx.AsyncClient", FakeAsyncClient),
    ):
        res_from_prefixed = await service.generate_json(
            system_prompt="Audit",
            user_prompt="Clause",
        )
        res_from_double_prefixed = await service.generate_json(
            system_prompt="Grade",
            user_prompt="Chunk",
            model="models/models/gemini-3.1-flash-lite",
        )

    assert res_from_prefixed == {"status": "SATISFIED"}
    assert res_from_double_prefixed == {"status": "SATISFIED"}
    assert captured_urls == [
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent",
    ]
    for url in captured_urls:
        assert "/models/models/" not in url


@pytest.mark.asyncio
async def test_crag_selects_gemini_tier_models_and_preserves_other_providers():
    from src.backend.app.services.crag import (
        CRAGEvaluationResult,
        CRAGFinding,
        audit_covenant_crag,
        classify_contract_type,
        grade_retrieval_quality,
        refine_findings_with_feedback,
    )

    chunks = [{"id": 1, "text": "Liability is capped at 12 months of fees.", "section_header": "8.1"}]
    rule = {"name": "Liability Cap", "query": "liability cap", "threshold": 0.5}
    good_eval = CRAGEvaluationResult(
        rule_name="Liability Cap",
        retrieval_grade="CORRECT",
        confidence=0.95,
        relevant_chunk_indices=[0],
        reasoning="Found",
    )
    policies = [{"id": 1, "name": "MSA Policy", "rules": [rule]}]
    findings = [
        CRAGFinding(
            rule_name="Liability Cap",
            status="DEVIATION",
            confidence_score=0.85,
            retrieval_grade="CORRECT",
            citations=[],
            rationale="Cap is lower than standard.",
        )
    ]

    responses = [
        {
            "retrieval_grade": "CORRECT",
            "confidence": 0.9,
            "relevant_chunk_indices": [0],
            "reasoning": "Matched",
        },
        {
            "document_type": "MSA",
            "recommended_policy_id": 1,
            "confidence": 0.92,
            "summary": "MSA",
        },
        {
            "status": "SATISFIED",
            "confidence_score": 0.9,
            "citations": [
                {
                    "chunk_id": 1,
                    "chunk_index": 0,
                    "exact_quote": "Liability is capped at 12 months of fees.",
                    "section_reference": "8.1",
                    "relevance_score": 0.95,
                }
            ],
            "rationale": "Compliant",
            "suggested_redline": None,
        },
        {
            "refined_findings": [
                {
                    "rule_name": "Liability Cap",
                    "status": "WAIVED_BY_COUNSEL",
                    "confidence_score": 0.95,
                    "rationale": "Waived",
                }
            ],
            "recalculated_risk_score": 0.1,
            "counsel_notes": "Waived",
        },
    ]

    # 1. Gemini provider uses cheap lite model for grading/classification and 3.8-flash for audit/refinement
    with (
        patch(
            "src.backend.app.services.crag.get_active_setting",
            new_callable=AsyncMock,
            return_value={"provider": "gemini", "selected_llm": "gemini-3.8-flash"},
        ),
        patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None),
        patch(
            "src.backend.app.services.crag.hf_service.generate_json",
            new_callable=AsyncMock,
            side_effect=list(responses),
        ) as mock_gen,
    ):
        await grade_retrieval_quality(rule, chunks)
        await classify_contract_type("Master Services Agreement", policies)
        await audit_covenant_crag(rule, chunks, good_eval)
        await refine_findings_with_feedback("Waive Liability Cap", findings, "MSA.pdf")

        called_models = [call.kwargs.get("model") for call in mock_gen.call_args_list]
        assert called_models == [
            "gemini-3.1-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-3.8-flash",
            "gemini-3.8-flash",
        ]

    # 2. Non-gemini provider (e.g. openai / local) passes model=None to preserve default behavior
    for non_gemini_provider in ("openai", "local"):
        with (
            patch(
                "src.backend.app.services.crag.get_active_setting",
                new_callable=AsyncMock,
                return_value={"provider": non_gemini_provider, "selected_llm": "gpt-4o"},
            ),
            patch("src.backend.app.services.crag._grade_with_jev", new_callable=AsyncMock, return_value=None),
            patch(
                "src.backend.app.services.crag.hf_service.generate_json",
                new_callable=AsyncMock,
                side_effect=list(responses),
            ) as mock_gen,
        ):
            await grade_retrieval_quality(rule, chunks)
            await classify_contract_type("Master Services Agreement", policies)
            await audit_covenant_crag(rule, chunks, good_eval)
            await refine_findings_with_feedback("Waive Liability Cap", findings, "MSA.pdf")

            called_models = [call.kwargs.get("model") for call in mock_gen.call_args_list]
            assert called_models == [None, None, None, None]
