from datetime import datetime
from typing import Optional

from sqlalchemy import insert, text
from sqlalchemy.engine import Connection

from src.db_tables import growth_events
from src.generation_config import GROWTH_TYPES


def insert_gacha_breakthrough_growth_event(
    connection: Connection,
    user_id: int,
    user_character_id: int,
    session_id: Optional[int],
    power_delta: int,
    occurred_at: datetime,
) -> int:
    """중복 소환의 breakthrough 성장 이벤트를 저장하고 ID를 반환한다.

    사용자와 캐릭터 전투력 변경은 growth event INSERT trigger가 담당한다.
    돌파 단계 UPDATE와 비용 저장은 수행하지 않는다. 외부 Connection을
    사용하며 commit/rollback은 호출자가 관리한다. DB 예외는 그대로 전파한다.

    INSERT 대상은 ops.growth_events이며 RNG는 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        user_character_id: 대상 보유 캐릭터의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        power_delta: 성장으로 증가할 양의 전투력.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.

    Returns:
        생성된 growth_event_id.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = text(
        """
            INSERT INTO ops.growth_events(
                user_id,
                user_character_id,
                session_id,
                growth_type,
                power_delta,
                occurred_at
            )
            VALUES(
                :user_id,
                :user_character_id,
                :session_id,
                :growth_type,
                :power_delta,
                :occurred_at
            )
            RETURNING growth_event_id
        """
    )

    insert_value = {
        "user_id": user_id,
        "user_character_id": user_character_id,
        "session_id": session_id,
        "growth_type": "breakthrough",
        "power_delta": power_delta,
        "occurred_at": occurred_at,
    }

    growth_event_id = connection.execute(query, insert_value).scalar_one()

    return int(growth_event_id)


def insert_growth_event(
    connection: Connection,
    user_id: int,
    user_character_id: int,
    session_id: int,
    growth_type: str,
    power_delta: int,
    occurred_at: datetime,
) -> int:
    """성장 이벤트를 외부 transaction에 저장하고 생성 ID를 반환한다.

    ``ops.growth_events``에 INSERT하며 schema 허용 목록 ``GROWTH_TYPES``와
    양의 증가량을 먼저 검사한다. 공용 허용 목록에는 breakthrough가 포함된다.
    Stage는 호출 전에 service에서 정규 네 종류로 제한하며 Daily Growth
    generator도 정규 종류만 선택한다. 전투력 전후 값과 사용자·캐릭터 전투력
    갱신은 DB trigger가 담당한다. 비용 거래와 돌파 단계
    갱신은 호출자 책임이며 이 함수는 transaction을 직접 관리하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        user_character_id: 대상 보유 캐릭터의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        growth_type: 적용할 성장 종류 코드.
        power_delta: 성장으로 증가할 양의 전투력.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.

    Returns:
        생성된 growth_event_id.

    Raises:
        ValueError: 증가량이 양수가 아니거나 허용되지 않는 성장 종류인 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if power_delta <= 0:
        raise ValueError(
            f"power_delta must be greater than 0: {power_delta}"
        )

    if growth_type not in GROWTH_TYPES:
        raise ValueError(
            f"unsupported growth_type: {growth_type}"
        )

    query = (
        insert(growth_events)
        .values(
            user_id=user_id,
            user_character_id=user_character_id,
            session_id=session_id,
            growth_type=growth_type,
            power_delta=power_delta,
            occurred_at=occurred_at,
        )
        .returning(growth_events.c.growth_event_id)
    )

    return int(connection.execute(query).scalar_one())
