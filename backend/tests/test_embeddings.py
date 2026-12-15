"""Offline unit tests for configurable API and in-memory embedding pipeline."""

from __future__ import annotations

from typing import Any, Dict, List
from unittest.mock import MagicMock

import httpx
import numpy as np
import pytest
from pydantic import SecretStr

from src.backend.app.services import embeddings as emb_mod
from src.backend.app.services import rag as rag_mod
from src.backend.app.services.embeddings import (
    EmbeddingError,
    GeminiEmbeddingClient,
    create_api_embedding_client,
)


def _reset_rag_caches() -> None:
    rag_mod._model = None
    rag_mod._model_name = None
    rag_mod._api_client = None
    rag_mod._api_client_key = None


def test_get_embedding_model_toggles_between_local_and_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    """USE_API_EMBEDDINGS=false loads SentenceTransformer; true creates GeminiEmbeddingClient."""
    _reset_rag_caches()

    local_instance = MagicMock()
    st_cls = MagicMock(return_value=local_instance)
    monkeypatch.setattr(rag_mod, "SentenceTransformer", st_cls)

    monkeypatch.setattr(rag_mod.settings, "use_api_embeddings", False)
    monkeypatch.setattr(rag_mod.settings, "embedding_model_name", "sentence-transformers/all-mpnet-base-v2")

    model = rag_mod.get_embedding_model()
    assert model is local_instance
    st_cls.assert_called_once_with("sentence-transformers/all-mpnet-base-v2")

    # Toggle to API embeddings
    monkeypatch.setattr(rag_mod.settings, "use_api_embeddings", True)
    monkeypatch.setattr(rag_mod.settings, "embedding_api_provider", "gemini")
    monkeypatch.setattr(rag_mod.settings, "embedding_api_model", "gemini-embedding-001")
    monkeypatch.setattr(rag_mod.settings, "embedding_dimensions", 768)
    monkeypatch.setattr(rag_mod.settings, "gemini_api_key", SecretStr("test-gemini-key"))

    api_model = rag_mod.get_embedding_model()
    assert isinstance(api_model, GeminiEmbeddingClient)
    assert api_model.model == "models/gemini-embedding-001"
    assert api_model.dimensions == 768
    # SentenceTransformer should not have been called again
    assert st_cls.call_count == 1

    _reset_rag_caches()


def test_api_embeddings_fail_closed_when_key_missing_or_provider_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing GEMINI_API_KEY or unsupported provider raises an explicit error."""
    _reset_rag_caches()
    monkeypatch.setattr(rag_mod.settings, "use_api_embeddings", True)
    monkeypatch.setattr(rag_mod.settings, "embedding_api_provider", "gemini")
    monkeypatch.setattr(rag_mod.settings, "gemini_api_key", SecretStr(""))

    with pytest.raises(EmbeddingError, match="GEMINI_API_KEY"):
        rag_mod.get_embedding_model()

    with pytest.raises(ValueError, match="Unsupported embedding API provider"):
        create_api_embedding_client("unknown-provider", "model-x", "key-123")

    _reset_rag_caches()


def test_gemini_client_encode_batching_payload_and_single_string(monkeypatch: pytest.MonkeyPatch) -> None:
    """GeminiEmbeddingClient batches >100 texts, sends expected headers/payload, and returns float32 arrays."""
    captured_calls: List[Dict[str, Any]] = []

    class FakeResponse:
        def __init__(self, count: int) -> None:
            self._count = count

        def raise_for_status(self) -> None:
            return None

        def json(self) -> Dict[str, Any]:
            return {
                "embeddings": [
                    {"values": [0.25] * 768}
                    for _ in range(self._count)
                ]
            }

    class FakeHttpxClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "FakeHttpxClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> FakeResponse:
            captured_calls.append({"url": url, "headers": headers, "json": json})
            return FakeResponse(len(json["requests"]))

    monkeypatch.setattr(emb_mod.httpx, "Client", FakeHttpxClient)

    client = GeminiEmbeddingClient(
        api_key="gem-secret-123",
        model="gemini-embedding-001",
        dimensions=768,
    )

    # Empty list makes no HTTP calls
    empty_out = client.encode([])
    assert empty_out.shape == (0, 768)
    assert captured_calls == []

    # Single string returns 1D (768,) array
    single_out = client.encode("Indemnification clause")
    assert single_out.shape == (768,)
    assert single_out.dtype == np.float32
    assert len(captured_calls) == 1
    assert captured_calls[0]["url"].endswith("/models/gemini-embedding-001:batchEmbedContents")
    assert captured_calls[0]["headers"]["x-goog-api-key"] == "gem-secret-123"
    assert captured_calls[0]["json"]["requests"][0]["outputDimensionality"] == 768

    # 105 texts triggers 2 batches (100 + 5)
    captured_calls.clear()
    many_texts = [f"clause {i}" for i in range(105)]
    batch_out = client.encode(many_texts)
    assert batch_out.shape == (105, 768)
    assert len(captured_calls) == 2
    assert len(captured_calls[0]["json"]["requests"]) == 100
    assert len(captured_calls[1]["json"]["requests"]) == 5


def test_gemini_client_legacy_model_omits_output_dimensionality_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy models/embedding-001 omits outputDimensionality; transient 429 retries succeed."""
    attempts = 0
    captured_payloads: List[Dict[str, Any]] = []

    class FakeResponse:
        def __init__(self, status_code: int, payload: Dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = "rate limited"

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                request = httpx.Request("POST", "https://example.com")
                raise httpx.HTTPStatusError("err", request=request, response=self)  # type: ignore[arg-type]

        def json(self) -> Dict[str, Any]:
            return self._payload

    class FakeHttpxClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "FakeHttpxClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> FakeResponse:
            nonlocal attempts
            attempts += 1
            captured_payloads.append(json)
            if attempts == 1:
                return FakeResponse(429, {})
            return FakeResponse(200, {"embeddings": [{"values": [0.5] * 768}]})

    monkeypatch.setattr(emb_mod.httpx, "Client", FakeHttpxClient)
    monkeypatch.setattr(emb_mod.time, "sleep", lambda _: None)

    client = GeminiEmbeddingClient(api_key="gem-key", model="models/embedding-001", dimensions=768)
    result = client.encode(["hello"])
    assert attempts == 2
    assert result.shape == (1, 768)
    assert "outputDimensionality" not in captured_payloads[0]["requests"][0]


def test_generate_embeddings_uses_active_client_and_handles_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    """generate_embeddings returns [] for empty input and delegates non-empty lists."""
    assert rag_mod.generate_embeddings([]) == []

    fake_model = MagicMock()
    fake_model.encode.return_value = np.array([[0.1] * 768, [0.2] * 768], dtype=np.float32)
    monkeypatch.setattr(rag_mod, "get_embedding_model", lambda: fake_model)

    out = rag_mod.generate_embeddings(["chunk one", "chunk two"])
    assert len(out) == 2
    assert len(out[0]) == 768
    fake_model.encode.assert_called_once_with(["chunk one", "chunk two"])
