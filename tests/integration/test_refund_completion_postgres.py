"""Real completion/revoke transactions; the final Refund Service is not assumed.

All data belongs to the automatic disposable DB. Fixed amounts are arithmetic
fixtures, not new refund approval probabilities or partial-refund policies.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import MappingProxyType, SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generators.refund_generator import calculate_refund_revoke_resources
from src.models.refund_models import PreparedRefundRequest
from src.repositories.refund_repository import (
    fetch_refund_payment_context,
    insert_refund_request,
    insert_refund_revoke_transactions_with_connection,
    mark_refund_completed_with_connection,
)

KST = timezone(timedelta(hours=9))
PAID_AT = datetime(2026, 10, 1, 10, 0, 0, 123456, tzinfo=KST)
REQUESTED_AT = PAID_AT + timedelta(hours=1)
COMPLETED_AT = REQUESTED_AT + timedelta(hours=24, microseconds=1)
MIXED_GRANTS = {"diamond": 120, "gold": 101, "growth_material": 7, "gacha_ticket": 5}


def ledger_insert(connection, case, resource, delta, kind="payment_grant"):
    connection.execute(text("""
        INSERT INTO ops.resource_transactions
            (user_id,resource_type,amount_delta,transaction_type,reference_type,reference_id,occurred_at)
        VALUES (:uid,:resource,:delta,:kind,'payment',:pid,:at)
    """), dict(uid=case.user_id, resource=resource, delta=delta, kind=kind,
               pid=case.payment_id, at=PAID_AT))


def add_refund(connection, case, amount, status="approved", requested_at=REQUESTED_AT):
    return insert_refund_request(connection, PreparedRefundRequest(
        user_id=case.user_id, payment_id=case.payment_id, refund_source="additional",
        reason="purchase_regret", amount_krw=amount, requested_at=requested_at,
        review_status=status, completion_candidate_at=None,
    ))


@pytest.fixture
def completion_case():
    assert (engine.url.database or "").startswith(("gameops_test_", "gameops_verify_"))
    created = []

    def make(grants=None, amount=600, status="approved", spent=None):
        case = SimpleNamespace(user_id=8_000_000_000_000_000_000 + uuid4().int % 900_000_000_000_000_000,
                               grants=dict({"diamond": 120} if grants is None else grants), amount=amount)
        with engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO ops.users (user_id,signup_at,platform,current_stage_id,created_at)
                VALUES (:uid,:signup,'ios',1,:signup)
            """), dict(uid=case.user_id, signup=PAID_AT - timedelta(days=30)))
            connection.execute(text("""
                INSERT INTO simulation.user_profiles
                    (user_id,player_type,payer_profile,login_probability,failure_sensitivity,crash_sensitivity,random_seed)
                VALUES (:uid,'normal','middle',0.5,0.5,0.5,42)
            """), dict(uid=case.user_id))
            product_id, case.price = connection.execute(text("""
                SELECT product_id,price_krw FROM ops.products WHERE product_code='DIAMOND_SMALL'
            """)).one()
            assert case.price == 1200  # These explicit arithmetic fixtures use 1,200 KRW.
            case.payment_id = connection.execute(text("""
                INSERT INTO ops.payments (user_id,product_id,paid_at,amount_krw,status,provider_reference)
                VALUES (:uid,:product,:at,:price,'succeeded',:ref) RETURNING payment_id
            """), dict(uid=case.user_id, product=product_id, at=PAID_AT,
                       price=case.price, ref="refund-completion-" + uuid4().hex)).scalar_one()
            # The actual payment ledger is authoritative for revoke quantities.
            for resource, quantity in case.grants.items():
                ledger_insert(connection, case, resource, quantity)
            for resource, quantity in (spent or {}).items():
                ledger_insert(connection, case, resource, -quantity, "admin_adjustment")
            case.refund_id = add_refund(connection, case, amount, "approved" if status == "completed" else status)
            if status == "completed":
                planned = calculate_refund_revoke_resources(payment_context(connection, case), amount)
                mark_refund_completed_with_connection(connection, case.refund_id, COMPLETED_AT)
                insert_refund_revoke_transactions_with_connection(
                    connection, case.user_id, case.refund_id, planned, COMPLETED_AT)
        created.append(case)
        return case

    try:
        yield make
    finally:
        if created:
            ids = [case.user_id for case in created]
            with engine.begin() as connection:
                connection.execute(text("""
                    DELETE FROM ops.refunds WHERE payment_id IN
                    (SELECT payment_id FROM ops.payments WHERE user_id=ANY(:ids))
                """), dict(ids=ids))
                for table in ("ops.resource_transactions", "ops.user_resources", "ops.payments",
                              "simulation.user_profiles", "ops.users"):
                    connection.execute(text("DELETE FROM " + table + " WHERE user_id=ANY(:ids)"), dict(ids=ids))


def payment_context(connection, case):
    return fetch_refund_payment_context(connection, case.user_id, case.payment_id)


def refund_row(connection, refund_id):
    return dict(connection.execute(text("SELECT * FROM ops.refunds WHERE refund_id=:rid"),
                                   dict(rid=refund_id)).mappings().one())


def balances(connection, case):
    return dict(connection.execute(text("""
        SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid ORDER BY resource_type
    """), dict(uid=case.user_id)).all())


def revoke_rows(connection, case, refund_id=None):
    rows = connection.execute(text("""
        SELECT * FROM ops.resource_transactions
        WHERE user_id=:uid AND transaction_type='refund_revoke' ORDER BY resource_transaction_id
    """), dict(uid=case.user_id)).mappings().all()
    return [dict(row) for row in rows if refund_id is None or row["reference_id"] == refund_id]


def snapshot(connection, case):
    result = {}
    for table in ("ops.user_resources", "ops.resource_transactions"):
        result[table] = connection.execute(text(
            "SELECT to_jsonb(t)::text FROM " + table + " t WHERE user_id=:uid ORDER BY 1"
        ), dict(uid=case.user_id)).scalars().all()
    result["refunds"] = connection.execute(text("""
        SELECT to_jsonb(r)::text FROM ops.refunds r WHERE payment_id=:pid ORDER BY 1
    """), dict(pid=case.payment_id)).scalars().all()
    return result


@contextmanager
def observe(connection):
    seen = SimpleNamespace(control=[], sql=[])

    def commit(conn):
        seen.control.append("commit")

    def rollback(conn):
        seen.control.append("rollback")

    def execute(conn, cursor, statement, parameters, context, executemany):
        seen.sql.append(statement)

    hooks = [("commit", commit), ("rollback", rollback), ("before_cursor_execute", execute)]
    for name, callback in hooks:
        event.listen(connection, name, callback)
    try:
        yield seen
    finally:
        for name, callback in hooks:
            event.remove(connection, name, callback)


def assert_revoke_fields(rows, case, refund_id, expected, after, occurred_at=COMPLETED_AT):
    assert len(rows) == len(expected)
    assert {row["resource_type"]: row["amount_delta"] for row in rows} == {r: -n for r, n in expected.items()}
    for row in rows:
        assert row["user_id"] == case.user_id
        assert row["transaction_type"] == "refund_revoke"
        assert row["reference_type"] == "refund" and row["reference_id"] == refund_id
        assert row["balance_after"] == after[row["resource_type"]]
        assert row["occurred_at"] == occurred_at and row["session_id"] is None


@pytest.mark.parametrize("completed_at", [REQUESTED_AT, COMPLETED_AT], ids=["equal-request-time", "later-time"])
def test_approved_refund_updates_actual_status_and_completion_time(completion_case, completed_at):
    case = completion_case()
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            before = refund_row(connection, case.refund_id)
            with observe(connection) as seen:
                result = mark_refund_completed_with_connection(connection, case.refund_id, completed_at)
            assert result == case.refund_id and isinstance(result, int)
            assert seen.control == [] and connection.get_transaction() is transaction and transaction.is_active
            assert refund_row(connection, result) == dict(before, status="completed", completed_at=completed_at)
            with engine.connect() as observer:
                assert refund_row(observer, result) == before
        finally:
            # This isolated UPDATE test must not commit a completion without its revoke.
            transaction.rollback()


@pytest.mark.parametrize("status", ["requested", "rejected", "completed"])
def test_nonapproved_refund_cannot_be_completed_again(completion_case, status, request):
    case = completion_case(status=status)
    with engine.begin() as connection:
        before = snapshot(connection, case)
        with observe(connection) as seen:
            with pytest.raises(ValueError, match="cannot be completed") as error:
                mark_refund_completed_with_connection(connection, case.refund_id, COMPLETED_AT + timedelta(hours=1))
        assert seen.control == [] and connection.get_transaction().is_active
        assert snapshot(connection, case) == before
        request.node.user_properties.append(("completion_rejection_message", str(error.value)))


@pytest.mark.parametrize("invalid_id", ["missing", 0, -1])
def test_missing_or_invalid_refund_id_is_rejected(completion_case, invalid_id, request):
    case = completion_case()
    refund_id = case.user_id if invalid_id == "missing" else invalid_id
    with engine.begin() as connection:
        before = snapshot(connection, case)
        if invalid_id == "missing":
            assert connection.execute(text("SELECT 1 FROM ops.refunds WHERE refund_id=:rid"), dict(rid=refund_id)).first() is None
        with observe(connection) as seen:
            with pytest.raises(ValueError, match="cannot be completed" if invalid_id == "missing" else "Invalid refund_id") as error:
                mark_refund_completed_with_connection(connection, refund_id, COMPLETED_AT)
        assert seen.control == [] and snapshot(connection, case) == before
        if invalid_id != "missing":
            assert seen.sql == []
        request.node.user_properties.append(("completion_rejection_message", str(error.value)))


def test_completion_before_request_is_rejected_without_changes(completion_case):
    case = completion_case()
    with engine.begin() as connection:
        before = snapshot(connection, case)
        with observe(connection) as seen:
            with pytest.raises(ValueError, match="cannot be completed"):
                mark_refund_completed_with_connection(connection, case.refund_id, REQUESTED_AT - timedelta(microseconds=1))
        assert seen.control == [] and snapshot(connection, case) == before


@pytest.mark.parametrize("grants,amount,expected", [
    ({"diamond": 120}, 600, {"diamond": 60}),
    (MIXED_GRANTS, 600, {"diamond": 60, "gold": 50, "growth_material": 3, "gacha_ticket": 2}),
    (MIXED_GRANTS, 1200, MIXED_GRANTS),
], ids=["diamond-minus-sixty", "multiple-resources", "full-revoke-to-zero"])
def test_completion_and_revoke_commit_together_with_trigger_balances(completion_case, grants, amount, expected):
    case = completion_case(grants=grants, amount=amount)
    after = {r: n - expected.get(r, 0) for r, n in grants.items()}
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            before = snapshot(connection, case)
            planned = calculate_refund_revoke_resources(payment_context(connection, case), amount)
            assert planned == expected
            with observe(connection) as seen:
                assert mark_refund_completed_with_connection(connection, case.refund_id, COMPLETED_AT) == case.refund_id
                count = insert_refund_revoke_transactions_with_connection(
                    connection, case.user_id, case.refund_id, MappingProxyType(planned), COMPLETED_AT)
            assert count == len(expected) and seen.control == []
            assert transaction.is_active and connection.get_transaction() is transaction
            assert refund_row(connection, case.refund_id)["status"] == "completed"
            assert refund_row(connection, case.refund_id)["completed_at"] == COMPLETED_AT
            assert balances(connection, case) == after
            assert_revoke_fields(revoke_rows(connection, case), case, case.refund_id, expected, after)
            with engine.connect() as observer:
                assert snapshot(observer, case) == before
            transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()
    with engine.connect() as observer:
        assert refund_row(observer, case.refund_id)["status"] == "completed"
        assert balances(observer, case) == after
        assert_revoke_fields(revoke_rows(observer, case), case, case.refund_id, expected, after)


def test_empty_mapping_returns_zero_without_executing_sql(completion_case):
    case = completion_case()
    with engine.begin() as connection:
        before = snapshot(connection, case)
        with observe(connection) as seen:
            result = insert_refund_revoke_transactions_with_connection(
                connection, case.user_id, case.refund_id, MappingProxyType({}), COMPLETED_AT)
        assert result == 0 and seen.sql == [] and seen.control == []
        assert snapshot(connection, case) == before


@pytest.mark.parametrize("remaining", [59, 0])
def test_insufficient_resources_abort_transaction_and_restore_approved_refund(completion_case, remaining):
    case = completion_case(spent={"diamond": 120 - remaining})
    with engine.connect() as connection:
        transaction = connection.begin()
        before = snapshot(connection, case)
        try:
            assert balances(connection, case) == {"diamond": remaining}
            with observe(connection) as seen:
                mark_refund_completed_with_connection(connection, case.refund_id, COMPLETED_AT)
                assert refund_row(connection, case.refund_id)["status"] == "completed"
                with pytest.raises(DBAPIError, match="Insufficient resource balance") as error:
                    insert_refund_revoke_transactions_with_connection(
                        connection, case.user_id, case.refund_id, {"diamond": 60}, COMPLETED_AT)
            assert error.value.orig.sqlstate == "P0001"
            assert "resource=diamond" in error.value.orig.diag.message_primary
            assert seen.control == [] and connection.get_transaction() is transaction
            with pytest.raises(DBAPIError) as aborted:
                connection.execute(text("SELECT 1"))
            assert aborted.value.orig.sqlstate == "25P02"
        finally:
            transaction.rollback()
    with engine.connect() as observer:
        assert snapshot(observer, case) == before
        assert refund_row(observer, case.refund_id)["status"] == "approved"
        assert refund_row(observer, case.refund_id)["completed_at"] is None
        assert balances(observer, case) == {"diamond": remaining}
        assert revoke_rows(observer, case) == []


def test_second_resource_failure_rolls_back_completion_and_first_successful_revoke(completion_case):
    case = completion_case(grants={"diamond": 120, "gacha_ticket": 5}, spent={"gacha_ticket": 4})
    observed = []
    with engine.connect() as observer:
        before = snapshot(observer, case)

    def after_insert(conn, cursor, statement, parameters, execution_context, executemany):
        if statement.lower().lstrip().startswith("insert into ops.resource_transactions"):
            observed.append((refund_row(conn, case.refund_id), balances(conn, case), revoke_rows(conn, case)))

    with pytest.raises(DBAPIError, match="Insufficient resource balance") as error:
        with engine.begin() as connection:
            event.listen(connection, "after_cursor_execute", after_insert)
            try:
                with observe(connection) as seen:
                    try:
                        mark_refund_completed_with_connection(connection, case.refund_id, COMPLETED_AT)
                        insert_refund_revoke_transactions_with_connection(
                            connection, case.user_id, case.refund_id,
                            {"diamond": 60, "gacha_ticket": 2}, COMPLETED_AT)
                    except DBAPIError:
                        assert seen.control == [] and connection.get_transaction().is_active
                        raise  # The caller's engine.begin() rolls back both Repository calls.
            finally:
                event.remove(connection, "after_cursor_execute", after_insert)
    assert error.value.orig.sqlstate == "P0001"
    assert "resource=gacha_ticket" in error.value.orig.diag.message_primary
    assert len(observed) == 1
    row, partial_balances, partial_ledger = observed[0]
    assert row["status"] == "completed" and row["completed_at"] == COMPLETED_AT
    assert partial_balances == {"diamond": 60, "gacha_ticket": 1}
    assert_revoke_fields(partial_ledger, case, case.refund_id, {"diamond": 60}, partial_balances)
    with engine.connect() as observer:
        assert snapshot(observer, case) == before
        assert refund_row(observer, case.refund_id)["status"] == "approved"
        assert balances(observer, case) == {"diamond": 120, "gacha_ticket": 1}
        assert revoke_rows(observer, case) == []


@pytest.mark.parametrize("outer_exception", [False, True], ids=["explicit-rollback", "caller-exception"])
def test_caller_can_roll_back_both_successful_repository_calls(completion_case, outer_exception):
    case = completion_case()
    with engine.connect() as observer:
        before = snapshot(observer, case)

    def perform(connection):
        transaction = connection.get_transaction()
        with observe(connection) as seen:
            mark_refund_completed_with_connection(connection, case.refund_id, COMPLETED_AT)
            insert_refund_revoke_transactions_with_connection(
                connection, case.user_id, case.refund_id, {"diamond": 60}, COMPLETED_AT)
        assert seen.control == [] and transaction.is_active
        assert balances(connection, case) == {"diamond": 60}
        assert refund_row(connection, case.refund_id)["status"] == "completed"

    if outer_exception:
        with pytest.raises(RuntimeError, match="caller failed"):
            with engine.begin() as connection:
                perform(connection)
                raise RuntimeError("caller failed after both writes")
    else:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                perform(connection)
            finally:
                transaction.rollback()
    with engine.connect() as observer:
        assert snapshot(observer, case) == before


@pytest.mark.parametrize("amounts,expected_totals", [
    ((300, 600, 300), [
        {"diamond": 30, "gold": 25, "growth_material": 1, "gacha_ticket": 1},
        {"diamond": 90, "gold": 75, "growth_material": 5, "gacha_ticket": 3}, MIXED_GRANTS]),
    ((1, 299, 300, 600), [{},
        {"diamond": 30, "gold": 25, "growth_material": 1, "gacha_ticket": 1},
        {"diamond": 60, "gold": 50, "growth_material": 3, "gacha_ticket": 2}, MIXED_GRANTS]),
    ((400, 400, 400), [
        {"diamond": 40, "gold": 33, "growth_material": 2, "gacha_ticket": 1},
        {"diamond": 80, "gold": 67, "growth_material": 4, "gacha_ticket": 3}, MIXED_GRANTS]),
], ids=["three-parts", "initial-zero-revoke", "rounding-carry"])
def test_partial_refunds_use_committed_context_and_finish_at_exact_grant_cap(completion_case, amounts, expected_totals):
    case = completion_case(grants=MIXED_GRANTS, amount=amounts[0])
    previous = {}
    completed_amount = 0
    for index, (amount, expected_total) in enumerate(zip(amounts, expected_totals)):
        completed_at = COMPLETED_AT + timedelta(hours=index)
        with engine.begin() as connection:
            refund_id = case.refund_id if index == 0 else add_refund(connection, case, amount)
            current = payment_context(connection, case)
            assert current.granted_resources == MIXED_GRANTS
            assert current.completed_refund_amount_krw == completed_amount
            assert current.revoked_resources == previous
            assert current.reserved_refund_amount_krw == completed_amount + amount
            # Compute BEFORE marking completed, so the current refund is counted once.
            planned = calculate_refund_revoke_resources(current, amount)
            expected_step = {r: total - previous.get(r, 0) for r, total in expected_total.items()
                             if total > previous.get(r, 0)}
            assert planned == expected_step
            mark_refund_completed_with_connection(connection, refund_id, completed_at)
            count = insert_refund_revoke_transactions_with_connection(
                connection, case.user_id, refund_id, planned, completed_at)
            assert count == len(expected_step)
            after = {r: grant - expected_total.get(r, 0) for r, grant in MIXED_GRANTS.items()}
            assert balances(connection, case) == after
            assert_revoke_fields(revoke_rows(connection, case, refund_id), case, refund_id, expected_step, after, completed_at)
        completed_amount += amount
        previous = dict(expected_total)
        # A new Connection observes the committed results before the next installment.
        with engine.connect() as observer:
            current = payment_context(observer, case)
            assert current.completed_refund_amount_krw == completed_amount
            assert current.revoked_resources == expected_total
            assert balances(observer, case) == after
            assert all(0 <= current.revoked_resources.get(r, 0) <= grant for r, grant in MIXED_GRANTS.items())
    with engine.begin() as connection:
        before = snapshot(connection, case)
        current = payment_context(connection, case)
        assert current.completed_refund_amount_krw == case.price
        assert current.revoked_resources == MIXED_GRANTS
        assert balances(connection, case) == {r: 0 for r in MIXED_GRANTS}
        with pytest.raises(ValueError, match="Cumulative refund amount exceeds payment amount"):
            calculate_refund_revoke_resources(current, 1)
        with pytest.raises(DBAPIError, match="Total refund amount exceeds original payment"):
            with connection.begin_nested():
                add_refund(connection, case, 1)
        assert snapshot(connection, case) == before
