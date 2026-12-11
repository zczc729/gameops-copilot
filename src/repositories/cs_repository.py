from datetime import datetime
from typing import Optional

from sqlalchemy import insert, select, text
from sqlalchemy.engine import Connection

from src.db_tables import cs_tickets


def insert_crash_cs_ticket(
    connection: Connection,
    record: dict[str, object],
) -> int:
    """외부 transaction에 CS record를 INSERT하고 생성된 정수 ID를 반환한다.

    전달받은 record를 ops.cs_tickets에 저장하며 입력을 변경하지 않는다.
    생성 규칙은 Generator/Service, FK·CHECK 검증은 PostgreSQL이 담당한다.
    transaction을 열거나 commit/rollback하지 않으며 DB 예외는 호출자에게
    전파한다. 성공적인 반환 이후의 commit/rollback도 호출자 책임이다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        record: 테이블 컬럼명과 저장할 값을 담은 record.

    Returns:
        생성된 cs_ticket_id.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = insert(cs_tickets).values(**record).returning(cs_tickets.c.cs_ticket_id)

    return int(connection.execute(query).scalar_one())


def find_required_refund_cs_ticket(
    connection: Connection,
    user_id: int,
    payment_id: int,
    category: str,
    requested_at: datetime,
) -> Optional[int]:
    """결제 잠금을 가진 caller가 같은 원인 CS를 조회한다. 거래 제어는 없다.

    Refund FK가 없으므로 실제 사용자·결제·사유별 category·요청 시각을 사용한다.
    같은 결제의 동시 실행은 Service의 payment → refund 잠금으로 직렬화한다.
    """
    query = select(cs_tickets.c.cs_ticket_id).where(
        cs_tickets.c.user_id == user_id,
        cs_tickets.c.related_payment_id == payment_id,
        cs_tickets.c.category == category,
        cs_tickets.c.created_at == requested_at,
    )
    return connection.execute(query).scalar_one_or_none()


def insert_required_refund_cs_ticket(connection: Connection, record: dict[str, object]) -> int:
    """같은 외부 transaction에서 CS만 INSERT한다. 예외는 owner로 전파한다."""
    query = insert(cs_tickets).values(**record).returning(cs_tickets.c.cs_ticket_id)
    return int(connection.execute(query).scalar_one())


def fetch_first_incident_c_experience(connection: Connection, user_id: int, as_of: datetime):
    """실제 사건·출시·획득·Party·Session의 as_of 이하 최초 정상 전투를 SELECT한다.

    시작 시각에 사건 대상이며 종료를 실제 관찰한 win/loss만 인정한다. Stage
    Attempt/Incident FK를 CS에 가정하지 않고 실제 사용자·Stage·종료를 근거로 쓴다.
    미래 전투와 다른 사용자의 편성, 실제 획득 전 편성은 제외한다.
    """
    return connection.execute(text("""
        SELECT a.stage_attempt_id,a.stage_id,a.ended_at,ch.name character_name,r.incident_code
        FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
        JOIN ops.stage_party_members pm USING(stage_attempt_id)
        JOIN ops.user_characters uc USING(user_character_id)
        JOIN ops.characters ch USING(character_id)
        JOIN simulation.incident_rules r ON r.incident_code='adena_balance_issue'
        WHERE s.user_id=:uid AND uc.user_id=s.user_id AND a.result IN ('win','loss')
            AND ch.character_id=(r.parameter_config->>'character_id')::int
            AND ch.character_code=r.parameter_config->>'character_code'
            AND uc.acquired_at<=s.started_at AND ch.released_at<=a.attempted_at
            AND a.attempted_at>=r.starts_at AND (r.ends_at IS NULL OR a.attempted_at<r.ends_at)
            AND (r.target_stage_id IS NULL OR a.stage_id=r.target_stage_id)
            AND (r.target_platform IS NULL OR s.platform=r.target_platform)
            AND (r.target_version_id IS NULL OR s.game_version_id=r.target_version_id)
            AND a.ended_at<=:at
        ORDER BY a.ended_at,a.attempted_at,a.stage_attempt_id LIMIT 1
    """), dict(uid=user_id, at=as_of)).mappings().one_or_none()


def find_incident_c_cs_ticket(connection: Connection, user_id: int, stage_id: int, ended_at: datetime):
    """최초 원인 전투의 일반 CS만 조회한다. Payment가 있는 필수 CS와 구별한다."""
    return connection.execute(select(cs_tickets.c.cs_ticket_id).where(
        cs_tickets.c.user_id == user_id, cs_tickets.c.category == 'balance',
        cs_tickets.c.related_stage_id == stage_id, cs_tickets.c.created_at == ended_at,
        cs_tickets.c.related_payment_id.is_(None), cs_tickets.c.related_crash_event_id.is_(None),
    )).scalar_one_or_none()


def insert_incident_c_cs_ticket(connection: Connection, record: dict[str, object]) -> int:
    """일반 CS 한 건만 외부 사용자 transaction에서 INSERT한다. 예외는 전파한다."""
    return int(connection.execute(insert(cs_tickets).values(**record).returning(cs_tickets.c.cs_ticket_id)).scalar_one())
