from datetime import datetime

from sqlalchemy import insert, select, text
from sqlalchemy.engine import Connection

from src.repositories.resource_transaction_receipts import record_resource_transaction_ids

from src.db_tables import (
    resource_transactions,
    user_resources,
)


def insert_initial_resource_transactions(
    connection: Connection,
    user_id: int,
    resource_balances: dict[str, int],
    occurred_at: datetime,
) -> None:
    """외부 transaction에 초기 재화 획득 거래를 추가한다.

    ``balance_after`` 계산과 ``ops.user_resources`` upsert는 DB trigger가
    수행한다. 이 함수는 전달받은 connection을 사용하며 commit이나 rollback을
    직접 수행하지 않는다. 전체 잔액을 첫 INSERT 전에 검증하고 입력은 변경하지
    않는다. 빈 mapping이면 INSERT를 수행하지 않는다.

    Args:
        connection: 호출자가 transaction을 관리하는 DB 연결.
        user_id: 초기 재화를 받을 사용자 ID.
        resource_balances: 재화 유형별 양의 opening balance.
        occurred_at: 초기 재화 거래 발생 시각.

    Raises:
        ValueError: opening balance가 0 이하인 경우.
        SQLAlchemyError: 거래 INSERT가 실패한 경우.
    """
    if any(balance <= 0 for balance in resource_balances.values()):
        raise ValueError("initial resource balance must be greater than 0")

    query = text(
        """
            INSERT INTO ops.resource_transactions (
                user_id,
                session_id,
                resource_type,
                amount_delta,
                transaction_type,
                reference_type,
                reference_id,
                occurred_at
            )
            VALUES (
                :user_id,
                :session_id,
                :resource_type,
                :amount_delta,
                :transaction_type,
                :reference_type,
                :reference_id,
                :occurred_at
            )
        """
    )

    for resource_type, balance in resource_balances.items():
        connection.execute(
            query,
            {
                "user_id": user_id,
                "session_id": None,
                "resource_type": resource_type,
                "amount_delta": balance,
                "transaction_type": "initial_balance",
                "reference_type": None,
                "reference_id": None,
                "occurred_at": occurred_at,
            },
        )


def insert_stage_stamina_cost_resource_transaction(
    connection: Connection,
    user_id: int,
    session_id: int,
    stage_attempt_id: int,
    stamina_spent: int,
    occurred_at: datetime,
) -> int:
    """양의 소비량을 스태미나 음수 거래로 외부 transaction에 저장한다.

    도전 ID를 참조하며 잔액 계산은 DB trigger가 담당한다. 생성된 거래 ID를
    반환하고 commit·rollback은 호출자가 관리한다.

    ops.resource_transactions에 INSERT하며 Trigger가 balance_after와 ops.user_resources를
    갱신한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        stage_attempt_id: 참조할 실제 전투 도전 ID.
        stamina_spent: 차감할 양의 스태미나 수량.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.

    Returns:
        생성된 resource_transaction_id.

    Raises:
        ValueError: 소비량이 0 이하인 경우. 기존 메시지는 빈 문자열이다.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if stamina_spent <= 0:
        raise ValueError()

    query = (
        insert(resource_transactions)
        .values(
            user_id=user_id,
            session_id=session_id,
            resource_type="stamina",
            amount_delta=-stamina_spent,
            transaction_type="stage_cost",
            reference_type="stage_attempt",
            reference_id=stage_attempt_id,
            occurred_at=occurred_at,
        )
        .returning(resource_transactions.c.resource_transaction_id)
    )

    resource_transaction_id = connection.execute(query).scalar_one()

    record_resource_transaction_ids(connection, [resource_transaction_id])
    return resource_transaction_id


def insert_stage_reward_resource_transactions(
    connection: Connection,
    user_id: int,
    session_id: int,
    stage_attempt_id: int,
    reward_gold: int,
    reward_growth_material: int,
    occurred_at: datetime,
) -> list[int]:
    """양의 골드·성장 재료 보상만 호출자의 transaction에 거래로 저장한다.

    두 보상이 모두 0이면 INSERT 없이 빈 목록을 반환한다. 잔액 계산은
    DB trigger가 담당하며 commit·rollback은 호출자가 관리한다.

    ops.resource_transactions에 INSERT하며 Trigger가 balance_after와 ops.user_resources를
    갱신한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        stage_attempt_id: 참조할 실제 전투 도전 ID.
        reward_gold: 지급할 음수가 아닌 골드 보상.
        reward_growth_material: 지급할 음수가 아닌 성장 재료 보상.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.

    Returns:
        골드·재료 순서로 저장된 거래 ID 목록. 두 보상이 0이면 빈 목록.

    Raises:
        ValueError: 골드 또는 성장 재료 보상이 음수인 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if reward_gold < 0:
        raise ValueError(
            f"reward_gold must be greater than or equal to 0: {reward_gold}"
        )

    if reward_growth_material < 0:
        raise ValueError(
            "reward_growth_material must be greater than or equal to 0: "
            f"{reward_growth_material}"
        )

    if reward_gold == 0 and reward_growth_material == 0:
        return []

    transaction_records = []

    if reward_gold > 0:
        transaction_records.append(
            {
                "user_id": user_id,
                "session_id": session_id,
                "resource_type": "gold",
                "amount_delta": reward_gold,
                "transaction_type": "stage_reward",
                "reference_type": "stage_attempt",
                "reference_id": stage_attempt_id,
                "occurred_at": occurred_at,
            }
        )

    if reward_growth_material > 0:
        transaction_records.append(
            {
                "user_id": user_id,
                "session_id": session_id,
                "resource_type": "growth_material",
                "amount_delta": reward_growth_material,
                "transaction_type": "stage_reward",
                "reference_type": "stage_attempt",
                "reference_id": stage_attempt_id,
                "occurred_at": occurred_at,
            }
        )

    query = (
        insert(resource_transactions)
        .returning(
            resource_transactions.c.resource_transaction_id,
            sort_by_parameter_order=True
        )
    )

    ids = list(connection.execute(query, transaction_records).scalars().all())
    record_resource_transaction_ids(connection, ids)
    return ids


def insert_growth_cost_resource_transactions(
    connection: Connection,
    user_id: int,
    session_id: int,
    growth_event_id: int,
    gold_cost: int,
    growth_material_cost: int,
    occurred_at: datetime,
) -> list[int]:
    """성장 이벤트를 참조하는 소비 거래를 외부 transaction에 추가한다.

    Stage retry와 Daily Growth가 공유하는 ``ops.resource_transactions``
    INSERT 경로다. 비용은 생성된 metadata를 사용하며, 잔액 계산과 user_resources 갱신은
    ``ops.apply_resource_transaction()`` trigger가 담당한다. 양의 비용만
    골드·성장 재료 순서로 기록하며, 두 비용이 모두 0이면 INSERT를 생략한다.
    음수 비용은 첫 INSERT 전에 ``ValueError``로 거부한다. 입력을 변경하거나
    RNG를 사용하지 않으며 commit·rollback은 호출자가 관리한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        growth_event_id: 비용 거래가 참조할 저장된 성장 이벤트 ID.
        gold_cost: 차감할 음수가 아닌 골드 비용.
        growth_material_cost: 차감할 음수가 아닌 성장 재료 비용.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.

    Returns:
        골드·재료 순서로 저장된 거래 ID 목록. 두 비용이 0이면 빈 목록.

    Raises:
        ValueError: 골드 또는 성장 재료 비용이 음수인 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if gold_cost < 0 or growth_material_cost < 0:
        raise ValueError("growth costs must be greater than or equal to 0")

    transaction_records = [
        {
            "user_id": user_id,
            "session_id": session_id,
            "resource_type": resource_type,
            "amount_delta": -cost,
            "transaction_type": "growth_cost",
            "reference_type": "growth_event",
            "reference_id": growth_event_id,
            "occurred_at": occurred_at,
        }
        for resource_type, cost in (
            ("gold", gold_cost),
            ("growth_material", growth_material_cost),
        )
        if cost > 0
    ]
    if not transaction_records:
        return []

    query = insert(resource_transactions).returning(
        resource_transactions.c.resource_transaction_id,
        sort_by_parameter_order=True,
    )
    ids = list(connection.execute(query, transaction_records).scalars().all())
    record_resource_transaction_ids(connection, ids)
    return ids


def insert_daily_stamina_recovery_transaction(
    connection: Connection,
    user_id: int,
    session_id: int,
    occurred_at: datetime,
    recovery_amount: int,
) -> int:
    """최초 일일 접속의 양의 스태미나 회복 거래를 저장하고 ID를 반환한다.

    ``daily_recovery``와 session 시작 시각을 기록한다. 회복량 상한 계산과
    날짜별 최초 접속 판정은 호출자가 담당하며, 잔액 계산과 user_resources
    갱신은 DB trigger가 담당한다. 같은 외부 Connection을 사용하고 transaction을
    직접 열거나 commit·rollback하지 않는다. 0 이하의 회복량은 INSERT 전에
    ``ValueError``로 거부한다.

    INSERT 대상은 ops.resource_transactions이다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.
        recovery_amount: 지급할 양의 스태미나 회복량.

    Returns:
        생성된 resource_transaction_id.

    Raises:
        ValueError: 회복량이 0 이하인 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if recovery_amount <= 0:
        raise ValueError(
            "recovery_amount must be greater than 0"
        )

    transaction_record = {
        "user_id": user_id,
        "session_id": session_id,
        "resource_type": "stamina",
        "amount_delta": recovery_amount,
        "transaction_type": "daily_recovery",
        "reference_type": None,
        "reference_id": None,
        "occurred_at": occurred_at,
    }

    query = insert(resource_transactions).returning(
        resource_transactions.c.resource_transaction_id,
        sort_by_parameter_order=True,
    )

    transaction_id = int(connection.execute(query, transaction_record).scalar_one())
    record_resource_transaction_ids(connection, [transaction_id])
    return transaction_id



def fetch_user_stamina_balance(
    connection: Connection,
    user_id: int,
) -> int:
    """같은 외부 Connection에서 사용자의 필수 스태미나 잔액을 조회한다.

    행이 없으면 ``NoResultFound``를 전파한다. bootstrap된 사용자를 전제로
    하며 transaction을 열거나 잔액을 변경하지 않는다.

    SELECT 대상은 ops.user_resources이며 resource_type=stamina로 제한한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.

    Returns:
        사용자의 현재 정수 스태미나 잔액.

    Raises:
        NoResultFound: 사용자의 스태미나 행이 없는 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        select(user_resources.c.balance)
        .where(
            user_resources.c.user_id == user_id,
            user_resources.c.resource_type == "stamina"
        )
    )

    return int(connection.execute(query).scalar_one())
