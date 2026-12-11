"""RAG 문서의 검색 및 임베딩용 텍스트를 구성한다."""

from src.rag.document import RAGDocument


def build_retrieval_text(document: RAGDocument) -> str:
    """문서의 title과 content를 빈 줄 하나(개행 두 개)로 연결해 반환한다.

    원문의 공백은 보존하며 임베딩이나 검색은 실행하지 않는다.
    """

    return document.title + "\n\n" + document.content