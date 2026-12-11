from datetime import datetime, timezone
from unittest.mock import Mock

import numpy as np

from src.rag.document import RAGDocument
from src.rag.dense_retriever import DenseSearchService

documents = [
    RAGDocument(
        source_type="knowledge_document",
        source_id=1,
        source_key="A",
        title="iOS 앱 강제 종료",
        content="iOS 앱에서 강제 종료 현상이 발생했습니다.",
        created_at=datetime(2026, 9, 26, tzinfo=timezone.utc),
        metadata={},
    ),
    RAGDocument(
        source_type="knowledge_document",
        source_id=2,
        source_key="B",
        title="게임 캐릭터 밸런스 조정",
        content="신규 캐릭터의 공격력과 방어력을 조정했습니다.",
        created_at=datetime(2026, 9, 27, tzinfo=timezone.utc),
        metadata={},
    ),
    RAGDocument(
        source_type="knowledge_document",
        source_id=3,
        source_key="C",
        title="결제 및 환불 운영 정책",
        content="유료 상품의 결제 및 환불 기준을 안내합니다.",
        created_at=datetime(2026, 9, 28, tzinfo=timezone.utc),
        metadata={},
    ),
]


query_vector = np.array([1.0, 0.0])

document_vectors = np.array([
    [1.0, 0.0],  # 문서 A
    [0.0, 1.0],  # 문서 B
    [0.8, 0.6],  # 문서 C
])

def test_dense_search_returns_ranked_documents():
    mock_embedding_model = Mock()
    mock_embedding_model.encode_query.return_value = query_vector

    service = DenseSearchService(documents, document_vectors, mock_embedding_model)

    results = service.search(query="테스트 질문", top_k=2)

    assert [result.source_key for result in results] == ["A", "C"]
    assert all(isinstance(result, RAGDocument) for result in results)
    
    mock_embedding_model.encode_query.assert_called_once_with(
        "테스트 질문",
        normalize_embeddings=True,
        batch_size=2,
    )