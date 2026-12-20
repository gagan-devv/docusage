"""Offline unit tests for RAG, MultiVector, and Hybrid retrievers."""

from __future__ import annotations

import uuid
import numpy as np
import pytest

from src.backend.app.services import hybrid_retriever as hybrid_mod
from src.backend.app.services import multi_vector_retriever as mv_mod
from src.backend.app.services import rag as rag_mod
from src.backend.app.services.rag import (
    RetrievalError,
    decode_pgvector,
    retrieve_relevant_chunks_with_metadata,
    retrieve_relevant_clauses,
)
from tests.fakes import FakeEmbeddingModel, FakePGConnection


def _vec_literal(vec: np.ndarray) -> str:
    return "[" + ", ".join(f"{float(x):.6f}" for x in vec.tolist()) + "]"


def test_retrievers_decode_pgvector_strings_and_arrays_and_raise_on_db_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rag.py decodes ndarray, list[float], and pgvector string vectors and raises RetrievalError on failures."""
    contract_id = str(uuid.uuid4())
    embedder = FakeEmbeddingModel()

    query = "indemnification liability cap"
    q_vec = embedder.encode(query)

    # Construct 3 vectors:
    # 1. Exact match as pgvector string "[...]"
    # 2. Orthogonal/different vector as list[float]
    # 3. Different vector as np.ndarray
    other_vec_1 = embedder.encode("governing law jurisdiction Delaware")
    other_vec_2 = embedder.encode("confidentiality non-disclosure obligations")

    conn = FakePGConnection()
    conn.add_handler(
        "FROM clauses",
        handler=lambda sql, params: (
            [
                (
                    1,
                    "Governing law shall be Delaware.",
                    "Governing Law",
                    '{"page_number": 4, "section_header": "Misc"}',
                    other_vec_1.tolist(),
                ),
                (
                    2,
                    "Confidentiality obligations survive termination.",
                    "Confidentiality",
                    {"page_number": 3, "section_header": "NDA"},
                    other_vec_2,
                ),
                (
                    3,
                    "Indemnification liability cap is limited to fees paid.",
                    "Indemnification",
                    '{"page_number": 2, "section_header": "Liability"}',
                    _vec_literal(q_vec),
                ),
            ]
            if params and params[0] == contract_id
            else []
        ),
    )

    monkeypatch.setattr(rag_mod, "get_db_connection", lambda: conn)
    monkeypatch.setattr(rag_mod, "release_db_connection", lambda c: None)
    monkeypatch.setattr(rag_mod, "get_embedding_model", lambda: embedder)
    monkeypatch.setattr(rag_mod, "get_active_embedding_model", lambda org_id=None: "local:all-mpnet-base-v2")

    chunks = retrieve_relevant_chunks_with_metadata(query, contract_id, top_k=3)
    assert len(chunks) == 3
    assert chunks[0]["id"] == 3
    assert "retrieval_score" in chunks[0]
    assert chunks[0]["retrieval_score"] > 0.0
    assert any("WHERE contract_id = %s AND embedding_model = %s" in sql for sql, _ in conn.executed_queries)

    clauses = retrieve_relevant_clauses(query, contract_id, top_k=2)
    assert len(clauses) == 2
    assert "Indemnification liability cap" in clauses[0]

    # Empty contract (0 ingested clauses) returns []
    empty_contract_id = str(uuid.uuid4())
    assert retrieve_relevant_chunks_with_metadata(query, empty_contract_id, top_k=3) == []

    # DB failure must raise RetrievalError, never return []
    broken_conn = FakePGConnection()
    broken_conn.add_handler("FROM clauses", error=RuntimeError("db connection lost"))
    monkeypatch.setattr(rag_mod, "get_db_connection", lambda: broken_conn)

    with pytest.raises(RetrievalError):
        retrieve_relevant_chunks_with_metadata(query, contract_id, top_k=3)

    with pytest.raises(RetrievalError):
        retrieve_relevant_clauses(query, contract_id, top_k=3)

    # Embedding failure must raise RetrievalError
    class BrokenEmbedder:
        def encode(self, texts):
            raise RuntimeError("embedding model failed")

    monkeypatch.setattr(rag_mod, "get_db_connection", lambda: conn)
    monkeypatch.setattr(rag_mod, "get_embedding_model", lambda: BrokenEmbedder())
    with pytest.raises(RetrievalError):
        retrieve_relevant_chunks_with_metadata(query, contract_id, top_k=3)


@pytest.mark.asyncio
async def test_multi_vector_retriever_requires_contract_id_preserves_rrf_order_and_dedupes_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MultiVector requires contract_id, preserves RRF order across parent_documents, and Hybrid normalizes IDs."""
    retriever = mv_mod.LegalMultiVectorRetriever()

    # Missing/empty contract_id must raise ValueError before touching DB
    with pytest.raises(ValueError):
        await retriever.retrieve_clauses("termination notice", contract_id=None)

    with pytest.raises(ValueError):
        await retriever.retrieve_clauses("termination notice", contract_id="")

    contract_id = str(uuid.uuid4())
    parent_best = str(uuid.uuid4())
    parent_second = str(uuid.uuid4())

    embedder = FakeEmbeddingModel()
    query = "termination notice period thirty days"
    q_vec = embedder.encode(query)
    mid_vec = embedder.encode("payment terms net sixty")
    low_vec = embedder.encode("entire agreement severability")

    conn = FakePGConnection()
    conn.add_handler(
        "FROM clauses",
        rows=[
            (
                10,
                "Entire agreement and severability.",
                "General",
                '{"page_number": 5, "section_header": "General"}',
                low_vec.tolist(),
                parent_second,
            ),
            (
                11,
                "Termination notice period is thirty days written notice.",
                "Termination",
                '{"page_number": 2, "section_header": "Termination"}',
                _vec_literal(q_vec),
                parent_best,
            ),
            (
                12,
                "Another termination notice clause in same section.",
                "Termination",
                '{"page_number": 2, "section_header": "Termination"}',
                _vec_literal(mid_vec),
                parent_best,
            ),
        ],
    )
    # Return parent rows in reverse order to verify RRF rank preservation
    conn.add_handler(
        "FROM parent_documents",
        rows=[
            (
                uuid.UUID(parent_second),
                "Section 5: General Provisions...",
                "General",
                '{"page_number": 5, "section_header": "General"}',
                uuid.UUID(contract_id),
            ),
            (
                uuid.UUID(parent_best),
                "Section 2: Termination...",
                "Termination",
                '{"page_number": 2, "section_header": "Termination"}',
                uuid.UUID(contract_id),
            ),
        ],
    )

    monkeypatch.setattr(mv_mod, "get_db_connection", lambda: conn)
    monkeypatch.setattr(mv_mod, "release_db_connection", lambda c: None)
    monkeypatch.setattr(mv_mod, "get_embedding_model", lambda: embedder)

    results = await retriever.retrieve_clauses(query, contract_id=contract_id, top_k=5)
    assert [r["id"] for r in results] == [parent_best, parent_second]
    assert results[0]["retrieval_score"] >= results[1]["retrieval_score"]
    assert all("WHERE contract_id = %s" in sql for sql, _ in conn.executed_queries if "FROM clauses" in sql)

    # DB failure in MultiVector must raise RetrievalError instead of returning []
    broken_conn = FakePGConnection()
    broken_conn.add_handler("FROM clauses", error=RuntimeError("parent lookup failed"))
    monkeypatch.setattr(mv_mod, "get_db_connection", lambda: broken_conn)

    with pytest.raises(RetrievalError):
        await retriever.retrieve_clauses(query, contract_id=contract_id, top_k=5)

    # HybridLegalRetriever ID normalization (UUID vs str, int vs str) and score fusion
    hybrid = hybrid_mod.HybridLegalRetriever()
    shared_uuid = uuid.uuid4()
    mv_only_uuid = uuid.uuid4()

    class StubMV:
        async def retrieve_clauses(self, query: str, contract_id: str | None = None, top_k: int = 5):
            return [
                {"id": shared_uuid, "text": "Shared parent", "retrieval_score": 0.5},
                {"id": mv_only_uuid, "text": "MV only", "retrieval_score": 0.4},
            ]

    def stub_rag(query: str, contract_id: str | None = None, top_k: int = 5):
        return [
            {"id": str(shared_uuid), "text": "Shared clause", "retrieval_score": 0.8},
            {"id": 42, "text": "RAG int clause", "retrieval_score": 0.9},
        ]

    hybrid.multi_vector = StubMV()  # type: ignore[assignment]
    hybrid.rag_function = stub_rag

    fused = await hybrid.retrieve(query, contract_id=contract_id, top_k=5, multi_vector_weight=0.6, rag_weight=0.4)
    fused_ids = [r["id"] for r in fused]
    # shared_uuid: 0.5*0.6 + 0.8*0.4 = 0.62
    # 42 ("42"): 0.9*0.4 = 0.36
    # mv_only_uuid: 0.4*0.6 = 0.24
    assert len(fused_ids) == 3
    assert str(fused_ids[0]) == str(shared_uuid)
    assert str(fused_ids[1]) == "42"
    assert str(fused_ids[2]) == str(mv_only_uuid)


def test_decode_pgvector_accepts_vector_objects() -> None:
    """decode_pgvector supports pgvector Vector-like objects with .to_numpy() or .to_list()."""
    class FakeVectorNumpy:
        def to_numpy(self):
            return np.array([0.25, 0.5, 0.75], dtype=np.float64)

    class FakeVectorList:
        def to_list(self):
            return [1.0, 2.0, 3.0]

    vec_np = decode_pgvector(FakeVectorNumpy())
    assert isinstance(vec_np, np.ndarray)
    assert vec_np.dtype == np.float32
    assert np.allclose(vec_np, np.array([0.25, 0.5, 0.75], dtype=np.float32))

    vec_list = decode_pgvector(FakeVectorList())
    assert isinstance(vec_list, np.ndarray)
    assert vec_list.dtype == np.float32
    assert np.allclose(vec_list, np.array([1.0, 2.0, 3.0], dtype=np.float32))

    assert decode_pgvector(None) is None
    assert np.allclose(decode_pgvector(b"[0.1, 0.2]"), np.array([0.1, 0.2], dtype=np.float32))
    assert np.allclose(decode_pgvector(memoryview(b"[0.3, 0.4]")), np.array([0.3, 0.4], dtype=np.float32))
