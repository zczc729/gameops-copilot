from datetime import datetime
from typing import Optional

from sqlalchemy import func, insert, select
from sqlalchemy.engine import Connection

from src.repositories.resource_transaction_receipts import record_resource_transaction_ids

from src.db_tables import payments, products, resource_transactions, sessions, users

PAYMENT_GRANT_RESOURCE_TYPES = {
    "grant_diamonds": "diamond",
    "grant_gold": "gold",
    "grant_material": "growth_material",
    "grant_tickets": "gacha_ticket",
}


def fetch_payment_session_for_save(
    connection: Connection,
    user_id: int,
    session_id: int,
) -> tuple[datetime, datetime, str]:
    """저장할 사용자 Session 범위/종료 사유를 읽고 사용자와 Session 행을 잠근다.

    같은 사용자의 새 저장 함수 호출을 직렬화해 성공 이력 검사와 INSERT 사이의
    비반복 구매 경쟁을 막는다. 프로젝트의 기본 READ COMMITTED transaction에서
    사용한다. ops.users/sessions를 SELECT FOR UPDATE하며 직접 UPDATE하지 않는다.
    잠금은 호출자의 transaction 종료까지 유지한다. 기존 시각 계획 조회와 달리
    저장 시에만 사용하므로 기존 읽기 전용 준비 경로의 계약은 바꾸지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.

    Returns:
        (started_at, ended_at, end_reason). Crash 경계 판단은 Service가 수행한다.

    Raises:
        ValueError: 미존재/타 사용자/미종료/0초 Session인 경우.
        SQLAlchemyError: 조회/잠금 실패. 별도 transaction이나 commit/rollback은 없다.
    """
    # 사용자 잠금을 먼저 잡아야 다른 Session을 처리하는 동시 호출과 잠금 순서가 같다.
    user_query = select(users.c.user_id).where(users.c.user_id == user_id).with_for_update()
    if connection.execute(user_query).scalar_one_or_none() is None:
        raise ValueError("payment session must be an ended session belonging to the user")
    query = (
        select(sessions.c.started_at, sessions.c.ended_at, sessions.c.end_reason)
        .where(
            sessions.c.user_id == user_id,
            sessions.c.session_id == session_id,
            sessions.c.ended_at > sessions.c.started_at,
        )
        .with_for_update()
    )
    row = connection.execute(query).mappings().one_or_none()
    if row is None:
        raise ValueError("payment session must be an ended session belonging to the user")
    return row["started_at"], row["ended_at"], row["end_reason"]


def fetch_payment_product_for_save(
    connection: Connection,
    product_id: int,
) -> dict[str, object]:
    """확정 상품을 SELECT FOR SHARE로 읽어 저장 중 master 변경을 막는다.

    활성/반복/출시 조건의 검증은 Service, 실제 가격 일치는 기존 Payment Trigger가
    담당한다. 현재 가격/지급량으로 준비 값을 대체하지 않는다. 공유 잠금은 다른
    사용자의 같은 상품 저장을 허용하고 caller의 transaction 종료까지 유지된다.
    조회 결과가 없으면 NoResultFound, DB 오류는 그대로 전파한다.
    transaction 생성/commit/rollback이나 DB write는 수행하지 않는다.

    SELECT 대상은 ops.products이며 RNG는 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        product_id: 조회할 상품의 저장 ID.

    Returns:
        공유 잠금을 획득한 상품 행의 새 dict.

    Raises:
        NoResultFound: 상품 ID에 대응하는 행이 없는 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        select(products)
        .where(products.c.product_id == product_id)
        .with_for_update(read=True)
    )
    return dict(connection.execute(query).mappings().one())


def fetch_user_payment_session_timings(
    connection: Connection,
    user_id: int,
    session_ids: list[int],
) -> list[tuple[datetime, datetime, int]]:
    """사용자의 실제 저장된 종료 Session 범위를 입력 ID 순서로 조회한다.

    Crash로 갱신된 ended_at을 사용한다. 취소/타 사용자/미종료/지속시간 0인
    Session 또는 중복 ID는 ValueError로 거부한다. ops.sessions만 SELECT하며
    외부 Connection의 begin/commit/rollback과 RNG를 관리하거나 사용하지 않는다.

    Args:
        connection: 호출자가 소유한 PostgreSQL Connection.
        user_id: Session 소유자의 정수 ID.
        session_ids: 중복 없는 정수 Session ID 목록.

    Returns:
        입력 ID 순서의 (시작 datetime, 실제 종료 datetime, 정수 ID) 목록.
        빈 입력은 DB 조회 없이 []를 반환한다.

    Raises:
        ValueError: 중복 ID 또는 유효한 소유 Session 범위를 찾지 못한 경우.
        SQLAlchemyError: 조회가 실패한 경우. 호출자에게 전파한다.
    """
    if len(set(session_ids)) != len(session_ids):
        raise ValueError("payment session IDs must be unique")
    if not session_ids:
        return []
    query = select(
        sessions.c.started_at,
        sessions.c.ended_at,
        sessions.c.session_id,
    ).where(
        sessions.c.user_id == user_id,
        sessions.c.session_id.in_(session_ids),
        sessions.c.ended_at > sessions.c.started_at,
    )
    rows = connection.execute(query).mappings().all()
    timings = {
        row["session_id"]: (row["started_at"], row["ended_at"], row["session_id"])
        for row in rows
    }
    if len(timings) != len(session_ids):
        raise ValueError("payment sessions must be ended sessions belonging to the user")
    return [timings[session_id] for session_id in session_ids]


def fetch_latest_payment_grant_resource_time(
    connection: Connection,
    user_id: int,
    grants: dict[str, int],
) -> Optional[datetime]:
    """양의 결제 지급과 같은 재화의 마지막 거래 시각을 조회한다.

    재화별 INSERT 당시 잔액을 사용하는 Trigger에 과거 지급을 추가하기 전에
    사용한다. 관련 없는 재화의 저장 시각은 결제 가능 여부를 제한하지 않는다.
    ops.resource_transactions만 SELECT하며 RNG를 쓰지 않는다.
    외부 Connection의 begin/commit/rollback은 호출자 책임이다.

    Args:
        connection: 호출자가 소유한 PostgreSQL Connection.
        user_id: 거래를 조회할 정수 사용자 ID.
        grants: grant_diamonds/gold/material/tickets 키와 음수가 아닌 정수 지급량.

    Returns:
        양의 지급에 해당하는 모든 재화 거래 중 가장 늦은 datetime.
        양의 지급이나 관련 거래가 없으면 None. 지급 거래만 조회하는 것은 아니다.

    Raises:
        ValueError: 미지원 지급 키 또는 음수 지급량인 경우.
        SQLAlchemyError: 조회가 실패한 경우.
    """
    if any(key not in PAYMENT_GRANT_RESOURCE_TYPES for key in grants):
        raise ValueError("grants contains unsupported resource types")
    if any(value < 0 for value in grants.values()):
        raise ValueError("payment grants must be non-negative")
    resource_types = [
        PAYMENT_GRANT_RESOURCE_TYPES[key]
        for key, value in grants.items()
        if value > 0
    ]
    if not resource_types:
        return None
    query = select(func.max(resource_transactions.c.occurred_at)).where(
        resource_transactions.c.user_id == user_id,
        resource_transactions.c.resource_type.in_(resource_types),
    )
    return connection.execute(query).scalar_one()


def fetch_active_payment_products(
    connection: Connection,
) -> list[dict[str, object]]:
    """외부 Connection에서 활성 결제 상품을 product_id 순서로 조회한다.

    ops.products의 is_active=True 행을 새 dict 목록으로 반환한다. 결과가
    없으면 빈 목록이며 transaction을 열거나 commit/rollback하지 않는다.
    조회 예외는 호출자에게 전파한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.

    Returns:
        product_id 순서의 활성 상품 dict 목록. 결과가 없으면 빈 목록.

    Raises:
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        select(products)
        .where(products.c.is_active.is_(True))
        .order_by(products.c.product_id)
    )

    result = connection.execute(query).mappings().all()

    return [dict(row) for row in result]


def fetch_user_successfully_purchased_product_ids(
    connection: Connection,
    user_id: int,
) -> set[int]:
    """외부 Connection에서 사용자의 성공 결제 상품 ID를 중복 없이 조회한다.

    ops.payments의 status=succeeded인 이력만 포함하며 결과가 없으면 빈
    집합을 반환한다. 환불 이력을 별도로 확인하지 않는다. transaction을
    관리하지 않으며 조회 예외는 호출자에게 전파한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.

    Returns:
        성공 결제 상품 ID 집합. 성공 이력이 없으면 빈 집합.

    Raises:
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        select(payments.c.product_id)
        .distinct()
        .where(payments.c.user_id == user_id, payments.c.status == "succeeded")
    )

    result = connection.execute(query).scalars().all()

    return set(result)


def insert_payment(
    connection: Connection,
    record: dict[str, object],
) -> int:
    """외부 transaction에 결제 record를 INSERT하고 정수 payment_id를 반환한다.

    ops.payments만 INSERT하며 RNG를 쓰지 않는다. 입력을 변경하지 않으며
    생성 규칙 검증은 호출자, FK·CHECK 등 저장 제약
    검증은 PostgreSQL에 맡긴다. transaction을 열거나 commit/rollback하지
    않고 DB 예외를 전파한다. 반환 이후의 commit/rollback도 호출자 책임이다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        record: 테이블 컬럼명과 저장할 값을 담은 record.

    Returns:
        생성된 payment_id.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = insert(payments).values(**record).returning(payments.c.payment_id)

    return int(connection.execute(query).scalar_one())


def fetch_payment_product_price(
    connection: Connection,
    product_id: int,
) -> int:
    """외부 Connection으로 ops.products의 상품 가격을 조회한다. RNG는 쓰지 않는다.

    Args:
        connection: 호출자가 begin/commit/rollback을 관리하는 연결.
        product_id: 조회할 정수 상품 ID. 활성·출시·재구매 조건은 검사하지 않는다.

    Returns:
        해당 상품의 정수 price_krw. DB 상태는 변경하지 않는다.

    Raises:
        NoResultFound: 상품이 없는 경우.
        SQLAlchemyError: 조회가 실패한 경우. 호출자에게 전파한다.
    """
    query = select(products.c.price_krw).where(products.c.product_id == product_id)

    return int(connection.execute(query).scalar_one())


def fetch_payment_product_grants(
    connection: Connection,
    product_id: int,
) -> dict[str, int]:
    """외부 Connection으로 ops.products의 지급량을 조회한다. RNG는 쓰지 않는다.

    Args:
        connection: 호출자가 begin/commit/rollback을 관리하는 연결.
        product_id: 조회할 정수 상품 ID. 활성·출시·재구매 조건은 검사하지 않는다.

    Returns:
        grant_diamonds/gold/material/tickets를 키로 하는 정수 지급량 dict.
        지급 거래를 INSERT하거나 DB 상태를 변경하지 않는다.

    Raises:
        NoResultFound: 상품이 없는 경우.
        SQLAlchemyError: 조회가 실패한 경우. 호출자에게 전파한다.
    """
    query = select(
        products.c.grant_diamonds,
        products.c.grant_gold,
        products.c.grant_material,
        products.c.grant_tickets,
    ).where(products.c.product_id == product_id)

    result = connection.execute(query).mappings().one()

    return {
        "grant_diamonds": result["grant_diamonds"],
        "grant_gold": result["grant_gold"],
        "grant_material": result["grant_material"],
        "grant_tickets": result["grant_tickets"],
    }


def insert_payment_grant_resource_transactions(
    connection: Connection,
    user_id: int,
    payment_id: int,
    grants: dict[str, int],
    occurred_at: datetime,
    session_id: Optional[int] = None,
) -> list[int]:
    """결제 지급 거래를 같은 외부 transaction에 저장한다. RNG는 쓰지 않는다.

    ops.resource_transactions에 양의 지급만 입력 dict 순서로 INSERT한다.
    Trigger가 balance_after와 ops.user_resources를 갱신한다. payments에
    Session 컬럼은 없으며 지급 거래의 session_id와 payment 참조로 연결한다.
    발생 시각 정렬·실제 Session 검증·결제와 지급의 원자성은 caller 책임이다.
    begin/commit/rollback/savepoint를 만들지 않으며 중간 실패도 전파한다.

    Args:
        connection: 호출자가 소유한 PostgreSQL Connection과 transaction.
        user_id: 지급받을 정수 사용자 ID.
        payment_id: reference_id로 연결할 저장된 정수 결제 ID.
        grants: 지원되는 grant 키와 음수가 아닌 정수 지급량 dict.
        occurred_at: 모든 지급 거래에 그대로 사용할 datetime.
        session_id: 지급을 연결할 정수 Session ID 또는 None.

    Returns:
        INSERT된 정수 resource_transaction_id 목록. 0 지급은 생략한다.

    Raises:
        ValueError: 음수 지급량 또는 미지원 지급 키인 경우. INSERT 전에 거부한다.
        SQLAlchemyError: 저장 또는 Trigger 검증이 실패한 경우.
    """
    if any(a < 0 for a in grants.values()):
        raise ValueError("payment grants must be non-negative")

    if any(key not in PAYMENT_GRANT_RESOURCE_TYPES for key in grants):
        raise ValueError("grants contains unsupported resource types")

    transaction_ids = []

    for key, value in grants.items():
        if value == 0:
            continue

        resource_type = PAYMENT_GRANT_RESOURCE_TYPES[key]

        query = (
            insert(resource_transactions)
            .values(
                user_id=user_id,
                session_id=session_id,
                resource_type=resource_type,
                amount_delta=value,
                transaction_type="payment_grant",
                reference_type="payment",
                reference_id=payment_id,
                occurred_at=occurred_at,
            )
            .returning(resource_transactions.c.resource_transaction_id)
        )

        transaction_ids.append(connection.execute(query).scalar_one())

    record_resource_transaction_ids(connection, transaction_ids)
    return transaction_ids
