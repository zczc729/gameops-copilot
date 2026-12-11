import pytest
from unittest.mock import Mock

from src.rag.hybrid_retriever import (
    calculate_rrf_scores,
    HybridSearchService,
)

document_a = Mock(source_key="A")
document_b = Mock(source_key="B")
document_c = Mock(source_key="C")

bm25_documents = [document_a, document_b]
dense_documents = [document_b, document_c]

rrf_k = 60


def test_calculate_rrf_scores():
    expected_scores = {
        "A": 1 / 61,
        "B": 1 / 62 + 1 / 61,
        "C": 1 / 62,
    }

    result = calculate_rrf_scores(bm25_documents, dense_documents, rrf_k)

    assert result == expected_scores


def test_hybrid_search():
    mock_bm25_service = Mock()
    mock_dense_service = Mock()
    mock_bm25_service.search.return_value = [document_a, document_b]
    mock_dense_service.search.return_value = [document_b, document_c]

    service = HybridSearchService(mock_bm25_service, mock_dense_service)

    result = service.search(query="test", top_k=2,)


    assert [doc.source_key for doc in result] == ["B", "A"]
    assert len(result) == 2

    mock_bm25_service.search.assert_called_once_with(
        "test",
        2,
    )
    mock_dense_service.search.assert_called_once_with(
        "test",
        2,
    )
