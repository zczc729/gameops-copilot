from sqlalchemy import select
from sqlalchemy.engine import Connection

from src.db_tables import incident_rules

def fetch_crash_incident_rule(
    connection: Connection,
    incident_code: str,
) -> dict[str, object]:
    """incident_code의 사건 설정을 외부 Connection에서 SELECT해 dict로 반환한다.

    parameter_config를 포함한 저장 값을 그대로 반환한다. 설정이 없으면 ValueError,
    DB 조회 실패는 SQLAlchemyError로 전파한다. RNG 또는 별도 transaction,
    commit/rollback은 사용하지 않는다.

    SELECT 대상은 simulation.incident_rules이다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        incident_code: 조회할 사건의 고유 코드.

    Returns:
        parameter_config를 포함한 사건 행의 새 dict.

    Raises:
        ValueError: 지정한 사건 코드의 설정이 없는 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        select(incident_rules)
        .where(incident_rules.c.incident_code == incident_code)
    )

    result = connection.execute(query).mappings().one_or_none()

    if result is None:
        raise ValueError(f"Incident rule not found: {incident_code}")

    return dict(result)
