from typing import List

from src.backend.app.services.rag import retrieve_relevant_chunks_with_metadata


class RetrieverAgent:
    """Deprecated wrapper delegating clause retrieval to services.rag."""

    def retrieve(self, query: str, contract_id: str, top_k: int = 3) -> List[str]:
        chunks = retrieve_relevant_chunks_with_metadata(query, contract_id, top_k=top_k)
        return [chunk.get("text", "") for chunk in chunks]
