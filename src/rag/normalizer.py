from typing import Any, Mapping

from src.rag.document import RAGDocument


def normalize_knowledge_document(
    row: Mapping[str, Any],
) -> RAGDocument:
    """운영 문서 행을 원문과 NULL 메타데이터를 보존한 문서로 변환한다.

    Args:
        row: RAG View의 10개 컬럼을 모두 포함하는 매핑.

    Returns:
        source_type이 knowledge_document이고 source_id가 document_id인 문서.
        문서 유형·적용 시각·버전·플랫폼·스테이지는 metadata에 담는다.

    Raises:
        ValueError: content가 빈 문자열이거나 공백만 포함하는 경우.
        KeyError: 필요한 컬럼이 없는 경우.
        AttributeError: content에 strip 메서드가 없는 경우(예: None).
    """

    if not row["content"].strip():
        raise ValueError("문서 본문이 비어 있습니다.")

    metadata = {
        "document_type": row["document_type"],
        "effective_at": row["effective_at"],
        "game_version_id": row["game_version_id"],
        "platform": row["platform"],
        "stage_id": row["stage_id"],
    }

    return RAGDocument(
        source_type="knowledge_document",
        source_id=row["document_id"],
        title=row["title"],
        content=row["content"],
        created_at=row["created_at"],
        metadata=metadata,
        source_key=row["source_key"],
    )