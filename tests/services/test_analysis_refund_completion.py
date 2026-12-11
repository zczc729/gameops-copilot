"""Independent completion adapter: no scheduler, RNG, or transaction ownership."""
import random
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import AnalysisRefundCompletionOutcome as Outcome, PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest, RefundPaymentContext
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as owner


@pytest.fixture
def completing(monkeypatch):
    requested = datetime(2026, 9, 26, 12, 0, 0, 123456, tzinfo=GAME_TIMEZONE)
    prepared = PreparedRefundRequest(42, 501, 'additional', 'purchase_regret', 600,
                                     requested, 'approved', requested + timedelta(hours=1))
    plan = PlannedAnalysisRefund(prepared, 1, refund_id=601)
    original_rng = random.Random(1729)
    rng_before, global_before = original_rng.getstate(), random.getstate()
    context = owner._AnalysisPeriodContext(
        connection=Mock(spec=Connection), user_profile=SessionUserProfile(42, 'ios', 'normal', .8, 1729),
        start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
        stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={}, game_versions=[],
        incident_rule={}, behavior_probabilities={}, next_day_login_penalty_pp={},
        rng=Mock(spec=random.Random, wraps=original_rng),
    )
    state = owner._AnalysisPeriodState(refund_plans=[plan], next_refund_plan_sequence=2)
    saved = dict(payment_id=501, amount_krw=600, requested_at=requested,
                 reason='purchase_regret', status='approved', completed_at=None)
    payment = RefundPaymentContext(42, 501, 3, 1200, requested - timedelta(hours=1),
        'succeeded', 'package', 'STARTER_PACK', 'middle',
        {'diamond': 120, 'gold': 101, 'growth_material': 7, 'gacha_ticket': 5}, 600, 0, {})
    mocks = {
        'fetch_analysis_refund_request_for_update': Mock(return_value=saved),
        'fetch_refund_payment_context': Mock(return_value=payment),
        'calculate_refund_revoke_resources': Mock(wraps=owner.calculate_refund_revoke_resources),
        'fetch_refund_resource_balances_for_update': Mock(return_value=dict(payment.granted_resources)),
        'complete_refund_with_connection': Mock(return_value=601),
    }
    pipeline = Mock()
    for name, mock in mocks.items():
        monkeypatch.setattr(owner, name, mock)
        pipeline.attach_mock(mock, name)
    s = SimpleNamespace(context=context, state=state, plan=plan, saved=saved, payment=payment,
                        mocks=mocks, pipeline=pipeline)
    s.run = lambda as_of=prepared.completion_candidate_at: owner._complete_analysis_refund_if_due(
        s.context, s.state, s.plan, as_of)
    yield s
    assert context.connection.mock_calls == []
    assert context.rng.mock_calls == []
    assert original_rng.getstate() == rng_before and random.getstate() == global_before


def memory(s):
    return vars(s.plan).copy(), vars(s.state).copy()


@pytest.mark.parametrize('case', ['no_candidate', 'early', 'planned_requested', 'planned_rejected'])
def test_not_due_or_not_selected_keeps_memory_and_has_no_queries(completing, case):
    s = completing
    at = s.plan.prepared_request.completion_candidate_at
    if case == 'no_candidate':
        s.plan.prepared_request = replace(s.plan.prepared_request, completion_candidate_at=None)
    elif case == 'early':
        at -= timedelta(microseconds=1)
    else:
        s.plan.prepared_request = replace(s.plan.prepared_request, review_status=case.removeprefix('planned_'))
    before = memory(s)
    assert s.run(at) is Outcome.SKIPPED
    assert memory(s) == before and s.pipeline.mock_calls == []


@pytest.mark.parametrize('status', ['requested', 'rejected', 'completed'])
def test_actual_database_status_controls_completion(completing, status):
    s = completing
    s.saved['status'] = status
    before = memory(s)
    assert s.run() is Outcome.SKIPPED
    assert memory(s) == before
    assert [call[0] for call in s.pipeline.mock_calls] == ['fetch_analysis_refund_request_for_update']


@pytest.mark.parametrize('late', [False, True])
def test_success_uses_candidate_instead_of_as_of_and_only_records_after_service(completing, late):
    s = completing
    candidate = s.plan.prepared_request.completion_candidate_at
    before = memory(s)

    def complete(**kwargs):
        assert kwargs == dict(connection=s.context.connection, refund_id=601, completed_at=candidate)
        assert memory(s) == before
        return 601

    s.mocks['complete_refund_with_connection'].side_effect = complete
    assert s.run((candidate + timedelta(days=1) if late else candidate).astimezone(timezone.utc)) is Outcome.COMPLETED
    assert s.plan.completion_attempted is True and s.plan.completion_succeeded is True
    assert s.plan.refund_id == 601 and s.state.required_refund_id is None
    assert [call[0] for call in s.pipeline.mock_calls] == list(s.mocks)
    s.mocks['fetch_refund_resource_balances_for_update'].assert_called_once_with(
        connection=s.context.connection, user_id=42,
        resource_types=['diamond', 'gold', 'growth_material', 'gacha_ticket'])


@pytest.mark.parametrize('resource', ['diamond', 'gold', 'growth_material', 'gacha_ticket'])
def test_one_short_resource_prevents_the_whole_service_and_repeated_attempt(completing, resource):
    s = completing
    required = dict(diamond=60, gold=50, growth_material=3, gacha_ticket=2)
    balances = dict(s.payment.granted_resources)
    balances[resource] = required[resource] - 1
    s.mocks['fetch_refund_resource_balances_for_update'].return_value = balances
    assert s.run() is Outcome.INSUFFICIENT_RESOURCES
    assert s.plan.completion_attempted is True and s.plan.completion_succeeded is False
    s.mocks['complete_refund_with_connection'].assert_not_called()
    before, calls = memory(s), list(s.pipeline.mock_calls)
    # A later invocation and replenished balance do not invent a retry.
    s.mocks['fetch_refund_resource_balances_for_update'].return_value = dict(s.payment.granted_resources)
    assert s.run(s.plan.prepared_request.completion_candidate_at + timedelta(days=1)) is Outcome.SKIPPED
    assert memory(s) == before and s.pipeline.mock_calls == calls


def test_successful_plan_is_skipped_on_repeat_without_queries(completing):
    s = completing
    assert s.run() is Outcome.COMPLETED
    before, calls = memory(s), list(s.pipeline.mock_calls)
    assert s.run() is Outcome.SKIPPED
    assert memory(s) == before and s.pipeline.mock_calls == calls


def test_zero_recovery_still_calls_service_to_complete_request(completing):
    s = completing
    s.plan.prepared_request = replace(s.plan.prepared_request, amount_krw=1)
    s.saved['amount_krw'] = 1
    s.mocks['fetch_refund_payment_context'].return_value = replace(
        s.payment, granted_resources={'diamond': 1}, reserved_refund_amount_krw=1)
    s.mocks['fetch_refund_resource_balances_for_update'].return_value = {}
    assert s.run() is Outcome.COMPLETED
    assert s.mocks['fetch_refund_resource_balances_for_update'].call_args.kwargs['resource_types'] == []
    s.mocks['complete_refund_with_connection'].assert_called_once()


@pytest.mark.parametrize('dependency', [
    'fetch_analysis_refund_request_for_update', 'fetch_refund_payment_context',
    'calculate_refund_revoke_resources', 'fetch_refund_resource_balances_for_update',
    'complete_refund_with_connection',
])
@pytest.mark.parametrize('error_type', [ValueError, SQLAlchemyError])
def test_errors_are_propagated_without_a_business_failure_or_retry(completing, dependency, error_type):
    s = completing
    error = error_type('failure is not an insufficient-resource outcome')
    s.mocks[dependency].side_effect = error
    before = memory(s)
    with pytest.raises(error_type) as caught:
        s.run()
    assert caught.value is error and memory(s) == before
    assert s.mocks[dependency].call_count == 1


@pytest.mark.parametrize('failure', ['unregistered', 'equal_copy', 'other_user', 'duplicate_sequence', 'duplicate_refund'])
def test_plan_registration_and_ownership_are_validated(completing, failure):
    s = completing
    if failure == 'unregistered':
        s.state.refund_plans.clear()
    elif failure == 'equal_copy':
        s.plan = replace(s.plan)
    elif failure == 'other_user':
        s.plan.prepared_request = replace(s.plan.prepared_request, user_id=99)
    elif failure == 'duplicate_sequence':
        s.state.refund_plans.append(replace(s.plan, refund_id=602))
    else:
        s.state.refund_plans.append(replace(s.plan, plan_sequence=2))
    before = memory(s)
    with pytest.raises(ValueError):
        s.run()
    assert memory(s) == before and s.pipeline.mock_calls == []


@pytest.mark.parametrize('field', ['user_id', 'payment_id', 'amount_krw', 'refund_id', 'plan_sequence'])
@pytest.mark.parametrize('value', [0, -1, True, '501'])
def test_invalid_identifiers_and_amounts_fail_before_sql(completing, field, value):
    s = completing
    if field in {'refund_id', 'plan_sequence'}:
        setattr(s.plan, field, value)
    else:
        s.plan.prepared_request = replace(s.plan.prepared_request, **{field: value})
    before = memory(s)
    with pytest.raises(ValueError, match=field):
        s.run()
    assert memory(s) == before and s.pipeline.mock_calls == []


@pytest.mark.parametrize('field', ['as_of', 'requested_at', 'completion_candidate_at'])
@pytest.mark.parametrize('value', [datetime(2026, 9, 26), '2026-09-26'])
def test_naive_or_invalid_time_is_rejected_without_sql(completing, field, value):
    s = completing
    if field != 'as_of':
        s.plan.prepared_request = replace(s.plan.prepared_request, **{field: value})
    before = memory(s)
    with pytest.raises(ValueError, match=field):
        s.run(value) if field == 'as_of' else s.run()
    assert memory(s) == before and s.pipeline.mock_calls == []


def test_due_plan_without_saved_request_is_an_error(completing):
    s = completing
    s.plan.refund_id = None
    with pytest.raises(RuntimeError, match='saved refund_id'):
        s.run()
    assert not s.plan.completion_attempted and s.plan.completion_succeeded is None
    assert s.pipeline.mock_calls == []


@pytest.mark.parametrize('field,value', [
    ('requested_at', datetime(2026, 9, 25, tzinfo=GAME_TIMEZONE)),
    ('amount_krw', 599), ('reason', 'payment_error'),
])
def test_actual_request_must_match_original_plan(completing, field, value):
    s = completing
    s.saved[field] = value
    before = memory(s)
    with pytest.raises(ValueError, match='does not match'):
        s.run()
    assert memory(s) == before
    s.mocks['fetch_refund_payment_context'].assert_not_called()


@pytest.mark.parametrize('failure', ['candidate_before_request', 'request_before_payment',
                                      'attempt_flag', 'result_flag', 'required_ids'])
def test_inconsistent_time_or_memory_is_an_explicit_error(completing, failure):
    s = completing
    if failure == 'candidate_before_request':
        s.plan.prepared_request = replace(s.plan.prepared_request,
            completion_candidate_at=s.plan.prepared_request.requested_at - timedelta(microseconds=1))
    elif failure == 'request_before_payment':
        s.mocks['fetch_refund_payment_context'].return_value = replace(
            s.payment, paid_at=s.plan.prepared_request.requested_at + timedelta(microseconds=1))
    elif failure == 'attempt_flag':
        s.plan.completion_attempted = True
    elif failure == 'result_flag':
        s.plan.completion_succeeded = True
    else:
        s.plan.is_required = True
        s.state.required_payment_id = 501
        s.state.required_refund_id = 602
        s.context = replace(s.context, required_refund_source='additional')
    before = memory(s)
    with pytest.raises((ValueError, RuntimeError)):
        s.run()
    assert memory(s) == before
    s.mocks['complete_refund_with_connection'].assert_not_called()


@pytest.mark.parametrize('result', [None, True, 602, '601'])
def test_service_must_return_the_actual_planned_id_before_memory_success(completing, result):
    s = completing
    s.mocks['complete_refund_with_connection'].return_value = result
    before = memory(s)
    with pytest.raises(RuntimeError, match='completed refund ID'):
        s.run()
    assert memory(s) == before
