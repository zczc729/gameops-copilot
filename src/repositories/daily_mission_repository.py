from datetime import date, datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection


def insert_started_daily_mission(connection: Connection, user_id: int, mission_date: date) -> int:
    """INSERT participation only; date UNIQUE prevents a second Mission or redraw."""
    return connection.execute(text("""
        INSERT INTO ops.daily_mission_events(user_id,mission_date,status)
        VALUES(:uid,:day,'started') RETURNING daily_mission_event_id
    """), dict(uid=user_id, day=mission_date)).scalar_one()


def abandon_daily_mission(connection: Connection, user_id: int, mission_id: int) -> None:
    """Resolve an actual natural exit; never alter a completed Mission or its rewards."""
    row = connection.execute(text("""
        SELECT status FROM ops.daily_mission_events
        WHERE daily_mission_event_id=:id AND user_id=:uid FOR UPDATE
    """), dict(id=mission_id, uid=user_id)).scalar_one()
    if row == 'abandoned':
        return
    if row != 'started':
        raise ValueError('only a started Mission can be abandoned')
    connection.execute(text("UPDATE ops.daily_mission_events SET status='abandoned' WHERE daily_mission_event_id=:id"), dict(id=mission_id))


def insert_completed_daily_mission_event(
    connection: Connection,
    user_id: int,
    mission_date: date,
    completed_at: datetime,
    reward_ticket: int,
    reward_gold: int = 0,
    reward_material: int = 0,
    account_exp: int = 0,
) -> int:
    """완료된 일일 미션 이벤트를 저장하고 생성 ID를 반환한다.

    status는 completed이며 호출자가 확정한 보상을 기록한다. 추가 보상의 기본값
    0은 기존 소환권 API 호환용이다. 실제 재화/EXP 지급은 Service 책임이다. 전달받은 connection의
    transaction에는 참여하지만 commit이나 rollback은 직접 수행하지 않는다.

    INSERT 대상은 ops.daily_mission_events다. 보상 거래와 실제 잔액 반영은 호출자가 별도로 연결한다.

    Args:
        connection: transaction 소유자가 전달한 SQLAlchemy 연결.
        user_id: 미션을 완료한 사용자 ID.
        mission_date: 일일 미션 기준 날짜.
        completed_at: 미션 완료 시각.
        reward_ticket: 이벤트에 기록할 소환권 보상 수량.

    Returns:
        생성된 ``daily_mission_event_id``.

    Raises:
        SQLAlchemyError: INSERT, 제약조건 검사 또는 ID 조회가 실패한 경우.
    """
    query = text(
        """
            INSERT INTO ops.daily_mission_events(
                user_id,
                mission_date,
                status,
                completed_at,
                reward_gold,
                reward_material,
                reward_ticket,
                account_exp
            )
            VALUES(
                :user_id,
                :mission_date,
                :status,
                :completed_at,
                :reward_gold,
                :reward_material,
                :reward_ticket,
                :account_exp
            )
            RETURNING daily_mission_event_id
        """
    )

    insert_value = {
        "user_id": user_id,
        "mission_date": mission_date,
        "status": "completed",
        "completed_at": completed_at,
        "reward_gold": reward_gold,
        "reward_material": reward_material,
        "reward_ticket": reward_ticket,
        "account_exp": account_exp,
    }

    daily_mission_event_id = connection.execute(query, insert_value).scalar_one()

    return int(daily_mission_event_id)
