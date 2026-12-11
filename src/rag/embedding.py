from typing import List

import numpy as np
from sentence_transformers import SentenceTransformer

from src.rag.document import RAGDocument
from src.rag.retrieval_text import build_retrieval_text


def embed_documents(
    documents: List[RAGDocument],
    embedding_model: SentenceTransformer,
    batch_size: int = 2,
) -> np.ndarray:
    document_text = [build_retrieval_text(document) for document in documents]

    return embedding_model.encode_document(
        document_text,
        normalize_embeddings=True,
        batch_size=batch_size,
        convert_to_numpy=True,
    )