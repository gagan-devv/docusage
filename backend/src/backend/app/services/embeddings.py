"""Configurable API embedding clients with a uniform SentenceTransformer-compatible interface."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Protocol, Union, runtime_checkable

import httpx
import numpy as np

logger = logging.getLogger("docusage.embeddings")

_GEMINI_BATCH_LIMIT = 100
_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class EmbeddingError(Exception):
    """Raised when embedding configuration or API generation fails."""


@runtime_checkable
class EmbeddingClient(Protocol):
    """Protocol implemented by both in-memory and API-based embedding models."""

    def encode(self, sentences: Union[str, List[str]], **kwargs: Any) -> np.ndarray:
        """Encode a single string or list of strings into float32 numpy embeddings."""
        ...


def _normalize_gemini_model_name(model: str) -> str:
    cleaned = model.strip()
    if not cleaned:
        raise EmbeddingError("EMBEDDING_API_MODEL must not be empty.")
    return cleaned if cleaned.startswith("models/") else f"models/{cleaned}"


class GeminiEmbeddingClient:
    """Google Gemini REST API embedding client using batchEmbedContents."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-embedding-001",
        dimensions: int = 768,
        timeout: float = 30.0,
        max_retries: int = 3,
    ) -> None:
        if not api_key or not api_key.strip():
            raise EmbeddingError("GEMINI_API_KEY is required when USE_API_EMBEDDINGS is enabled.")
        if dimensions <= 0:
            raise EmbeddingError("EMBEDDING_DIMENSIONS must be a positive integer.")

        self.api_key = api_key.strip()
        self.model = _normalize_gemini_model_name(model)
        self.dimensions = dimensions
        self.timeout = timeout
        self.max_retries = max_retries

    def encode(self, sentences: Union[str, List[str]], **kwargs: Any) -> np.ndarray:
        """Encode text(s) via Gemini batchEmbedContents and return float32 embeddings."""
        if isinstance(sentences, str):
            vectors = self._embed_all([sentences])
            return np.asarray(vectors[0], dtype=np.float32)

        texts = list(sentences)
        if not texts:
            return np.empty((0, self.dimensions), dtype=np.float32)

        vectors = self._embed_all(texts)
        return np.asarray(vectors, dtype=np.float32)

    def _embed_all(self, texts: List[str]) -> List[List[float]]:
        all_vectors: List[List[float]] = []
        for start in range(0, len(texts), _GEMINI_BATCH_LIMIT):
            batch = texts[start : start + _GEMINI_BATCH_LIMIT]
            all_vectors.extend(self._embed_batch(batch))
        return all_vectors

    def _build_request_item(self, text: str) -> Dict[str, Any]:
        item: Dict[str, Any] = {
            "model": self.model,
            "content": {"parts": [{"text": text}]},
        }
        # Legacy models/embedding-001 is fixed at 768 dims and rejects outputDimensionality
        if self.model != "models/embedding-001":
            item["outputDimensionality"] = self.dimensions
        return item

    def _embed_batch(self, batch: List[str]) -> List[List[float]]:
        url = f"{_GEMINI_BASE_URL}/{self.model}:batchEmbedContents"
        headers = {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload = {"requests": [self._build_request_item(text) for text in batch]}

        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                embeddings = data.get("embeddings")
                if not isinstance(embeddings, list) or len(embeddings) != len(batch):
                    raise EmbeddingError(
                        f"Unexpected Gemini embedding response count: expected {len(batch)}, got {len(embeddings) if isinstance(embeddings, list) else type(embeddings).__name__}"
                    )
                return [item["values"] for item in embeddings]
            except EmbeddingError:
                raise
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status not in (429, 500, 502, 503, 504) or attempt + 1 >= self.max_retries:
                    raise EmbeddingError(f"Gemini embedding API error ({status}): {exc.response.text}") from exc
                last_exc = exc
            except (httpx.TimeoutException, httpx.TransportError, KeyError, ValueError) as exc:
                if attempt + 1 >= self.max_retries:
                    raise EmbeddingError(f"Gemini embedding request failed: {exc}") from exc
                last_exc = exc

            delay = 0.5 * (attempt + 1)
            logger.warning("Gemini embedding attempt %d/%d failed (%s); retrying in %.1fs", attempt + 1, self.max_retries, last_exc, delay)
            time.sleep(delay)

        raise EmbeddingError(f"Gemini embedding request failed after retries: {last_exc}")


API_EMBEDDING_PROVIDERS: Dict[str, Callable[..., EmbeddingClient]] = {
    "gemini": GeminiEmbeddingClient,
}


def create_api_embedding_client(
    provider: str,
    model: str,
    api_key: str,
    dimensions: int = 768,
) -> EmbeddingClient:
    """Instantiate an API embedding client for the configured provider."""
    key = (provider or "").strip().lower()
    factory = API_EMBEDDING_PROVIDERS.get(key)
    if factory is None:
        supported = ", ".join(sorted(API_EMBEDDING_PROVIDERS))
        raise ValueError(f"Unsupported embedding API provider '{provider}'. Supported providers: {supported}")
    return factory(api_key=api_key, model=model, dimensions=dimensions)
