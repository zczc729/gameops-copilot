from typing import List

import numpy as np
from sentence_transformers import SentenceTransformer, CrossEncoder

from src.rag.document import RAGDocument
from src.rag.retriever import retrieve_documents

class RAGSearchService:
    def __init__(
        self,
        documents: List[RAGDocument],
        document_vectors: np.ndarray,
        embedding_model: SentenceTransformer,
        reranker_model: CrossEncoder,
    ) -> None:
        if len(documents) != len(document_vectors):
            raise ValueError("문서 개수와 임베딩 개수가 일치하지 않습니다.")

        if document_vectors.ndim != 2:
            raise ValueError("문서 임베딩은 2차원 배열이어야 합니다.")

        self.documents = documents
        self.document_vectors = document_vectors
        self.embedding_model = embedding_model
        self.reranker_model = reranker_model



    def search(
        self,
        query: str,
        top_k: int = 3,
    ) -> List[RAGDocument]:
        return retrieve_documents(
            query=query,
            documents=self.documents,
            document_vectors=self.document_vectors,
            embedding_model=self.embedding_model,
            reranker_model=self.reranker_model,
            top_k=top_k,
        )
    