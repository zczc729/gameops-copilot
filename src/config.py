import os
from dataclasses import dataclass

from dotenv import load_dotenv
from sqlalchemy.engine import URL

load_dotenv()


@dataclass(frozen=True)
class Settings:
    """PostgreSQL 연결에 필요한 환경 설정을 보관한다."""

    postgres_db: str
    postgres_user: str
    postgres_password: str
    postgres_host: str
    postgres_port: int

    @property
    def database_url(self) -> URL:
        """현재 설정으로 SQLAlchemy용 PostgreSQL 접속 URL을 만든다.

        Returns:
            psycopg 드라이버와 데이터베이스 접속 정보가 포함된 URL 객체.
        """
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


def get_required_env(name: str) -> str:
    """필수 환경변수의 값을 조회한다.

    Args:
        name: 조회할 환경변수 이름.

    Returns:
        비어 있지 않은 환경변수 값.

    Raises:
        RuntimeError: 환경변수가 없거나 빈 문자열인 경우.
    """
    value = os.getenv(name)

    if not value:
        raise RuntimeError(f"필수 환경변수가 없습니다: {name}")

    return value


settings = Settings(
    postgres_db=get_required_env("POSTGRES_DB"),
    postgres_user=get_required_env("POSTGRES_USER"),
    postgres_password=get_required_env("POSTGRES_PASSWORD"),
    postgres_host=os.getenv("POSTGRES_HOST", "localhost"),
    postgres_port=int(os.getenv("POSTGRES_PORT", "5432")),
)
