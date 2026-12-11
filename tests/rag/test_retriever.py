from datetime import datetime, timezone
from unittest.mock import Mock

import numpy as np

from src.rag.document import RAGDocument
from src.rag.retriever import retrieve_documents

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

def test_retrieve_documents_reranks_dense_top_k():
    query_vector = np.array([1.0, 0.0])

    document_vectors = np.array([
        [1.0, 0.0],  # 문서 A
        [0.0, 1.0],  # 문서 B
        [0.8, 0.6],  # 문서 C
    ])    

    mock_embedding_model = Mock()
    mock_embedding_model.encode_query.return_value = query_vector

    mock_reranker_model = Mock()
    mock_reranker_model.predict.return_value = [0.2, 0.9]

    result = retrieve_documents(
        query="test",
        documents=documents,
        document_vectors=document_vectors,
        embedding_model=mock_embedding_model,
        reranker_model=mock_reranker_model,
        top_k=2,
    )

    assert result[0].source_key == "C"
    assert result[1].source_key == "A"


def test_retrieve_documents_empty_documents():
    mock_embedding_model = Mock()
    mock_reranker_model = Mock()

    result = retrieve_documents(
        query="test",
        documents=[],
        document_vectors=np.empty((0, 2)),
        embedding_model=mock_embedding_model,
        reranker_model=mock_reranker_model,
        top_k=3,
    )

    assert result == []
    mock_embedding_model.encode_query.assert_not_called()
    mock_reranker_model.predict.assert_not_called()
    