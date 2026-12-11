from datetime import datetime, timezone
from unittest.mock import Mock

from src.rag.document import RAGDocument
from src.rag.benchmark_runner import run_retrieval_benchmark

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


def test_run_retrieval_benchmark():
    mock_retriever_a = Mock()
    mock_retriever_b = Mock()

    mock_retriever_a.side_effect = [
        [documents[0], documents[1]],  # Q01: A → B
        [documents[0], documents[1]],  # Q02: A → B
    ]

    mock_retriever_b.side_effect = [
        [documents[0]],  # Q01: A
        [documents[0]],  # Q02: A
    ]

    retrievers = {
        "Retriever A": mock_retriever_a,
        "Retriever B": mock_retriever_b,
    }

    expected_ranks_a = {
        "Q01": 1,
        "Q02": 2,
    }

    expected_ranks_b = {
        "Q01": 1,
        "Q02": None,
    }

    result = run_retrieval_benchmark(
        questions=questions,
        retrievers=retrievers,
        top_k=3,
    )

    assert result["Retriever A"]["ranks_by_query_id"] == expected_ranks_a
    assert result["Retriever B"]["ranks_by_query_id"] == expected_ranks_b

    assert result["Retriever A"]["hit_at_1"] == 0.5
    assert result["Retriever A"]["hit_at_3"] == 1.0
    assert result["Retriever A"]["mrr"] == 0.75

    assert result["Retriever B"]["hit_at_1"] == 0.5
    assert result["Retriever B"]["hit_at_3"] == 0.5
    assert result["Retriever B"]["mrr"] == 0.5

    assert 0 <= result["Retriever A"]["avg_latency_ms"]
    assert 0 <= result["Retriever B"]["avg_latency_ms"]

    assert mock_retriever_a.call_count == 2
    assert mock_retriever_b.call_count == 2
