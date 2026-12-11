
"""RAG Reader 전용 PostgreSQL 연결 설정을 구성한다."""

import os

from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import URL


ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def build_rag_reader_url() -> URL:
    """.env와 OS의 RAG_READER_* 설정으로 전용 연결 URL을 생성한다.

    OS 환경변수가 우선하며 호스트는 localhost/127.0.0.1, DB는 gameops,
    계정은 gameops_rag_reader, 포트는 1~65535만 허용한다.

    Returns:
        gameops_rag_reader 계정의 SQLAlchemy URL.
        실제 데이터베이스 연결은 수행하지 않는다.

    Raises:
        ValueError: 필수 환경변수 누락 또는 잘못된 연결 설정.
    """

    # OS 환경변수가 프로젝트 .env보다 우선한다.
    settings = dict(dotenv_values(ENV_PATH))
    settings.update(os.environ)

    required_keys = (
        "RAG_READER_HOST",
        "RAG_READER_PORT",
        "RAG_READER_DB",
        "RAG_READER_USER",
        "RAG_READER_PASSWORD",
    )

    for key in required_keys:
        value = settings.get(key)

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"필수 환경변수가 없습니다: {key}")

    host = settings["RAG_READER_HOST"]
    database = settings["RAG_READER_DB"]
    username = settings["RAG_READER_USER"]
    password = settings["RAG_READER_PASSWORD"]

    if host not in ("127.0.0.1", "localhost"):
        raise ValueError(
            "RAG Reader는 로컬 PostgreSQL에만 연결할 수 있습니다."
        )

    if database != "gameops":
        raise ValueError(
            "RAG Reader 데이터베이스가 올바르지 않습니다."
        )

    if username != "gameops_rag_reader":
        raise ValueError(
            "RAG Reader 계정이 올바르지 않습니다."
        )

    try:
        port = int(settings["RAG_READER_PORT"])
    except ValueError as exc:
        raise ValueError(
            "RAG_READER_PORT는 정수여야 합니다."
        ) from exc

    if not 1 <= port <= 65535:
        raise ValueError(
            "RAG_READER_PORT 범위가 올바르지 않습니다."
        )

    return URL.create(
        drivername="postgresql+psycopg",
        username=username,
        password=password,
        host=host,
        port=port,
        database=database,
    )
