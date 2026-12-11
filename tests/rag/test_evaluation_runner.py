from datetime import datetime, timezone
from unittest.mock import Mock, patch

import numpy as np

from src.rag.document import RAGDocument
from src.rag.evaluation_runner import evaluate_retriever_questions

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
]


document_vectors = np.array([
    [1.0, 0.0],  # 문서 A
    [0.0, 1.0],  # 문서 B
])

def test_evaluate_retriever_questions():
    questions = [
        {
            "query_id": "Q01",
            "query": "문서 A에 대한 질문",
            "relevant_source_keys": ["A"],
        },
        {
            "query_id": "Q02",
            "query": "문서 B에 대한 질문",
            "relevant_source_keys": ["B"],
        },
    ]

    expected = {
        "Q01": 1,
        "Q02": 2,
    }

    mock_embedding_model = Mock()
    mock_reranker_model = Mock()

    with patch(
        "src.rag.evaluation_runner.retrieve_documents"
    ) as mock_retrieve:
        mock_retrieve.return_value = [documents[0], documents[1]]

        result = evaluate_retriever_questions(
            questions=questions,
            documents=documents,
            document_vectors=document_vectors,
            embedding_model=mock_embedding_model,
            reranker_model=mock_reranker_model,
            top_k=2,
        )

        assert result == expected


def test_evaluate_retriever_questions_no_relevant_document():
    questions = [
        {
            "query_id": "Q03",
            "query": "문서 C에 대한 질문",
            "relevant_source_keys": ["C"],
        },
    ]

    expected = {
        "Q03": None,
    }

    mock_embedding_model = Mock()
    mock_reranker_model = Mock()

    with patch(
        "src.rag.evaluation_runner.retrieve_documents"
    ) as mock_retrieve:
        mock_retrieve.return_value = [documents[0], documents[1]]

        result = evaluate_retriever_questions(
            questions=questions,
            documents=documents,
            document_vectors=document_vectors,
            embedding_model=mock_embedding_model,
            reranker_model=mock_reranker_model,
            top_k=2,
        )

        assert result == expected


def test_evaluate_retriever_questions_empty_questions():
    questions = []
    expected = {}

    mock_embedding_model = Mock()
    mock_reranker_model = Mock()

    with patch(
        "src.rag.evaluation_runner.retrieve_documents"
    ) as mock_retrieve:
        
        result = evaluate_retriever_questions(
            questions=questions,
            documents=documents,
            document_vectors=document_vectors,
            embedding_model=mock_embedding_model,
            reranker_model=mock_reranker_model,
            top_k=2,
        )

        assert result == expected
        mock_retrieve.assert_not_called()