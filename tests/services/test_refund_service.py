
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

from src.models.refund_models import (
    PreparedRefundRequest,
    RefundPaymentContext,
)
from src.services import (
    refund_service,
)


KST = timezone(timedelta(hours=9))

PAID_AT = datetime(2026, 9, 25, 10, 0, tzinfo=KST)
REQUESTED_AT = datetime(2026, 9, 26, 13, 0, tzinfo=KST)
COMPLETED_AT = datetime(2026, 9, 27, 15, 0, tzinfo=KST)


@pytest.fixture
def context():
    return RefundPaymentContext(
        user_id=6,
        payment_id=1,
        product_id=3,
        amount_krw=1200,
        paid_at=PAID_AT,
        payment_status="succeeded",
        product_type="diamond",
        product_code="DIAMOND_SMALL",
        payer_profile="low",
        granted_resources={"diamond": 120},
        reserved_refund_amount_krw=200,
        completed_refund_amount_krw=0,
        revoked_resources={},
    )


@pytest.fixture
def prepared_request():
    return PreparedRefundRequest(
        user_id=6,
        payment_id=1,
        refund_source="payment_error",
        reason="payment_error",
        amount_krw=600,
        requested_at=REQUESTED_AT,
        review_status="approved",
        completion_candidate_at=COMPLETED_AT,
    )


@pytest.fixture
def connection():
    connection = Mock()
    connection.execute.return_value.scalar_one_or_none.return_value = 1
    return connection


@pytest.fixture
def dependencies(monkeypatch, context):
    # Repository와 Generator 함수의 결과를 고정한다.
    mocks = {
        "fetch_refund_payment_context": Mock(return_value=context),
        "is_eligible_refund_payment": Mock(return_value=True),
        "calculate_remaining_refundable_amount": Mock(
            return_value=1000
        ),
        "determine_refund_reason": Mock(
            return_value="payment_error"
        ),
        "insert_refund_request": Mock(return_value=42),
    }

    for function_name, mock in mocks.items():
        monkeypatch.setattr(refund_service, function_name, mock)

    return mocks


@pytest.mark.parametrize(
    ("review_status", "completion_candidate_at"),
    [
        ("requested", None),
        ("approved", None),
        ("approved", COMPLETED_AT),
        ("rejected", None),
    ],
)
def test_save_refund_request_success(
    connection,
    dependencies,
    prepared_request,
    review_status,
    completion_candidate_at,
):
    # 심사 상태와 완료 후보 시각을 변경한다.
    request = replace(
        prepared_request,
        review_status=review_status,
        completion_candidate_at=completion_candidate_at,
    )

    refund_id = refund_service.save_prepared_refund_request_with_connection(
        connection=connection,
        prepared_request=request,
    )

    # 생성된 환불 ID 반환 확인
    assert refund_id == 42

    # SELECT는 한 번 실행하며, 결제 행에 잠금을 설정한다.
    connection.execute.assert_called_once()

    statement = connection.execute.call_args.args[0]
    compiled = statement.compile(
        dialect=postgresql.dialect()
    )

    sql = str(compiled)

    assert "ops.payments" in sql
    assert "FOR UPDATE" in sql
    assert list(compiled.params.values()) == [1]

    # 최신 환불 Context 조회
    dependencies[
        "fetch_refund_payment_context"
    ].assert_called_once_with(
        connection=connection,
        user_id=6,
        payment_id=1,
    )

    # 실제 Context의 결제 상태와 상품 정보를 사용한다.
    dependencies[
        "is_eligible_refund_payment"
    ].assert_called_once_with(
        payment_status="succeeded",
        product_type="diamond",
        product_code="DIAMOND_SMALL",
        payer_profile="low",
        refund_source="payment_error",
    )

    # 요청 금액이 아니라 원래 결제액을 기준으로 계산한다.
    dependencies[
        "calculate_remaining_refundable_amount"
    ].assert_called_once_with(
        payment_amount_krw=1200,
        reserved_refund_amount_krw=200,
    )

    # 환불 경로를 공식 환불 사유로 변환한다.
    dependencies[
        "determine_refund_reason"
    ].assert_called_once_with(
        refund_source="payment_error",
    )

    # 검증된 원본 요청 객체를 Repository에 전달한다.
    dependencies[
        "insert_refund_request"
    ].assert_called_once_with(
        connection=connection,
        prepared_request=request,
    )

    # 트랜잭션은 상위 Service가 관리한다.
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_save_refund_request_payment_not_found(
    connection,
    dependencies,
    prepared_request,
):
    connection.execute.return_value.scalar_one_or_none.return_value = None

    with pytest.raises(ValueError, match="Payment not found"):
        refund_service.save_prepared_refund_request_with_connection(
            connection=connection,
            prepared_request=prepared_request,
        )

    # 결제가 없다면 Context 조회와 INSERT를 수행하지 않는다.
    dependencies["fetch_refund_payment_context"].assert_not_called()
    dependencies["insert_refund_request"].assert_not_called()


def test_save_refund_request_wrong_payment_owner(
    connection,
    dependencies,
    prepared_request,
):
    # Context Repository가 다른 사용자 결제를 거부한다.
    dependencies["fetch_refund_payment_context"].side_effect = ValueError(
        "Payment does not belong to the user"
    )

    with pytest.raises(
        ValueError,
        match="Payment does not belong to the user",
    ):
        refund_service.save_prepared_refund_request_with_connection(
            connection=connection,
            prepared_request=prepared_request,
        )

    dependencies["insert_refund_request"].assert_not_called()


def test_save_refund_request_ineligible_payment(
    connection,
    dependencies,
    prepared_request,
):
    dependencies["is_eligible_refund_payment"].return_value = False

    with pytest.raises(ValueError, match="not eligible"):
        refund_service.save_prepared_refund_request_with_connection(
            connection=connection,
            prepared_request=prepared_request,
        )

    # 적격성 검증 실패 시 금액 계산과 INSERT를 중단한다.
    dependencies[
        "calculate_remaining_refundable_amount"
    ].assert_not_called()

    dependencies["insert_refund_request"].assert_not_called()


@pytest.mark.parametrize(
    "amount_krw",
    [
        0,
        -100,
        1001,
    ],
)
def test_save_refund_request_invalid_amount(
    connection,
    dependencies,
    prepared_request,
    amount_krw,
):
    # 현재 환불 가능 잔액은 1000원으로 설정되어 있다.
    request = replace(
        prepared_request,
        amount_krw=amount_krw,
    )

    with pytest.raises(ValueError, match="Invalid refund amount"):
        refund_service.save_prepared_refund_request_with_connection(
            connection=connection,
            prepared_request=request,
        )

    dependencies["insert_refund_request"].assert_not_called()


@pytest.mark.parametrize(
    ("overrides", "error_message"),
    [
        (
            {"requested_at": PAID_AT - timedelta(seconds=1)},
            "Refund request cannot precede payment",
        ),
        (
            {"reason": "balance_complaint"},
            "Refund reason does not match refund source",
        ),
        (
            {"review_status": "completed"},
            "Invalid refund review status",
        ),
        (
            {"review_status": "unknown"},
            "Invalid refund review status",
        ),
    ],
)
def test_save_refund_request_invalid_metadata(
    connection,
    dependencies,
    prepared_request,
    overrides,
    error_message,
):
    request = replace(prepared_request, **overrides)

    with pytest.raises(ValueError, match=error_message):
        refund_service.save_prepared_refund_request_with_connection(
            connection=connection,
            prepared_request=request,
        )

    # 잘못된 요청은 절대 INSERT하지 않는다.
    dependencies["insert_refund_request"].assert_not_called()


def test_save_refund_request_accepts_payment_timestamp(
    connection,
    dependencies,
    prepared_request,
):
    # 결제 시각과 환불 요청 시각이 같으면 허용한다.
    request = replace(
        prepared_request,
        requested_at=PAID_AT,
    )

    result = refund_service.save_prepared_refund_request_with_connection(
        connection=connection,
        prepared_request=request,
    )

    assert result == 42

    dependencies["insert_refund_request"].assert_called_once_with(
        connection=connection,
        prepared_request=request,
    )


def test_save_refund_request_propagates_insert_error(
    connection,
    dependencies,
    prepared_request,
):
    dependencies["insert_refund_request"].side_effect = RuntimeError(
        "Database insert failed"
    )

    with pytest.raises(RuntimeError, match="Database insert failed"):
        refund_service.save_prepared_refund_request_with_connection(
            connection=connection,
            prepared_request=prepared_request,
        )

    # 오류를 숨기거나 직접 트랜잭션을 종료하지 않는다.
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
