from typing import List

from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.rag.document import RAGDocument

from src.rag.normalizer import normalize_knowledge_document


def load_knowledge_documents(
    engine: Engine,
) -> List[RAGDocument]:
    """RAG View 전체 행을 document_id 순서로 조회하고 정규화한다.

    Args:
        engine: RAG View SELECT 권한을 가진 SQLAlchemy Engine.
            읽기 전용 권한·세션 설정은 전달된 연결의 구성을 따른다.

    Returns:
        정규화한 문서 목록. 조회 결과가 없으면 빈 리스트.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: 연결 또는 조회에 실패한 경우.
        ValueError, KeyError, AttributeError: 행 정규화에 실패한 경우.
            예외를 변환하거나 해당 행을 건너뛰지 않는다.
    """
    with engine.connect() as connection:
        sql = text(
            """
                SELECT
                    document_id, 
                    source_key, 
                    document_type, 
                    title, 
                    content, 
                    created_at, 
                    effective_at, 
                    game_version_id, 
                    platform, 
                    stage_id
                FROM
                    ops.v_rag_knowledge_documents
                ORDER BY document_id
            """
        )


        rows = connection.execute(sql).mappings().all()

        document_list = []

        for row in rows:
            document_list.append(normalize_knowledge_document(row))

        return document_list
