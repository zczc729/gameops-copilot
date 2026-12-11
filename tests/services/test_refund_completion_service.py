
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

from src.models.refund_models import RefundPaymentContext
from src.services import refund_service


KST = timezone(timedelta(hours=9))

PAID_AT = datetime(2026, 9, 25, 10, 0, tzinfo=KST)
REQUESTED_AT = datetime(2026, 9, 26, 13, 0, tzinfo=KST)
COMPLETED_AT = datetime(2026, 9, 27, 15, 0, tzinfo=KST)


def scalar_result(value):
    result = Mock()
    result.scalar_one_or_none.return_value = value
    return result


def mapping_result(value):
    result = Mock()
    result.mappings.return_value.one_or_none.return_value = value
    return result


def refund_data(
    status="approved",
    amount_krw=600,
    requested_at=REQUESTED_AT,
    payment_id=15,
):
    return {
        "payment_id": payment_id,
        "amount_krw": amount_krw,
        "requested_at": requested_at,
        "status": status,
    }


def configure_queries(
    connection,
    payment_id=15,
    user_id=6,
    refund_row=None,
):
    if refund_row is None:
        refund_row = refund_data()

    connection.execute.side_effect = [
        scalar_result(payment_id),
        scalar_result(user_id),
        mapping_result(refund_row),
    ]


@pytest.fixture
def connection():
    connection = MagicMock(spec=Connection)
    configure_queries(connection)
    return connection


@pytest.fixture
def refund_context():
    return RefundPaymentContext(
        user_id=6,
        payment_id=15,
        product_id=3,
        amount_krw=1200,
        paid_at=PAID_AT,
        payment_status="succeeded",
        product_type="diamond",
        product_code="DIAMOND_SMALL",
        payer_profile="low",
        granted_resources={"diamond": 120},
        reserved_refund_amount_krw=900,
        completed_refund_amount_krw=300,
        revoked_resources={"diamond": 30},
    )


@pytest.fixture
def dependencies(monkeypatch, refund_context):
    mocks = {
        "fetch_refund_payment_context": Mock(
            return_value=refund_context
        ),
        "mark_refund_completed_with_connection": Mock(
            return_value=42
        ),
        "insert_refund_revoke_transactions_with_connection": Mock(
            return_value=1
        ),
    }

    for name, mocked_function in mocks.items():
        monkeypatch.setattr(
            refund_service,
            name,
            mocked_function,
        )

    return mocks


def test_complete_refund_success(
    connection,
    dependencies,
):
    result = refund_service.complete_refund_with_connection(
        connection=connection,
        refund_id=42,
        completed_at=COMPLETED_AT,
    )

    assert result == 42

    # 조회 3회: 환불→결제 ID, 결제 잠금, 최신 환불 정보
    assert connection.execute.call_count == 3

    # 실제 SELECT FOR UPDATE가 생성되는지 확인
    lock_statement = connection.execute.call_args_list[1].args[0]

    sql = str(
        lock_statement.compile(
            dialect=postgresql.dialect()
        )
    )

    assert "ops.payments" in sql
    assert "FOR UPDATE" in sql

    # 환불 완료 전 Context 조회
    dependencies[
        "fetch_refund_payment_context"
    ].assert_called_once_with(
        connection=connection,
        user_id=6,
        payment_id=15,
    )

    # 상태 UPDATE
    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_called_once_with(
        connection=connection,
        refund_id=42,
        completed_at=COMPLETED_AT,
    )

    # 120개 지급, 기존 30개 회수
    # 누적 환불 900원 → 목표 90개 → 이번 60개
    dependencies[
        "insert_refund_revoke_transactions_with_connection"
    ].assert_called_once_with(
        connection=connection,
        user_id=6,
        refund_id=42,
        revoked_resources={"diamond": 60},
        occurred_at=COMPLETED_AT,
    )

    connection.begin_nested.assert_called_once()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("refund_id", [0, -1])
def test_complete_refund_invalid_id(
    connection,
    dependencies,
    refund_id,
):
    with pytest.raises(ValueError, match="Invalid refund_id"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=refund_id,
            completed_at=COMPLETED_AT,
        )

    connection.execute.assert_not_called()
    connection.begin_nested.assert_not_called()


def test_complete_refund_naive_datetime(
    connection,
    dependencies,
):
    naive_datetime = datetime(2026, 9, 27, 15, 0)

    with pytest.raises(
        ValueError,
        match="completed_at must be timezone-aware",
    ):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=naive_datetime,
        )

    connection.execute.assert_not_called()


def test_complete_refund_not_found(
    connection,
    dependencies,
):
    connection.execute.side_effect = [
        scalar_result(None),
    ]

    with pytest.raises(ValueError, match="Refund not found"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    dependencies[
        "fetch_refund_payment_context"
    ].assert_not_called()

    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_not_called()


def test_complete_refund_payment_not_found(
    connection,
    dependencies,
):
    connection.execute.side_effect = [
        scalar_result(15),
        scalar_result(None),
    ]

    with pytest.raises(ValueError, match="Payment not found"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_not_called()


def test_complete_refund_disappears_after_lock(
    connection,
    dependencies,
):
    connection.execute.side_effect = [
        scalar_result(15),
        scalar_result(6),
        mapping_result(None),
    ]

    with pytest.raises(ValueError, match="Refund not found"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    dependencies[
        "fetch_refund_payment_context"
    ].assert_not_called()


def test_complete_refund_payment_changed(
    connection,
    dependencies,
):
    configure_queries(
        connection,
        refund_row=refund_data(payment_id=99),
    )

    with pytest.raises(ValueError, match="Refund payment changed"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    dependencies[
        "fetch_refund_payment_context"
    ].assert_not_called()


@pytest.mark.parametrize(
    "status",
    ["requested", "rejected", "completed"],
)
def test_complete_refund_invalid_status(
    connection,
    dependencies,
    status,
):
    configure_queries(
        connection,
        refund_row=refund_data(status=status),
    )

    with pytest.raises(ValueError, match="Refund is not approved"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    dependencies[
        "fetch_refund_payment_context"
    ].assert_not_called()

    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_not_called()

    dependencies[
        "insert_refund_revoke_transactions_with_connection"
    ].assert_not_called()


def test_complete_refund_invalid_completion_time(
    connection,
    dependencies,
):
    configure_queries(
        connection,
        refund_row=refund_data(
            requested_at=COMPLETED_AT + timedelta(seconds=1)
        ),
    )

    with pytest.raises(
        ValueError,
        match="Refund completion cannot precede request",
    ):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_not_called()


def test_complete_refund_allows_same_timestamp(
    connection,
    dependencies,
):
    configure_queries(
        connection,
        refund_row=refund_data(
            requested_at=COMPLETED_AT
        ),
    )

    result = refund_service.complete_refund_with_connection(
        connection=connection,
        refund_id=42,
        completed_at=COMPLETED_AT,
    )

    assert result == 42

    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_called_once()


def test_complete_refund_zero_revoke(
    connection,
    dependencies,
    refund_context,
):
    # 작은 부분 환불로 목표 회수량이 0인 상황
    context = replace(
        refund_context,
        granted_resources={"diamond": 1},
        completed_refund_amount_krw=0,
        revoked_resources={},
    )

    dependencies[
        "fetch_refund_payment_context"
    ].return_value = context

    result = refund_service.complete_refund_with_connection(
        connection=connection,
        refund_id=42,
        completed_at=COMPLETED_AT,
    )

    assert result == 42

    # 회수량이 없으면 Repository는 빈 Mapping을 받는다.
    dependencies[
        "insert_refund_revoke_transactions_with_connection"
    ].assert_called_once_with(
        connection=connection,
        user_id=6,
        refund_id=42,
        revoked_resources={},
        occurred_at=COMPLETED_AT,
    )


def test_complete_refund_invalid_cumulative_amount(
    connection,
    dependencies,
    refund_context,
):
    context = replace(
        refund_context,
        completed_refund_amount_krw=900,
    )

    dependencies[
        "fetch_refund_payment_context"
    ].return_value = context

    with pytest.raises(
        ValueError,
        match="Cumulative refund amount exceeds payment amount",
    ):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    # 회수량 계산 실패 시 UPDATE와 INSERT 모두 수행하지 않음
    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_not_called()

    dependencies[
        "insert_refund_revoke_transactions_with_connection"
    ].assert_not_called()


def test_complete_refund_update_error(
    connection,
    dependencies,
):
    dependencies[
        "mark_refund_completed_with_connection"
    ].side_effect = RuntimeError("Refund update failed")

    with pytest.raises(RuntimeError, match="Refund update failed"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    dependencies[
        "insert_refund_revoke_transactions_with_connection"
    ].assert_not_called()

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_complete_refund_revoke_error(
    connection,
    dependencies,
):
    dependencies[
        "insert_refund_revoke_transactions_with_connection"
    ].side_effect = RuntimeError("Resource revoke failed")

    with pytest.raises(RuntimeError, match="Resource revoke failed"):
        refund_service.complete_refund_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    # 완료 UPDATE는 호출됐지만 재화 회수에서 오류가 발생
    dependencies[
        "mark_refund_completed_with_connection"
    ].assert_called_once()

    # SAVEPOINT의 컨텍스트 매니저에 예외가 전달됨
    nested_transaction = connection.begin_nested.return_value
    exit_args = nested_transaction.__exit__.call_args.args

    assert exit_args[0] is RuntimeError

    # 실제 DB의 SAVEPOINT 롤백 여부는 통합 테스트에서 검증
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
