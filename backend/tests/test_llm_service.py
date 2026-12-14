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
