"""과거 지급 구성의 저장 경계. 행동 생성이나 현재 경제 원장 처리는 하지 않는다."""

from datetime import datetime
from typing import Mapping

from sqlalchemy import insert
from sqlalchemy.engine import Connection

from src.db_tables import historical_payment_grant_snapshots
from src.repositories.payment_repository import (
    PAYMENT_GRANT_RESOURCE_TYPES,
    insert_payment,
)


def insert_historical_payment_with_snapshot(
    connection: Connection,
    payment_record: Mapping[str, object],
    grants: Mapping[str, int],
    *,
    analysis_start_at: datetime,
) -> int:
    """과거 성공 Payment와 지급 스냅샷을 같은 외부 transaction에 저장한다.

    호출자는 활성 transaction을 제공하고 최종 commit/rollback을 소유한다.
    내부 SAVEPOINT는 두 INSERT 중 하나가 실패하면 둘 다 되돌린다. 예외를
    그대로 전파하므로 caller가 예외를 잡고 외부 transaction을 commit해도
    Payment만 남지 않는다. AUTOCOMMIT 연결은 거부한다. 반환은 commit이 아니다.

    paid_at < analysis_start_at 및 succeeded만 허용한다. 당시 확정된 네 지급량을
    모두 받아 그대로 보존하며 현재 상품 구성으로 대체하지 않는다. 가격/FK/중복은
    기존 payments 제약/Trigger, 지급량은 신규 테이블 CHECK로도 검증한다.
    가입일·90일·8일·성향별 횟수·반복 다이아 상품/seed 일치는 15B caller 책임이다.

    INSERT 대상은 ops.payments와 ops.historical_payment_grant_snapshots뿐이다.
    Session, payment_grant, 현재 지갑, initial_balance, payer_profile에 접근하거나
    변경하지 않는다. RNG/별도 Connection/외부 commit·rollback은 사용하지 않는다.
    """
    if not connection.in_transaction():
        raise RuntimeError("historical payment requires an active caller transaction")
    if connection.connection.driver_connection.autocommit:
        raise ValueError("historical payment requires a connection without autocommit")

    record = dict(payment_record)
    snapshot = dict(grants)
    paid_at = record.get("paid_at")
    for name, value in (("paid_at", paid_at), ("analysis_start_at", analysis_start_at)):
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError(f"{name} must be a timezone-aware datetime")
    if record.get("status") != "succeeded":
        raise ValueError("historical payment must be succeeded")
    if paid_at >= analysis_start_at:
        raise ValueError("historical payment must precede analysis_start_at")
    if set(snapshot) != set(PAYMENT_GRANT_RESOURCE_TYPES):
        raise ValueError("historical snapshot requires exactly all four grant fields")
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0
           for value in snapshot.values()):
        raise ValueError("historical grants must be non-negative integers")

    with connection.begin_nested():
        payment_id = insert_payment(connection, record)
        connection.execute(insert(historical_payment_grant_snapshots).values(
            payment_id=payment_id,
            analysis_start_at=analysis_start_at,
            **snapshot,
        ))
    return payment_id
