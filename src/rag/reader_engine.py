"""RAG Reader 전용 SQLAlchemy Engine을 생성한다."""

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from src.rag.reader_config import build_rag_reader_url


def create_rag_reader_engine() -> Engine:
    """전용 URL과 최대 1개 연결의 풀로 RAG Reader Engine을 생성한다.

    Returns:
        gameops_rag_reader 계정의 SQLAlchemy Engine. 실제 접속은 사용 시 이뤄진다.
        세션의 읽기 전용·쿼리 timeout은 DB 역할 설정을 따른다.

    Raises:
        ValueError: 필수 설정이 없거나 연결 설정이 허용 범위를 벗어난 경우.
        sqlalchemy.exc.SQLAlchemyError: Engine 구성에 실패한 경우.
        ImportError: 필요한 DB 드라이버를 불러올 수 없는 경우.
    """

    url = build_rag_reader_url()

    engine = create_engine(
        url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=3,
        pool_pre_ping=True,
        echo=False,
        hide_parameters=True,
    )

    return engine