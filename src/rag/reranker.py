from typing import List
import numpy as np

from sentence_transformers import CrossEncoder

from src.rag.document import RAGDocument

from src.rag.retrieval_text import build_retrieval_text


def rerank_documents(
    query: str,
    candidate_documents: List[RAGDocument],
    model: CrossEncoder,
) -> List[RAGDocument]:
    if not candidate_documents:
        return []

    pairs = [(query, build_retrieval_text(candidate_document)) for candidate_document in candidate_documents]

    reranker_scores = model.predict(
        pairs,
        batch_size=2,
    )

    reranked_indices = np.argsort(reranker_scores)[::-1]

    return [candidate_documents[i] for i in reranked_indices]