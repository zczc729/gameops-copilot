from collections import defaultdict
from typing import Mapping, Sequence

from sqlalchemy import and_, select, insert, update
from sqlalchemy.engine import Connection

from src.repositories.resource_transaction_receipts import record_resource_transaction_ids, resource_transaction_capture_active

from datetime import datetime

from src.db_tables import (
    historical_payment_grant_snapshots,
    payments,
    products,
    refunds,
    resource_transactions,
    user_resources,
    user_profiles,
)
from src.models.refund_models import (
    RefundPaymentContext,
    PreparedRefundRequest,
)


def fetch_analysis_refund_request_for_update(
    connection: Connection,
    user_id: int,
    payment_id: int,
    refund_id: int,
) -> Mapping[str, object]:
    """외부 transaction에서 결제 → 요청 순으로 잠그고 실제 요청을 반환한다.

    READ COMMITTED에서 잠금 대기 뒤의 조회도 최신 완료 이력을 읽도록 한다.
    잠금은 Service SAVEPOINT보다 먼저 획득해 외부 transaction 종료까지 유지한다.
    INSERT/UPDATE나 transaction 제어는 하지 않으며 조회/잠금 오류는 전파한다.
    """
    for name, value in (("user_id", user_id), ("payment_id", payment_id), ("refund_id", refund_id)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    if not connection.in_transaction():
        raise RuntimeError("analysis refund completion requires an active caller transaction")
    if (
        connection.get_execution_options().get("isolation_level") == "AUTOCOMMIT"
        or connection.connection.driver_connection.autocommit
        or connection.get_isolation_level() != "READ COMMITTED"
    ):
        raise ValueError("analysis refund completion requires READ COMMITTED without autocommit")

    payment_user_id = connection.execute(
        select(payments.c.user_id).where(payments.c.payment_id == payment_id).with_for_update()
    ).scalar_one_or_none()
    if payment_user_id is None:
        raise ValueError(f"Payment not found: {payment_id}")
    if payment_user_id != user_id:
        raise ValueError("Payment does not belong to the analysis user")

    row = connection.execute(
        select(
            refunds.c.payment_id, refunds.c.amount_krw, refunds.c.requested_at,
            refunds.c.reason, refunds.c.status, refunds.c.completed_at,
        ).where(refunds.c.refund_id == refund_id).with_for_update()
    ).mappings().one_or_none()
    if row is None:
        raise ValueError(f"Refund not found: {refund_id}")
    if row["payment_id"] != payment_id:
        raise ValueError("Refund does not belong to the planned payment")
    return row


def fetch_refund_resource_balances_for_update(
    connection: Connection,
    user_id: int,
    resource_types: Sequence[str],
) -> dict[str, int]:
    """회수 대상 행을 resource_type 순으로 잠그고 없는 잔액은 0으로 반환한다.

    caller가 결제 행을 먼저 잠근 같은 transaction에서 사용한다. 빈 대상은
    SQL 없이 반환한다. 잔액 행이 없는 양수 회수는 부족으로 판정되므로 그 경우
    완료 Service를 호출하지 않는다. 잠금은 외부 transaction 종료까지 유지한다.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id must be a positive integer")
    if any(not isinstance(resource, str) or not resource for resource in resource_types):
        raise ValueError("resource_types must contain nonempty resource names")
    resources = sorted(set(resource_types))
    if not resources:
        return {}
    rows = connection.execute(
        select(user_resources.c.resource_type, user_resources.c.balance)
        .where(user_resources.c.user_id == user_id, user_resources.c.resource_type.in_(resources))
        .order_by(user_resources.c.resource_type)
        .with_for_update()
    ).mappings().all()
    balances = dict.fromkeys(resources, 0)
    balances.update({row["resource_type"]: int(row["balance"]) for row in rows})
    return balances


def fetch_refund_payment_context(
    connection: Connection,
    user_id: int,
    payment_id: int,
) -> RefundPaymentContext:
    """환불 계산용 실제 이력을 읽는다. 스냅샷 결제는 현재 MVP 환불에서 제외한다.

    스냅샷은 실제 지급 원장이 아니므로 지급량으로 대체하지 않는다.
    일반 성공 결제의 실제 payment_grant 필수 검증은 그대로 유지한다.
    """

    if user_id <= 0:
        raise ValueError("user_id must be greater than 0")

    if payment_id <= 0:
        raise ValueError("payment_id must be greater than 0")

    # 1. 결제, 상품, 사용자 프로필 조회
    payment_query = (
        select(
            payments.c.payment_id,
            payments.c.user_id,
            payments.c.product_id,
            payments.c.amount_krw,
            payments.c.paid_at,
            payments.c.status.label("payment_status"),
            products.c.product_type,
            products.c.product_code,
            user_profiles.c.payer_profile,
            select(historical_payment_grant_snapshots.c.payment_id).where(
                historical_payment_grant_snapshots.c.payment_id == payments.c.payment_id
            ).exists().label("is_historical"),
        )
        .select_from(
            payments.join(
                products,
                payments.c.product_id == products.c.product_id,
            ).join(
                user_profiles,
                payments.c.user_id == user_profiles.c.user_id,
            )
        )
        .where(payments.c.payment_id == payment_id)
    )

    payment_row = connection.execute(payment_query).mappings().one_or_none()

    if payment_row is None:
        raise ValueError("Payment not found")

    if payment_row["user_id"] != user_id:
        raise ValueError("Payment does not belong to the user")

    if payment_row["is_historical"]:
        raise ValueError("Historical snapshot payment is not refundable")

    # 2. 해당 결제로 실제 지급된 재화 조회
    grant_query = select(
        resource_transactions.c.user_id,
        resource_transactions.c.resource_type,
        resource_transactions.c.amount_delta,
    ).where(
        resource_transactions.c.transaction_type == "payment_grant",
        resource_transactions.c.reference_type == "payment",
        resource_transactions.c.reference_id == payment_id,
    )

    grant_rows = connection.execute(grant_query).mappings().all()

    granted_resources = defaultdict(int)

    for row in grant_rows:
        if row["user_id"] != user_id or row["amount_delta"] <= 0:
            raise ValueError("Invalid payment grant transactions")

        granted_resources[row["resource_type"]] += row["amount_delta"]

    if payment_row["payment_status"] == "succeeded":
        if not granted_resources:
            raise ValueError("Succeeded payment has no grant transactions")
    elif granted_resources:
        raise ValueError("Non-succeeded payment has grant transactions")

    # 3. 기존 환불 요청 및 완료 금액 집계
    refund_query = select(
        refunds.c.refund_id,
        refunds.c.amount_krw,
        refunds.c.status,
    ).where(refunds.c.payment_id == payment_id)

    refund_rows = connection.execute(refund_query).mappings().all()

    reserved_refund_amount_krw = 0
    completed_refund_amount_krw = 0

    for row in refund_rows:
        if row["status"] in ("requested", "approved", "completed"):
            reserved_refund_amount_krw += row["amount_krw"]

        if row["status"] == "completed":
            completed_refund_amount_krw += row["amount_krw"]

    if reserved_refund_amount_krw > payment_row["amount_krw"]:
        raise ValueError("Reserved refund amount exceeds payment amount")

    # 4. 해당 결제의 기존 환불에 연결된 재화 회수량 조회
    revoke_query = (
        select(
            resource_transactions.c.user_id,
            resource_transactions.c.resource_type,
            resource_transactions.c.amount_delta,
            refunds.c.status.label("refund_status"),
        )
        .select_from(
            resource_transactions.join(
                refunds,
                and_(
                    resource_transactions.c.reference_type == "refund",
                    resource_transactions.c.reference_id == refunds.c.refund_id,
                ),
            )
        )
        .where(
            refunds.c.payment_id == payment_id,
            resource_transactions.c.transaction_type == "refund_revoke",
        )
    )

    revoke_rows = connection.execute(revoke_query).mappings().all()

    revoked_resources = defaultdict(int)

    for row in revoke_rows:
        if (
            row["user_id"] != user_id
            or row["refund_status"] != "completed"
            or row["amount_delta"] >= 0
        ):
            raise ValueError("Invalid refund revoke transactions")

        revoked_resources[row["resource_type"]] += -row["amount_delta"]

    # 5. 실제 지급량보다 많이 회수했는지 확인
    for resource_type, revoked_amount in revoked_resources.items():
        granted_amount = granted_resources.get(resource_type, 0)

        if revoked_amount > granted_amount:
            raise ValueError("Revoked resources exceed granted resources")

    # 6. 환불 계산 컨텍스트 반환
    return RefundPaymentContext(
        user_id=payment_row["user_id"],
        payment_id=payment_row["payment_id"],
        product_id=payment_row["product_id"],
        amount_krw=payment_row["amount_krw"],
        paid_at=payment_row["paid_at"],
        payment_status=payment_row["payment_status"],
        product_type=payment_row["product_type"],
        product_code=payment_row["product_code"],
        payer_profile=payment_row["payer_profile"],
        granted_resources=dict(granted_resources),
        reserved_refund_amount_krw=reserved_refund_amount_krw,
        completed_refund_amount_krw=completed_refund_amount_krw,
        revoked_resources=dict(revoked_resources),
    )


def insert_refund_request(
    connection: Connection,
    prepared_request: PreparedRefundRequest,
) -> int:

    insert_value = {
        "payment_id": prepared_request.payment_id,
        "requested_at": prepared_request.requested_at,
        "amount_krw": prepared_request.amount_krw,
        "reason": prepared_request.reason,
        "status": prepared_request.review_status,
    }

    query = insert(refunds).values(**insert_value).returning(refunds.c.refund_id)

    result = connection.execute(query).scalar_one()

    return int(result)


def mark_refund_completed_with_connection(
    connection: Connection,
    refund_id: int,
    completed_at: datetime,
) -> int:
    if refund_id <= 0:
        raise ValueError(f"Invalid refund_id: {refund_id}")

    query = (
        update(refunds)
        .where(
            refunds.c.refund_id == refund_id,
            refunds.c.status == "approved",
            refunds.c.requested_at <= completed_at,
        )
        .values(
            status="completed",
            completed_at=completed_at,
        )
        .returning(refunds.c.refund_id)
    )

    updated_refund_id = connection.execute(query).scalar_one_or_none()

    if updated_refund_id is None:
        raise ValueError(
            f"Refund {refund_id} cannot be completed: "
            "refund not found, not approved, or invalid completion time"
        )

    return int(updated_refund_id)


def insert_refund_revoke_transactions_with_connection(
    connection: Connection,
    user_id: int,
    refund_id: int,
    revoked_resources: Mapping[str, int],
    occurred_at: datetime,
) -> int:
    if user_id <= 0:
        raise ValueError(f"Invalid user_id: {user_id}")

    if refund_id <= 0:
        raise ValueError(f"Invalid refund_id: {refund_id}")

    transaction_count = 0

    for resource_type, amount in revoked_resources.items():
        if amount <= 0:
            raise ValueError(
                f"Invalid refund revoke amount: "
                f"resource={resource_type}, amount={amount}"
            )
    for resource_type, amount in revoked_resources.items():
        query = insert(resource_transactions).values(
            user_id=user_id,
            resource_type=resource_type,
            amount_delta=-amount,
            transaction_type="refund_revoke",
            reference_type="refund",
            reference_id=refund_id,
            occurred_at=occurred_at,
        )

        result = connection.execute(query)
        if resource_transaction_capture_active(connection):
            record_resource_transaction_ids(connection, [result.inserted_primary_key[0]])

        transaction_count += 1

    return transaction_count
