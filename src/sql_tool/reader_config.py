"""관리자 연결 설정과 분리된 로컬 SQL Reader 연결 설정을 구성한다."""

import os
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import URL


ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def build_sql_reader_url() -> URL:
    """프로젝트 .env에 OS 환경변수를 덮어써 전용 Reader URL을 만든다.

    Returns:
        로컬 gameops DB의 gameops_sql_reader용 SQLAlchemy URL. 연결은 열지 않는다.

    Raises:
        ValueError: 필수 설정 누락, 허용되지 않은 호스트·계정·DB 또는 잘못된 포트.
    """

    settings = dict(dotenv_values(ENV_PATH))
    settings.update(os.environ)

    required_keys = (
        "SQL_READER_HOST",
        "SQL_READER_PORT",
        "SQL_READER_DB",
        "SQL_READER_USER",
        "SQL_READER_PASSWORD",
    )

    for key in required_keys:
        value = settings.get(key)

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"필수 환경변수가 없습니다: {key}")

    host = settings["SQL_READER_HOST"]
    database = settings["SQL_READER_DB"]
    username = settings["SQL_READER_USER"]
    password = settings["SQL_READER_PASSWORD"]

    # 관리용 DB 설정으로 대체하지 않고 로컬 개발용 접속 경계를 강제한다.
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("SQL Reader는 로컬 PostgreSQL에만 연결할 수 있습니다.")

    if username != "gameops_sql_reader":
        raise ValueError("SQL Reader 계정이 올바르지 않습니다.")

    if database != "gameops":
        raise ValueError("SQL Reader 데이터베이스가 올바르지 않습니다.")

    try:
        port = int(settings["SQL_READER_PORT"])
    except ValueError as exc:
        raise ValueError("SQL_READER_PORT는 정수여야 합니다.") from exc

    if not 1 <= port <= 65535:
        raise ValueError("SQL_READER_PORT 범위가 올바르지 않습니다.")

    return URL.create(
        drivername="postgresql+psycopg",
        username=username,
        password=password,
        host=host,
        port=port,
        database=database,
    )
