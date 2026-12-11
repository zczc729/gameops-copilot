"""Exercise the real completion Service, SAVEPOINT recovery, and payment locks.

No Production dependency is mocked. The uniquely named factory is local to this
module; existing fixtures and tests are not imported or changed.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.models.refund_models import PreparedRefundRequest
from src.repositories.refund_repository import fetch_refund_payment_context, insert_refund_request
from src.services.refund_service import complete_refund_with_connection

_CS_KST = timezone(timedelta(hours=9))
_CS_PAID = datetime(2026, 10, 1, 10, 0, 0, 123456, tzinfo=_CS_KST)
_CS_REQUESTED = _CS_PAID + timedelta(hours=1)
_CS_COMPLETED = _CS_REQUESTED + timedelta(hours=24, microseconds=1)
_CS_GRANTS = {"diamond": 120, "gold": 101, "growth_material": 7, "gacha_ticket": 5}


def _cs_add_request(connection, case, amount, status="approved"):
    return insert_refund_request(connection, PreparedRefundRequest(
        user_id=case.user_id, payment_id=case.payment_id, refund_source="additional",
        reason="purchase_regret", amount_krw=amount, requested_at=_CS_REQUESTED,
        review_status=status, completion_candidate_at=None,
    ))


def _cs_adjust(connection, case, resource, delta, kind="admin_adjustment"):
    connection.execute(text("""
        INSERT INTO ops.resource_transactions
            (user_id,resource_type,amount_delta,transaction_type,reference_type,reference_id,occurred_at)
        VALUES (:uid,:resource,:delta,:kind,:reference,:pid,:at)
    """), dict(uid=case.user_id, resource=resource, delta=delta, kind=kind,
               reference="payment" if kind == "payment_grant" else None,
               pid=case.payment_id if kind == "payment_grant" else None, at=_CS_PAID))


@pytest.fixture
def completion_service_case_factory():
    assert (engine.url.database or "").startswith(("gameops_test_", "gameops_verify_"))
    created = []

    def make(grants=None, amount=600, status="approved", spent=None, expensive=False):
        case = SimpleNamespace(user_id=8_000_000_000_000_000_000 + uuid4().int % 900_000_000_000_000_000,
                               grants=dict({"diamond": 120} if grants is None else grants), amount=amount)
        with engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO ops.users(user_id,signup_at,platform,current_stage_id,created_at)
                VALUES (:uid,:signup,'ios',1,:signup)
            """), dict(uid=case.user_id, signup=_CS_PAID - timedelta(days=30)))
            connection.execute(text("""
                INSERT INTO simulation.user_profiles
                    (user_id,player_type,payer_profile,login_probability,failure_sensitivity,crash_sensitivity,random_seed)
                VALUES (:uid,'normal','middle',0.5,0.5,0.5,42)
            """), dict(uid=case.user_id))
            product_sql = ("SELECT product_id,price_krw FROM ops.products WHERE price_krw>1800 ORDER BY price_krw,product_id LIMIT 1"
                           if expensive else "SELECT product_id,price_krw FROM ops.products WHERE product_code='DIAMOND_SMALL'")
            product_id, case.price = connection.execute(text(product_sql)).one()
            if not expensive:
                assert case.price == 1200
            case.payment_id = connection.execute(text("""
                INSERT INTO ops.payments(user_id,product_id,paid_at,amount_krw,status,provider_reference)
                VALUES (:uid,:product,:at,:amount,'succeeded',:ref) RETURNING payment_id
            """), dict(uid=case.user_id, product=product_id, at=_CS_PAID,
                       amount=case.price, ref="completion-service-" + uuid4().hex)).scalar_one()
            for resource, quantity in case.grants.items():
                _cs_adjust(connection, case, resource, quantity, "payment_grant")
            for resource, quantity in (spent or {}).items():
                _cs_adjust(connection, case, resource, -quantity)
            case.refund_id = _cs_add_request(connection, case, amount, "approved" if status == "completed" else status)
            if status == "completed":
                complete_refund_with_connection(connection, case.refund_id, _CS_COMPLETED)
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


def _cs_context(connection, case):
    return fetch_refund_payment_context(connection, case.user_id, case.payment_id)


def _cs_refund(connection, refund_id):
    return dict(connection.execute(text("SELECT * FROM ops.refunds WHERE refund_id=:rid"),
                                   dict(rid=refund_id)).mappings().one())


def _cs_balances(connection, case):
    return dict(connection.execute(text("SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"),
                                   dict(uid=case.user_id)).all())


def _cs_rows(connection, case, refund_id=None):
    rows = connection.execute(text("""
        SELECT * FROM ops.resource_transactions WHERE user_id=:uid AND transaction_type='refund_revoke'
        ORDER BY resource_transaction_id
    """), dict(uid=case.user_id)).mappings().all()
    return [dict(row) for row in rows if refund_id is None or row["reference_id"] == refund_id]


def _cs_snapshot(connection, case):
    result = {}
    for table in ("ops.payments", "ops.user_resources", "ops.resource_transactions"):
        result[table] = connection.execute(text(
            "SELECT to_jsonb(t)::text FROM " + table + " t WHERE user_id=:uid ORDER BY 1"
        ), dict(uid=case.user_id)).scalars().all()
    result["refunds"] = connection.execute(text("""
        SELECT to_jsonb(r)::text FROM ops.refunds r WHERE payment_id=:pid ORDER BY 1
    """), dict(pid=case.payment_id)).scalars().all()
    return result


@contextmanager
def _cs_trace(connection, case):
    trace = SimpleNamespace(control=[], sql=[], partial=[])

    def commit(conn):
        trace.control.append("commit")

    def rollback(conn):
        trace.control.append("rollback")

    def before(conn, cursor, statement, params, context, executemany):
        trace.sql.append(statement)

    def after(conn, cursor, statement, params, context, executemany):
        if statement.lower().lstrip().startswith("insert into ops.resource_transactions"):
            trace.partial.append(dict(refund=_cs_refund(conn, case.refund_id),
                                      balances=_cs_balances(conn, case), rows=_cs_rows(conn, case)))

    hooks = [("commit", commit), ("rollback", rollback),
             ("before_cursor_execute", before), ("after_cursor_execute", after)]
    for name, callback in hooks:
        event.listen(connection, name, callback)
    try:
        yield trace
    finally:
        for name, callback in hooks:
            event.remove(connection, name, callback)


def _cs_assert_savepoint(trace, success, started=True):
    statements = [s.lstrip().upper() for s in trace.sql]
    assert trace.control == []  # Final transaction control belongs to the caller.
    assert sum(s.startswith("SAVEPOINT ") for s in statements) == int(started)
    assert sum(s.startswith("RELEASE SAVEPOINT ") for s in statements) == int(started and success)
    assert sum(s.startswith("ROLLBACK TO SAVEPOINT ") for s in statements) == int(started and not success)


def _cs_assert_rows(connection, case, refund_id, expected, after, completed_at=_CS_COMPLETED):
    rows = _cs_rows(connection, case, refund_id)
    assert len(rows) == len(expected)
    assert {r["resource_type"]: r["amount_delta"] for r in rows} == {r: -n for r, n in expected.items()}
    for row in rows:
        assert row["user_id"] == case.user_id and row["transaction_type"] == "refund_revoke"
        assert row["reference_type"] == "refund" and row["reference_id"] == refund_id
        assert row["balance_after"] == after[row["resource_type"]]
        assert row["occurred_at"] == completed_at and row["session_id"] is None


@pytest.mark.parametrize("grants,amount,completed_at,expected", [
    ({"diamond": 120}, 600, _CS_COMPLETED, {"diamond": 60}),
    (_CS_GRANTS, 600, _CS_COMPLETED, {"diamond": 60, "gold": 50, "growth_material": 3, "gacha_ticket": 2}),
    (_CS_GRANTS, 1200, _CS_COMPLETED, _CS_GRANTS),
    ({"diamond": 120}, 600, _CS_REQUESTED, {"diamond": 60}),
], ids=["diamond-sixty", "multiple-resources", "full-refund", "equal-request-time"])
def test_service_completes_three_tables_and_releases_only_savepoint(
    completion_service_case_factory, grants, amount, completed_at, expected, request,
):
    case = completion_service_case_factory(grants=grants, amount=amount)
    after = {r: grant - expected.get(r, 0) for r, grant in grants.items()}
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            before = _cs_snapshot(connection, case)
            with _cs_trace(connection, case) as trace:
                result = complete_refund_with_connection(connection, case.refund_id, completed_at)
            _cs_assert_savepoint(trace, success=True)
            assert result == case.refund_id and isinstance(result, int)
            assert transaction.is_active and connection.get_transaction() is transaction
            assert not connection.in_nested_transaction()
            row = _cs_refund(connection, result)
            assert row["status"] == "completed" and row["completed_at"] == completed_at
            assert row["amount_krw"] == amount and row["requested_at"] == _CS_REQUESTED
            assert row["reason"] == "purchase_regret" and row["payment_id"] == case.payment_id
            assert _cs_balances(connection, case) == after
            _cs_assert_rows(connection, case, result, expected, after, completed_at)
            current = _cs_context(connection, case)
            assert current.completed_refund_amount_krw == amount and current.revoked_resources == expected
            persisted = _cs_snapshot(connection, case)
            with engine.connect() as observer:
                assert _cs_snapshot(observer, case) == before
            transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()
    with engine.connect() as observer:
        assert _cs_snapshot(observer, case) == persisted
    request.node.user_properties.append(("verified_balances", json.dumps(dict(before=grants, after=after))))


@pytest.mark.parametrize("failure,message", [
    ("missing", "Refund not found"), ("zero", "Invalid refund_id"), ("negative", "Invalid refund_id"),
    ("naive", "completed_at must be timezone-aware"),
    ("requested", "Refund is not approved"), ("rejected", "Refund is not approved"),
    ("completed", "Refund is not approved"), ("early", "Refund completion cannot precede request"),
])
def test_service_validation_preserves_parent_transaction(completion_service_case_factory, failure, message):
    case = completion_service_case_factory(status=failure if failure in ("requested", "rejected", "completed") else "approved")
    refund_id = {"missing": case.user_id, "zero": 0, "negative": -1}.get(failure, case.refund_id)
    completed_at = (_CS_COMPLETED.replace(tzinfo=None) if failure == "naive" else
                    _CS_REQUESTED - timedelta(microseconds=1) if failure == "early" else _CS_COMPLETED)
    with engine.begin() as connection:
        transaction = connection.get_transaction()
        before = _cs_snapshot(connection, case)
        if failure == "missing":
            assert connection.execute(text("SELECT 1 FROM ops.refunds WHERE refund_id=:rid"), dict(rid=refund_id)).first() is None
        with _cs_trace(connection, case) as trace:
            with pytest.raises(ValueError, match=message):
                complete_refund_with_connection(connection, refund_id, completed_at)
        _cs_assert_savepoint(trace, success=False, started=failure not in ("zero", "negative", "naive"))
        if failure in ("zero", "negative", "naive"):
            assert trace.sql == []
        assert connection.get_transaction() is transaction and transaction.is_active
        assert not connection.in_nested_transaction()
        assert connection.execute(text("SELECT 1")).scalar_one() == 1
        assert _cs_snapshot(connection, case) == before


def test_service_rejects_actual_cumulative_overpayment_without_disabling_constraints(completion_service_case_factory):
    case = completion_service_case_factory(amount=1200, expensive=True)
    with engine.begin() as connection:
        complete_refund_with_connection(connection, case.refund_id, _CS_COMPLETED)
        second_id = _cs_add_request(connection, case, 600)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            # Both refunds were valid for the original product. A valid payment
            # product/price update creates an inconsistent legacy-style state;
            # no Trigger, CHECK, schema, or seed row is altered or bypassed.
            small_id, small_price = connection.execute(text("""
                SELECT product_id,price_krw FROM ops.products WHERE product_code='DIAMOND_SMALL'
            """)).one()
            connection.execute(text("UPDATE ops.payments SET product_id=:product,amount_krw=:price WHERE payment_id=:pid"),
                               dict(product=small_id, price=small_price, pid=case.payment_id))
            assert connection.execute(text("SELECT SUM(amount_krw) FROM ops.refunds WHERE payment_id=:pid"),
                                      dict(pid=case.payment_id)).scalar_one() == 1800 > small_price
            before = _cs_snapshot(connection, case)
            with _cs_trace(connection, case) as trace:
                with pytest.raises(ValueError, match="Reserved refund amount exceeds payment amount"):
                    complete_refund_with_connection(connection, second_id, _CS_COMPLETED)
            _cs_assert_savepoint(trace, success=False)
            assert connection.get_transaction() is transaction and transaction.is_active
            assert connection.execute(text("SELECT 1")).scalar_one() == 1
            assert _cs_snapshot(connection, case) == before
        finally:
            transaction.rollback()  # Also undo the deliberately inconsistent parent update.


@pytest.mark.parametrize("grants,spent,partial_count,failed_resource", [
    ({"diamond": 120}, {"diamond": 61}, 0, "diamond"),
    ({"diamond": 120}, {"diamond": 120}, 0, "diamond"),
    ({"diamond": 120, "gacha_ticket": 5}, {"gacha_ticket": 4}, 1, "gacha_ticket"),
], ids=["first-resource-short", "zero-balance", "second-resource-short"])
def test_real_trigger_error_rolls_back_only_service_savepoint_and_parent_can_commit(
    completion_service_case_factory, grants, spent, partial_count, failed_resource, request,
):
    case = completion_service_case_factory(grants=grants, spent=spent)
    with engine.begin() as connection:
        transaction = connection.get_transaction()
        _cs_adjust(connection, case, "gold", 7)  # Caller write BEFORE the Service SAVEPOINT.
        before_service = _cs_snapshot(connection, case)
        with _cs_trace(connection, case) as trace:
            with pytest.raises(DBAPIError, match="Insufficient resource balance") as error:
                complete_refund_with_connection(connection, case.refund_id, _CS_COMPLETED)
        assert error.value.orig.sqlstate == "P0001"
        assert "resource=" + failed_resource in error.value.orig.diag.message_primary
        _cs_assert_savepoint(trace, success=False)
        assert len(trace.partial) == partial_count
        if partial_count:
            partial = trace.partial[0]
            assert partial["refund"]["status"] == "completed"
            assert partial["balances"] == {"diamond": 60, "gacha_ticket": 1, "gold": 7}
            assert len(partial["rows"]) == 1 and partial["rows"][0]["amount_delta"] == -60
        # No caller rollback has happened. The real DB is immediately usable.
        assert connection.execute(text("SELECT 1")).scalar_one() == 1
        assert connection.get_transaction() is transaction and transaction.is_active
        assert not connection.in_nested_transaction()
        assert _cs_snapshot(connection, case) == before_service
        assert _cs_refund(connection, case.refund_id)["status"] == "approved"
        assert _cs_refund(connection, case.refund_id)["completed_at"] is None
        assert _cs_rows(connection, case) == []
        _cs_adjust(connection, case, "gold", 11)  # Normal write AFTER the failed Service.
        assert _cs_balances(connection, case)["gold"] == 18
    with engine.connect() as observer:
        expected = {r: quantity - spent.get(r, 0) for r, quantity in grants.items()}
        assert _cs_balances(observer, case) == dict(expected, gold=18)
        assert _cs_refund(observer, case.refund_id)["status"] == "approved"
        assert _cs_refund(observer, case.refund_id)["completed_at"] is None
        assert _cs_rows(observer, case) == []
    request.node.user_properties.extend([
        ("trigger_sqlstate", error.value.orig.sqlstate), ("successful_inserts_before_failure", partial_count),
        ("outer_gold_write_before", 7), ("outer_gold_committed_after", 18),
        ("savepoint_recovered_without_parent_rollback", True),
    ])


@pytest.mark.parametrize("multiple", [False, True], ids=["retry-first-failure", "retry-second-failure"])
def test_parent_can_repair_balance_and_retry_same_service_without_duplicate_recovery(
    completion_service_case_factory, multiple,
):
    grants = {"diamond": 120, "gacha_ticket": 5} if multiple else {"diamond": 120}
    spent = {"gacha_ticket": 4} if multiple else {"diamond": 61}
    case = completion_service_case_factory(grants=grants, spent=spent)
    expected_revoke = {"diamond": 60, "gacha_ticket": 2} if multiple else {"diamond": 60}
    after = {"diamond": 60, "gacha_ticket": 0, "gold": 7} if multiple else {"diamond": 0, "gold": 7}
    with engine.begin() as connection:
        transaction = connection.get_transaction()
        _cs_adjust(connection, case, "gold", 7)
        baseline = _cs_snapshot(connection, case)
        with _cs_trace(connection, case) as failed:
            with pytest.raises(DBAPIError, match="Insufficient resource balance"):
                complete_refund_with_connection(connection, case.refund_id, _CS_COMPLETED)
        _cs_assert_savepoint(failed, success=False)
        assert _cs_snapshot(connection, case) == baseline
        _cs_adjust(connection, case, "gacha_ticket" if multiple else "diamond", 1)
        with _cs_trace(connection, case) as succeeded:
            assert complete_refund_with_connection(connection, case.refund_id, _CS_COMPLETED) == case.refund_id
        _cs_assert_savepoint(succeeded, success=True)
        assert connection.get_transaction() is transaction and transaction.is_active
        assert _cs_balances(connection, case) == after
        _cs_assert_rows(connection, case, case.refund_id, expected_revoke, after)
    with engine.connect() as observer:
        assert _cs_refund(observer, case.refund_id)["status"] == "completed"
        assert _cs_balances(observer, case) == after
        _cs_assert_rows(observer, case, case.refund_id, expected_revoke, after)


@pytest.mark.parametrize("exception", [False, True], ids=["caller-rollback", "caller-exception"])
def test_released_service_savepoint_does_not_commit_outer_transaction(completion_service_case_factory, exception):
    case = completion_service_case_factory()
    with engine.connect() as observer:
        before = _cs_snapshot(observer, case)

    def perform(connection):
        transaction = connection.get_transaction()
        with _cs_trace(connection, case) as trace:
            complete_refund_with_connection(connection, case.refund_id, _CS_COMPLETED)
        _cs_assert_savepoint(trace, success=True)
        assert connection.get_transaction() is transaction and transaction.is_active
        assert _cs_refund(connection, case.refund_id)["status"] == "completed"
        assert _cs_balances(connection, case) == {"diamond": 60}

    if exception:
        with pytest.raises(RuntimeError, match="caller failed"):
            with engine.begin() as connection:
                perform(connection)
                raise RuntimeError("caller failed after Service success")
    else:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                perform(connection)
            finally:
                transaction.rollback()
    with engine.connect() as observer:
        assert _cs_snapshot(observer, case) == before


@pytest.mark.parametrize("amounts,totals", [
    ((300, 600, 300), [
        {"diamond": 30, "gold": 25, "growth_material": 1, "gacha_ticket": 1},
        {"diamond": 90, "gold": 75, "growth_material": 5, "gacha_ticket": 3}, _CS_GRANTS]),
    ((1, 299, 300, 600), [{},
        {"diamond": 30, "gold": 25, "growth_material": 1, "gacha_ticket": 1},
        {"diamond": 60, "gold": 50, "growth_material": 3, "gacha_ticket": 2}, _CS_GRANTS]),
    ((400, 400, 400), [
        {"diamond": 40, "gold": 33, "growth_material": 2, "gacha_ticket": 1},
        {"diamond": 80, "gold": 67, "growth_material": 4, "gacha_ticket": 3}, _CS_GRANTS]),
], ids=["first-and-additional-parts", "zero-initial-revoke", "rounding-carry"])
def test_service_partial_refunds_reload_committed_history_and_finish_at_grant_cap(
    completion_service_case_factory, amounts, totals,
):
    case = completion_service_case_factory(grants=_CS_GRANTS, amount=amounts[0])
    previous, completed_amount = {}, 0
    for index, (amount, total) in enumerate(zip(amounts, totals)):
        completed_at = _CS_COMPLETED + timedelta(hours=index)
        with engine.begin() as connection:
            refund_id = case.refund_id if index == 0 else _cs_add_request(connection, case, amount)
            before = _cs_context(connection, case)
            assert before.completed_refund_amount_krw == completed_amount
            assert before.revoked_resources == previous
            expected_step = {r: quantity - previous.get(r, 0) for r, quantity in total.items()
                             if quantity > previous.get(r, 0)}
            with _cs_trace(connection, case) as trace:
                assert complete_refund_with_connection(connection, refund_id, completed_at) == refund_id
            _cs_assert_savepoint(trace, success=True)
            after = {r: granted - total.get(r, 0) for r, granted in _CS_GRANTS.items()}
            assert _cs_balances(connection, case) == after
            _cs_assert_rows(connection, case, refund_id, expected_step, after, completed_at)
            if not expected_step:
                assert trace.partial == []
                assert not any(s.lower().lstrip().startswith("insert into ops.resource_transactions") for s in trace.sql)
            assert _cs_refund(connection, refund_id)["status"] == "completed"
        completed_amount += amount
        previous = dict(total)
        with engine.connect() as observer:
            actual = _cs_context(observer, case)
            assert actual.completed_refund_amount_krw == completed_amount
            assert actual.revoked_resources == total
            assert _cs_balances(observer, case) == after
            assert all(0 <= actual.revoked_resources.get(r, 0) <= grant for r, grant in _CS_GRANTS.items())
    with engine.connect() as observer:
        assert _cs_context(observer, case).completed_refund_amount_krw == 1200
        assert _cs_context(observer, case).revoked_resources == _CS_GRANTS
        assert _cs_balances(observer, case) == {r: 0 for r in _CS_GRANTS}


def _cs_wait_for_payment_lock(observer, blocked_pid, blocking_pid, finished):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        row = observer.execute(text("""
            SELECT pg_blocking_pids(pid) AS blockers,wait_event_type,query
            FROM pg_stat_activity WHERE pid=:pid
        """), dict(pid=blocked_pid)).mappings().one()
        if blocking_pid in row["blockers"] and row["wait_event_type"] == "Lock":
            assert "FOR UPDATE" in row["query"].upper() and "OPS.PAYMENTS" in row["query"].upper()
            return dict(row)
        assert not finished.is_set(), "Second completion finished before the first payment lock was released"
        finished.wait(0.01)
    pytest.fail("PostgreSQL did not report the expected payment row-lock blocker within 5 seconds")


@pytest.mark.parametrize("same_refund", [True, False], ids=["duplicate-same-refund", "different-partial-refunds"])
def test_service_payment_lock_serializes_completion_and_prevents_duplicate_revoke(
    completion_service_case_factory, same_refund, request,
):
    first_amount = 600 if same_refund else 900
    first_expected = ({"diamond": 60, "gold": 50, "growth_material": 3, "gacha_ticket": 2} if same_refund else
                      {"diamond": 90, "gold": 75, "growth_material": 5, "gacha_ticket": 3})
    case = completion_service_case_factory(grants=_CS_GRANTS, amount=first_amount)
    with engine.begin() as connection:
        second_id = case.refund_id if same_refund else _cs_add_request(connection, case, 300)
    submitted, finished = Event(), Event()
    outcome = {}

    def worker():
        try:
            with engine.connect() as second:
                assert second.get_isolation_level() == "READ COMMITTED"
                transaction = second.begin()

                def before_lock(conn, cursor, statement, params, context, executemany):
                    if "FOR UPDATE" in statement.upper():
                        submitted.set()

                def after_lock(conn, cursor, statement, params, context, executemany):
                    if "FOR UPDATE" in statement.upper():
                        # Read-only instrumentation after the real payment lock
                        # returns; it never replaces a Production query/result.
                        current = _cs_context(conn, case)
                        outcome["after_lock_completed"] = current.completed_refund_amount_krw
                        outcome["after_lock_revoked"] = dict(current.revoked_resources)
                        outcome["after_lock_status"] = _cs_refund(conn, second_id)["status"]

                event.listen(second, "before_cursor_execute", before_lock)
                event.listen(second, "after_cursor_execute", after_lock)
                try:
                    outcome["raw_connection"] = second.connection.driver_connection
                    second.execute(text("SET LOCAL lock_timeout='10s'"))
                    second.execute(text("SET LOCAL statement_timeout='15s'"))
                    outcome["pid"] = second.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    prior = _cs_context(second, case)
                    outcome["before_completed"] = prior.completed_refund_amount_krw
                    outcome["before_revoked"] = dict(prior.revoked_resources)
                    try:
                        outcome["refund_id"] = complete_refund_with_connection(
                            second, second_id, _CS_COMPLETED + timedelta(hours=1))
                    except ValueError as error:
                        outcome["error"] = error
                    assert second.get_transaction() is transaction and transaction.is_active
                    assert not second.in_nested_transaction()
                    assert second.execute(text("SELECT 1")).scalar_one() == 1
                    latest = _cs_context(second, case)
                    outcome["final_completed"] = latest.completed_refund_amount_krw
                    outcome["final_revoked"] = dict(latest.revoked_resources)
                    transaction.commit()
                finally:
                    event.remove(second, "before_cursor_execute", before_lock)
                    event.remove(second, "after_cursor_execute", after_lock)
                    if transaction.is_active:
                        transaction.rollback()
        except BaseException as error:
            outcome["unexpected"] = error
        finally:
            finished.set()

    thread = Thread(target=worker, name="refund-completion-contender", daemon=True)
    with engine.connect() as first, engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        assert first.get_isolation_level() == "READ COMMITTED"
        transaction = first.begin()
        try:
            first.execute(text("SET LOCAL statement_timeout='15s'"))
            first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert complete_refund_with_connection(first, case.refund_id, _CS_COMPLETED) == case.refund_id
            assert transaction.is_active and first.get_transaction() is transaction
            assert not first.in_nested_transaction()  # RELEASE SAVEPOINT keeps the outer payment lock.
            thread.start()
            assert submitted.wait(5), "Second completion did not submit SELECT FOR UPDATE"
            assert outcome["pid"] != first_pid
            blocked = _cs_wait_for_payment_lock(observer, outcome["pid"], first_pid, finished)
            assert outcome["before_completed"] == 0 and outcome["before_revoked"] == {}
            assert not finished.is_set()
            assert _cs_refund(observer, case.refund_id)["status"] == "approved"
            assert _cs_rows(observer, case) == []
            transaction.commit()
            assert finished.wait(10), "Second completion did not finish after the first commit"
        finally:
            if transaction.is_active:
                transaction.rollback()
            if thread.ident is not None:
                thread.join(timeout=16)
                if thread.is_alive() and "raw_connection" in outcome:
                    outcome["raw_connection"].cancel()  # Only this test's own backend.
                    thread.join(timeout=3)
                assert not thread.is_alive(), "Refund completion worker did not terminate"
        if "unexpected" in outcome:
            raise outcome["unexpected"]
        assert outcome["after_lock_completed"] == first_amount
        assert outcome["after_lock_revoked"] == first_expected
        assert outcome["after_lock_status"] == ("completed" if same_refund else "approved")
        first_balances = {r: grant - first_expected[r] for r, grant in _CS_GRANTS.items()}
        _cs_assert_rows(observer, case, case.refund_id, first_expected, first_balances)
        assert _cs_refund(observer, case.refund_id)["completed_at"] == _CS_COMPLETED
        if same_refund:
            assert isinstance(outcome.get("error"), ValueError)
            assert "Refund is not approved" in str(outcome["error"])
            assert "refund_id" not in outcome
            assert outcome["final_completed"] == 600 and outcome["final_revoked"] == first_expected
            assert _cs_balances(observer, case) == first_balances
            assert len(_cs_rows(observer, case)) == len(first_expected)
        else:
            assert "error" not in outcome and outcome["refund_id"] == second_id
            second_expected = {"diamond": 30, "gold": 26, "growth_material": 2, "gacha_ticket": 2}
            final_balances = {r: 0 for r in _CS_GRANTS}
            _cs_assert_rows(observer, case, second_id, second_expected, final_balances,
                            _CS_COMPLETED + timedelta(hours=1))
            assert _cs_refund(observer, second_id)["status"] == "completed"
            assert outcome["final_completed"] == 1200 and outcome["final_revoked"] == _CS_GRANTS
            assert _cs_balances(observer, case) == final_balances
            assert len(_cs_rows(observer, case)) == 8
        request.node.user_properties.extend([
            ("first_backend_pid", first_pid), ("second_backend_pid", outcome["pid"]),
            ("observed_wait_event_type", blocked["wait_event_type"]),
            ("completed_before_wait", outcome["before_completed"]),
            ("completed_after_payment_lock", outcome["after_lock_completed"]),
            ("revoked_after_payment_lock", json.dumps(outcome["after_lock_revoked"], sort_keys=True)),
            ("final_completed_amount", outcome["final_completed"]),
            ("second_result", "duplicate-rejected" if same_refund else "partial-completed"),
        ])
