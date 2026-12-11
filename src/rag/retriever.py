from typing import List

import numpy as np
from sentence_transformers import SentenceTransformer, CrossEncoder

from src.rag.document import RAGDocument

from src.rag.retrieval_ranking import rank_document_indices
from src.rag.reranker import rerank_documents


def retrieve_documents(
    query: str,
    documents: List[RAGDocument],
    document_vectors: np.ndarray,
    embedding_model: SentenceTransformer,
    reranker_model: CrossEncoder,
    top_k: int = 3,
) -> List[RAGDocument]:
    if not documents:
        return []

    query_vector = embedding_model.encode_query(
        query,
        normalize_embeddings=True,
        batch_size=2,
    )

    top_k_indices = rank_document_indices(
        query_vector=query_vector,
        document_vectors=document_vectors,
    )[:top_k]

    reranked_documents = rerank_documents(
        query=query,
        candidate_documents=[documents[i] for i in top_k_indices],
        model=reranker_model,
    )

    return reranked_documents

