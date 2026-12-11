import random
from datetime import datetime
from typing import Optional

from sqlalchemy.engine import Connection

from src.generators.resource_generator import (
    generate_initial_resource_balances,
    determine_daily_stamina_recovery_amount,
)
from src.repositories.resource_repository import (
    insert_initial_resource_transactions,
    fetch_user_stamina_balance,
    insert_daily_stamina_recovery_transaction,
)
from src.models.stage_models import StageConfig


def generate_and_save_initial_resources(
    connection: Connection,
    user_id: int,
    current_stage_id: int,
    player_type: str,
    stage_configs_by_id: dict[int, StageConfig],
    occurred_at: datetime,
    rng: random.Random,
) -> None:
    """초기 재화 잔액을 생성해 호출자의 transaction에 저장한다.

    전달받은 RNG를 generator에 그대로 사용하고, 생성 결과와 connection을
    repository에 그대로 전달한다. transaction 경계는 호출자가 관리한다.

    Args:
        connection: 호출자가 transaction을 관리하는 DB 연결.
        user_id: 초기 재화를 받을 사용자 ID.
        current_stage_id: 반복 보상 buffer의 기준 스테이지 ID.
        player_type: 초기 스태미나 범위를 결정할 플레이 성향.
        stage_configs_by_id: 스테이지 ID별 마스터 데이터.
        occurred_at: 초기 재화 거래 발생 시각.
        rng: 재화 생성에 사용할 외부 난수 생성기.

    Raises:
        ValueError: 생성된 opening balance가 저장 조건을 만족하지 않는 경우.
        KeyError: 필요한 플레이 성향이나 스테이지 설정이 없는 경우.
        SQLAlchemyError: 거래 INSERT가 실패한 경우.
    """
    resource_balances = generate_initial_resource_balances(
        current_stage_id=current_stage_id,
        player_type=player_type,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    insert_initial_resource_transactions(
        connection=connection,
        user_id=user_id,
        resource_balances=resource_balances,
        occurred_at=occurred_at,
    )


def generate_and_save_daily_stamina_recovery_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    occurred_at: datetime,
) -> Optional[int]:
    """외부 transaction에서 최초 일일 접속 스태미나 회복을 저장한다.

    현재 잔액을 조회해 최대 20, 총 잔액 240 이하로 회복한다. 같은 Connection을
    조회와 INSERT에 공유하고 transaction을 직접 열거나 commit·rollback하지
    않는다. 날짜별 한 번 호출하는 책임은 상위 owner에 있다. RNG를 소비하지
    않으며 저장 실패는 호출자에게 전파된다.

    ops.user_resources를 조회하고 ops.resource_transactions에 회복 거래를 INSERT한다. Trigger가 잔액을
    갱신하며 실패 시 caller가 rollback한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.

    Returns:
        회복 거래 ID. 이미 최대 잔액이면 INSERT 없이 ``None``.

    Raises:
        NoResultFound: 사용자의 스태미나 행이 없는 경우.
        ValueError: 현재 스태미나가 허용 범위를 벗어난 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    current_stamina = fetch_user_stamina_balance(
        connection=connection,
        user_id=user_id,
    )

    recovery_amount = determine_daily_stamina_recovery_amount(
        current_stamina=current_stamina,
    )

    if recovery_amount == 0:
        return None

    resource_transaction_id = insert_daily_stamina_recovery_transaction(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        occurred_at=occurred_at,
        recovery_amount=recovery_amount,
    )

    return resource_transaction_id
