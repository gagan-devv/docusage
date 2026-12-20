import json
import re
import uuid
from typing import Any, Dict, List, Optional

import numpy as np
from sentence_transformers import SentenceTransformer

from src.backend.app.config import settings
from src.backend.app.services.circuit_breaker import (
    CircuitOpenError,
    is_rate_limit_exceeded_error,
)
from src.backend.app.services.embeddings import (
    embed_documents,
    embed_query,
    get_active_embedding_model,
    get_local_embedding_model,
)
from src.backend.app.utils.db import get_db_connection, get_guarded_cursor, release_db_connection
from src.backend.app.utils.metrics import rag_search_duration_seconds

try:
    from pgvector.psycopg2 import register_vector
except Exception:  # pragma: no cover - optional at import time
    register_vector = None  # type: ignore[assignment]


class RetrievalError(Exception):
    """Raised when vector decoding, embedding generation, or DB retrieval fails."""


_model: Optional[SentenceTransformer] = None

def get_embedding_model() -> SentenceTransformer:
    global _model
    if _model is None:
        _model = get_local_embedding_model(settings.embedding_model_name)
    return _model


def _resolve_contract_org_id(cursor: Any, contract_id: str) -> Optional[str]:
    """Look up contracts.org_id for workspace-scoped embedding selection."""
    try:
        cursor.execute("SELECT org_id FROM contracts WHERE id = %s", (contract_id,))
        row = cursor.fetchone()
        if row and row[0]:
            return str(uuid.UUID(str(row[0])))
    except Exception:
        return None
    return None

def chunk_contract(file_path: str, chunk_size: int = 512) -> List[str]:
    with open(file_path, "r", encoding="utf-8") as f:
        text = f.read()

    return [text[i:i+chunk_size] for i in range(0, len(text), chunk_size)]

def _safe_register_vector(conn: Any) -> None:
    """Register pgvector adapter on a psycopg2 connection without failing on fake connections."""
    if register_vector is None:
        return
    try:
        register_vector(conn)
    except Exception:
        pass


def decode_pgvector(raw: Any) -> Optional[np.ndarray]:
    """Decode a pgvector column value from Vector, ndarray, sequence, bytes, or '[...]' string."""
    if raw is None:
        return None
    if isinstance(raw, np.ndarray):
        return raw.astype(np.float32, copy=False)
    to_numpy = getattr(raw, "to_numpy", None)
    if callable(to_numpy):
        return np.asarray(to_numpy(), dtype=np.float32)
    to_list = getattr(raw, "to_list", None)
    if callable(to_list):
        return np.asarray(to_list(), dtype=np.float32)
    if isinstance(raw, (list, tuple)):
        return np.asarray(raw, dtype=np.float32)
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw = bytes(raw).decode("utf-8")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise RetrievalError(f"Invalid pgvector string literal: {exc}") from exc
            return np.asarray(parsed, dtype=np.float32)
        raise RetrievalError(f"Unsupported pgvector string format: {raw!r}")
    raise RetrievalError(f"Unsupported pgvector type: {type(raw).__name__}")


def compute_cosine_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    if vec_a.size == 0 or vec_b.size == 0 or vec_a.shape != vec_b.shape:
        return 0.0
    norm_a = np.linalg.norm(vec_a)
    norm_b = np.linalg.norm(vec_b)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(np.dot(vec_a, vec_b) / (norm_a * norm_b))

def generate_embeddings(chunks: List[str], org_id: Optional[str] = None) -> List[List[float]]:
    return embed_documents(chunks, org_id=org_id, local_model_fn=get_embedding_model)


def compute_bm25_sparse_scores(query: str, chunks: List[Dict[str, Any]]) -> List[float]:
    """Compute BM25-style keyword relevance scores for sparse retrieval."""
    if not query or not chunks:
        return [0.0] * len(chunks)

    stop_words = {"the", "a", "an", "and", "or", "in", "on", "at", "of", "to", "for", "with", "by", "is", "be", "are", "this", "that", "shall"}
    query_tokens = [t.lower() for t in re.findall(r'[a-zA-Z0-9%\$]+', query) if t.lower() not in stop_words]
    if not query_tokens:
        query_tokens = [t.lower() for t in query.split()]

    scores = []
    for chk in chunks:
        text = chk.get("text", "").lower()
        score = 0.0
        for token in query_tokens:
            if token in text:
                weight = 2.5 if any(c.isdigit() or c in "%$" for c in token) else 1.0
                freq = text.count(token)
                score += weight * (freq / (freq + 1.0))
        scores.append(score)
    return scores


@rag_search_duration_seconds.time()
def retrieve_relevant_clauses(
    query: str,
    contract_id: Any,
    top_k: int = 3,
    org_id: Optional[str] = None,
) -> List[str]:
    chunks = retrieve_relevant_chunks_with_metadata(query, contract_id, top_k, org_id=org_id)
    return [c["text"] for c in chunks]


def retrieve_relevant_chunks_with_metadata(
    query: str,
    contract_id: Any,
    top_k: int = 3,
    org_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Hybrid Retrieval: Combines pgvector dense cosine similarity with sparse BM25 keyword matching via RRF."""
    if contract_id is None or not str(contract_id).strip():
        raise ValueError("contract_id is required")
    valid_uuid = str(uuid.UUID(str(contract_id)))

    conn = None
    try:
        conn = get_db_connection()
        _safe_register_vector(conn)
        cursor = get_guarded_cursor(conn)

        resolved_org_id = org_id or _resolve_contract_org_id(cursor, valid_uuid)
        active_model = get_active_embedding_model(org_id=resolved_org_id)
        embed_kwargs: Dict[str, Any] = {"org_id": resolved_org_id, "local_model_fn": get_embedding_model}
        if user_id is not None:
            embed_kwargs["user_id"] = user_id
        query_embedding = np.asarray(
            embed_query(query, **embed_kwargs),
            dtype=np.float32,
        )

        # 1. Fetch all candidate clauses scoped to the contract and active embedding model
        cursor.execute(
            """
            SELECT id, text, clause_type, entities, embedding
            FROM clauses
            WHERE contract_id = %s AND embedding_model = %s
            """,
            (valid_uuid, active_model),
        )
        rows = cursor.fetchall()
        cursor.close()

        if not rows:
            return []

        all_chunks = []
        dense_scores = []
        for r in rows:
            clause_id, clause_text, clause_type, raw_entities, clause_emb = r
            ent_dict = (
                raw_entities
                if isinstance(raw_entities, dict)
                else json.loads(raw_entities)
                if isinstance(raw_entities, str) and raw_entities.startswith("{")
                else {}
            )

            chk_obj = {
                "id": clause_id,
                "text": clause_text,
                "clause_type": clause_type or "Clause",
                "entities": ent_dict,
                "page_number": ent_dict.get("page_number", 1),
                "section_header": ent_dict.get("section_header", "Document"),
            }
            all_chunks.append(chk_obj)

            decoded_emb = decode_pgvector(clause_emb)
            if decoded_emb is not None:
                sim = compute_cosine_similarity(query_embedding, decoded_emb)
            else:
                sim = 0.0
            dense_scores.append(sim)

        # 2. Compute Sparse BM25 scores
        sparse_scores = compute_bm25_sparse_scores(query, all_chunks)

        # 3. Compute Ranks for RRF
        dense_ranked_indices = np.argsort(dense_scores)[::-1]
        dense_ranks = {idx: rank + 1 for rank, idx in enumerate(dense_ranked_indices)}

        sparse_ranked_indices = np.argsort(sparse_scores)[::-1]
        sparse_ranks = {idx: rank + 1 for rank, idx in enumerate(sparse_ranked_indices)}

        # 4. Reciprocal Rank Fusion (RRF) with k=60
        rrf_k = 60.0
        fused_candidates = []
        for idx, chk in enumerate(all_chunks):
            d_rank = dense_ranks[idx]
            s_rank = sparse_ranks[idx]
            rrf_score = (1.0 / (rrf_k + d_rank)) + (1.0 / (rrf_k + s_rank))
            chk["retrieval_score"] = float(rrf_score)
            fused_candidates.append((chk, rrf_score))

        fused_candidates.sort(key=lambda x: x[1], reverse=True)
        return [c for c, _ in fused_candidates[:top_k]]
    except (RetrievalError, CircuitOpenError):
        raise
    except Exception as exc:
        if is_rate_limit_exceeded_error(exc):
            raise
        raise RetrievalError(f"RAG retrieval failed: {exc}") from exc
    finally:
        if conn is not None:
            release_db_connection(conn)
