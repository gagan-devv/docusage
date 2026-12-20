import asyncio
import json
import logging
import uuid
from typing import Any

import numpy as np
from src.backend.app.config import settings
from src.backend.app.services.circuit_breaker import (
    CircuitOpenError,
    is_rate_limit_exceeded_error,
)
from src.backend.app.services.embeddings import (
    embed_query,
    get_active_embedding_model,
)
from src.backend.app.services.rag import (
    RetrievalError,
    _resolve_contract_org_id,
    _safe_register_vector,
    compute_bm25_sparse_scores,
    compute_cosine_similarity,
    decode_pgvector,
    get_embedding_model,
)
from src.backend.app.utils.db import get_db_connection, get_guarded_cursor, release_db_connection

logger = logging.getLogger("docusage.multi_vector")


class LegalMultiVectorRetriever:
    """
    Hierarchical retriever for legal contracts.
    - Parents: Contract sections
    - Children: Individual clauses
    """

    async def retrieve_clauses(
        self,
        query: str,
        contract_id: str | None = None,
        top_k: int = 5,
        use_reranker: bool = False,
        filter_metadata: dict[str, Any] | None = None,
        org_id: str | None = None,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Retrieve clauses using MultiVector approach.
        1. Search for matching child clauses using hybrid retrieval.
        2. Resolve those child clauses to their parent documents (sections).
        3. Return the parent documents to provide full section context.
        """
        if contract_id is None or not str(contract_id).strip():
            raise ValueError("contract_id is required for multi-vector retrieval")
        valid_uuid = str(uuid.UUID(str(contract_id)))

        return await asyncio.to_thread(
            self._retrieve_clauses_sync,
            query,
            valid_uuid,
            top_k,
            use_reranker,
            filter_metadata,
            org_id,
            user_id,
        )

    def _retrieve_clauses_sync(
        self,
        query: str,
        valid_uuid: str,
        top_k: int,
        use_reranker: bool,
        filter_metadata: dict[str, Any] | None,
        org_id: str | None = None,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        conn = None
        try:
            conn = get_db_connection()
            _safe_register_vector(conn)
            cursor = get_guarded_cursor(conn)

            resolved_org_id = org_id or _resolve_contract_org_id(cursor, valid_uuid)
            active_model = get_active_embedding_model(org_id=resolved_org_id)
            embed_kwargs: dict[str, Any] = {"org_id": resolved_org_id, "local_model_fn": get_embedding_model}
            if user_id is not None:
                embed_kwargs["user_id"] = user_id
            query_embedding = np.asarray(
                embed_query(query, **embed_kwargs),
                dtype=np.float32,
            )

            # 1. Fetch child clauses scoped to contract_id and active embedding model
            cursor.execute(
                """
                SELECT id, text, clause_type, entities, embedding, parent_document_id
                FROM clauses
                WHERE contract_id = %s AND embedding_model = %s
                """,
                (valid_uuid, active_model),
            )
            rows = cursor.fetchall()

            if not rows:
                cursor.close()
                return []

            all_chunks = []
            dense_scores = []
            for r in rows:
                (
                    clause_id,
                    clause_text,
                    clause_type,
                    raw_entities,
                    clause_emb,
                    parent_doc_id,
                ) = r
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
                    "parent_document_id": parent_doc_id,
                    "contract_id": valid_uuid,
                }
                all_chunks.append(chk_obj)

                decoded_emb = decode_pgvector(clause_emb)
                if decoded_emb is not None:
                    sim = compute_cosine_similarity(query_embedding, decoded_emb)
                else:
                    sim = 0.0
                dense_scores.append(sim)

            # Sparse BM25 scores
            sparse_scores = compute_bm25_sparse_scores(query, all_chunks)

            # RRF Fusion
            dense_ranked_indices = np.argsort(dense_scores)[::-1]
            dense_ranks = {
                idx: rank + 1 for rank, idx in enumerate(dense_ranked_indices)
            }
            sparse_ranked_indices = np.argsort(sparse_scores)[::-1]
            sparse_ranks = {
                idx: rank + 1 for rank, idx in enumerate(sparse_ranked_indices)
            }

            rrf_k = 60.0
            fused_candidates = []
            for idx, chk in enumerate(all_chunks):
                d_rank = dense_ranks[idx]
                s_rank = sparse_ranks[idx]
                rrf_score = (1.0 / (rrf_k + d_rank)) + (1.0 / (rrf_k + s_rank))
                chk["retrieval_score"] = float(rrf_score)
                fused_candidates.append((chk, rrf_score))

            fused_candidates.sort(key=lambda x: x[1], reverse=True)

            # 2. Extract top child clauses in RRF rank order
            top_child_chunks = [c for c, _ in fused_candidates[: top_k * 2]]

            # 3. Resolve parent documents while preserving RRF rank order & deduplicating
            ordered_parent_ids: list[str] = []
            parent_best_score: dict[str, float] = {}
            for c in top_child_chunks:
                pid = c.get("parent_document_id")
                if pid is None:
                    continue
                pid_str = str(pid)
                score = float(c.get("retrieval_score", 0.0))
                if pid_str not in parent_best_score:
                    ordered_parent_ids.append(pid_str)
                    parent_best_score[pid_str] = score
                else:
                    parent_best_score[pid_str] = max(parent_best_score[pid_str], score)

            results = []
            if ordered_parent_ids:
                format_strings = ",".join(["%s"] * len(ordered_parent_ids))
                cursor.execute(
                    f"""
                    SELECT id, text, clause_type, metadata, contract_id
                    FROM parent_documents
                    WHERE id IN ({format_strings}) AND contract_id = %s AND embedding_model = %s
                    """,
                    (*ordered_parent_ids, valid_uuid, active_model),
                )
                parent_rows = cursor.fetchall()

                parent_by_id: dict[str, dict[str, Any]] = {}
                for pr in parent_rows:
                    p_id, p_text, p_type, p_metadata, p_contract = pr
                    p_id_str = str(p_id)
                    p_meta_dict = (
                        p_metadata
                        if isinstance(p_metadata, dict)
                        else json.loads(p_metadata)
                        if isinstance(p_metadata, str) and p_metadata.startswith("{")
                        else {}
                    )

                    parent_by_id[p_id_str] = {
                        "id": p_id_str,
                        "text": p_text,
                        "clause_type": p_type,
                        "entities": p_meta_dict,
                        "page_number": p_meta_dict.get("page_number", 1),
                        "section_header": p_meta_dict.get("section_header", "Document"),
                        "parent_document_id": p_id_str,
                        "contract_id": str(p_contract),
                        "retrieval_score": parent_best_score.get(p_id_str, 0.0),
                    }

                for pid_str in ordered_parent_ids:
                    if pid_str in parent_by_id:
                        results.append(parent_by_id[pid_str])

            # If no parent documents found (e.g. legacy data), fallback to child chunks
            if not results:
                results = top_child_chunks[:top_k]

            cursor.close()

            # Optional Re-ranking
            if use_reranker and settings.enable_reranker and len(results) > 1:
                results = self._rerank_results(query, results)

            return results[:top_k]

        except (RetrievalError, CircuitOpenError):
            raise
        except Exception as exc:
            if is_rate_limit_exceeded_error(exc):
                raise
            logger.error(f"❌ MultiVector retrieval failed: {exc}")
            raise RetrievalError(f"MultiVector retrieval failed: {exc}") from exc
        finally:
            if conn is not None:
                release_db_connection(conn)

    def _rerank_results(
        self, query: str, results: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Re-rank results using cross-encoder."""
        try:
            # Simple dummy re-ranker logic for now if FlagReranker is not installed
            # You would integrate FlagReranker here.
            return results
        except Exception as e:
            logger.warning(f"⚠️ Re-ranking failed: {e}")
            return results


multi_vector_retriever = LegalMultiVectorRetriever()
