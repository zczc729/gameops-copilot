from sqlalchemy import select
from sqlalchemy.engine import Connection

from datetime import datetime
from src.db_tables import payments, refunds
from src.models.refund_models import PreparedRefundRequest

from src.generators.refund_generator import (
    is_eligible_refund_payment,
    calculate_remaining_refundable_amount,
    determine_refund_reason,
    calculate_refund_revoke_resources,
)

from src.repositories.refund_repository import (
    fetch_refund_payment_context,
    insert_refund_request,
    mark_refund_completed_with_connection,
    insert_refund_revoke_transactions_with_connection,
)


def save_prepared_refund_request_with_connection(
    connection: Connection,
    prepared_request: PreparedRefundRequest,
) -> int:
    # 1. 환불 대상 결제 행을 잠가 동시 환불 요청을 직렬화한다.
    # 반환값: 결제 ID (int 또는 None)
    query = (
        select(payments.c.payment_id)
        .where(payments.c.payment_id == prepared_request.payment_id)
        .with_for_update()
    )

    payment_id = connection.execute(query).scalar_one_or_none()

    if payment_id is None:
        raise ValueError(f"Payment not found: {prepared_request.payment_id}")

    # 2. DB의 최신 결제, 지급 원장, 기존 환불 정보를 조회한다.
    # 반환값: RefundPaymentContext
    # 결제 소유권도 이 함수에서 검증한다.
    context = fetch_refund_payment_context(
        connection=connection,
        user_id=prepared_request.user_id,
        payment_id=payment_id,
    )

    # 3. 최신 결제 정보를 기준으로 환불 적격성을 다시 검사한다.
    # 반환값: 환불 적격 여부 (bool)
    is_eligible_refund = is_eligible_refund_payment(
        payment_status=context.payment_status,
        product_type=context.product_type,
        product_code=context.product_code,
        payer_profile=context.payer_profile,
        refund_source=prepared_request.refund_source,
    )

    if not is_eligible_refund:
        raise ValueError(
            f"Payment {payment_id} is not eligible for "
            f"refund source: {prepared_request.refund_source}"
        )

    # 4. 원래 결제 금액에서 기존 예약 환불액을 차감한다.
    # 반환값: 현재 환불 가능한 잔여 금액 (int)
    remaining_refundable_amount = calculate_remaining_refundable_amount(
        payment_amount_krw=context.amount_krw,
        reserved_refund_amount_krw=context.reserved_refund_amount_krw,
    )

    # 환불 요청액은 양수이며, 잔여 환불 가능 금액 이하여야 한다.
    if (
        prepared_request.amount_krw <= 0
        or prepared_request.amount_krw > remaining_refundable_amount
    ):
        raise ValueError(
            f"Invalid refund amount for payment {payment_id}: "
            f"requested={prepared_request.amount_krw}, "
            f"available={remaining_refundable_amount}"
        )

    # 5. 환불 요청 시각이 실제 결제 시각보다 빠르면 거부한다.
    if prepared_request.requested_at < context.paid_at:
        raise ValueError("Refund request cannot precede payment")

    # 6. 환불 경로에 맞는 공식 환불 사유를 확인한다.
    # 반환값: DB 저장용 환불 사유 (str)
    expected_reason = determine_refund_reason(
        refund_source=prepared_request.refund_source,
    )

    if prepared_request.reason != expected_reason:
        raise ValueError(
            f"Refund reason does not match refund source: "
            f"expected={expected_reason}, "
            f"received={prepared_request.reason}"
        )

    # 7. 환불 요청 생성 단계에서 허용하는 심사 상태인지 검증한다.
    if prepared_request.review_status not in {"requested", "approved", "rejected"}:
        raise ValueError(
            f"Invalid refund review status: " f"{prepared_request.review_status}"
        )

    # 8. 검증을 통과한 환불 요청을 ops.refunds에 저장한다.
    # 반환값: 새로 생성된 refund_id (int)
    refund_id = insert_refund_request(
        connection=connection,
        prepared_request=prepared_request,
    )

    return refund_id


def complete_refund_with_connection(
    connection: Connection,
    refund_id: int,
    completed_at: datetime,
) -> int:
    # 1. 입력값 검증
    if refund_id <= 0:
        raise ValueError(f"Invalid refund_id: {refund_id}")

    if completed_at.tzinfo is None or completed_at.utcoffset() is None:
        raise ValueError("completed_at must be timezone-aware")

    # SAVEPOINT: 실패 시 이번 함수의 DB 변경사항을 되돌린다.
    # 상위 트랜잭션의 commit/rollback은 호출자가 관리한다.
    with connection.begin_nested():

        # 2. 환불에 연결된 결제 ID 조회
        query = select(refunds.c.payment_id).where(refunds.c.refund_id == refund_id)

        payment_id = connection.execute(query).scalar_one_or_none()

        if payment_id is None:
            raise ValueError(f"Refund not found: {refund_id}")

        # 3. 결제 행 잠금
        query = (
            select(payments.c.user_id)
            .where(payments.c.payment_id == payment_id)
            .with_for_update()
        )

        user_id = connection.execute(query).scalar_one_or_none()

        if user_id is None:
            raise ValueError(f"Payment not found: {payment_id}")

        # 4. 잠금 획득 이후 최신 환불 정보 조회
        query = select(
            refunds.c.payment_id,
            refunds.c.amount_krw,
            refunds.c.requested_at,
            refunds.c.status,
        ).where(refunds.c.refund_id == refund_id)

        refund_row = connection.execute(query).mappings().one_or_none()

        if refund_row is None:
            raise ValueError(f"Refund not found: {refund_id}")

        if refund_row["payment_id"] != payment_id:
            raise ValueError(
                f"Refund payment changed: "
                f"refund_id={refund_id}, "
                f"expected_payment_id={payment_id}, "
                f"actual_payment_id={refund_row['payment_id']}"
            )

        if refund_row["status"] != "approved":
            raise ValueError(
                f"Refund is not approved: "
                f"refund_id={refund_id}, "
                f"status={refund_row['status']}"
            )

        if completed_at < refund_row["requested_at"]:
            raise ValueError(
                f"Refund completion cannot precede request: " f"refund_id={refund_id}"
            )

        refund_amount_krw = int(refund_row["amount_krw"])

        # 5. 환불 완료 전 결제 및 회수 Context 조회
        context = fetch_refund_payment_context(
            connection=connection,
            user_id=int(user_id),
            payment_id=int(payment_id),
        )

        # 6. 이번 환불에 따른 재화 회수량 계산
        revoked_resources = calculate_refund_revoke_resources(
            context=context,
            refund_amount_krw=refund_amount_krw,
        )

        # 7. 환불 완료 상태 UPDATE
        completed_refund_id = mark_refund_completed_with_connection(
            connection=connection,
            refund_id=refund_id,
            completed_at=completed_at,
        )

        # 8. 재화 회수 원장 INSERT
        insert_refund_revoke_transactions_with_connection(
            connection=connection,
            user_id=int(user_id),
            refund_id=refund_id,
            revoked_resources=revoked_resources,
            occurred_at=completed_at,
        )

    return int(completed_refund_id)
