from unittest.mock import Mock, patch

import numpy as np
import pytest

from src.rag.search_service import RAGSearchService
from src.rag.document import RAGDocument


def test_rag_search_service_initialization():
    documents = []
    document_vectors = np.empty((0, 2))
    mock_embedding_model = Mock()
    mock_reranker_model = Mock()

    service = RAGSearchService(
        documents=documents,
        document_vectors=document_vectors,
        embedding_model=mock_embedding_model,
        reranker_model=mock_reranker_model,
    )

    assert service.documents is documents
    assert service.document_vectors is document_vectors
    assert service.embedding_model is mock_embedding_model
    assert service.reranker_model is mock_reranker_model


def test_rag_search_service_search():
    documents = []

    document_vectors = np.empty((0, 2))

    mock_embedding_model = Mock()
    mock_reranker_model = Mock()

    query = "테스트 질문"
    top_k = 2

    with patch("src.rag.search_service.retrieve_documents") as mock_retrieve:
        mock_retrieve.return_value = []

        service = RAGSearchService(
            documents=documents,
            document_vectors=document_vectors,
            embedding_model=mock_embedding_model,
            reranker_model=mock_reranker_model,
        )

        result = service.search(
            query=query,
            top_k=top_k,
        )

        assert result == []
        mock_retrieve.assert_called_once_with(
            query="테스트 질문",
            documents=documents,
            document_vectors=document_vectors,
            embedding_model=mock_embedding_model,
            reranker_model=mock_reranker_model,
            top_k=2,
        )


def test_rag_search_service_mismatched_document_vectors():
    documents = [Mock(spec=RAGDocument)]
    document_vectors = np.empty((0, 2))
    mock_embedding_model = Mock()
    mock_reranker_model = Mock()

    with pytest.raises(ValueError):
        RAGSearchService(
            documents=documents,
            document_vectors=document_vectors,
            embedding_model=mock_embedding_model,
            reranker_model=mock_reranker_model,
        )