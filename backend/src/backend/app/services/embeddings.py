import asyncio
import concurrent.futures
import logging
import os
from typing import Any, Callable, Dict, List, Optional

import httpx
from sentence_transformers import SentenceTransformer

from src.backend.app.config import settings
from src.backend.app.services import provider_manager
from src.backend.app.services.circuit_breaker import (
    CircuitOpenError,
    get_circuit_breaker,
    is_rate_limit_exceeded_error,
)
from src.backend.app.services.rate_limiter import (
    FundingMode,
    RateLimitExceededError,
    rate_limiter,
    resolve_funding_mode,
)

logger = logging.getLogger("docusage.embeddings")

EMBEDDING_DIMENSION = 768
DEFAULT_LOCAL_EMBEDDING_MODEL = "sentence-transformers/all-mpnet-base-v2"
DEFAULT_GEMINI_EMBEDDING_MODEL = "gemini-embedding-001"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_BATCH_LIMIT = 100

_local_models: Dict[str, SentenceTransformer] = {}


class EmbeddingError(RuntimeError):
    """Raised when embedding generation fails or returns invalid dimensions/counts."""


def _run_coro_sync(coro: Any) -> Any:
    """Execute an async coroutine from synchronous code, even if an event loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def get_local_embedding_model(model_name: Optional[str] = None) -> SentenceTransformer:
    """Return a cached SentenceTransformer instance for the given model name."""
    target = (model_name or settings.embedding_model_name or DEFAULT_LOCAL_EMBEDDING_MODEL).strip()
    if target not in _local_models:
        _local_models[target] = SentenceTransformer(target)
    return _local_models[target]


def _gemini_model_resource(model: str) -> str:
    cleaned = model.strip()
    return cleaned if cleaned.startswith("models/") else f"models/{cleaned}"


def _validate_vector(vec: Any, expected_dim: int = EMBEDDING_DIMENSION) -> List[float]:
    if not isinstance(vec, (list, tuple)) and hasattr(vec, "tolist"):
        vec = vec.tolist()
    if not isinstance(vec, (list, tuple)):
        raise EmbeddingError(f"Invalid embedding vector type: {type(vec).__name__}")
    result = [float(x) for x in vec]
    if len(result) != expected_dim:
        raise EmbeddingError(
            f"Embedding dimension mismatch: expected {expected_dim}, got {len(result)}"
        )
    return result


def resolve_embedding_config(org_id: Optional[str] = None) -> Dict[str, Any]:
    """Resolve active embedding provider, model name, and credentials for an org workspace."""
    fallback_model = (settings.embedding_model_name or DEFAULT_LOCAL_EMBEDDING_MODEL).strip()
    try:
        active = _run_coro_sync(provider_manager.get_active_setting(org_id=org_id))
    except Exception as exc:
        logger.warning("Failed to load active embedding setting (falling back to local): %s", exc)
        return {
            "provider": "local",
            "model": fallback_model,
            "api_key": "",
            "funding_mode": FundingMode.BYOK.value,
        }

    if not isinstance(active, dict):
        return {
            "provider": "local",
            "model": fallback_model,
            "api_key": "",
            "funding_mode": FundingMode.BYOK.value,
        }

    provider = str(active.get("provider") or "local").strip().lower()
    selected_model = str(active.get("selected_embedding") or "").strip()

    if provider == "local" or selected_model.startswith("sentence-transformers/"):
        return {
            "provider": "local",
            "model": selected_model or fallback_model,
            "api_key": "",
            "funding_mode": FundingMode.BYOK.value,
        }

    if provider == "gemini":
        db_api_key = ""
        try:
            db_api_key = provider_manager.get_active_decrypted_api_key(org_id=org_id) or ""
        except Exception as exc:
            logger.warning("Failed to read decrypted Gemini API key from DB: %s", exc)
        funding_mode = resolve_funding_mode(
            active,
            provider="gemini",
            has_api_key=bool(db_api_key) or bool(active.get("has_api_key")),
            api_key=db_api_key,
        )
        api_key = db_api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        return {
            "provider": "gemini",
            "model": selected_model or DEFAULT_GEMINI_EMBEDDING_MODEL,
            "api_key": api_key,
            "funding_mode": funding_mode.value,
        }

    logger.warning(
        "Embedding provider '%s' is not configured for vector generation; falling back to local.",
        provider,
    )
    return {
        "provider": "local",
        "model": fallback_model,
        "api_key": "",
        "funding_mode": FundingMode.BYOK.value,
    }


def get_active_embedding_model(org_id: Optional[str] = None) -> str:
    """Return the canonical active embedding model identifier for the workspace."""
    return resolve_embedding_config(org_id=org_id)["model"]


def _gemini_embed_query(text: str, model: str, api_key: str) -> List[float]:
    if not api_key:
        raise EmbeddingError("Gemini API key is not configured.")
    model_resource = _gemini_model_resource(model)
    url = f"{GEMINI_API_BASE}/{model_resource}:embedContent"
    payload = {
        "model": model_resource,
        "content": {"parts": [{"text": text}]},
        "taskType": "RETRIEVAL_QUERY",
        "outputDimensionality": EMBEDDING_DIMENSION,
    }
    def _call_gemini_query() -> Dict[str, Any]:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            return resp.json()

    try:
        data = get_circuit_breaker("embedding").call(_call_gemini_query)
    except (CircuitOpenError, EmbeddingError, RateLimitExceededError):
        raise
    except Exception as exc:
        if is_rate_limit_exceeded_error(exc) or type(exc).__name__ == "RetryExhaustedError":
            raise
        raise EmbeddingError(f"Gemini embedContent request failed: {exc}") from exc

    values = (data.get("embedding") or {}).get("values")
    if values is None:
        raise EmbeddingError("Gemini embedContent response missing 'embedding.values'.")
    return _validate_vector(values)


def _gemini_embed_documents(texts: List[str], model: str, api_key: str) -> List[List[float]]:
    if not texts:
        return []
    if not api_key:
        raise EmbeddingError("Gemini API key is not configured.")

    model_resource = _gemini_model_resource(model)
    url = f"{GEMINI_API_BASE}/{model_resource}:batchEmbedContents"
    all_vectors: List[List[float]] = []

    with httpx.Client(timeout=60.0) as client:
        for start in range(0, len(texts), GEMINI_BATCH_LIMIT):
            batch = texts[start : start + GEMINI_BATCH_LIMIT]
            payload = {
                "requests": [
                    {
                        "model": model_resource,
                        "content": {"parts": [{"text": t}]},
                        "taskType": "RETRIEVAL_DOCUMENT",
                        "outputDimensionality": EMBEDDING_DIMENSION,
                    }
                    for t in batch
                ]
            }
            def _call_gemini_batch() -> Dict[str, Any]:
                resp = client.post(
                    url,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=payload,
                )
                resp.raise_for_status()
                return resp.json()

            try:
                data = get_circuit_breaker("embedding").call(_call_gemini_batch)
            except (CircuitOpenError, EmbeddingError, RateLimitExceededError):
                raise
            except Exception as exc:
                if is_rate_limit_exceeded_error(exc) or type(exc).__name__ == "RetryExhaustedError":
                    raise
                raise EmbeddingError(f"Gemini batchEmbedContents request failed: {exc}") from exc

            raw_embeddings = data.get("embeddings")
            if not isinstance(raw_embeddings, list):
                raise EmbeddingError("Gemini batchEmbedContents response missing 'embeddings' list.")
            if len(raw_embeddings) != len(batch):
                raise EmbeddingError(
                    f"Gemini batchEmbedContents count mismatch: sent {len(batch)}, got {len(raw_embeddings)}"
                )
            for item in raw_embeddings:
                values = (item or {}).get("values")
                if values is None:
                    raise EmbeddingError("Gemini batchEmbedContents item missing 'values'.")
                all_vectors.append(_validate_vector(values))

    if len(all_vectors) != len(texts):
        raise EmbeddingError(
            f"Document embedding count mismatch: expected {len(texts)}, got {len(all_vectors)}"
        )
    return all_vectors


def _local_embed_texts(
    texts: List[str],
    model_name: str,
    local_model_fn: Optional[Callable[[], Any]] = None,
) -> List[List[float]]:
    if not texts:
        return []
    def _encode_local() -> Any:
        model = local_model_fn() if local_model_fn is not None else get_local_embedding_model(model_name)
        return model.encode(texts)

    try:
        encoded = get_circuit_breaker("embedding").call(_encode_local)
    except (CircuitOpenError, EmbeddingError):
        raise
    except Exception as exc:
        if is_rate_limit_exceeded_error(exc):
            raise
        raise EmbeddingError(f"Local embedding generation failed: {exc}") from exc

    raw_list = encoded.tolist() if hasattr(encoded, "tolist") else list(encoded)
    if len(raw_list) != len(texts):
        raise EmbeddingError(
            f"Local embedding count mismatch: expected {len(texts)}, got {len(raw_list)}"
        )
    return [_validate_vector(vec) for vec in raw_list]


def embed_documents(
    texts: List[str],
    org_id: Optional[str] = None,
    local_model_fn: Optional[Callable[[], Any]] = None,
    user_id: Optional[str] = None,
) -> List[List[float]]:
    """Embed a list of document chunks using the active workspace embedding provider."""
    if not texts:
        return []

    cfg = resolve_embedding_config(org_id=org_id)
    funding_mode = cfg.get("funding_mode", FundingMode.BYOK.value)
    logger.info(
        "Generating document embeddings",
        extra={
            "provider": cfg["provider"],
            "model": cfg["model"],
            "funding_mode": funding_mode,
            "org_id": org_id,
            "user_id": user_id,
        },
    )
    rate_limiter.check_and_consume_request(
        funding_mode=funding_mode,
        workspace_id=org_id,
        user_id=user_id,
    )
    with rate_limiter.sync_provider_slot(
        funding_mode=funding_mode,
        workspace_id=org_id,
        user_id=user_id,
        provider=cfg["provider"],
    ):
        if cfg["provider"] == "gemini":
            vectors = _gemini_embed_documents(texts, model=cfg["model"], api_key=cfg["api_key"])
        else:
            vectors = _local_embed_texts(texts, model_name=cfg["model"], local_model_fn=local_model_fn)
    estimated_tokens = max(1, sum(len(t) for t in texts) // 4)
    rate_limiter.record_token_usage(
        funding_mode=funding_mode,
        workspace_id=org_id,
        user_id=user_id,
        tokens=estimated_tokens,
    )
    return vectors


def embed_query(
    text: str,
    org_id: Optional[str] = None,
    local_model_fn: Optional[Callable[[], Any]] = None,
    user_id: Optional[str] = None,
) -> List[float]:
    """Embed a single search query using the active workspace embedding provider."""
    cfg = resolve_embedding_config(org_id=org_id)
    funding_mode = cfg.get("funding_mode", FundingMode.BYOK.value)
    logger.info(
        "Generating query embedding",
        extra={
            "provider": cfg["provider"],
            "model": cfg["model"],
            "funding_mode": funding_mode,
            "org_id": org_id,
            "user_id": user_id,
        },
    )
    rate_limiter.check_and_consume_request(
        funding_mode=funding_mode,
        workspace_id=org_id,
        user_id=user_id,
    )
    with rate_limiter.sync_provider_slot(
        funding_mode=funding_mode,
        workspace_id=org_id,
        user_id=user_id,
        provider=cfg["provider"],
    ):
        if cfg["provider"] == "gemini":
            vector = _gemini_embed_query(text, model=cfg["model"], api_key=cfg["api_key"])
        else:
            vectors = _local_embed_texts([text], model_name=cfg["model"], local_model_fn=local_model_fn)
            vector = vectors[0]
    estimated_tokens = max(1, len(text) // 4)
    rate_limiter.record_token_usage(
        funding_mode=funding_mode,
        workspace_id=org_id,
        user_id=user_id,
        tokens=estimated_tokens,
    )
    return vector
