import asyncio
import inspect
import logging
from typing import Any, Dict, List, Optional

from src.backend.app.services.multi_vector_retriever import multi_vector_retriever
from src.backend.app.services.rag import (
    RetrievalError,
    retrieve_relevant_chunks_with_metadata,
)

logger = logging.getLogger("docusage.hybrid_retriever")

class HybridLegalRetriever:
    """
    Combines MultiVectorRetriever (hierarchical) + Existing Hybrid RAG (dense + sparse).
    Best of both worlds: structure + keyword + semantic.
    """

    def __init__(self):
        self.multi_vector = multi_vector_retriever
        self.rag_function = retrieve_relevant_chunks_with_metadata

    async def retrieve(
        self,
        query: str,
        contract_id: Optional[str] = None,
        top_k: int = 5,
        multi_vector_weight: float = 0.6,
        rag_weight: float = 0.4
    ) -> List[Dict[str, Any]]:
        """
        Retrieve clauses using both MultiVector and existing RAG.
        Combines results using weighted fusion.
        """
        try:
            mv_results = await self.multi_vector.retrieve_clauses(
                query=query,
                contract_id=contract_id,
                top_k=top_k,
            )

            if inspect.iscoroutinefunction(self.rag_function):
                rag_results = await self.rag_function(
                    query=query,
                    contract_id=contract_id,
                    top_k=top_k,
                )
            else:
                rag_results = await asyncio.to_thread(
                    self.rag_function,
                    query=query,
                    contract_id=contract_id,
                    top_k=top_k,
                )

            # Deduplicate with normalized string IDs and fuse populated similarity/RRF scores
            combined_scores: Dict[str, float] = {}
            results_dict: Dict[str, Dict[str, Any]] = {}

            for i, res in enumerate(mv_results):
                raw_id = res.get("id")
                doc_id = str(raw_id) if raw_id is not None else f"mv:{i}"
                raw_score = res.get("retrieval_score")
                score = float(raw_score) if raw_score is not None else 1.0 / (i + 1)
                combined_scores[doc_id] = combined_scores.get(doc_id, 0.0) + (
                    score * multi_vector_weight
                )
                if doc_id not in results_dict:
                    results_dict[doc_id] = dict(res)

            for i, res in enumerate(rag_results):
                raw_id = res.get("id")
                doc_id = str(raw_id) if raw_id is not None else f"rag:{i}"
                raw_score = res.get("retrieval_score")
                score = float(raw_score) if raw_score is not None else 1.0 / (i + 1)
                combined_scores[doc_id] = combined_scores.get(doc_id, 0.0) + (
                    score * rag_weight
                )
                if doc_id not in results_dict:
                    results_dict[doc_id] = dict(res)

            sorted_doc_ids = sorted(
                combined_scores.keys(),
                key=lambda x: combined_scores[x],
                reverse=True,
            )

            fused: List[Dict[str, Any]] = []
            for doc_id in sorted_doc_ids[:top_k]:
                item = dict(results_dict[doc_id])
                item["id"] = doc_id
                item["retrieval_score"] = combined_scores[doc_id]
                fused.append(item)
            return fused

        except (ValueError, RetrievalError):
            raise
        except Exception as e:
            logger.error(f"❌ Hybrid retrieval failed: {e}")
            raise RetrievalError(f"Hybrid retrieval failed: {e}") from e

hybrid_retriever = HybridLegalRetriever()
