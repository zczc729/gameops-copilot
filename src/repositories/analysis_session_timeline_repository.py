from datetime import date, datetime
from typing import Optional

from sqlalchemy import func, select, text
from sqlalchemy.engine import Connection

from src.db_tables import resource_transactions, sessions, users


def fetch_analysis_session_for_timeline(
    connection: Connection, user_id: int, session_id: int,
) -> tuple[datetime, datetime, str]:
    """사용자 → Session 순으로 잠그고 실제 종료를 조회한다. 0초 정상 Session도 허용한다.

    저장된 기록 단계와 같은 외부 transaction에서 사용한다. 직접 UPDATE나
    transaction 관리는 없으며 조회/잠금 오류는 전파한다. 사용자/소유 종료 Session이
    없으면 ValueError다. 반환은 (started_at, ended_at, end_reason)이며 RNG는 쓰지 않는다.

    ops.users와 ops.sessions를 이 순서로 SELECT FOR UPDATE한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.

    Returns:
        (started_at, ended_at, end_reason).

    Raises:
        ValueError: 사용자 또는 해당 사용자의 종료 Session을 찾지 못한 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    user = select(users.c.user_id).where(users.c.user_id == user_id).with_for_update()
    if connection.execute(user).scalar_one_or_none() is None:
        raise ValueError("timeline user does not exist")
    query = select(sessions.c.started_at, sessions.c.ended_at, sessions.c.end_reason).where(
        sessions.c.session_id == session_id, sessions.c.user_id == user_id,
        sessions.c.ended_at >= sessions.c.started_at,
    ).with_for_update()
    row = connection.execute(query).mappings().one_or_none()
    if row is None:
        raise ValueError("timeline requires an ended session belonging to the user")
    return row["started_at"], row["ended_at"], row["end_reason"]


def validate_timeline_storage(
    connection: Connection, user_id: int, session_id: int,
    stage_attempt_ids: list[int], mission_dates: list[date],
    mission_participation_ids: Optional[dict[date, int]] = None,
) -> None:
    """실제 Attempt ID 매핑과 미저장 원장/미션을 검사한다. Recovery 거래는 허용한다.

    Stage/Payment 원장을 이미 처리한 Session이나 기존 Mission 완료는 재생하지
    않는다. 참여 ID를 명시한 경우 해당 사용자의 정확한 미지급 started 행만
    허용한다. 기록 단계는 이 함수 이전에 한 번 실행되어 있어야 한다.
    실제 ID 순서 불일치나 기저장 경제 이벤트/Mission은 ValueError다. SELECT만
    수행하며 UNIQUE 제약을 대체하거나 내부 commit/rollback하지 않는다. RNG는 없다.

    ops.stage_attempts/growth_events/resource_transactions/daily_mission_events를
    SELECT하며 DB 상태를 변경하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        stage_attempt_ids: 저장된 도전 ID 목록. 생성 record의 입력 순서와 대응한다.
        mission_dates: 중복 저장 여부를 검사할 미션 날짜 목록.
        mission_participation_ids: 완료할 기존 started 행의 날짜별 ID. 생략하면
            기존처럼 해당 날짜의 모든 Mission 행을 중복으로 거부한다.

    Raises:
        ValueError: 도전 ID 매핑 불일치 또는 기존 원장/미션 중복 저장인 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    parameters = dict(uid=user_id, sid=session_id)
    actual_ids = connection.execute(text(
        "SELECT stage_attempt_id FROM ops.stage_attempts WHERE session_id=:sid ORDER BY stage_attempt_id"
    ), parameters).scalars().all()
    if actual_ids != stage_attempt_ids:
        raise ValueError("timeline stage attempt IDs do not match saved session records")
    processed = connection.execute(text("""
        SELECT EXISTS(SELECT 1 FROM ops.growth_events WHERE session_id=:sid)
            OR EXISTS(SELECT 1 FROM ops.resource_transactions WHERE user_id=:uid AND session_id=:sid
                AND transaction_type IN ('stage_reward','stage_cost','growth_cost','payment_grant'))
    """), parameters).scalar_one()
    if processed:
        raise ValueError("session timeline resources have already been saved")
    if mission_participation_ids:
        if not set(mission_participation_ids) <= set(mission_dates):
            raise ValueError("Mission participation is outside the original Timeline dates")
        rows = connection.execute(text("""
            SELECT mission_date,daily_mission_event_id,status,reward_gold,reward_material,reward_ticket,account_exp
            FROM ops.daily_mission_events WHERE user_id=:uid AND mission_date=ANY(:dates)
        """), dict(uid=user_id, dates=mission_dates)).mappings().all()
        actual = {row["mission_date"]: row for row in rows}
        if set(actual) != set(mission_participation_ids) or any(
            actual[day]["daily_mission_event_id"] != mid or actual[day]["status"] != "started"
            or any(actual[day][key] for key in ("reward_gold", "reward_material", "reward_ticket", "account_exp"))
            for day, mid in mission_participation_ids.items()
        ):
            raise ValueError("timeline requires its exact unpaid started Mission")
    elif mission_dates and connection.execute(text("""
        SELECT EXISTS(SELECT 1 FROM ops.daily_mission_events
            WHERE user_id=:uid AND mission_date=ANY(:dates))
    """), dict(uid=user_id, dates=mission_dates)).scalar_one():
        raise ValueError("timeline mission date has already been saved")


def fetch_latest_timeline_resource_times(
    connection: Connection, user_id: int, resource_types: list[str],
) -> dict[str, datetime]:
    """대상 재화별 마지막 거래를 조회해 Stage/Mission의 과거 삽입도 검사할 수 있게 한다.

    ops.resource_transactions만 SELECT한다. DB 변경이나 transaction 관리는 하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        resource_types: 마지막 거래 시각을 조회할 재화 코드 목록.

    Returns:
        거래가 존재하는 재화별 마지막 시각 dict. 빈 후보/이력이면 빈 dict.

    Raises:
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    if not resource_types:
        return {}
    query = select(resource_transactions.c.resource_type,
                   func.max(resource_transactions.c.occurred_at).label("latest")).where(
        resource_transactions.c.user_id == user_id,
        resource_transactions.c.resource_type.in_(resource_types),
    ).group_by(resource_transactions.c.resource_type)
    return {row["resource_type"]: row["latest"] for row in connection.execute(query).mappings()}


def fetch_timeline_stage_totals(connection: Connection, user_id: int) -> dict[str, int]:
    """최종 검증에 필요한 진행/전투력과 세 Stage 재화만 읽는다. 잔액을 덮어쓰지 않는다.

    ops.users와 ops.user_resources를 SELECT하며 transaction 관리는 호출자 책임이다. 재화 행이 없으면 해당 잔액은
    None이다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.

    Returns:
        사용자 진행·경험치·레벨·전투력 및 gold/material/stamina 잔액 dict.

    Raises:
        NoResultFound: 대상 사용자가 없는 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = text("""
        SELECT u.current_stage_id,u.account_exp_total,u.account_level,u.current_power AS user_power,
            (SELECT balance FROM ops.user_resources WHERE user_id=u.user_id AND resource_type='gold') AS current_gold,
            (SELECT balance FROM ops.user_resources WHERE user_id=u.user_id AND resource_type='growth_material') AS current_growth_material,
            (SELECT balance FROM ops.user_resources WHERE user_id=u.user_id AND resource_type='stamina') AS current_stamina
        FROM ops.users u WHERE u.user_id=:uid
    """)
    return dict(connection.execute(query, dict(uid=user_id)).mappings().one())


def fetch_analysis_batch_resource_rows(
    connection: Connection, user_id: int, occurred_at: datetime,
) -> list[dict[str, object]]:
    """Read every row at/after a D2 batch, without adopting any of them as owned.

    Ownership must come from actual INSERT receipts, never from this SELECT.
    Later or unreceipted same-time rows invalidate the active batch. No balance
    calculation, row mutation, transaction or additional locks are introduced.
    """
    query = select(resource_transactions).where(
        resource_transactions.c.user_id == user_id,
        resource_transactions.c.occurred_at >= occurred_at,
    ).order_by(resource_transactions.c.resource_transaction_id)
    return [dict(row) for row in connection.execute(query).mappings()]
