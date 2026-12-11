"""격리 PostgreSQL의 실제 환불 CHECK/Trigger 회귀 검증. 모든 표본은 rollback한다."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.models.refund_models import PreparedRefundRequest
from src.repositories.refund_repository import insert_refund_request


REASONS = ("payment_error", "balance_complaint", "purchase_regret")
PAID_AT = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)


@pytest.fixture
def refund_context():
    assert (engine.url.database or "").startswith(("gameops_test_", "gameops_verify_"))
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            user_id = 8_000_000_000_000_000_000 + uuid4().int % 1_000_000_000_000_000_000
            connection.execute(text("""
                INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id, created_at)
                VALUES (:uid, :at, 'ios', 1, :at)
            """), dict(uid=user_id, at=PAID_AT))
            product_id, price = connection.execute(text("""
                SELECT product_id, price_krw FROM ops.products WHERE product_code = 'DIAMOND_SMALL'
            """)).one()
            payment_id = connection.execute(text("""
                INSERT INTO ops.payments
                    (user_id, product_id, paid_at, amount_krw, status, provider_reference)
                VALUES (:uid, :product, :at, :price, 'succeeded', :reference)
                RETURNING payment_id
            """), dict(uid=user_id, product=product_id, at=PAID_AT, price=price,
                       reference="refund-test-" + uuid4().hex)).scalar_one()
            yield SimpleNamespace(connection=connection, payment_id=payment_id, price=price,
                                  user_id=user_id, transaction=transaction)
        finally:
            transaction.rollback()


def insert_refund(context, reason="purchase_regret", amount=None, status="requested",
                  requested_at=PAID_AT, completed_at=None):
    return context.connection.execute(text("""
        INSERT INTO ops.refunds (payment_id, requested_at, completed_at, amount_krw, reason, status)
        VALUES (:pid, :requested, :completed, :amount, :reason, :status)
        RETURNING refund_id
    """), dict(pid=context.payment_id, requested=requested_at, completed=completed_at,
               amount=context.price if amount is None else amount, reason=reason,
               status=status)).scalar_one()


@pytest.mark.parametrize("reason", REASONS)
def test_supported_reason_insert(refund_context, reason):
    refund_id = insert_refund(refund_context, reason=reason)
    row = refund_context.connection.execute(text("""
        SELECT reason, amount_krw FROM ops.refunds WHERE refund_id=:rid
    """), dict(rid=refund_id)).one()
    assert tuple(row) == (reason, refund_context.price)


@pytest.mark.parametrize("reason", REASONS)
@pytest.mark.parametrize("status,candidate", [
    ("requested", None), ("approved", None),
    ("approved", PAID_AT + timedelta(days=1)), ("rejected", None),
])
def test_repository_insert_request_uses_real_refund_constraints(refund_context, reason, status, candidate):
    context = refund_context
    request = PreparedRefundRequest(
        user_id=context.user_id, payment_id=context.payment_id,
        refund_source="additional" if reason == "purchase_regret" else reason,
        reason=reason, amount_krw=context.price, requested_at=PAID_AT,
        review_status=status, completion_candidate_at=candidate,
    )
    refund_id = insert_refund_request(context.connection, request)
    assert isinstance(refund_id, int) and refund_id > 0
    assert context.transaction.is_active
    assert context.connection.get_transaction() is context.transaction
    row = context.connection.execute(text("""
        SELECT payment_id, requested_at, completed_at, amount_krw, reason, status
        FROM ops.refunds WHERE refund_id=:rid
    """), dict(rid=refund_id)).one()
    assert tuple(row) == (context.payment_id, PAID_AT, None, context.price, reason, status)


@pytest.mark.parametrize("reason", ["unsupported", "refund_policy", "PURCHASE_REGRET", ""])
def test_unsupported_reason_is_rejected(refund_context, reason):
    with pytest.raises(DBAPIError, match="ck_refunds_reason"):
        with refund_context.connection.begin_nested():
            insert_refund(refund_context, reason=reason)


def test_reason_update_uses_same_check(refund_context):
    connection = refund_context.connection
    refund_id = insert_refund(refund_context, reason="payment_error")
    for reason in REASONS:
        connection.execute(text("UPDATE ops.refunds SET reason=:reason WHERE refund_id=:rid"),
                           dict(reason=reason, rid=refund_id))
    with pytest.raises(DBAPIError, match="ck_refunds_reason"):
        with connection.begin_nested():
            connection.execute(text("UPDATE ops.refunds SET reason='unsupported' WHERE refund_id=:rid"),
                               dict(rid=refund_id))
    assert connection.execute(text("SELECT reason FROM ops.refunds WHERE refund_id=:rid"),
                              dict(rid=refund_id)).scalar_one() == "purchase_regret"


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_refund_requires_succeeded_payment(refund_context, status):
    refund_context.connection.execute(text("UPDATE ops.payments SET status=:status WHERE payment_id=:pid"),
                                      dict(status=status, pid=refund_context.payment_id))
    with pytest.raises(DBAPIError, match="Refund can only reference a succeeded payment"):
        with refund_context.connection.begin_nested():
            insert_refund(refund_context)


@pytest.mark.parametrize("previous_status", ["requested", "approved", "completed"])
@pytest.mark.parametrize("next_status", ["requested", "approved", "completed"])
def test_cumulative_refunds_allow_exact_limit_and_reject_excess(
    refund_context, previous_status, next_status,
):
    context = refund_context
    first_amount = context.price // 2
    first_id = insert_refund(context, reason="payment_error", amount=first_amount,
                             status=previous_status,
                             completed_at=PAID_AT if previous_status == "completed" else None)
    insert_refund(context, amount=context.price - first_amount, status=next_status,
                  completed_at=PAID_AT if next_status == "completed" else None)
    connection = context.connection
    # UPDATE of an existing row must not double-count its own amount.
    connection.execute(text("UPDATE ops.refunds SET amount_krw=amount_krw WHERE refund_id=:rid"),
                       dict(rid=first_id))
    with pytest.raises(DBAPIError, match="Total refund amount exceeds original payment"):
        with connection.begin_nested():
            insert_refund(context, reason="balance_complaint", amount=1)
    with pytest.raises(DBAPIError, match="Total refund amount exceeds original payment"):
        with connection.begin_nested():
            connection.execute(text("UPDATE ops.refunds SET amount_krw=amount_krw+1 WHERE refund_id=:rid"),
                               dict(rid=first_id))
    assert connection.execute(text("SELECT SUM(amount_krw) FROM ops.refunds WHERE payment_id=:pid"),
                              dict(pid=context.payment_id)).scalar_one() == context.price


def test_rejected_refunds_do_not_consume_limit_but_approval_does(refund_context):
    rejected_id = insert_refund(refund_context, status="rejected")
    insert_refund(refund_context)
    with pytest.raises(DBAPIError, match="Total refund amount exceeds original payment"):
        with refund_context.connection.begin_nested():
            refund_context.connection.execute(text("UPDATE ops.refunds SET status='approved' WHERE refund_id=:rid"),
                                              dict(rid=rejected_id))


@pytest.mark.parametrize("reason", REASONS)
def test_request_cannot_precede_payment(refund_context, reason):
    with pytest.raises(DBAPIError, match="Refund request cannot precede the original payment"):
        with refund_context.connection.begin_nested():
            insert_refund(refund_context, reason=reason, requested_at=PAID_AT - timedelta(microseconds=1))


@pytest.mark.parametrize("offset,allowed", [(-1, False), (0, True), (1, True)])
def test_completion_date_boundary(refund_context, offset, allowed):
    requested_at = PAID_AT + timedelta(days=1)
    completed_at = requested_at + timedelta(microseconds=offset)
    if allowed:
        insert_refund(refund_context, status="completed", requested_at=requested_at,
                      completed_at=completed_at)
    else:
        with pytest.raises(DBAPIError, match="ck_refunds_dates"):
            with refund_context.connection.begin_nested():
                insert_refund(refund_context, status="completed", requested_at=requested_at,
                              completed_at=completed_at)


@pytest.mark.parametrize("status", ["requested", "approved", "rejected", "completed"])
def test_completion_presence_matches_status(refund_context, status):
    with pytest.raises(DBAPIError, match="ck_refunds_completion"):
        with refund_context.connection.begin_nested():
            insert_refund(refund_context, status=status,
                          completed_at=None if status == "completed" else PAID_AT)


@pytest.mark.parametrize("column,value,message", [
    ("requested_at", PAID_AT - timedelta(microseconds=1), "Refund request cannot precede"),
    ("completed_at", PAID_AT - timedelta(microseconds=1), "ck_refunds_dates"),
])
def test_date_checks_also_apply_on_update(refund_context, column, value, message):
    refund_id = insert_refund(refund_context, status="completed", completed_at=PAID_AT)
    with pytest.raises(DBAPIError, match=message):
        with refund_context.connection.begin_nested():
            refund_context.connection.execute(
                text(f"UPDATE ops.refunds SET {column}=:value WHERE refund_id=:rid"),
                dict(value=value, rid=refund_id),
            )
