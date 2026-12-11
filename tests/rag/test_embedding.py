from datetime import datetime, timezone
from unittest.mock import Mock

import numpy as np

from src.rag.document import RAGDocument
from src.rag.embedding import embed_documents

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


def test_embed_documents_uses_encode_document():
    expected_vectors = np.array(
        [
            [1.0, 0.0],
            [0.0, 1.0],
        ]
    )

    mock_embedding_model = Mock()
    mock_embedding_model.encode_document.return_value = expected_vectors

    result = embed_documents(
        documents=documents, 
        embedding_model=mock_embedding_model, 
        batch_size=2,
    )

    mock_embedding_model.encode_document.assert_called_once_with(
        [
            "문서 A\n\n문서 A의 내용입니다.",
            "문서 B\n\n문서 B의 내용입니다.",
        ],
        normalize_embeddings=True,
        batch_size=2,
        convert_to_numpy=True,
    )

    np.testing.assert_array_equal(result, expected_vectors)