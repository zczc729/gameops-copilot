"""Refund Service against real PostgreSQL, including two-connection row locking.

Uses root pytest bootstrap's disposable DB. No Production dependencies are
mocked, no constraints are disabled, and cleanup deletes only fixture owners.
"""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from src.database import engine
from src.models.refund_models import PreparedRefundRequest
from src.repositories.refund_repository import (
    fetch_refund_payment_context,
    insert_refund_request,
)
from src.services.refund_service import save_prepared_refund_request_with_connection

KST = timezone(timedelta(hours=9))
PAID_AT = datetime(2026, 10, 1, 10, 0, 0, 123456, tzinfo=KST)
REQUESTED_AT = PAID_AT + timedelta(hours=1)
CANDIDATE_AT = REQUESTED_AT + timedelta(days=1)


@pytest.fixture
def refund_case():
    assert (engine.url.database or "").startswith(("gameops_test_", "gameops_verify_"))
    base = 8_000_000_000_000_000_000 + uuid4().int % 900_000_000_000_000_000
    ids = [base, base + 1]
    created = False

    def make_payment(product_code="DIAMOND_SMALL", status="succeeded"):
        with engine.begin() as connection:
            product = dict(connection.execute(text("""
                SELECT * FROM ops.products WHERE product_code=:code
            """), dict(code=product_code)).mappings().one())
            payment_id = connection.execute(text("""
                INSERT INTO ops.payments
                    (user_id,product_id,paid_at,amount_krw,status,provider_reference)
                VALUES (:uid,:product,:paid,:amount,:status,:reference) RETURNING payment_id
            """), dict(uid=ids[0], product=product["product_id"], paid=PAID_AT,
                       amount=product["price_krw"], status=status,
                       reference="refund-service-" + uuid4().hex)).scalar_one()
            if status == "succeeded":
                for column, resource in (("grant_diamonds", "diamond"), ("grant_gold", "gold"),
                                         ("grant_material", "growth_material"), ("grant_tickets", "gacha_ticket")):
                    if product[column]:
                        connection.execute(text("""
                            INSERT INTO ops.resource_transactions
                                (user_id,resource_type,amount_delta,transaction_type,
                                 reference_type,reference_id,occurred_at)
                            VALUES (:uid,:resource,:amount,'payment_grant','payment',:pid,:paid)
                        """), dict(uid=ids[0], resource=resource, amount=product[column],
                                   pid=payment_id, paid=PAID_AT))
        return payment_id, product

    try:
        with engine.begin() as connection:
            for uid in ids:
                connection.execute(text("""
                    INSERT INTO ops.users (user_id,signup_at,platform,current_stage_id,created_at)
                    VALUES (:uid,:signup,'ios',1,:signup)
                """), dict(uid=uid, signup=PAID_AT - timedelta(days=30)))
                connection.execute(text("""
                    INSERT INTO simulation.user_profiles
                        (user_id,player_type,payer_profile,login_probability,
                         failure_sensitivity,crash_sensitivity,random_seed)
                    VALUES (:uid,'normal','middle',0.5,0.5,0.5,42)
                """), dict(uid=uid))
        created = True
        payment_id, product = make_payment()
        yield SimpleNamespace(
            ids=ids, user_id=ids[0], other_user_id=ids[1], payment_id=payment_id,
            product=product, make_payment=make_payment,
            prepared=PreparedRefundRequest(
                user_id=ids[0], payment_id=payment_id, refund_source="payment_error",
                reason="payment_error", amount_krw=product["price_krw"] // 2,
                requested_at=REQUESTED_AT, review_status="approved",
                completion_candidate_at=CANDIDATE_AT,
            ),
        )
    finally:
        if created:
            with engine.begin() as connection:
                connection.execute(text("""
                    DELETE FROM ops.refunds WHERE payment_id IN
                    (SELECT payment_id FROM ops.payments WHERE user_id=ANY(:ids))
                """), dict(ids=ids))
                for table in ("ops.resource_transactions", "ops.payments", "ops.user_resources",
                              "simulation.user_profiles", "ops.users"):
                    connection.execute(text("DELETE FROM " + table + " WHERE user_id=ANY(:ids)"), dict(ids=ids))


def refund_rows(connection, payment_id):
    return [dict(row) for row in connection.execute(text("""
        SELECT * FROM ops.refunds WHERE payment_id=:pid ORDER BY refund_id
    """), dict(pid=payment_id)).mappings()]


def context(connection, case):
    return fetch_refund_payment_context(connection, case.user_id, case.payment_id)


def owner_snapshot(connection, case):
    snapshot = {}
    for table in ("ops.users", "simulation.user_profiles", "ops.payments", "ops.user_resources",
                  "ops.resource_transactions"):
        snapshot[table] = connection.execute(text(
            "SELECT to_jsonb(t)::text FROM " + table + " t WHERE user_id=ANY(:ids) ORDER BY 1"
        ), dict(ids=case.ids)).scalars().all()
    snapshot["refunds"] = connection.execute(text("""
        SELECT to_jsonb(r)::text FROM ops.refunds r JOIN ops.payments p USING(payment_id)
        WHERE p.user_id=ANY(:ids) ORDER BY 1
    """), dict(ids=case.ids)).scalars().all()
    return snapshot


@contextmanager
def observe_transaction_control(connection):
    commands = []

    def committed(conn):
        commands.append("commit")

    def rolled_back(conn):
        commands.append("rollback")

    event.listen(connection, "commit", committed)
    event.listen(connection, "rollback", rolled_back)
    try:
        yield commands
    finally:
        event.remove(connection, "commit", committed)
        event.remove(connection, "rollback", rolled_back)


@pytest.mark.parametrize("source,reason,product_code", [
    ("payment_error", "payment_error", "DIAMOND_SMALL"),
    ("balance_complaint", "balance_complaint", "ADENA_GACHA_PACK"),
    ("additional", "purchase_regret", "DIAMOND_SMALL"),
])
@pytest.mark.parametrize("status,candidate", [
    ("requested", None), ("approved", None), ("approved", CANDIDATE_AT), ("rejected", None),
])
def test_save_persists_real_fields_and_leaves_transaction_to_caller(
    refund_case, source, reason, product_code, status, candidate,
):
    case = refund_case
    pid, product = (case.payment_id, case.product) if product_code == "DIAMOND_SMALL" else case.make_payment(product_code)
    prepared = replace(case.prepared, payment_id=pid, amount_krw=product["price_krw"] // 2,
                       refund_source=source, reason=reason, review_status=status, completion_candidate_at=candidate)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            with observe_transaction_control(connection) as commands:
                refund_id = save_prepared_refund_request_with_connection(connection, prepared)
            assert commands == []
            assert transaction.is_active and connection.get_transaction() is transaction
            assert isinstance(refund_id, int) and refund_id > 0
            rows = refund_rows(connection, pid)
            assert rows == [dict(refund_id=refund_id, payment_id=pid, requested_at=REQUESTED_AT,
                                 completed_at=None, amount_krw=prepared.amount_krw, reason=reason, status=status)]
            actual = fetch_refund_payment_context(connection, case.user_id, pid)
            assert actual.reserved_refund_amount_krw == (0 if status == "rejected" else prepared.amount_krw)
            assert actual.completed_refund_amount_krw == 0
            with engine.connect() as observer:
                assert refund_rows(observer, pid) == []  # Service did not commit.
            transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()
    with engine.connect() as observer:
        assert refund_rows(observer, pid) == rows


@pytest.mark.parametrize("failure,message", [
    ("missing_payment", "Payment not found"),
    ("wrong_owner", "Payment does not belong to the user"),
    ("failed_payment", "not eligible"), ("cancelled_payment", "not eligible"),
    ("non_payer", "not eligible"), ("wrong_product", "not eligible"),
    ("zero_amount", "Invalid refund amount"), ("negative_amount", "Invalid refund amount"),
    ("remaining_exceeded", "Invalid refund amount"), ("fully_reserved", "Invalid refund amount"),
    ("before_payment", "Refund request cannot precede payment"),
    ("source_reason_mismatch", "Refund reason does not match refund source"),
    ("completed_review", "Invalid refund review status"), ("unknown_review", "Invalid refund review status"),
    ("unknown_source", "Unsupported refund_source"),
])
def test_validation_failure_has_no_partial_writes_or_transaction_control(refund_case, failure, message):
    case = refund_case
    prepared = case.prepared
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            if failure == "missing_payment":
                assert connection.execute(text("SELECT payment_id FROM ops.payments WHERE payment_id=:pid"),
                                          dict(pid=case.other_user_id)).first() is None
                prepared = replace(prepared, payment_id=case.other_user_id)
            elif failure == "wrong_owner":
                prepared = replace(prepared, user_id=case.other_user_id)
            elif failure in ("failed_payment", "cancelled_payment"):
                connection.execute(text("DELETE FROM ops.resource_transactions WHERE reference_type='payment' AND reference_id=:pid"),
                                   dict(pid=case.payment_id))
                connection.execute(text("UPDATE ops.payments SET status=:status WHERE payment_id=:pid"),
                                   dict(status=failure.split("_")[0], pid=case.payment_id))
            elif failure == "non_payer":
                connection.execute(text("UPDATE simulation.user_profiles SET payer_profile='non_payer' WHERE user_id=:uid"),
                                   dict(uid=case.user_id))
            elif failure == "wrong_product":
                prepared = replace(prepared, refund_source="balance_complaint", reason="balance_complaint")
            elif failure in ("zero_amount", "negative_amount"):
                prepared = replace(prepared, amount_krw=0 if failure == "zero_amount" else -1)
            elif failure in ("remaining_exceeded", "fully_reserved"):
                reserved = case.product["price_krw"] - (100 if failure == "remaining_exceeded" else 0)
                insert_refund_request(connection, replace(case.prepared, amount_krw=reserved))
                prepared = replace(prepared, amount_krw=101 if failure == "remaining_exceeded" else 1)
            elif failure == "before_payment":
                prepared = replace(prepared, requested_at=PAID_AT - timedelta(microseconds=1))
            elif failure == "source_reason_mismatch":
                prepared = replace(prepared, reason="purchase_regret")
            elif failure in ("completed_review", "unknown_review"):
                prepared = replace(prepared, review_status=failure.split("_")[0])
            elif failure == "unknown_source":
                prepared = replace(prepared, refund_source="unknown")
            before = owner_snapshot(connection, case)
            with observe_transaction_control(connection) as commands:
                with pytest.raises(ValueError, match=message):
                    save_prepared_refund_request_with_connection(connection, prepared)
            assert commands == []
            assert transaction.is_active and connection.get_transaction() is transaction
            assert connection.execute(text("SELECT 1")).scalar_one() == 1
            assert owner_snapshot(connection, case) == before
        finally:
            transaction.rollback()
    with engine.connect() as observer:
        assert refund_rows(observer, case.payment_id) == []


def test_exact_remaining_amount_and_payment_timestamp_are_allowed(refund_case):
    case = refund_case
    with engine.begin() as connection:
        insert_refund_request(connection, replace(case.prepared, amount_krw=case.product["price_krw"] - 100))
        refund_id = save_prepared_refund_request_with_connection(
            connection, replace(case.prepared, amount_krw=100, requested_at=PAID_AT))
        row = next(row for row in refund_rows(connection, case.payment_id) if row["refund_id"] == refund_id)
        assert row["requested_at"] == PAID_AT
        assert context(connection, case).reserved_refund_amount_krw == case.product["price_krw"]


def test_outer_rollback_removes_successful_insert(refund_case):
    case = refund_case
    with engine.connect() as connection:
        transaction = connection.begin()
        refund_id = save_prepared_refund_request_with_connection(connection, case.prepared)
        assert refund_rows(connection, case.payment_id)[0]["refund_id"] == refund_id
        transaction.rollback()
    with engine.connect() as observer:
        assert refund_rows(observer, case.payment_id) == []


def test_service_failure_preserves_prior_insert_until_caller_commit(refund_case):
    case = refund_case
    with engine.begin() as connection:
        transaction = connection.get_transaction()
        first = save_prepared_refund_request_with_connection(connection, case.prepared)
        with observe_transaction_control(connection) as commands:
            with pytest.raises(ValueError, match="Invalid refund amount"):
                save_prepared_refund_request_with_connection(connection, replace(case.prepared, amount_krw=0))
        assert commands == [] and connection.get_transaction() is transaction and transaction.is_active
        assert [row["refund_id"] for row in refund_rows(connection, case.payment_id)] == [first]
    with engine.connect() as observer:
        assert [row["refund_id"] for row in refund_rows(observer, case.payment_id)] == [first]


def test_outer_exception_rolls_back_successful_service_call(refund_case):
    case = refund_case
    with pytest.raises(RuntimeError, match="caller failed after insert"):
        with engine.begin() as connection:
            save_prepared_refund_request_with_connection(connection, case.prepared)
            assert len(refund_rows(connection, case.payment_id)) == 1
            raise RuntimeError("caller failed after insert")
    with engine.connect() as observer:
        assert refund_rows(observer, case.payment_id) == []


def wait_for_payment_blocker(observer, blocked_pid, blocking_pid, finished):
    """Wait for a database fact, not an assumed scheduling/sleep duration."""
    deadline = monotonic() + 5
    while monotonic() < deadline:
        row = observer.execute(text("""
            SELECT pg_blocking_pids(pid) AS blockers, wait_event_type, query
            FROM pg_stat_activity WHERE pid=:pid
        """), dict(pid=blocked_pid)).mappings().one()
        if blocking_pid in row["blockers"] and row["wait_event_type"] == "Lock":
            assert "FOR UPDATE" in row["query"].upper()
            return dict(row)
        assert not finished.is_set(), "Second request finished before the first transaction released its lock"
        finished.wait(0.01)
    pytest.fail("PostgreSQL did not report the expected payment row-lock blocker within 5 seconds")


@pytest.mark.parametrize("exceeds_remaining", [True, False], ids=["reject-excess", "allow-exact-remainder"])
def test_for_update_waits_then_rechecks_latest_reservations(refund_case, exceeds_remaining, request):
    case = refund_case
    price = case.product["price_krw"]
    first_amount = price * 3 // 4
    remaining = price - first_amount
    second_amount = remaining + (1 if exceeds_remaining else 0)
    submitted, finished = Event(), Event()
    outcome = {}
    lock_queries = []

    def worker():
        try:
            with engine.connect() as second:
                assert second.get_isolation_level() == "READ COMMITTED"
                transaction = second.begin()

                def observe_sql(conn, cursor, statement, parameters, execution_context, executemany):
                    if "FOR UPDATE" in statement.upper():
                        lock_queries.append(statement)
                        submitted.set()

                event.listen(second, "before_cursor_execute", observe_sql)
                try:
                    second.execute(text("SET LOCAL lock_timeout='10s'"))
                    second.execute(text("SET LOCAL statement_timeout='15s'"))
                    outcome["pid"] = second.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    # Before first commit this connection still sees zero reservations.
                    outcome["before_reserved"] = context(second, case).reserved_refund_amount_krw
                    try:
                        refund_id = save_prepared_refund_request_with_connection(
                            second, replace(case.prepared, amount_krw=second_amount))
                    except ValueError as error:
                        outcome["error"] = error
                        assert transaction.is_active and second.get_transaction() is transaction
                        outcome["after_reserved"] = context(second, case).reserved_refund_amount_krw
                        transaction.rollback()
                    else:
                        outcome["refund_id"] = refund_id
                        outcome["after_reserved"] = context(second, case).reserved_refund_amount_krw
                        transaction.commit()
                finally:
                    event.remove(second, "before_cursor_execute", observe_sql)
                    if transaction.is_active:
                        transaction.rollback()
        except BaseException as error:
            outcome["unexpected"] = error
        finally:
            finished.set()

    thread = Thread(target=worker, name="refund-row-lock-contender", daemon=True)
    with engine.connect() as first, engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        assert first.get_isolation_level() == "READ COMMITTED"
        transaction = first.begin()
        try:
            first.execute(text("SET LOCAL statement_timeout='15s'"))
            first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
            first_id = save_prepared_refund_request_with_connection(
                first, replace(case.prepared, amount_krw=first_amount))
            assert transaction.is_active and first.get_transaction() is transaction
            thread.start()
            assert submitted.wait(5), "Second request did not submit SELECT FOR UPDATE"
            assert outcome["pid"] != first_pid
            blocked = wait_for_payment_blocker(observer, outcome["pid"], first_pid, finished)
            assert not finished.is_set()
            assert outcome["before_reserved"] == 0
            assert refund_rows(observer, case.payment_id) == []
            assert len(lock_queries) == 1
            transaction.commit()  # Only the caller releases the first payment lock.
            assert finished.wait(10), "Second refund did not finish after the first commit"
        finally:
            if transaction.is_active:
                transaction.rollback()
            if thread.ident is not None:
                thread.join(timeout=16)
                assert not thread.is_alive(), "Refund worker exceeded its statement timeout"
        if "unexpected" in outcome:
            raise outcome["unexpected"]
        rows = refund_rows(observer, case.payment_id)
        assert rows[0]["refund_id"] == first_id
        assert rows[0]["amount_krw"] == first_amount
        if exceeds_remaining:
            assert isinstance(outcome.get("error"), ValueError)
            assert "Invalid refund amount" in str(outcome["error"])
            assert "available=" + str(remaining) in str(outcome["error"])
            assert "refund_id" not in outcome
            assert outcome["after_reserved"] == first_amount
            assert len(rows) == 1
        else:
            assert "error" not in outcome
            assert len(rows) == 2
            assert rows[1]["refund_id"] == outcome["refund_id"]
            assert rows[1]["amount_krw"] == remaining
            assert outcome["after_reserved"] == price
        assert sum(row["amount_krw"] for row in rows) <= price
        request.node.user_properties.extend([
            ("first_backend_pid", first_pid), ("second_backend_pid", outcome["pid"]),
            ("observed_wait_event_type", blocked["wait_event_type"]),
            ("second_reserved_before_wait", outcome["before_reserved"]),
            ("second_reserved_after_wait", outcome["after_reserved"]),
            ("second_outcome", "rejected" if exceeds_remaining else "inserted"),
        ])
