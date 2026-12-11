import random
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.models.session_models import SessionUserProfile
from src.repositories.payment_repository import insert_payment, insert_payment_grant_resource_transactions
from src.services import data_generation_service as owner


PAID_AT = datetime(2026, 10, 1, 10, tzinfo=GAME_TIMEZONE)
REQUESTED_AT = PAID_AT + timedelta(hours=1)


@pytest.fixture
def refund_save_case(postgres_sample):
    user_id, other_user_id = postgres_sample
    ids = [user_id, other_user_id]
    try:
        with engine.begin() as connection:
            product = connection.execute(text('''SELECT product_id,price_krw,grant_diamonds
                FROM ops.products WHERE product_code='DIAMOND_SMALL' ''')).mappings().one()
            payments = []
            for uid in ids:
                connection.execute(text('''INSERT INTO simulation.user_profiles
                    (user_id,player_type,payer_profile,login_probability,failure_sensitivity,
                     crash_sensitivity,random_seed)
                    VALUES (:uid,'normal','low',0.8,0.5,0.5,1729)'''), dict(uid=uid))
                payment_id = insert_payment(connection, dict(
                    user_id=uid, product_id=product['product_id'], paid_at=PAID_AT,
                    amount_krw=product['price_krw'], status='succeeded',
                    provider_reference=f'analysis-refund-save-{uid}',
                ))
                insert_payment_grant_resource_transactions(
                    connection, uid, payment_id, {'grant_diamonds': product['grant_diamonds']}, PAID_AT,
                )
                payments.append(payment_id)
        request = PreparedRefundRequest(
            user_id=user_id, payment_id=payments[0], refund_source='payment_error', reason='payment_error',
            amount_krw=product['price_krw'], requested_at=REQUESTED_AT, review_status='approved',
            completion_candidate_at=REQUESTED_AT + timedelta(days=1),
        )
        plan = PlannedAnalysisRefund(request, plan_sequence=1, is_required=True)
        state = owner._AnalysisPeriodState(
            required_payment_id=payments[0], refund_plans=[plan], next_refund_plan_sequence=2,
        )

        def context(connection):
            return owner._AnalysisPeriodContext(
                connection=connection, user_profile=SessionUserProfile(user_id, 'ios', 'normal', .8, 1729),
                start_date=date(2026, 9, 30), end_date=date(2026, 10, 6),
                stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={}, game_versions=[],
                incident_rule={}, behavior_probabilities={}, next_day_login_penalty_pp={},
                rng=random.Random(1729), required_refund_source='payment_error',
            )

        yield SimpleNamespace(user_id=user_id, other_user_id=other_user_id, payment_id=payments[0],
                              other_payment_id=payments[1], plan=plan, state=state, context=context)
    finally:
        with engine.begin() as connection:
            connection.execute(text('DELETE FROM ops.cs_tickets WHERE user_id=ANY(:ids)'), dict(ids=ids))
            connection.execute(text('''DELETE FROM ops.refunds WHERE payment_id IN
                (SELECT payment_id FROM ops.payments WHERE user_id=ANY(:ids))'''), dict(ids=ids))
            connection.execute(text('''DELETE FROM ops.resource_transactions
                WHERE user_id=ANY(:ids) AND transaction_type='payment_grant' '''), dict(ids=ids))
            connection.execute(text('DELETE FROM ops.payments WHERE user_id=ANY(:ids)'), dict(ids=ids))
            connection.execute(text('DELETE FROM simulation.user_profiles WHERE user_id=ANY(:ids)'), dict(ids=ids))


def refunds_for_case(connection, case):
    return [dict(row) for row in connection.execute(text('''SELECT * FROM ops.refunds
        WHERE payment_id=:pid ORDER BY refund_id'''), dict(pid=case.payment_id)).mappings()]


def resource_snapshot(connection, case):
    return {
        table: connection.execute(text('SELECT to_jsonb(t)::text FROM ops.' + table +
            ' t WHERE user_id=:uid ORDER BY 1'), dict(uid=case.user_id)).scalars().all()
        for table in ('payments', 'resource_transactions', 'user_resources')
    }


@contextmanager
def trace(connection):
    observed = SimpleNamespace(sql=[], control=[])

    def execute(conn, cursor, statement, parameters, execution_context, executemany):
        observed.sql.append(statement)

    def commit(conn):
        observed.control.append('commit')

    def rollback(conn):
        observed.control.append('rollback')

    hooks = [('before_cursor_execute', execute), ('commit', commit), ('rollback', rollback)]
    for name, hook in hooks:
        event.listen(connection, name, hook)
    try:
        yield observed
    finally:
        for name, hook in hooks:
            event.remove(connection, name, hook)


@pytest.mark.parametrize('required', [False, True])
@pytest.mark.parametrize('status', ['requested', 'approved', 'rejected'])
def test_due_request_persists_once_with_real_id_and_no_resource_writes(refund_save_case, required, status):
    case = refund_save_case
    case.plan.is_required = required
    case.plan.prepared_request = replace(case.plan.prepared_request, review_status=status)
    with engine.begin() as connection:
        context = case.context(connection)
        transaction = connection.get_transaction()
        before = resource_snapshot(connection, case)
        rng_state, global_state = context.rng.getstate(), random.getstate()
        with trace(connection) as not_due:
            assert owner._save_analysis_refund_request_if_due(
                context, case.state, case.plan, REQUESTED_AT - timedelta(microseconds=1),
            ) is None
        assert not_due.sql == [] and not_due.control == []
        assert case.plan.refund_id is None and case.state.required_refund_id is None

        with trace(connection) as saved:
            refund_id = owner._save_analysis_refund_request_if_due(context, case.state, case.plan, REQUESTED_AT)
        assert isinstance(refund_id, int) and refund_id > 0
        assert case.plan.refund_id == refund_id
        assert case.state.required_refund_id == (refund_id if required else None)
        # The original Refund Service's six statements remain the exact prefix.
        assert len(saved.sql) == (14 if required else 6)
        assert sum(statement.lstrip().startswith('SELECT ') for statement in saved.sql[:6]) == 5
        assert 'FOR UPDATE' in saved.sql[0]
        assert saved.sql[5].startswith('INSERT INTO ops.refunds ')
        if required:
            assert saved.sql[-1].startswith('INSERT INTO ops.cs_tickets ')
            assert case.state.required_refund_cs_ticket_id is not None
        else:
            assert case.state.required_refund_cs_ticket_id is None
        assert saved.control == []
        assert connection.get_transaction() is transaction and transaction.is_active
        assert not connection.in_nested_transaction()
        rows = refunds_for_case(connection, case)
        assert rows == [dict(
            refund_id=refund_id, payment_id=case.payment_id, requested_at=REQUESTED_AT,
            completed_at=None, amount_krw=case.plan.prepared_request.amount_krw,
            reason='payment_error', status=status,
        )]
        assert resource_snapshot(connection, case) == before

        with trace(connection) as repeated:
            assert owner._save_analysis_refund_request_if_due(
                context, case.state, case.plan, REQUESTED_AT + timedelta(hours=1),
            ) == refund_id
        assert repeated.sql == [] and repeated.control == []
        assert context.rng.getstate() == rng_state and random.getstate() == global_state
        assert case.plan.completion_attempted is False and case.plan.completion_succeeded is None
        with engine.connect() as observer:
            assert refunds_for_case(observer, case) == []
    with engine.connect() as observer:
        assert refunds_for_case(observer, case) == rows


def test_another_required_request_is_rejected_before_any_sql(refund_save_case):
    case = refund_save_case
    with engine.begin() as connection:
        context = case.context(connection)
        original_id = owner._save_analysis_refund_request_if_due(context, case.state, case.plan, REQUESTED_AT)
        conflicting = PlannedAnalysisRefund(case.plan.prepared_request, plan_sequence=2, is_required=True)
        case.state.refund_plans.append(conflicting)

        with trace(connection) as observed:
            with pytest.raises(RuntimeError, match='required refund request ID conflicts with the plan'):
                owner._save_analysis_refund_request_if_due(context, case.state, conflicting, REQUESTED_AT)

        assert observed.sql == [] and observed.control == []
        assert conflicting.refund_id is None
        assert case.state.required_refund_id == case.plan.refund_id == original_id
        assert len(refunds_for_case(connection, case)) == 1


@pytest.mark.parametrize('failure', ['wrong_payment_owner', 'amount_exceeds_payment'])
def test_service_validation_failure_preserves_memory_and_parent_transaction(refund_save_case, failure):
    case = refund_save_case
    if failure == 'wrong_payment_owner':
        case.plan.prepared_request = replace(case.plan.prepared_request, payment_id=case.other_payment_id)
        case.state.required_payment_id = case.other_payment_id
        message = 'Payment does not belong to the user'
    else:
        case.plan.prepared_request = replace(
            case.plan.prepared_request, amount_krw=case.plan.prepared_request.amount_krw + 1,
        )
        message = 'Invalid refund amount'
    with engine.begin() as connection:
        context = case.context(connection)
        transaction = connection.get_transaction()
        before = resource_snapshot(connection, case)
        with trace(connection) as observed:
            with pytest.raises(ValueError, match=message):
                owner._save_analysis_refund_request_if_due(context, case.state, case.plan, REQUESTED_AT)

        assert case.plan.refund_id is None and case.state.required_refund_id is None
        assert case.state.next_refund_plan_sequence == 2
        assert not any(statement.startswith('INSERT ') for statement in observed.sql)
        assert observed.control == []
        assert connection.get_transaction() is transaction and transaction.is_active
        assert connection.execute(text('SELECT 1')).scalar_one() == 1
        assert refunds_for_case(connection, case) == []
        assert resource_snapshot(connection, case) == before


def test_real_database_error_propagates_without_success_flags_or_internal_rollback(refund_save_case):
    case = refund_save_case
    with engine.connect() as connection:
        transaction = connection.begin()
        context = case.context(connection)
        connection.execute(text("SET LOCAL lock_timeout = '100ms'"))
        try:
            with engine.begin() as blocker:
                blocker.execute(text('LOCK TABLE ops.refunds IN ACCESS EXCLUSIVE MODE'))
                with trace(connection) as observed:
                    with pytest.raises(DBAPIError) as caught:
                        owner._save_analysis_refund_request_if_due(context, case.state, case.plan, REQUESTED_AT)
                assert caught.value.orig.sqlstate == '55P03'
                assert observed.control == []
                assert case.plan.refund_id is None and case.state.required_refund_id is None
                assert case.plan.completion_attempted is False
                assert case.state.next_refund_plan_sequence == 2
                assert connection.get_transaction() is transaction
        finally:
            transaction.rollback()
    with engine.connect() as observer:
        assert refunds_for_case(observer, case) == []


def test_successful_save_is_still_rolled_back_by_outer_owner(refund_save_case):
    case = refund_save_case
    with pytest.raises(RuntimeError, match='outer owner failed'):
        with engine.begin() as connection:
            refund_id = owner._save_analysis_refund_request_if_due(
                case.context(connection), case.state, case.plan, REQUESTED_AT,
            )
            assert len(refunds_for_case(connection, case)) == 1
            raise RuntimeError('outer owner failed')

    with engine.connect() as observer:
        assert refunds_for_case(observer, case) == []
    # commit 전 메모리는 잠정 상태다. 실패한 owner의 메모리는 재사용하지 않는다.
    assert case.plan.refund_id == case.state.required_refund_id == refund_id


def test_scheduler_orders_multiple_requests_and_preserves_resource_ledger(refund_save_case):
    case = refund_save_case
    original = case.plan.prepared_request
    plans = [PlannedAnalysisRefund(replace(
        original, refund_source='additional', reason='purchase_regret', amount_krw=200,
        requested_at=REQUESTED_AT + timedelta(hours=hours), completion_candidate_at=None,
    ), plan_sequence=sequence) for hours, sequence in [(1, 1), (0, 3), (0, 2)]]
    case.state.refund_plans = plans.copy()
    expected = [plans[2], plans[1], plans[0]]
    with engine.begin() as connection:
        context = case.context(connection)
        before = resource_snapshot(connection, case)
        transaction = connection.get_transaction()
        rng_state = context.rng.getstate()
        assert owner._run_due_analysis_refund_requests(context, case.state, REQUESTED_AT - timedelta(microseconds=1)) == 0
        assert owner._run_due_analysis_refund_requests(context, case.state, REQUESTED_AT + timedelta(hours=2)) == 3
        rows = refunds_for_case(connection, case)
        assert [row['refund_id'] for row in rows] == [plan.refund_id for plan in expected]
        assert [row['requested_at'] for row in rows] == [plan.prepared_request.requested_at for plan in expected]
        assert all(row['completed_at'] is None for row in rows)
        assert resource_snapshot(connection, case) == before
        assert context.rng.getstate() == rng_state
        assert connection.get_transaction() is transaction and transaction.is_active
        with trace(connection) as repeated:
            assert owner._run_due_analysis_refund_requests(context, case.state, REQUESTED_AT + timedelta(days=1)) == 0
        assert repeated.sql == [] and repeated.control == []
        assert case.state.refund_plans == plans


def test_scheduler_reservation_failure_rolls_back_all_requests_in_owner_transaction(refund_save_case):
    case = refund_save_case
    original = case.plan.prepared_request
    plans = [PlannedAnalysisRefund(replace(
        original, refund_source='additional', reason='purchase_regret', amount_krw=700,
        requested_at=REQUESTED_AT + timedelta(seconds=index), completion_candidate_at=None,
    ), plan_sequence=index + 1) for index in range(2)]
    case.state.refund_plans = plans
    with engine.connect() as connection:
        before = resource_snapshot(connection, case)
    with pytest.raises(ValueError, match='Invalid refund amount'):
        with engine.begin() as connection:
            owner._run_due_analysis_refund_requests(
                case.context(connection), case.state, REQUESTED_AT + timedelta(hours=1),
            )
    with engine.connect() as connection:
        assert refunds_for_case(connection, case) == []
        assert resource_snapshot(connection, case) == before
    assert plans[0].refund_id is not None and plans[1].refund_id is None
