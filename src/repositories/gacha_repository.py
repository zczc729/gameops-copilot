from datetime import datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection


def insert_gacha_pull(
    connection: Connection,
    user_id: int,
    session_id: Optional[int],
    pulled_at: datetime,
    banner_code: str,
    cost_resource_type: str,
    cost_amount: int,
    result_character_id: int,
    is_duplicate: bool,
    breakthrough_level_after: int,
) -> int:
    """소환 1회 결과를 저장하고 생성된 gacha pull ID를 반환한다.

    같은 외부 Connection의 transaction에 INSERT만 수행한다. 캐릭터 상태·
    성장·비용 저장과 commit/rollback은 호출자가 조율하며 DB 예외는 전파한다.

    INSERT 대상은 ops.gacha_pulls이며 RNG는 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        banner_code: 소환 banner 코드.
        cost_resource_type: 소환 비용 유형(free 또는 gacha_ticket).
        cost_amount: 해당 소환의 비용 수량.
        result_character_id: 소환으로 획득한 캐릭터 마스터 ID.
        is_duplicate: 기존 보유 캐릭터의 중복 획득 여부.
        breakthrough_level_after: 소환 또는 갱신 이후의 돌파 단계.

    Returns:
        생성된 gacha_pull_id.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = text(
        """
            INSERT INTO ops.gacha_pulls(
                user_id,
                session_id,
                pulled_at,
                banner_code,
                cost_resource_type,
                cost_amount,
                result_character_id,
                is_duplicate,
                breakthrough_level_after
            )
            VALUES(
                :user_id,
                :session_id,
                :pulled_at,
                :banner_code,
                :cost_resource_type,
                :cost_amount,
                :result_character_id,
                :is_duplicate,
                :breakthrough_level_after
            )
            RETURNING gacha_pull_id
        """
    )

    gacha_pull_id = connection.execute(
        query,
        {
            "user_id": user_id,
            "session_id": session_id,
            "pulled_at": pulled_at,
            "banner_code": banner_code,
            "cost_resource_type": cost_resource_type,
            "cost_amount": cost_amount,
            "result_character_id": result_character_id,
            "is_duplicate": is_duplicate,
            "breakthrough_level_after": breakthrough_level_after,
        },
    ).scalar_one()

    return int(gacha_pull_id)
