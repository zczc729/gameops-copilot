from datetime import datetime, timezone
from unittest.mock import Mock

import numpy as np

from src.rag.document import RAGDocument
from src.rag.reranker import rerank_documents

documents = [
    RAGDocument(
        source_type="knowledge_document",
        source_id=1,
        source_key="A",
        title="문서 A",
        content="문서 A의 내용입니다.",
        created_at=datetime(2026, 9, 26, tzinfo=timezone.utc),
        metadata={},
    ),
    RAGDocument(
        source_type="knowledge_document",
        source_id=2,
        source_key="B",
        title="문서 B",
        content="문서 B의 내용입니다.",
        created_at=datetime(2026, 9, 27, tzinfo=timezone.utc),
        metadata={},
    ),
    RAGDocument(
        source_type="knowledge_document",
        source_id=3,
        source_key="C",
        title="문서 C",
        content="문서 C의 내용입니다.",
        created_at=datetime(2026, 9, 28, tzinfo=timezone.utc),
        metadata={},
    ),
]


def test_rerank_documents_orders_by_score():
    mock_model = Mock()
    mock_model.predict.return_value = np.array([0.2, 0.9, 0.5])

    result = rerank_documents(
        query="test",
        candidate_documents=documents,
        model=mock_model,
    )

    assert result[0].source_key == "B"
    assert result[1].source_key == "C"
    assert result[2].source_key == "A"


def test_rerank_documents_empty_candidates():
    mock_model = Mock()

    result = rerank_documents(
        query="test",
        candidate_documents=[],
        model=mock_model,
    )

    assert result == []
    mock_model.predict.assert_not_called()


def test_rerank_documents_passes_correct_pairs():
    mock_model = Mock()
    mock_model.predict.return_value = [0.2, 0.9, 0.5]

    rerank_documents(
        query="테스트 질문",
        candidate_documents=documents,
        model=mock_model,
    )

    expected_pairs = [
        ("테스트 질문", "문서 A\n\n문서 A의 내용입니다."),
        ("테스트 질문", "문서 B\n\n문서 B의 내용입니다."),
        ("테스트 질문", "문서 C\n\n문서 C의 내용입니다."),
    ]

    mock_model.predict.assert_called_once_with(
        expected_pairs,
        batch_size=2,
    )