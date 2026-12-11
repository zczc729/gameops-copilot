from typing import List

import numpy as np
from sentence_transformers import SentenceTransformer

from src.rag.document import RAGDocument
from src.rag.retrieval_ranking import rank_document_indices

class DenseSearchService:
    def __init__(
        self,
        documents: List[RAGDocument],
        document_vectors: np.ndarray,
        embedding_model: SentenceTransformer,
    ) -> None:
        self.documents = documents
        self.document_vectors = document_vectors
        self.embedding_model = embedding_model

    def search(
        self,
        query: str,
        top_k: int = 3,
    ) -> List[RAGDocument]:
        query_vector = self.embedding_model.encode_query(
            query,
            normalize_embeddings=True,
            batch_size=2
        )

        top_indexes = rank_document_indices(query_vector, self.document_vectors)[:top_k]

        result = []

        for i in top_indexes:
            result.append(self.documents[i])

        return result
