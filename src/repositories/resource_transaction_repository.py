from datetime import datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.repositories.resource_transaction_receipts import record_resource_transaction_ids


def insert_gacha_cost_resource_transaction(
    connection: Connection,
    user_id: int,
    session_id: Optional[int],
    gacha_pull_id: int,
    occurred_at: datetime,
    cost_resource_type: str = "gacha_ticket",
    cost_amount: int = 1,
) -> int:
    """실제 pull을 참조하는 ticket -1 또는 diamond -100 비용을 저장한다.

    ``ops.apply_resource_transaction()`` trigger가 ``balance_after`` 계산과
    ``ops.user_resources`` 갱신을 담당한다. transaction 경계는 호출자가
    관리한다.

    INSERT 대상은 ops.resource_transactions이며 별도 transaction과 RNG를 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        gacha_pull_id: 비용 거래가 참조할 실제 소환 ID.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.

    Returns:
        생성된 resource_transaction_id.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    from src.generation_config import DIAMOND_GACHA_COST
    expected = {"gacha_ticket": 1, "diamond": DIAMOND_GACHA_COST}
    if (cost_resource_type not in expected or isinstance(cost_amount, bool)
            or not isinstance(cost_amount, int) or cost_amount != expected[cost_resource_type]):
        raise ValueError("invalid gacha cost resource/amount")
    insert_value = {
        "user_id": user_id,
        "session_id": session_id,
        "resource_type": cost_resource_type,
        "transaction_type": "gacha_cost",
        "amount_delta": -cost_amount,
        "reference_type": "gacha_pull",
        "reference_id": gacha_pull_id,
        "occurred_at": occurred_at,
    }

    query = text(
        """
            INSERT INTO ops.resource_transactions(
                user_id,
                session_id,
                resource_type,
                transaction_type,
                amount_delta,
                reference_type,
                reference_id,
                occurred_at
            )
            VALUES(
                :user_id,
                :session_id,
                :resource_type,
                :transaction_type,
                :amount_delta,
                :reference_type,
                :reference_id,
                :occurred_at
            )
        RETURNING resource_transaction_id
        """
    )

    resource_transaction_id = connection.execute(query, insert_value).scalar_one()

    record_resource_transaction_ids(connection, [int(resource_transaction_id)])
    return int(resource_transaction_id)


def fetch_user_gacha_ticket_balance(
    connection: Connection,
    user_id: int,
) -> int:
    """현재 gacha ticket 잔액을 조회하며 행이 없으면 0을 반환한다.

    ops.user_resources에서 gacha_ticket만 SELECT한다. 외부 Connection을 사용하며 transaction을 관리하지
    않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.

    Returns:
        정수 소환권 잔액. 해당 재화 행이 없으면 0.

    Raises:
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = text(
        """
            SELECT balance
            FROM ops.user_resources
            WHERE
                user_id = :user_id
                AND
                resource_type = 'gacha_ticket'
        """
    )

    gacha_ticket_balance = connection.execute(
        query,
        {"user_id": user_id},
    ).scalar_one_or_none()

    if gacha_ticket_balance is None:
        return 0

    return int(gacha_ticket_balance)


def insert_daily_mission_gacha_ticket_reward_transaction(
    connection: Connection,
    user_id: int,
    daily_mission_event_id: int,
    occurred_at: datetime,
    reward_ticket: int,
) -> int:
    """일일 미션 소환권 보상 거래를 저장하고 생성 ID를 반환한다.

    ``ops.apply_resource_transaction()``이 ``balance_after`` 계산과
    ``ops.user_resources`` 갱신을 담당한다. commit과 rollback은 호출자가
    관리한다.

    Args:
        connection: transaction 소유자가 관리하는 SQLAlchemy 연결.
        user_id: 소환권 보상을 받을 사용자 ID.
        daily_mission_event_id: 거래가 참조할 일일 미션 이벤트 ID.
        occurred_at: 보상 거래 발생 시각.
        reward_ticket: 지급할 양의 소환권 수량.

    Returns:
        생성된 ``resource_transaction_id``.

    Raises:
        SQLAlchemyError: INSERT, trigger 처리 또는 ID 조회가 실패한 경우.
    """
    query = text(
        """
            INSERT INTO ops.resource_transactions(
                user_id,
                resource_type,
                transaction_type,
                amount_delta,
                reference_type,
                reference_id,
                occurred_at
            )
            VALUES(
                :user_id,
                :resource_type,
                :transaction_type,
                :amount_delta,
                :reference_type,
                :reference_id,
                :occurred_at
            )
            RETURNING resource_transaction_id
        """
    )

    insert_value = {
        "user_id": user_id,
        "resource_type": "gacha_ticket",
        "transaction_type": "daily_mission_reward",
        "amount_delta": reward_ticket,
        "reference_type": "daily_mission_event",
        "reference_id": daily_mission_event_id,
        "occurred_at": occurred_at,
    }

    resource_transaction_id = connection.execute(query, insert_value).scalar_one()

    record_resource_transaction_ids(connection, [int(resource_transaction_id)])
    return int(resource_transaction_id)
