from datetime import datetime

from sqlalchemy import insert, update
from sqlalchemy.engine import Connection

from src.db_tables import crash_events

def insert_crash_event(
    connection: Connection,
    user_id: int,
    session_id: int,
    stage_attempt_id: int,
    game_version_id: int,
    occurred_at: datetime,
    crash_code: str,
) -> int:
    """외부 Connection으로 Crash Event를 INSERT하고 생성된 정수 ID를 반환한다.

    user_id/session_id/stage_attempt_id/game_version_id, occurred_at, crash_code를
    저장하고 재접속 필드는 NULL로 둔다. transaction을 열거나 commit/rollback하지
    않는다. DB 예외는 전파하며 Session/도전 연결의 지연 제약은 호출자의 commit에서
    검증된다. 실제 Crash 종료 시각과 사건 코드 결정은 호출자 책임이다.

    INSERT 대상은 ops.crash_events이며 RNG는 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        stage_attempt_id: 참조할 실제 전투 도전 ID.
        game_version_id: 전투에 적용된 게임 버전 ID.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.
        crash_code: 저장할 강제 종료 사건 코드.

    Returns:
        생성된 crash_event_id.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        insert(crash_events)
        .values(
            user_id=user_id,
            session_id=session_id,
            stage_attempt_id=stage_attempt_id,
            game_version_id=game_version_id,
            occurred_at=occurred_at,
            crash_code=crash_code,
            reconnected_session_id=None,
            reconnected_at=None,
        )
        .returning(crash_events.c.crash_event_id)
    )

    return int(connection.execute(query).scalar_one())

def update_crash_event_reconnection(
    connection: Connection,
    crash_event_id: int,
    reconnected_session_id: int,
    reconnected_at: datetime,
) -> None:
    """Crash Event의 재접속 Session ID와 시작 시각을 외부 Connection에서 UPDATE한다.

    crash_event_id가 없으면 ValueError이며 DB 예외는 전파한다. 지연 정합성 검증과
    commit/rollback은 호출자 책임이다. 1~600초 및 실제 Session 시작 시각 일치는
    호출자가 보장해야 한다. 성공하면 None을 반환한다.

    UPDATE 대상은 ops.crash_events이며 RNG는 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        crash_event_id: 갱신할 강제 종료 이벤트 ID.
        reconnected_session_id: 실제 재접속 Session ID.
        reconnected_at: 실제 재접속 시작 시각.

    Raises:
        ValueError: 대상 Crash 이벤트가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        update(crash_events)
        .where(crash_events.c.crash_event_id == crash_event_id)
        .values(
            reconnected_session_id=reconnected_session_id,
            reconnected_at=reconnected_at,
        )
    )

    result = connection.execute(query)

    if result.rowcount == 0:
        raise ValueError(f"crash_event_id {crash_event_id} not found")
