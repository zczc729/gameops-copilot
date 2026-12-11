import random
from datetime import date, datetime
from typing import Optional

from sqlalchemy.engine import Connection
from sqlalchemy import text

from src.database import engine
from src.repositories.daily_mission_repository import insert_completed_daily_mission_event
from src.generators.resource_generator import (
    determine_daily_mission_gacha_ticket_reward,
    generate_daily_mission_completed_at,
)
from src.repositories.resource_transaction_repository import (
    insert_daily_mission_gacha_ticket_reward_transaction,
)
from src.repositories.resource_transaction_receipts import record_resource_transaction_ids


def save_completed_daily_mission(
    connection: Connection,
    user_id: int,
    mission_date: date,
    completed_at: datetime,
    reward_ticket: int,
    reward_gold: int = 0,
    reward_material: int = 0,
    account_exp: int = 0,
    daily_mission_event_id: Optional[int] = None,
) -> tuple[int, int]:
    """실제 완료와 확정 재화·EXP를 같은 외부 transaction에 한 번만 저장한다.

    commit과 rollback은 호출자가 관리한다. 재화 거래 trigger가
    ``ops.user_resources``를 갱신하므로 잔액을 직접 변경하지 않는다.
    RNG를 소비하지 않는다. 분석 기간 owner는 완료 시각과 session 귀속을
    먼저 계획한 뒤 이 저장 함수만 호출한다. 이 API는 session ID를 저장하지 않는다.

    참여 ID가 있으면 started -> completed UPDATE, 없으면 기존 완료 INSERT API다.
    Gold/material/ticket 원장의 Trigger가 잔액을 갱신한다. EXP는 users 행을 잠그고
    account_levels를 읽어 누적 EXP/레벨을 UPDATE한다. 알려진 완료 ID의 동일 재처리는
    보상·EXP를 다시 적용하지 않는다. 반환 거래 ID는 기존 API대로 소환권 ID다.
    중간 실패는 전파하며 caller가 상태·원장·EXP를 함께 rollback해야 한다.

    Args:
        connection: transaction 소유자가 관리하는 SQLAlchemy 연결.
        user_id: 미션을 완료하고 보상을 받을 사용자 ID.
        mission_date: 일일 미션 기준 날짜.
        completed_at: 미션 완료와 보상 거래 발생 시각.
        reward_ticket: 기록하고 지급할 소환권 수량.

    Returns:
        ``(daily_mission_event_id, resource_transaction_id)``.

    Raises:
        SQLAlchemyError: 이벤트나 거래 저장 또는 trigger 처리가 실패한 경우.
    """
    amounts = (reward_ticket, reward_gold, reward_material, account_exp)
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in amounts) or reward_ticket <= 0:
        raise ValueError('Mission rewards must be nonnegative integers with a positive ticket reward')
    values = dict(uid=user_id, day=mission_date, at=completed_at, ticket=reward_ticket,
                  gold=reward_gold, material=reward_material, exp=account_exp)
    if daily_mission_event_id is not None:
        values['id'] = daily_mission_event_id
        row = connection.execute(text("""
            SELECT * FROM ops.daily_mission_events
            WHERE daily_mission_event_id=:id AND user_id=:uid AND mission_date=:day FOR UPDATE
        """), values).mappings().one()
        if row['status'] == 'completed':
            if (row['completed_at'],row['reward_ticket'],row['reward_gold'],row['reward_material'],row['account_exp']) != (
                completed_at,reward_ticket,reward_gold,reward_material,account_exp):
                raise ValueError('completed Mission cannot be changed')
            ticket_id = connection.execute(text("""
                SELECT resource_transaction_id FROM ops.resource_transactions
                WHERE user_id=:uid AND reference_type='daily_mission_event' AND reference_id=:id
                  AND transaction_type='daily_mission_reward' AND resource_type='gacha_ticket'
                  AND amount_delta=:ticket AND occurred_at=:at
            """), values).scalar_one()
            return daily_mission_event_id, ticket_id
        if row['status'] != 'started' or any(row[k] for k in ('reward_gold','reward_material','reward_ticket','account_exp')):
            raise ValueError('only an unpaid started Mission can complete')
        connection.execute(text("""
            UPDATE ops.daily_mission_events SET status='completed',completed_at=:at,
                reward_gold=:gold,reward_material=:material,reward_ticket=:ticket,account_exp=:exp
            WHERE daily_mission_event_id=:id
        """), values)
    else:
        extras = (dict(reward_gold=reward_gold,reward_material=reward_material,account_exp=account_exp)
                  if any((reward_gold,reward_material,account_exp)) else {})
        daily_mission_event_id = insert_completed_daily_mission_event(
            connection=connection, user_id=user_id, mission_date=mission_date,
            completed_at=completed_at, reward_ticket=reward_ticket, **extras,
        )

    for resource, amount in (('gold',reward_gold),('growth_material',reward_material)):
        if amount:
            transaction_id = connection.execute(text("""
                INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,
                    transaction_type,reference_type,reference_id,occurred_at)
                VALUES(:uid,:resource,:amount,'daily_mission_reward','daily_mission_event',:id,:at)
                RETURNING resource_transaction_id
            """), dict(uid=user_id, resource=resource, amount=amount, id=daily_mission_event_id, at=completed_at)).scalar_one()
            record_resource_transaction_ids(connection, [transaction_id])

    if account_exp:
        old_exp = connection.execute(text('SELECT account_exp_total FROM ops.users WHERE user_id=:uid FOR UPDATE'),
                                     dict(uid=user_id)).scalar_one()
        connection.execute(text("""
            UPDATE ops.users SET account_exp_total=:total,account_level=(
                SELECT MAX(account_level) FROM ops.account_levels WHERE required_total_exp<=:total)
            WHERE user_id=:uid
        """), dict(uid=user_id, total=old_exp+account_exp))

    resource_transaction_id = insert_daily_mission_gacha_ticket_reward_transaction(
        connection=connection,
        user_id=user_id,
        daily_mission_event_id=daily_mission_event_id,
        occurred_at=completed_at,
        reward_ticket=reward_ticket,
    )

    return daily_mission_event_id, resource_transaction_id


def generate_and_save_daily_mission(
    user_id: int,
    mission_date: date,
    session_time_ranges: list[tuple[datetime, datetime]],
    player_type: str,
    rng: random.Random,
) -> Optional[tuple[int, int]]:
    """standalone transaction owner로 일일 미션을 생성하고 저장한다.

    보상 여부를 정확히 한 번 판정하며, 보상이 0이면 DB 접근이나
    transaction 없이 ``None``을 반환한다. 보상이 있으면 하나의
    ``engine.begin()``에서 participant를 호출하고 반환값을 그대로 반환한다.
    같은 rng를 보상 판정과 participant의 완료 시각 생성에 연속 사용한다.

    Args:
        user_id: 미션 결과를 생성할 사용자 ID.
        mission_date: 일일 미션 기준 날짜.
        session_time_ranges: 완료 시각 후보로 사용할 세션 시작·종료 구간.
        player_type: 완료 확률을 조회할 플레이 성향.
        rng: 보상 여부 판정과 완료 시각 생성에 순서대로 공유할 난수 생성기.

    Returns:
        미완료이면 ``None``. 완료이면
        ``(daily_mission_event_id, resource_transaction_id)``.

    Raises:
        ValueError: 플레이 성향이 지원되지 않거나 완료 시각을 생성할
            세션 구간이 유효하지 않은 경우.
        TypeError: 입력 datetime끼리 비교할 수 없는 경우.
        SQLAlchemyError: 미션이나 보상 저장이 실패한 경우. 예외는 전파되며
            transaction context manager가 rollback을 처리한다.
    """
    reward_ticket = determine_daily_mission_gacha_ticket_reward(
        player_type=player_type,
        rng=rng,
    )

    if reward_ticket == 0:
        return None

    with engine.begin() as connection:
        return generate_and_save_daily_mission_with_connection(
            connection=connection,
            user_id=user_id,
            mission_date=mission_date,
            session_time_ranges=session_time_ranges,
            reward_ticket=reward_ticket,
            rng=rng,
        )


def generate_and_save_daily_mission_with_connection(
    connection: Connection,
    user_id: int,
    mission_date: date,
    session_time_ranges: list[tuple[datetime, datetime]],
    reward_ticket: int,
    rng: random.Random,
) -> Optional[tuple[int, int]]:
    """외부 Connection을 그대로 사용하는 일일 미션 transaction participant다.

    transaction을 직접 열거나 commit/rollback하지 않는다. owner 또는
    상위 orchestration이 결정한 reward_ticket을 재판정 없이 사용한다.
    보상이 0이면 ``None``을 반환하며, 보상이 있으면 완료 시각을 생성한 뒤
    같은 connection으로 저장한다. 저장 실패 예외는 호출자에게 전파한다.
    분석 기간 owner는 별도로 완료 시각을 계획하므로 이 생성 participant 대신
    ``save_completed_daily_mission()``을 사용한다.

    Args:
        connection: transaction 소유자가 관리하는 SQLAlchemy 연결.
        user_id: 미션을 완료하고 보상을 받을 사용자 ID.
        mission_date: 일일 미션 기준 날짜.
        session_time_ranges: 완료 시각 후보로 사용할 세션 시작·종료 구간.
        reward_ticket: 호출자가 이미 결정한 소환권 보상 수량.
        rng: 완료 시각 생성에만 사용할 난수 생성기.

    Returns:
        보상이 0이면 ``None``. 저장하면
        ``(daily_mission_event_id, resource_transaction_id)``.

    Raises:
        ValueError: 완료 시각을 생성할 세션 구간이 유효하지 않은 경우.
        TypeError: 입력 datetime끼리 비교할 수 없는 경우.
        SQLAlchemyError: 미션이나 보상 저장이 실패한 경우.
    """

    if reward_ticket == 0:
        return None

    completed_at = generate_daily_mission_completed_at(
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        rng=rng,
    )

    daily_mission_event_id, resource_transaction_id = save_completed_daily_mission(
        connection=connection,
        user_id=user_id,
        mission_date=mission_date,
        completed_at=completed_at,
        reward_ticket=reward_ticket,
    )

    return daily_mission_event_id, resource_transaction_id
