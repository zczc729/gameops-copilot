import random
from datetime import datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.generators.crash_generator import should_generate_crash_cs_ticket
from src.generators.cs_generator import (
    REQUIRED_REFUND_CS_CATEGORIES,
    generate_crash_cs_ticket_record,
    generate_required_refund_cs_ticket_record,
    should_generate_incident_c_cs, generate_incident_c_cs_ticket_record,
)
from src.generators.refund_generator import is_eligible_refund_payment
from src.models.refund_models import PreparedRefundRequest
from src.repositories.cs_repository import (
    insert_crash_cs_ticket, find_required_refund_cs_ticket, insert_required_refund_cs_ticket,
    fetch_first_incident_c_experience, find_incident_c_cs_ticket, insert_incident_c_cs_ticket,
)
from src.repositories.refund_repository import (
    fetch_analysis_refund_request_for_update, fetch_refund_payment_context,
)


def generate_and_save_incident_c_cs_ticket_with_connection(
    connection: Connection, user_id: int, stage_attempt_id: int, occurred_at: datetime,
    random_seed: int,
) -> Optional[int]:
    """실제 최초 정상 아데나 편성 전투를 검증하고 일반 CS를 20%로 저장한다.

    사용자 잠금 뒤 실제 사건/획득/Party를 재검증한다. 기저장 양성은 재추첨 없이
    반환한다. 최초 판정 및 음성 재진입 방지는 owner State의 책임이다. 필수 환불
    대상/Payment/Refund는 조회하지 않고 일반 CS가 환불을 만들지도 않는다.
    caller의 READ COMMITTED transaction을 그대로 쓰며 예외/rollback을 가로채지 않는다.
    """
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in (user_id, stage_attempt_id)):
        raise ValueError("CS requires positive actual user and attempt IDs")
    if not isinstance(occurred_at, datetime) or occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
        raise ValueError("CS requires a timezone-aware cause time")
    if not connection.in_transaction() or connection.get_isolation_level() != 'READ COMMITTED':
        raise RuntimeError("incident C CS requires the caller READ COMMITTED transaction")
    if connection.connection.driver_connection.autocommit:
        raise ValueError("incident C CS does not support autocommit")
    user = connection.execute(text('SELECT user_id FROM ops.users WHERE user_id=:uid FOR UPDATE'),dict(uid=user_id)).scalar_one_or_none()
    if user is None:
        raise ValueError("CS user does not exist")
    cause = fetch_first_incident_c_experience(connection,user_id,occurred_at)
    if cause is None or cause['stage_attempt_id'] != stage_attempt_id or cause['ended_at'] != occurred_at:
        raise ValueError("CS requires the actual first normal incident C party battle")
    previous = find_incident_c_cs_ticket(connection,user_id,cause['stage_id'],cause['ended_at'])
    if previous is not None:
        return previous
    if not should_generate_incident_c_cs(random_seed):
        return None
    record = generate_incident_c_cs_ticket_record(user_id,cause['stage_id'],cause['ended_at'],cause['character_name'])
    return insert_incident_c_cs_ticket(connection,record)


def generate_and_save_required_refund_cs_ticket_with_connection(
    connection: Connection,
    prepared_request: PreparedRefundRequest,
    refund_id: int,
) -> int:
    """실제 저장된 필수 요청을 재검증하고 같은 요청 시각의 CS를 한 번 저장한다.

    owner가 is_required인 계획에만 호출한다. 기존 Repository의 payment →
    refund 잠금 뒤 실제 요청/결제/상품/프로필을 읽고 원본 환불 적격성을 재사용한다.
    READ COMMITTED에서 같은 결제의 동시 호출도 직렬화하고 기존 CS ID를 반환한다.
    requested/approved/rejected/completed 모두 CS 대상이며 완료/회수는 하지 않는다.
    별도 transaction, SAVEPOINT, commit/rollback, RNG는 없고 예외는 owner로 전파한다.
    """
    request = prepared_request
    if request.refund_source not in REQUIRED_REFUND_CS_CATEGORIES or request.reason != request.refund_source:
        raise ValueError("CS requires a required refund source and matching reason")
    saved = fetch_analysis_refund_request_for_update(
        connection, request.user_id, request.payment_id, refund_id,
    )
    if (saved["reason"] != request.reason or saved["requested_at"] != request.requested_at
            or saved["amount_krw"] != request.amount_krw):
        raise ValueError("CS requires the actual saved refund request")
    context = fetch_refund_payment_context(connection, request.user_id, request.payment_id)
    if not is_eligible_refund_payment(
        context.payment_status, context.product_type, context.product_code,
        context.payer_profile, request.refund_source,
    ):
        raise ValueError("CS payment does not satisfy the required refund conditions")
    category = REQUIRED_REFUND_CS_CATEGORIES[request.reason]
    previous = find_required_refund_cs_ticket(
        connection, context.user_id, context.payment_id, category, saved["requested_at"],
    )
    if previous is not None:
        return previous
    record = generate_required_refund_cs_ticket_record(context, saved["reason"], saved["requested_at"])
    return insert_required_refund_cs_ticket(connection, record)


def generate_and_save_crash_cs_ticket_with_connection(
    connection: Connection,
    user_id: int,
    crash_event_id: int,
    related_stage_id: int,
    crashed_at: datetime,
    cs_ticket_probability: float,
    rng: random.Random,
) -> Optional[int]:
    """호출자의 Connection/RNG로 Crash CS를 판정하고 생성·저장한다.

    음성 판정이면 record 생성과 INSERT 없이 None을 반환한다. 양성이면
    같은 RNG로 문의 내용·시각을 생성하고 같은 Connection에서 INSERT한다.
    사용자별 최초 Crash에 한 번만 호출하는 책임은 Analysis Period owner에
    있다. 이 함수는 중복 판정 상태를 보관하거나 transaction을 열지 않는다.
    commit/rollback은 호출자가 관리하며 생성·저장 예외는 그대로 전파한다.

    ops.cs_tickets INSERT만 수행하며 RNG나 transaction을 별도로 만들지 않는다.

    Args:
        connection: 호출자가 transaction을 관리하는 SQLAlchemy 연결.
        user_id: 실제 Crash를 겪은 사용자 ID.
        crash_event_id: 같은 transaction에서 저장한 Crash Event ID.
        related_stage_id: 실제 Crash 도전의 Stage ID.
        crashed_at: 실제 Crash 종료 시각.
        cs_ticket_probability: 사건 설정에서 읽은 0~1 생성 확률.
        rng: 생성 판정·내용·시각에 순서대로 공유할 외부 난수 생성기.

    Returns:
        생성된 cs_ticket_id 또는 음성 판정이면 None.

    Raises:
        ValueError: 확률 또는 양성 판정 이후의 record 입력이 유효하지 않은 경우.
        SQLAlchemyError: INSERT, 제약조건 검사 또는 ID 조회가 실패한 경우.
    """
    crash_cs_ticket = should_generate_crash_cs_ticket(
        cs_ticket_probability=cs_ticket_probability,
        rng=rng,
    )

    if crash_cs_ticket is False:
        return None

    crash_record = generate_crash_cs_ticket_record(
        user_id=user_id,
        crash_event_id=crash_event_id,
        related_stage_id=related_stage_id,
        crashed_at=crashed_at,
        rng=rng,
    )

    cs_ticket_id = insert_crash_cs_ticket(
        connection=connection,
        record=crash_record,
    )

    return cs_ticket_id
