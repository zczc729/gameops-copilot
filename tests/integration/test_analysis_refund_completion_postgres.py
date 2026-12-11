"""Independent completion helper against the automatically isolated PostgreSQL DB."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import random
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import AnalysisRefundCompletionOutcome as Outcome, PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.models.session_models import SessionUserProfile
from src.repositories.refund_repository import fetch_refund_payment_context
from src.services import data_generation_service as owner, refund_service

PAID = datetime(2026, 9, 26, 10, 0, 0, 123456, tzinfo=GAME_TIMEZONE)
REQUESTED = PAID + timedelta(hours=1)
CANDIDATE = REQUESTED + timedelta(hours=24, microseconds=1)


def adjust(connection, case, resource, delta, kind='admin_adjustment', at=PAID):
    connection.execute(text('''
        INSERT INTO ops.resource_transactions
            (user_id,resource_type,amount_delta,transaction_type,reference_type,reference_id,occurred_at)
        VALUES (:uid,:resource,:delta,:kind,:reference,:pid,:at)
    '''), dict(uid=case.user_id, resource=resource, delta=delta, kind=kind,
               reference='payment' if kind == 'payment_grant' else None,
               pid=case.payment_id if kind == 'payment_grant' else None, at=at))


@pytest.fixture
def completion_cases():
    assert (engine.url.database or '').startswith(('gameops_test_', 'gameops_verify_'))
    created = []

    def make(product='STARTER_PACK', grants=None, spent=None, amount=None, status='approved', required=False):
        case = SimpleNamespace(user_id=8_000_000_000_000_000_000 + uuid4().int % 900_000_000_000_000_000,
                               plans=[])
        created.append(case)

        def add_plan(connection, requested_amount, candidate=CANDIDATE, review_status='approved'):
            prepared = PreparedRefundRequest(case.user_id, case.payment_id, 'additional', 'purchase_regret',
                requested_amount, REQUESTED, review_status, candidate)
            refund_id = refund_service.save_prepared_refund_request_with_connection(connection, prepared)
            plan = PlannedAnalysisRefund(prepared, len(case.plans) + 1, refund_id=refund_id, is_required=required)
            case.plans.append(plan)
            return plan

        case.add_plan = add_plan
        case.context = lambda connection: owner._AnalysisPeriodContext(
            connection=connection, user_profile=SessionUserProfile(case.user_id, 'ios', 'normal', .8, 1729),
            start_date=date(2026, 9, 25), end_date=date(2026, 10, 1), stage_configs_by_id={},
            required_exp_by_level={}, characters_by_id={}, game_versions=[], incident_rule={},
            behavior_probabilities={}, next_day_login_penalty_pp={}, rng=random.Random(1729),
            required_refund_source='additional' if required else None,
        )
        with engine.begin() as connection:
            connection.execute(text('''INSERT INTO ops.users
                (user_id,signup_at,platform,current_stage_id,created_at)
                VALUES (:uid,:signup,'ios',1,:signup)'''),
                dict(uid=case.user_id, signup=PAID - timedelta(days=30)))
            connection.execute(text('''INSERT INTO simulation.user_profiles
                (user_id,player_type,payer_profile,login_probability,failure_sensitivity,crash_sensitivity,random_seed)
                VALUES (:uid,'normal','middle',0.5,0.5,0.5,1729)'''), dict(uid=case.user_id))
            product_row = connection.execute(text('''SELECT product_id,price_krw,grant_diamonds,
                grant_gold,grant_material,grant_tickets FROM ops.products WHERE product_code=:code'''),
                dict(code=product)).mappings().one()
            case.price = product_row['price_krw']
            case.grants = (dict(grants) if grants is not None else {
                resource: product_row[column] for resource, column in (
                    ('diamond', 'grant_diamonds'), ('gold', 'grant_gold'),
                    ('growth_material', 'grant_material'), ('gacha_ticket', 'grant_tickets'))
                if product_row[column] > 0})
            case.payment_id = connection.execute(text('''INSERT INTO ops.payments
                (user_id,product_id,paid_at,amount_krw,status,provider_reference)
                VALUES (:uid,:product,:at,:amount,'succeeded',:reference) RETURNING payment_id'''),
                dict(uid=case.user_id, product=product_row['product_id'], at=PAID,
                     amount=case.price, reference='analysis-completion-' + uuid4().hex)).scalar_one()
            for resource, quantity in case.grants.items():
                adjust(connection, case, resource, quantity, 'payment_grant')
            for resource, quantity in (spent or {}).items():
                adjust(connection, case, resource, -quantity)
            case.plan = add_plan(connection, case.price // 2 if amount is None else amount, review_status=status)
        case.state = owner._AnalysisPeriodState(refund_plans=case.plans, next_refund_plan_sequence=2,
            required_payment_id=case.payment_id if required else None,
            required_refund_id=case.plan.refund_id if required else None)
        return case

    try:
        yield make
    finally:
        if created:
            ids = [case.user_id for case in created]
            with engine.begin() as connection:
                connection.execute(text('''DELETE FROM ops.refunds WHERE payment_id IN
                    (SELECT payment_id FROM ops.payments WHERE user_id=ANY(:ids))'''), dict(ids=ids))
                for table in ('ops.resource_transactions', 'ops.user_resources', 'ops.payments',
                              'simulation.user_profiles', 'ops.users'):
                    connection.execute(text('DELETE FROM ' + table + ' WHERE user_id=ANY(:ids)'), dict(ids=ids))


def snapshot(connection, case):
    result = {}
    for table in ('ops.payments', 'ops.resource_transactions', 'ops.user_resources'):
        result[table] = connection.execute(text('SELECT to_jsonb(t)::text FROM ' + table +
            ' t WHERE user_id=:uid ORDER BY 1'), dict(uid=case.user_id)).scalars().all()
    result['refunds'] = connection.execute(text('''SELECT to_jsonb(r)::text FROM ops.refunds r
        WHERE payment_id=:pid ORDER BY 1'''), dict(pid=case.payment_id)).scalars().all()
    return result


def balances(connection, case):
    return dict(connection.execute(text('SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid'),
                                   dict(uid=case.user_id)).all())


def refund(connection, plan):
    return connection.execute(text('SELECT * FROM ops.refunds WHERE refund_id=:rid'),
                              dict(rid=plan.refund_id)).mappings().one()


def revokes(connection, case, plan=None):
    rows = connection.execute(text('''SELECT * FROM ops.resource_transactions
        WHERE user_id=:uid AND transaction_type='refund_revoke' ORDER BY resource_transaction_id'''),
        dict(uid=case.user_id)).mappings().all()
    return rows if plan is None else [row for row in rows if row['reference_id'] == plan.refund_id]


@contextmanager
def trace(connection):
    result = SimpleNamespace(sql=[], control=[])
    def before(conn, cursor, statement, params, context, executemany):
        result.sql.append(statement)
    def commit(conn):
        result.control.append('commit')
    def rollback(conn):
        result.control.append('rollback')
    hooks = [('before_cursor_execute', before), ('commit', commit), ('rollback', rollback)]
    for name, callback in hooks:
        event.listen(connection, name, callback)
    try:
        yield result
    finally:
        for name, callback in hooks:
            event.remove(connection, name, callback)


def run(connection, case, plan=None, state=None, as_of=CANDIDATE):
    return owner._complete_analysis_refund_if_due(case.context(connection), state or case.state,
                                                plan or case.plan, as_of)


@pytest.mark.parametrize('case_type', ['early', 'no_candidate', 'requested', 'rejected', 'completed'])
def test_not_due_or_not_approved_has_no_writes_or_attempt(completion_cases, case_type):
    case = completion_cases(status=case_type if case_type in {'requested', 'rejected'} else 'approved')
    if case_type == 'no_candidate':
        case.plan.prepared_request = replace(case.plan.prepared_request, completion_candidate_at=None)
    elif case_type in {'requested', 'rejected'}:
        # Check actual DB status even when the in-memory review is stale.
        case.plan.prepared_request = replace(case.plan.prepared_request, review_status='approved')
    with engine.begin() as connection:
        if case_type == 'completed':
            refund_service.complete_refund_with_connection(connection, case.plan.refund_id, CANDIDATE)
        before = snapshot(connection, case)
        with trace(connection) as observed:
            assert run(connection, case, as_of=CANDIDATE - timedelta(microseconds=1)
                       if case_type == 'early' else CANDIDATE) is Outcome.SKIPPED
        assert snapshot(connection, case) == before and observed.control == []
        assert not any(s.lstrip().upper().startswith(('UPDATE ', 'INSERT ', 'SAVEPOINT ')) for s in observed.sql)
        if case_type in {'early', 'no_candidate'}:
            assert observed.sql == []
        assert case.plan.completion_attempted is False and case.plan.completion_succeeded is None


@pytest.mark.parametrize('product', ['DIAMOND_SMALL', 'STARTER_PACK'])
@pytest.mark.parametrize('required', [False, True])
def test_real_completion_uses_original_candidate_and_keeps_outer_transaction_and_rng(
    completion_cases, product, required,
):
    case = completion_cases(product=product, required=required)
    expected = {r: n * case.plan.prepared_request.amount_krw // case.price for r, n in case.grants.items()}
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            before = snapshot(connection, case)
            context = case.context(connection)
            rng_before, global_before = context.rng.getstate(), random.getstate()
            with trace(connection) as observed:
                assert owner._complete_analysis_refund_if_due(context, case.state, case.plan,
                    (CANDIDATE + timedelta(days=1)).astimezone(timezone.utc)) is Outcome.COMPLETED
            assert 'FROM ops.payments' in observed.sql[0] and 'FOR UPDATE' in observed.sql[0]
            assert 'FROM ops.refunds' in observed.sql[1] and 'FOR UPDATE' in observed.sql[1]
            assert any('ORDER BY ops.user_resources.resource_type FOR UPDATE' in s for s in observed.sql)
            assert sum(s.startswith('UPDATE ops.refunds ') for s in observed.sql) == 1
            assert sum(s.startswith('INSERT INTO ops.resource_transactions ') for s in observed.sql) == len(expected)
            assert sum(s.startswith('SAVEPOINT ') for s in observed.sql) == 1
            assert sum(s.startswith('RELEASE SAVEPOINT ') for s in observed.sql) == 1
            assert observed.control == [] and connection.get_transaction() is transaction and transaction.is_active
            assert not connection.in_nested_transaction()
            assert context.rng.getstate() == rng_before and random.getstate() == global_before
            assert case.plan.completion_attempted is True and case.plan.completion_succeeded is True
            assert refund(connection, case.plan)['completed_at'] == CANDIDATE
            assert balances(connection, case) == {r: n - expected[r] for r, n in case.grants.items()}
            rows = revokes(connection, case)
            assert {r['resource_type']: -r['amount_delta'] for r in rows} == expected
            assert all(r['occurred_at'] == CANDIDATE and r['reference_type'] == 'refund'
                       and r['reference_id'] == case.plan.refund_id and r['session_id'] is None for r in rows)
            assert all(r['balance_after'] == case.grants[r['resource_type']] - expected[r['resource_type']]
                       for r in rows)
            if required:
                assert case.state.required_refund_id == case.plan.refund_id
            persisted = snapshot(connection, case)
            with trace(connection) as repeated:
                assert run(connection, case) is Outcome.SKIPPED
            assert repeated.sql == [] and repeated.control == []
            assert snapshot(connection, case) == persisted
            with engine.connect() as observer:
                assert snapshot(observer, case) == before
            transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()
    with engine.connect() as observer:
        assert snapshot(observer, case) == persisted


@pytest.mark.parametrize('resource', ['diamond', 'gold', 'growth_material', 'gacha_ticket'])
def test_any_short_resource_leaves_all_three_tables_unchanged_and_has_no_retry(completion_cases, resource):
    case = completion_cases()
    needed = case.grants[resource] // 2
    with engine.begin() as connection:
        adjust(connection, case, resource, -(case.grants[resource] - needed + 1))
        before = snapshot(connection, case)
        with trace(connection) as observed:
            assert run(connection, case) is Outcome.INSUFFICIENT_RESOURCES
        assert snapshot(connection, case) == before and observed.control == []
        assert not any(s.startswith(('UPDATE ', 'INSERT ', 'SAVEPOINT ')) for s in observed.sql)
        assert refund(connection, case.plan)['status'] == 'approved'
        assert refund(connection, case.plan)['completed_at'] is None
        assert case.plan.completion_attempted is True and case.plan.completion_succeeded is False
        adjust(connection, case, resource, 1)
        restored = snapshot(connection, case)
        with trace(connection) as repeated:
            assert run(connection, case, as_of=CANDIDATE + timedelta(days=1)) is Outcome.SKIPPED
        assert repeated.sql == [] and snapshot(connection, case) == restored


def test_zero_recovery_completes_even_with_zero_balance_and_no_resource_insert(completion_cases):
    case = completion_cases(product='DIAMOND_SMALL', grants={'diamond': 1}, spent={'diamond': 1}, amount=1)
    with engine.begin() as connection:
        with trace(connection) as observed:
            assert run(connection, case) is Outcome.COMPLETED
        assert refund(connection, case.plan)['status'] == 'completed'
        assert balances(connection, case) == {'diamond': 0} and revokes(connection, case) == []
        assert not any('FROM ops.user_resources' in s or s.startswith('INSERT ') for s in observed.sql)


def test_missing_resource_row_is_zero_and_never_calls_completion_service(completion_cases):
    case = completion_cases(product='DIAMOND_SMALL')
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text('DELETE FROM ops.user_resources WHERE user_id=:uid'), dict(uid=case.user_id))
            before = snapshot(connection, case)
            with trace(connection) as observed:
                assert run(connection, case) is Outcome.INSUFFICIENT_RESOURCES
            assert snapshot(connection, case) == before and revokes(connection, case) == []
            assert not any(s.startswith(('SAVEPOINT ', 'UPDATE ', 'INSERT ')) for s in observed.sql)
        finally:
            transaction.rollback()  # Restore the deliberately missing balance fixture.


@pytest.mark.parametrize('isolation', ['AUTOCOMMIT', 'REPEATABLE READ', 'SERIALIZABLE'])
def test_unsupported_isolation_is_rejected_before_row_locks_or_memory_changes(completion_cases, isolation):
    case = completion_cases()
    # Engine-level AUTOCOMMIT is absent from Connection.get_execution_options().
    # Check the real driver's setting as well as SQLAlchemy's declared options.
    test_engine = create_engine(engine.url, isolation_level=isolation)
    try:
        with test_engine.connect() as connection:
            transaction = connection.begin()
            try:
                with trace(connection) as observed:
                    with pytest.raises(ValueError, match='READ COMMITTED without autocommit'):
                        run(connection, case)
                assert observed.sql == [] and observed.control == []
                assert not case.plan.completion_attempted and case.plan.completion_succeeded is None
            finally:
                transaction.rollback()
    finally:
        test_engine.dispose()


def test_partial_refunds_use_latest_completion_order_and_rounding_history(completion_cases):
    case = completion_cases(grants={'diamond': 120, 'gold': 101, 'growth_material': 7, 'gacha_ticket': 5}, amount=1)
    amounts = (1, 1224, 1225, 2450)
    with engine.begin() as connection:
        for i, amount in enumerate(amounts[1:], 1):
            case.add_plan(connection, amount, candidate=CANDIDATE + timedelta(hours=i))
        case.state.next_refund_plan_sequence = 5
        # Execute by candidate time even when inventory/plan order differs.
        case.plans[:] = [case.plans[2], case.plans[0], case.plans[3], case.plans[1]]
        completed, previous = 0, {}
        for plan in sorted(case.plans, key=lambda p: p.prepared_request.completion_candidate_at):
            assert run(connection, case, plan=plan, as_of=plan.prepared_request.completion_candidate_at) is Outcome.COMPLETED
            completed += plan.prepared_request.amount_krw
            target = {r: n * completed // case.price for r, n in case.grants.items()}
            expected = {r: n - previous.get(r, 0) for r, n in target.items() if n > previous.get(r, 0)}
            assert {r['resource_type']: -r['amount_delta'] for r in revokes(connection, case, plan)} == expected
            current = fetch_refund_payment_context(connection, case.user_id, case.payment_id)
            assert current.completed_refund_amount_krw == completed
            assert dict(current.revoked_resources) == {r: n for r, n in target.items() if n}
            previous = target
        assert completed == case.price and balances(connection, case) == {r: 0 for r in case.grants}


@pytest.mark.parametrize('failure', ['wrong_owner', 'wrong_refund_payment', 'missing_payment', 'missing_refund', 'amount'])
def test_actual_identity_and_plan_mismatch_fail_without_writes(completion_cases, failure):
    case, other = completion_cases(), completion_cases()
    if failure == 'wrong_owner':
        case.plan.prepared_request = replace(case.plan.prepared_request, payment_id=other.payment_id)
    elif failure == 'wrong_refund_payment':
        case.plan.refund_id = other.plan.refund_id
    elif failure == 'missing_payment':
        case.plan.prepared_request = replace(case.plan.prepared_request, payment_id=case.user_id)
    elif failure == 'missing_refund':
        case.plan.refund_id = case.user_id
    else:
        case.plan.prepared_request = replace(case.plan.prepared_request, amount_krw=1)
    with engine.begin() as connection:
        before = snapshot(connection, case), snapshot(connection, other)
        with pytest.raises(ValueError):
            run(connection, case)
        assert (snapshot(connection, case), snapshot(connection, other)) == before
        assert not case.plan.completion_attempted and case.plan.completion_succeeded is None


@pytest.mark.parametrize('failure', ['division', 'trigger_shortage'])
def test_actual_service_sql_error_rolls_back_savepoint_and_does_not_record_insufficiency(
    completion_cases, monkeypatch, failure,
):
    case = completion_cases()
    original = refund_service.insert_refund_revoke_transactions_with_connection

    def fail_after_first_insert(connection, user_id, refund_id, revoked_resources, occurred_at):
        original(connection, user_id, refund_id, {'diamond': revoked_resources['diamond']}, occurred_at)
        if failure == 'division':
            connection.execute(text('SELECT 1 / 0'))
        else:
            original(connection, user_id, refund_id, {'gacha_ticket': 1_000_000}, occurred_at)

    monkeypatch.setattr(refund_service, 'insert_refund_revoke_transactions_with_connection', fail_after_first_insert)
    with engine.begin() as connection:
        transaction = connection.get_transaction()
        adjust(connection, case, 'gold', 7)
        before = snapshot(connection, case)
        with trace(connection) as observed:
            with pytest.raises(DBAPIError) as caught:
                run(connection, case)
        assert caught.value.orig.sqlstate == ('22012' if failure == 'division' else 'P0001')
        assert sum(s.startswith('SAVEPOINT ') for s in observed.sql) == 1
        assert sum(s.startswith('ROLLBACK TO SAVEPOINT ') for s in observed.sql) == 1
        assert observed.control == [] and connection.get_transaction() is transaction and transaction.is_active
        assert not connection.in_nested_transaction() and connection.execute(text('SELECT 1')).scalar_one() == 1
        assert snapshot(connection, case) == before
        assert not case.plan.completion_attempted and case.plan.completion_succeeded is None
        adjust(connection, case, 'gold', 11)
    with engine.connect() as observer:
        assert balances(observer, case)['gold'] == case.grants['gold'] + 18
        assert refund(observer, case.plan)['status'] == 'approved' and revokes(observer, case) == []


def test_preflight_database_lock_error_propagates_and_caller_rolls_back(completion_cases):
    case = completion_cases()
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("SET LOCAL lock_timeout='100ms'"))
            with engine.begin() as blocker:
                blocker.execute(text('SELECT payment_id FROM ops.payments WHERE payment_id=:pid FOR UPDATE'),
                                dict(pid=case.payment_id))
                with pytest.raises(DBAPIError) as caught:
                    run(connection, case)
                assert caught.value.orig.sqlstate == '55P03'
            assert not case.plan.completion_attempted and case.plan.completion_succeeded is None
        finally:
            transaction.rollback()
    with engine.connect() as observer:
        assert refund(observer, case.plan)['status'] == 'approved' and revokes(observer, case) == []
        assert balances(observer, case) == case.grants


def test_outer_owner_failure_rolls_back_success_and_discards_provisional_memory(completion_cases):
    case = completion_cases()
    with engine.connect() as observer:
        before = snapshot(observer, case)
    with pytest.raises(RuntimeError, match='outer owner failed'):
        with engine.begin() as connection:
            assert run(connection, case) is Outcome.COMPLETED
            raise RuntimeError('outer owner failed')
    with engine.connect() as observer:
        assert snapshot(observer, case) == before
    # Existing owner contract: rollback does not restore mutable in-memory plans.
    assert case.plan.completion_attempted and case.plan.completion_succeeded is True


def wait_for_block(observer, pid, blocker_pid, finished):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        row = observer.execute(text('''SELECT pg_blocking_pids(pid) AS blockers,wait_event_type,query
            FROM pg_stat_activity WHERE pid=:pid'''), dict(pid=pid)).mappings().one()
        if blocker_pid in row['blockers'] and row['wait_event_type'] == 'Lock':
            return row
        assert not finished.is_set(), 'Worker finished before the expected row lock wait'
        finished.wait(.01)
    pytest.fail('PostgreSQL did not report the expected blocking backend')


def join_worker(thread, result):
    if thread.ident is not None:
        thread.join(timeout=16)
        if thread.is_alive() and 'raw_connection' in result:
            result['raw_connection'].cancel()  # Only this test's own connection.
            thread.join(timeout=3)
        assert not thread.is_alive(), 'Completion worker did not terminate'
    if 'error' in result:
        raise result['error']


@pytest.mark.parametrize('same_refund', [True, False], ids=['duplicate-refund', 'partial-refunds'])
def test_two_connections_wait_for_payment_and_reload_latest_completion_history(completion_cases, same_refund):
    case = completion_cases(amount=2450 if same_refund else 3675)
    with engine.begin() as connection:
        second_plan = replace(case.plan) if same_refund else case.add_plan(connection, 1225,
            candidate=CANDIDATE + timedelta(hours=1))
    second_state = owner._AnalysisPeriodState(refund_plans=[second_plan])
    submitted, finished, result = Event(), Event(), {}

    def worker():
        try:
            with engine.begin() as second:
                result['raw_connection'] = second.connection.driver_connection
                second.execute(text("SET LOCAL lock_timeout='10s'"))
                second.execute(text("SET LOCAL statement_timeout='15s'"))
                result['pid'] = second.execute(text('SELECT pg_backend_pid()')).scalar_one()
                prior = fetch_refund_payment_context(second, case.user_id, case.payment_id)
                result['before_completed'] = prior.completed_refund_amount_krw
                def before(conn, cursor, statement, params, context, executemany):
                    if 'FROM ops.payments' in statement and 'FOR UPDATE' in statement:
                        submitted.set()
                event.listen(second, 'before_cursor_execute', before)
                try:
                    result['outcome'] = run(second, case, plan=second_plan, state=second_state,
                        as_of=second_plan.prepared_request.completion_candidate_at)
                    latest = fetch_refund_payment_context(second, case.user_id, case.payment_id)
                    result['completed'] = latest.completed_refund_amount_krw
                    result['revoked'] = dict(latest.revoked_resources)
                finally:
                    event.remove(second, 'before_cursor_execute', before)
        except BaseException as error:
            result['error'] = error
        finally:
            finished.set()

    thread = Thread(target=worker, daemon=True, name='analysis-refund-contender')
    with engine.connect() as first, engine.connect().execution_options(isolation_level='AUTOCOMMIT') as observer:
        transaction = first.begin()
        try:
            first_pid = first.execute(text('SELECT pg_backend_pid()')).scalar_one()
            assert run(first, case) is Outcome.COMPLETED
            assert not first.in_nested_transaction()
            thread.start()
            assert submitted.wait(5)
            blocked = wait_for_block(observer, result['pid'], first_pid, finished)
            assert 'ops.payments' in blocked['query'] and 'FOR UPDATE' in blocked['query']
            assert result['before_completed'] == 0 and not finished.is_set()
            assert refund(observer, case.plan)['status'] == 'approved' and revokes(observer, case) == []
            transaction.commit()
            assert finished.wait(10)
        finally:
            if transaction.is_active:
                transaction.rollback()
            join_worker(thread, result)
        if same_refund:
            assert result['outcome'] is Outcome.SKIPPED
            assert result['completed'] == 2450
            assert not second_plan.completion_attempted and second_plan.completion_succeeded is None
            assert len(revokes(observer, case)) == 4
        else:
            assert result['outcome'] is Outcome.COMPLETED and result['completed'] == case.price
            assert result['revoked'] == case.grants and balances(observer, case) == {r: 0 for r in case.grants}
            assert len(revokes(observer, case)) == 8
            assert second_plan.completion_attempted and second_plan.completion_succeeded is True


def test_resource_lock_is_held_between_balance_check_and_service_and_until_outer_commit(completion_cases, monkeypatch):
    case = completion_cases(product='DIAMOND_SMALL')
    submitted, finished, result = Event(), Event(), {}
    real_complete = owner.complete_refund_with_connection

    def spend():
        try:
            with engine.begin() as second:
                result['raw_connection'] = second.connection.driver_connection
                second.execute(text("SET LOCAL lock_timeout='10s'"))
                second.execute(text("SET LOCAL statement_timeout='15s'"))
                result['pid'] = second.execute(text('SELECT pg_backend_pid()')).scalar_one()
                submitted.set()
                try:
                    adjust(second, case, 'diamond', -61, at=CANDIDATE + timedelta(seconds=1))
                except DBAPIError as error:
                    result['sqlstate'] = error.orig.sqlstate
                    raise
        except DBAPIError:
            pass
        except BaseException as error:
            result['error'] = error
        finally:
            finished.set()

    thread = Thread(target=spend, daemon=True, name='analysis-refund-resource-contender')
    with engine.connect() as first, engine.connect().execution_options(isolation_level='AUTOCOMMIT') as observer:
        transaction = first.begin()
        try:
            first_pid = first.execute(text('SELECT pg_backend_pid()')).scalar_one()
            def complete_after_lock_check(**kwargs):
                thread.start()
                assert submitted.wait(5)
                blocked = wait_for_block(observer, result['pid'], first_pid, finished)
                assert 'ops.resource_transactions' in blocked['query']
                assert not finished.is_set()
                return real_complete(**kwargs)
            monkeypatch.setattr(owner, 'complete_refund_with_connection', complete_after_lock_check)
            assert run(first, case) is Outcome.COMPLETED
            assert not finished.is_set()  # Releasing Service SAVEPOINT did not release preflight locks.
            transaction.commit()
            assert finished.wait(10)
        finally:
            if transaction.is_active:
                transaction.rollback()
            join_worker(thread, result)
        assert result['sqlstate'] == 'P0001'  # Spending sees 60 after completion, not the old 120.
        assert balances(observer, case) == {'diamond': 60} and len(revokes(observer, case)) == 1
