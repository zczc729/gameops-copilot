"""SQL Tool 전용 연결 풀을 생성한다."""

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from src.sql_tool.reader_config import build_sql_reader_url


def create_sql_reader_engine() -> Engine:
    """전용 Reader 설정으로 연결 수와 대기 시간을 제한한 Engine을 만든다.

    Returns:
        연결 풀 최대 1개, 풀 대기 3초인 Engine. 실제 접속은 사용 시 수행하며,
        호출자가 사용을 마친 뒤 dispose()로 풀을 정리한다.

    Raises:
        ValueError: Reader 연결 설정이 유효하지 않은 경우.
    """

    url = build_sql_reader_url()

    # SQL·파라미터 로깅을 억제한다. 읽기 전용·타임아웃은 DB와 실행기가 적용한다.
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
