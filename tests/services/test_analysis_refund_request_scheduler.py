import random
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as owner


@pytest.fixture
def scheduling(monkeypatch):
    context = owner._AnalysisPeriodContext(
        connection=Mock(spec=Connection), user_profile=SessionUserProfile(42, 'ios', 'normal', .8, 1729),
        start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
        stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={}, game_versions=[],
        incident_rule={}, behavior_probabilities={}, next_day_login_penalty_pp={},
        rng=Mock(spec=random.Random, wraps=random.Random(1729)),
    )
    state = owner._AnalysisPeriodState()
    service = Mock(side_effect=range(601, 620))
    helper = Mock(wraps=owner._save_analysis_refund_request_if_due)
    monkeypatch.setattr(owner, 'save_prepared_refund_request_with_connection', service)
    monkeypatch.setattr(owner, '_save_analysis_refund_request_if_due', helper)
    global_state = random.getstate()

    def plan(at, sequence):
        value = PlannedAnalysisRefund(PreparedRefundRequest(
            user_id=42, payment_id=501, refund_source='additional', reason='purchase_regret',
            amount_krw=100, requested_at=at, review_status='requested', completion_candidate_at=None,
        ), plan_sequence=sequence)
        state.refund_plans.append(value)
        return value

    yield SimpleNamespace(context=context, state=state, service=service, helper=helper, plan=plan)
    assert context.connection.mock_calls == [] and context.rng.mock_calls == []
    assert random.getstate() == global_state


def at(day=26, hour=12):
    return datetime(2026, 9, day, hour, tzinfo=GAME_TIMEZONE)


def test_empty_state_performs_no_queries_or_saves(scheduling):
    s = scheduling
    assert owner._run_due_analysis_refund_requests(s.context, s.state, at()) == 0
    s.helper.assert_not_called()
    s.service.assert_not_called()


def test_future_exact_due_and_duplicate_calls(scheduling):
    s = scheduling
    plan = s.plan(at(), 1)
    assert owner._run_due_analysis_refund_requests(s.context, s.state, at() - timedelta(microseconds=1)) == 0
    assert plan.refund_id is None
    s.helper.assert_not_called()
    assert owner._run_due_analysis_refund_requests(s.context, s.state, at().astimezone(timezone.utc)) == 1
    assert plan.refund_id == 601
    assert owner._run_due_analysis_refund_requests(s.context, s.state, at() + timedelta(days=1)) == 0
    s.service.assert_called_once_with(connection=s.context.connection, prepared_request=plan.prepared_request)


def test_requests_sort_by_instant_then_sequence_without_reordering_inventory(scheduling):
    s = scheduling
    later = s.plan(at(hour=15), 1)
    tie_second = s.plan(at(), 4)
    tie_first = s.plan(at().astimezone(timezone.utc), 2)
    future = s.plan(at(day=27), 3)
    inventory = s.state.refund_plans.copy()

    assert owner._run_due_analysis_refund_requests(s.context, s.state, at(hour=18)) == 3

    assert s.helper.call_args_list == [
        call(s.context, s.state, plan, at(hour=18)) for plan in (tie_first, tie_second, later)
    ]
    assert s.state.refund_plans == inventory
    assert [plan.refund_id for plan in (tie_first, tie_second, later, future)] == [601, 602, 603, None]


def test_kst_boundaries_are_inclusive_and_outside_requests_are_not_shifted(scheduling):
    s = scheduling
    start = datetime.combine(s.context.start_date, time.min, tzinfo=GAME_TIMEZONE)
    limit = datetime.combine(s.context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    before = s.plan(start - timedelta(microseconds=1), 1)
    first = s.plan(start, 2)
    last = s.plan(limit, 3)
    after = s.plan(limit + timedelta(microseconds=1), 4)
    assert owner._run_due_analysis_refund_requests(s.context, s.state, start - timedelta(microseconds=1)) == 0

    assert owner._run_due_analysis_refund_requests(s.context, s.state, limit + timedelta(days=1)) == 2

    assert s.helper.call_args_list == [call(s.context, s.state, plan, limit) for plan in (first, last)]
    assert before.refund_id is after.refund_id is None
    assert before.prepared_request.requested_at == start - timedelta(microseconds=1)
    assert after.prepared_request.requested_at == limit + timedelta(microseconds=1)


@pytest.mark.parametrize('until', [datetime(2026, 9, 26), '2026-09-26', None])
def test_invalid_until_is_rejected_before_saving(scheduling, until):
    s = scheduling
    with pytest.raises(ValueError, match='until must be a timezone-aware datetime'):
        owner._run_due_analysis_refund_requests(s.context, s.state, until)
    s.helper.assert_not_called()


@pytest.mark.parametrize('failure', ['naive_request', 'duplicate_sequence', 'zero_sequence'])
def test_invalid_pending_plans_fail_before_any_save(scheduling, failure):
    s = scheduling
    first = s.plan(at(), 1)
    second = s.plan(at(), 2)
    if failure == 'naive_request':
        second.prepared_request = replace(second.prepared_request, requested_at=at().replace(tzinfo=None))
    else:
        second.plan_sequence = 1 if failure == 'duplicate_sequence' else 0
    with pytest.raises(ValueError):
        owner._run_due_analysis_refund_requests(s.context, s.state, at())
    assert first.refund_id is second.refund_id is None
    s.helper.assert_not_called()


def test_save_error_propagates_without_retry_or_processing_later_requests(scheduling):
    s = scheduling
    first = s.plan(at(), 1)
    later = s.plan(at(hour=13), 2)
    s.service.side_effect = SQLAlchemyError('request save failed')
    with pytest.raises(SQLAlchemyError, match='request save failed'):
        owner._run_due_analysis_refund_requests(s.context, s.state, at(hour=18))
    assert first.refund_id is later.refund_id is None
    assert s.service.call_count == s.helper.call_count == 1
