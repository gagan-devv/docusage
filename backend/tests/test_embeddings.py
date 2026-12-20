"""Tests for unified embeddings service, Gemini 768-dim enforcement, stamping, filtering, and re-embedding."""

from __future__ import annotations

import importlib.util
import json
import uuid
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import httpx
import numpy as np
import pytest

from src.backend.app.services import embeddings as emb_mod
from src.backend.app.services import multi_vector_retriever as mv_mod
from src.backend.app.services import provider_manager as pm_mod
from src.backend.app.services import rag as rag_mod
from src.backend.worker.tasks import ingest_contract_with_parents
from tests.fakes import FakeEmbeddingModel, FakePGConnection

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_vec(seed_val: float, dim: int = 768) -> List[float]:
    vec = [0.0] * dim
    vec[0] = seed_val
    vec[1] = 1.0 - seed_val if dim > 1 else 0.0
    return vec


class _FakeHTTPResponse:
    def __init__(self, status_code: int, payload: Dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("POST", "https://example.test"),
                response=httpx.Response(self.status_code),
            )

    def json(self) -> Dict[str, Any]:
        return self._payload


def test_gemini_embed_documents_uses_batch_embed_contents_and_enforces_768(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini embed_documents must call batchEmbedContents (not single embedContent), pass outputDimensionality=768, and return 1 vector per doc."""
    captured_calls: List[Dict[str, Any]] = []

    class FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> _FakeHTTPResponse:
            captured_calls.append({"url": url, "headers": headers, "json": json})
            reqs = json["requests"]
            return _FakeHTTPResponse(
                200,
                {
                    "embeddings": [
                        {"values": _make_vec(0.1 * (i + 1), dim=768)}
                        for i in range(len(reqs))
                    ]
                },
            )

    async def fake_active_setting(org_id: str | None = None) -> Dict[str, Any]:
        return {
            "provider": "gemini",
            "selected_embedding": "gemini-embedding-001",
            "has_api_key": True,
        }

    monkeypatch.setattr(pm_mod, "get_active_setting", fake_active_setting)
    monkeypatch.setattr(pm_mod, "get_active_decrypted_api_key", lambda org_id=None: "test-gemini-key")
    monkeypatch.setattr(emb_mod.httpx, "Client", FakeClient)

    texts = ["Clause one payment terms", "Clause two indemnification", "Clause three termination"]
    vectors = emb_mod.embed_documents(texts, org_id="org-1")

    assert len(captured_calls) == 1
    call = captured_calls[0]
    assert call["url"].endswith("/models/gemini-embedding-001:batchEmbedContents")
    assert call["headers"]["x-goog-api-key"] == "test-gemini-key"
    reqs = call["json"]["requests"]
    assert len(reqs) == 3
    for idx, req in enumerate(reqs):
        assert req["outputDimensionality"] == 768
        assert req["taskType"] == "RETRIEVAL_DOCUMENT"
        assert req["content"]["parts"] == [{"text": texts[idx]}]

    assert len(vectors) == 3
    assert all(len(v) == 768 for v in vectors)
    # Distinct vectors (not aggregated into one)
    assert vectors[0] != vectors[1] != vectors[2]
    assert emb_mod.embed_documents([], org_id="org-1") == []


def test_gemini_embed_documents_rejects_aggregated_count_and_wrong_dimension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini embed_documents must raise EmbeddingError if count != len(texts) or dim != 768."""

    class AggregatedClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "AggregatedClient":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> _FakeHTTPResponse:
            # Simulates returning a single aggregated vector instead of 2
            return _FakeHTTPResponse(200, {"embeddings": [{"values": _make_vec(0.5, dim=768)}]})

    async def fake_active_setting(org_id: str | None = None) -> Dict[str, Any]:
        return {"provider": "gemini", "selected_embedding": "gemini-embedding-001"}

    monkeypatch.setattr(pm_mod, "get_active_setting", fake_active_setting)
    monkeypatch.setattr(pm_mod, "get_active_decrypted_api_key", lambda org_id=None: "test-gemini-key")
    monkeypatch.setattr(emb_mod.httpx, "Client", AggregatedClient)

    with pytest.raises(emb_mod.EmbeddingError, match="count mismatch"):
        emb_mod.embed_documents(["doc A", "doc B"], org_id="org-1")

    class WrongDimClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "WrongDimClient":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> _FakeHTTPResponse:
            # Simulates 3072 default dimension leaking through
            return _FakeHTTPResponse(200, {"embeddings": [{"values": _make_vec(0.5, dim=3072)}]})

    monkeypatch.setattr(emb_mod.httpx, "Client", WrongDimClient)
    with pytest.raises(emb_mod.EmbeddingError, match="dimension mismatch"):
        emb_mod.embed_documents(["doc A"], org_id="org-1")


def test_gemini_embed_query_enforces_768_and_fails_closed_without_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemini embed_query must pass outputDimensionality=768, RETRIEVAL_QUERY, and fail closed if key is missing."""
    captured: List[Dict[str, Any]] = []

    class QueryClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "QueryClient":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> _FakeHTTPResponse:
            captured.append({"url": url, "json": json})
            return _FakeHTTPResponse(200, {"embedding": {"values": _make_vec(0.42, dim=768)}})

    async def fake_active_setting(org_id: str | None = None) -> Dict[str, Any]:
        return {"provider": "gemini", "selected_embedding": "gemini-embedding-001"}

    monkeypatch.setattr(pm_mod, "get_active_setting", fake_active_setting)
    monkeypatch.setattr(pm_mod, "get_active_decrypted_api_key", lambda org_id=None: "test-gemini-key")
    monkeypatch.setattr(emb_mod.httpx, "Client", QueryClient)

    vec = emb_mod.embed_query("limitation of liability", org_id="org-1")
    assert len(vec) == 768
    assert captured[0]["url"].endswith("/models/gemini-embedding-001:embedContent")
    assert captured[0]["json"]["outputDimensionality"] == 768
    assert captured[0]["json"]["taskType"] == "RETRIEVAL_QUERY"

    # Missing key fails closed
    monkeypatch.setattr(pm_mod, "get_active_decrypted_api_key", lambda org_id=None: "")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(emb_mod.EmbeddingError, match="API key"):
        emb_mod.embed_query("limitation of liability", org_id="org-1")


def test_org_scoped_provider_selection_and_local_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """embed_documents/embed_query routes per org_id and falls back to local sentence-transformers."""
    fake_local = FakeEmbeddingModel()

    async def fake_active_setting(org_id: str | None = None) -> Dict[str, Any]:
        if org_id == "org-gemini":
            return {"provider": "gemini", "selected_embedding": "gemini-embedding-001"}
        return {
            "provider": "local",
            "selected_embedding": "sentence-transformers/all-mpnet-base-v2",
        }

    monkeypatch.setattr(pm_mod, "get_active_setting", fake_active_setting)
    monkeypatch.setattr(emb_mod, "get_local_embedding_model", lambda name=None: fake_local)

    assert emb_mod.get_active_embedding_model(org_id="org-gemini") == "gemini-embedding-001"
    assert (
        emb_mod.get_active_embedding_model(org_id="org-local")
        == "sentence-transformers/all-mpnet-base-v2"
    )

    local_vecs = emb_mod.embed_documents(["hello world", "contract clause"], org_id="org-local")
    assert len(local_vecs) == 2
    assert all(len(v) == 768 for v in local_vecs)

    q_vec = emb_mod.embed_query("hello world", org_id="org-local")
    assert len(q_vec) == 768

    # DB failure when loading active setting falls back to local
    async def broken_setting(org_id: str | None = None) -> Dict[str, Any]:
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(pm_mod, "get_active_setting", broken_setting)
    cfg = emb_mod.resolve_embedding_config(org_id="org-any")
    assert cfg["provider"] == "local"
    assert cfg["model"] == "sentence-transformers/all-mpnet-base-v2"


def test_ingestion_stamps_embedding_model_on_parents_and_clauses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ingest_contract_with_parents stamps active embedding_model on parent_documents and clauses."""
    monkeypatch.chdir(tmp_path)
    contracts_dir = tmp_path / "data" / "contracts"
    contracts_dir.mkdir(parents=True)
    valid_file = contracts_dir / "contract.txt"
    sentence = "Vendor shall maintain $50,000.00 insurance and 70% uptime across all regions. "
    valid_file.write_text("1. INSURANCE\n" + (sentence * 12), encoding="utf-8")

    org_id = str(uuid.uuid4())
    contract_id = str(uuid.uuid4())

    executed: List[tuple[str, Any]] = []
    parent_seq = iter([str(uuid.uuid4()), str(uuid.uuid4())])

    mock_cursor = MagicMock()

    def _execute(sql: str, params: Any = None) -> None:
        executed.append((sql.strip(), params))

    def _fetchone() -> Any:
        last_sql = executed[-1][0].upper()
        if "SELECT ORG_ID FROM CONTRACTS" in last_sql:
            return (org_id,)
        return (next(parent_seq),)

    mock_cursor.execute.side_effect = _execute
    mock_cursor.fetchone.side_effect = _fetchone

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("src.backend.worker.tasks.get_db_connection", return_value=mock_conn), \
         patch("src.backend.worker.tasks.release_db_connection"), \
         patch("src.backend.worker.tasks.get_active_embedding_model", return_value="gemini-embedding-001"), \
         patch("src.backend.worker.tasks.generate_embeddings", side_effect=lambda texts, org_id=None: [[0.1] * 768 for _ in texts]):
        count = ingest_contract_with_parents(contract_id, str(valid_file))
        assert count >= 1

    parent_inserts = [p for sql, p in executed if "INSERT INTO PARENT_DOCUMENTS" in sql.upper()]
    clause_inserts = [p for sql, p in executed if "INSERT INTO CLAUSES" in sql.upper()]
    assert parent_inserts
    assert clause_inserts
    assert all(params[-1] == "gemini-embedding-001" for params in parent_inserts)
    assert all(params[-1] == "gemini-embedding-001" for params in clause_inserts)


@pytest.mark.asyncio
async def test_retrieval_filters_by_active_embedding_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both rag.py and MultiVectorRetriever must filter clauses/parents by active embedding_model."""
    contract_id = str(uuid.uuid4())
    parent_id = str(uuid.uuid4())
    embedder = FakeEmbeddingModel()
    q_vec = embedder.encode("indemnification cap")

    # 1. rag.py filtering
    rag_conn = FakePGConnection()

    def _rag_clauses_handler(sql: str, params: Any) -> List[tuple[Any, ...]]:
        # Simulate DB filtering: only return rows matching active model
        assert "embedding_model = %s" in sql
        active_model = params[1]
        if active_model == "gemini-embedding-001":
            return [
                (
                    1,
                    "Fresh Gemini clause: indemnification cap applies.",
                    "Indemnification",
                    {"page_number": 1, "section_header": "Liability"},
                    q_vec.tolist(),
                )
            ]
        return []

    rag_conn.add_handler("FROM clauses", handler=_rag_clauses_handler)
    monkeypatch.setattr(rag_mod, "get_db_connection", lambda: rag_conn)
    monkeypatch.setattr(rag_mod, "release_db_connection", lambda c: None)
    monkeypatch.setattr(rag_mod, "get_active_embedding_model", lambda org_id=None: "gemini-embedding-001")
    monkeypatch.setattr(rag_mod, "embed_query", lambda text, org_id=None, local_model_fn=None: q_vec.tolist())

    chunks = rag_mod.retrieve_relevant_chunks_with_metadata("indemnification cap", contract_id, top_k=3)
    assert len(chunks) == 1
    assert "Fresh Gemini clause" in chunks[0]["text"]

    # If active model changes to one with no stamped rows, stale vectors are excluded
    monkeypatch.setattr(rag_mod, "get_active_embedding_model", lambda org_id=None: "sentence-transformers/all-mpnet-base-v2")
    assert rag_mod.retrieve_relevant_chunks_with_metadata("indemnification cap", contract_id, top_k=3) == []

    # 2. MultiVectorRetriever filtering
    mv_conn = FakePGConnection()

    def _mv_clauses_handler(sql: str, params: Any) -> List[tuple[Any, ...]]:
        assert "embedding_model = %s" in sql
        if params[1] == "gemini-embedding-001":
            return [
                (
                    10,
                    "Fresh Gemini child clause.",
                    "Indemnification",
                    json.dumps({"page_number": 1, "section_header": "Liability"}),
                    q_vec.tolist(),
                    parent_id,
                )
            ]
        return []

    def _mv_parents_handler(sql: str, params: Any) -> List[tuple[Any, ...]]:
        assert "embedding_model = %s" in sql
        if params[-1] == "gemini-embedding-001":
            return [
                (
                    uuid.UUID(parent_id),
                    "Fresh Gemini parent section.",
                    "Section",
                    {"page_number": 1, "section_header": "Liability"},
                    uuid.UUID(contract_id),
                )
            ]
        return []

    mv_conn.add_handler("FROM clauses", handler=_mv_clauses_handler)
    mv_conn.add_handler("FROM parent_documents", handler=_mv_parents_handler)
    monkeypatch.setattr(mv_mod, "get_db_connection", lambda: mv_conn)
    monkeypatch.setattr(mv_mod, "release_db_connection", lambda c: None)
    monkeypatch.setattr(mv_mod, "get_active_embedding_model", lambda org_id=None: "gemini-embedding-001")
    monkeypatch.setattr(mv_mod, "embed_query", lambda text, org_id=None, local_model_fn=None: q_vec.tolist())

    retriever = mv_mod.LegalMultiVectorRetriever()
    mv_results = await retriever.retrieve_clauses("indemnification cap", contract_id=contract_id, top_k=3)
    assert len(mv_results) == 1
    assert mv_results[0]["text"] == "Fresh Gemini parent section."


def test_reembed_documents_script_updates_stale_rows_and_respects_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """scripts/reembed_documents.py re-embeds stale/NULL rows, stamps embedding_model, and supports dry-run."""
    spec = importlib.util.spec_from_file_location(
        "reembed_documents",
        REPO_ROOT / "scripts" / "reembed_documents.py",
    )
    reembed_mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(reembed_mod)

    org_id = str(uuid.uuid4())
    contract_id = str(uuid.uuid4())
    parent_id = str(uuid.uuid4())

    conn = FakePGConnection()
    conn.add_handler("SELECT id, org_id FROM contracts", rows=[(uuid.UUID(contract_id), uuid.UUID(org_id))])
    conn.add_handler("FROM parent_documents", rows=[(uuid.UUID(parent_id), "Parent section text")])
    conn.add_handler("FROM clauses", rows=[(101, "Child clause text 1"), (102, "Child clause text 2")])

    monkeypatch.setattr(reembed_mod, "get_db_connection", lambda: conn)
    monkeypatch.setattr(reembed_mod, "release_db_connection", lambda c: None)
    monkeypatch.setattr(reembed_mod, "get_active_embedding_model", lambda org_id=None: "gemini-embedding-001")
    monkeypatch.setattr(
        reembed_mod,
        "embed_documents",
        lambda texts, org_id=None: [_make_vec(0.25, dim=768) for _ in texts],
    )

    dry_summary = reembed_mod.reembed_documents(org_id=org_id, dry_run=True)
    assert dry_summary == {"contracts": 1, "parent_documents": 1, "clauses": 2}
    assert not any("UPDATE " in sql for sql, _ in conn.executed_queries)

    summary = reembed_mod.reembed_documents(org_id=org_id, dry_run=False)
    assert summary == {"contracts": 1, "parent_documents": 1, "clauses": 2}

    parent_updates = [p for sql, p in conn.executed_queries if sql.startswith("UPDATE parent_documents")]
    clause_updates = [p for sql, p in conn.executed_queries if sql.startswith("UPDATE clauses")]
    assert len(parent_updates) == 1
    assert parent_updates[0][1] == "gemini-embedding-001"
    assert len(clause_updates) == 2
    assert all(p[1] == "gemini-embedding-001" for p in clause_updates)
