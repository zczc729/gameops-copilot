from typing import List, Dict

from src.rag.document import RAGDocument
from src.rag.bm25_retriever import BM25SearchService
from src.rag.dense_retriever import DenseSearchService


class HybridSearchService:
    def __init__(
        self,
        bm25_service: BM25SearchService,
        dense_service: DenseSearchService,
    ) -> None:
        self.bm25_service = bm25_service
        self.dense_service = dense_service

    def search(
        self,
        query: str,
        top_k: int = 3,
    ) -> List[RAGDocument]:
        bm25_documents = self.bm25_service.search(query, top_k)
        dense_documents = self.dense_service.search(query, top_k)

        rrf_scores = calculate_rrf_scores(bm25_documents, dense_documents)

        document_map = {}

        for document in bm25_documents + dense_documents:
            document_map[document.source_key] = document

        sorted_scores = sorted(
            rrf_scores.items(),
            key=lambda item: item[1],
            reverse=True
        )

        rrf_documents = []

        for source_key, _ in sorted_scores:
            rrf_documents.append(document_map[source_key])

        return rrf_documents[:top_k]





def calculate_rrf_scores(
    bm25_documents: List[RAGDocument],
    dense_documents: List[RAGDocument],
    rrf_k: int = 60,
) -> Dict[str, float]:
    rrf_scores = {}

    for rank, bm25_document in enumerate(bm25_documents, start=1):
        source_key = bm25_document.source_key

        rrf_scores[source_key] = rrf_scores.get(source_key, 0.0) + 1 / (rrf_k + rank)

    for rank, dense_document in enumerate(dense_documents, start=1):
        source_key = dense_document.source_key

        rrf_scores[source_key] = rrf_scores.get(source_key, 0.0) + 1 / (rrf_k + rank)

    return rrf_scores
