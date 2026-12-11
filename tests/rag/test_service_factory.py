from unittest.mock import Mock, patch

import numpy as np
import pytest

from src.rag.search_service import RAGSearchService
from src.rag.document import RAGDocument
from src.rag.service_factory import create_rag_search_service


def test_create_rag_search_service():
    mock_engine = Mock()
    device = "mps"
    batch_size = 2

    with (
        patch("src.rag.service_factory.load_knowledge_documents") as mock_load,
        patch("src.rag.service_factory.create_bge_m3_model") as mock_embedding,
        patch("src.rag.service_factory.create_reranker_model") as mock_reranker,
        patch("src.rag.service_factory.embed_documents") as mock_embed,
    ):
        mock_load.return_value = [Mock(spec=RAGDocument)]
        mock_embedding.return_value = Mock()
        mock_reranker.return_value = Mock()
        mock_embed.return_value = np.array([[1.0, 0.0]])

        service = create_rag_search_service(
            engine=mock_engine,
            device=device,
            batch_size=batch_size,
        )

        assert isinstance(service, RAGSearchService)
        assert service.embedding_model is mock_embedding.return_value
        assert service.reranker_model is mock_reranker.return_value
        assert service.documents is mock_load.return_value
        assert service.document_vectors is mock_embed.return_value

        mock_load.assert_called_once_with(mock_engine)
        mock_embedding.assert_called_once_with(device)
        mock_reranker.assert_called_once_with(device)
        mock_embed.assert_called_once_with(
            documents=mock_load.return_value,
            embedding_model=mock_embedding.return_value,
            batch_size=batch_size,
        )


def test_create_rag_search_service_empty_documents():
    engine = Mock()
    device = "mps"
    batch_size = 2

    with (
        patch("src.rag.service_factory.load_knowledge_documents") as mock_load,
        patch("src.rag.service_factory.create_bge_m3_model") as mock_embedding,
        patch("src.rag.service_factory.create_reranker_model") as mock_reranker,
        patch("src.rag.service_factory.embed_documents") as mock_embed,
        ):
        mock_load.return_value = []

        with pytest.raises(ValueError):
            create_rag_search_service(
                engine=engine,
                device=device,
                batch_size=batch_size,
            )

        mock_embedding.assert_not_called()
        mock_reranker.assert_not_called()
        mock_embed.assert_not_called()
