from sqlalchemy.engine import Engine

from src.rag.loader import load_knowledge_documents
from src.rag.model_loader import create_reranker_model, create_bge_m3_model
from src.rag.embedding import embed_documents
from src.rag.search_service import RAGSearchService


def create_rag_search_service(
    engine: Engine,
    device: str = "mps",
    batch_size: int = 2,
) -> RAGSearchService:
    documents = load_knowledge_documents(engine)

    if not documents:
        raise ValueError("RAG 검색 서비스 초기화 실패: 운영 문서가 없습니다.")

    embedding_model = create_bge_m3_model(device)
    reranker_model = create_reranker_model(device)

    document_vectors = embed_documents(
        documents=documents,
        embedding_model=embedding_model,
        batch_size=batch_size,
    )

    return RAGSearchService(
        documents=documents,
        document_vectors=document_vectors,
        embedding_model=embedding_model,
        reranker_model=reranker_model,
    )
