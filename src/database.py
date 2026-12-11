from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from src.config import settings

engine: Engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    echo=False,
)


def test_connection() -> None:
    """PostgreSQL 연결과 기준 캐릭터 조회가 가능한지 확인해 출력한다.

    데이터베이스 이름과 ``ops.characters``의 행 수를 조회해 표준 출력에
    표시하며 값을 반환하지 않는다.

    Raises:
        SQLAlchemyError: 데이터베이스 연결 또는 조회가 실패한 경우.
    """
    query = text(
        """
        SELECT
            current_database() AS database_name,
            COUNT(*) AS character_count
        FROM ops.characters
        """
    )

    with engine.connect() as connection:
        result = connection.execute(query).mappings().one()

    print("PostgreSQL 연결 성공")
    print(f"데이터베이스: {result['database_name']}")
    print(f"캐릭터 수: {result['character_count']}")


if __name__ == "__main__":
    test_connection()
