"""Only a proved, closed same-runner Session gap may dispatch completion."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from src.models.analysis_refund_models import AnalysisRefundCompletionOutcome as Outcome
from src.services import data_generation_service as owner
from test_analysis_refund_completion import completing


@pytest.fixture
def gap(completing, monkeypatch):
    g = completing
    g.context = replace(g.context, required_refund_source="payment_error")
    g.plan.prepared_request = replace(g.plan.prepared_request, refund_source="payment_error", reason="payment_error")
    g.plan.is_required = True
    g.saved["reason"] = "payment_error"
    g.payment = replace(g.payment, product_type="diamond", product_code="DIAMOND_SMALL")
    g.mocks["fetch_refund_payment_context"].return_value = g.payment
    candidate = g.plan.prepared_request.completion_candidate_at
    def session(start, inserted=False):
        return owner._PlannedAnalysisSession(dict(user_id=42, started_at=start,
            ended_at=start + timedelta(minutes=20), end_reason="logout"), session_id=7 if inserted else None)
    g.previous = session(candidate - timedelta(hours=1), True)
    g.next = session(candidate + timedelta(hours=1))
    g.remaining = []
    g.state.required_payment_id = g.plan.prepared_request.payment_id
    g.state.required_refund_id = g.plan.refund_id
    g.state.required_refund_prepared_payment_sequence = 1
    g.state.actual_session_timings = [owner._analysis_session_timing(g.previous)]
    g.state.last_session_ended_at = g.previous.record["ended_at"]
    g.day = candidate.date()
    g.daily = owner._DailyAnalysisEventPlan(mission_reward_ticket=0,
        growth_session=g.previous, growth_processed=True, gacha_session=g.previous, gacha_processed=True)
    g.state.event_plans[g.day] = g.daily
    g.latest = Mock(return_value={"diamond": g.payment.paid_at, "gold": g.previous.record["ended_at"]})
    monkeypatch.setattr(owner, "fetch_latest_timeline_resource_times", g.latest)
    g.pipeline.attach_mock(g.latest, "latest")
    g.run_gap = lambda: owner._run_analysis_refund_completion_between_sessions(
        g.context, g.state, g.previous, [g.next] + g.remaining)
    return g


@pytest.mark.parametrize("enough,expected", [(True, "completed"), (False, "insufficient_resources")])
def test_safe_gap_uses_existing_locked_helper_original_candidate_and_single_attempt(gap, enough, expected):
    g = gap
    if not enough: g.mocks["fetch_refund_resource_balances_for_update"].return_value["gold"] = 0
    candidate = g.plan.prepared_request.completion_candidate_at
    assert g.run_gap() == expected
    assert g.plan.completion_attempted and g.plan.completion_succeeded is enough
    assert g.latest.call_args.args == (g.context.connection, 42,
        ["diamond", "gold", "growth_material", "gacha_ticket", "stamina"])
    assert g.pipeline.mock_calls[0][0] == "latest"
    if enough:
        g.mocks["complete_refund_with_connection"].assert_called_once_with(
            connection=g.context.connection, refund_id=g.plan.refund_id, completed_at=candidate)
    else: g.mocks["complete_refund_with_connection"].assert_not_called()
    before = list(g.pipeline.mock_calls)
    assert g.run_gap() == "skipped_already_attempted"
    assert g.pipeline.mock_calls == before


CASES = [
    ("no-plan", "skipped_no_plan"), ("multiple", "request_only_multiple_plans"),
    ("no-candidate", "skipped_no_candidate"), ("future", "skipped_not_due"),
    ("past", "request_only_past_candidate"), ("previous-tie", "request_only_same_time"),
    ("next-tie", "request_only_same_time"), ("outside-period", "request_only_outside_period"),
    ("cross-date", "request_only_session_scope"), ("crash", "request_only_session_scope"),
    ("reconnect", "request_only_session_scope"), ("records-open", "request_only_unclosed_session"),
    ("payment-plans-open", "request_only_unclosed_session"), ("timing-open", "request_only_unclosed_session"),
    ("history-empty", "request_only_unclosed_session"), ("next-inserted", "request_only_future_session_frontier"),
    ("next-prepared", "request_only_future_session_frontier"), ("pending-reconnect", "request_only_future_session_frontier"),
    ("unknown-mission", "request_only_unresolved_mission"), ("past-mission", "request_only_unresolved_mission"),
    ("gap-mission", "request_only_unresolved_mission"), ("growth-open", "request_only_unclosed_daily_action"),
    ("gacha-open", "request_only_unclosed_daily_action"), ("source-open", "request_only_unsealed_refund_source"),
    ("payment-unconfirmed", "request_only_unsealed_refund_source"), ("sequence-open", "request_only_unsealed_refund_source"),
    ("request-missing", "request_only_request_not_saved"), ("not-approved", "request_only_not_approved"),
    ("request-after-completion", "request_only_request_time"), ("ledger-tie", "request_only_database_frontier"),
    ("future-ledger", "request_only_database_frontier"),
]


@pytest.mark.parametrize("case,expected", CASES, ids=[row[0] for row in CASES])
def test_unproved_paths_are_request_only_without_attempt_flags_or_completion_sql(gap, case, expected):
    g = gap
    r = g.plan.prepared_request
    if case == "no-plan": g.state.refund_plans = []
    elif case == "multiple": g.state.refund_plans.append(replace(g.plan, plan_sequence=2))
    elif case == "no-candidate": g.plan.prepared_request = replace(r, completion_candidate_at=None)
    elif case == "future": g.plan.prepared_request = replace(r, completion_candidate_at=g.next.record["ended_at"])
    elif case == "past": g.plan.prepared_request = replace(r, completion_candidate_at=g.previous.record["ended_at"] - timedelta(microseconds=1))
    elif case == "previous-tie": g.plan.prepared_request = replace(r, completion_candidate_at=g.previous.record["ended_at"])
    elif case == "next-tie": g.plan.prepared_request = replace(r, completion_candidate_at=g.next.record["started_at"])
    elif case == "outside-period": g.context = replace(g.context, start_date=g.day + timedelta(days=1))
    elif case == "cross-date": g.previous.record["started_at"] -= timedelta(days=1)
    elif case == "crash": g.previous.record["end_reason"] = "crash"
    elif case == "reconnect": g.next.reconnect_crash_event_id = 99
    elif case == "records-open": g.previous.stage_records = Mock()
    elif case == "payment-plans-open": g.previous.prepared_payments = (Mock(),)
    elif case == "timing-open": g.state.last_session_ended_at = None
    elif case == "history-empty": g.state.actual_session_timings.clear()
    elif case == "next-inserted": g.next.session_id = 8
    elif case == "next-prepared": g.next.prepared_payments = (Mock(),)
    elif case == "pending-reconnect":
        hidden = owner._PlannedAnalysisSession(dict(started_at=r.completion_candidate_at,
            ended_at=r.completion_candidate_at + timedelta(minutes=1)))
        g.state.pending_reconnections[g.day] = [hidden]
    elif case == "unknown-mission": g.daily.mission_reward_ticket = None
    elif case == "past-mission":
        g.daily.mission_reward_ticket = 1
        g.daily.mission_session, g.daily.mission_completed_at = g.previous, g.previous.record["started_at"]
    elif case == "gap-mission":
        g.daily.mission_reward_ticket = 1
        g.daily.mission_session, g.daily.mission_completed_at = g.next, r.completion_candidate_at
    elif case == "growth-open": g.daily.growth_processed = False
    elif case == "gacha-open": g.daily.gacha_processed = False
    elif case == "source-open": g.context = replace(g.context, required_refund_source=None)
    elif case == "payment-unconfirmed": g.state.required_payment_id = None
    elif case == "sequence-open": g.state.required_refund_prepared_payment_sequence = None
    elif case == "request-missing": g.plan.refund_id = g.state.required_refund_id = None
    elif case == "not-approved": g.plan.prepared_request = replace(r, review_status="requested")
    elif case == "request-after-completion": g.plan.prepared_request = replace(r, requested_at=r.completion_candidate_at + timedelta(microseconds=1))
    elif case == "ledger-tie": g.latest.return_value = {"stamina": r.completion_candidate_at}
    elif case == "future-ledger": g.latest.return_value = {"gacha_ticket": g.next.record["started_at"]}
    assert g.run_gap() == expected
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None
    g.mocks["complete_refund_with_connection"].assert_not_called()
    g.mocks["fetch_analysis_refund_request_for_update"].assert_not_called()


def test_future_mission_and_exhausted_empty_day_do_not_fake_a_gap_event(gap):
    g = gap
    g.daily.mission_reward_ticket = 1
    g.daily.mission_session, g.daily.mission_completed_at = g.next, g.next.record["started_at"] + timedelta(minutes=1)
    g.daily.growth_session = g.daily.gacha_session = g.next
    g.daily.growth_processed = g.daily.gacha_processed = False
    g.state.event_plans[g.day - timedelta(days=1)] = owner._DailyAnalysisEventPlan()
    g.state.event_plans[g.day + timedelta(days=1)] = owner._DailyAnalysisEventPlan()
    assert g.run_gap() == "completed"


def test_skipped_saved_request_is_due_but_not_consumed_or_recorded_as_insufficient(gap):
    g = gap
    g.saved["status"] = "requested"
    assert g.run_gap() == "request_only_saved_request_not_approved"
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None
    g.mocks["complete_refund_with_connection"].assert_not_called()
    g.mocks["fetch_analysis_refund_request_for_update"].assert_called_once()


def test_known_before_is_constructed_only_after_proof_not_from_a_session_time_alone(gap, monkeypatch):
    create = Mock(wraps=owner._AnalysisEconomicExecutionPosition)
    select = Mock(wraps=owner._select_next_analysis_economic_event)
    monkeypatch.setattr(owner, "_AnalysisEconomicExecutionPosition", create)
    monkeypatch.setattr(owner, "_select_next_analysis_economic_event", select)
    gap.daily.mission_reward_ticket = None
    assert gap.run_gap() == "request_only_unresolved_mission"
    create.assert_not_called()
    gap.daily.mission_reward_ticket = 0
    assert gap.run_gap() == "completed"
    create.assert_called_once_with(known_before=gap.next.record["started_at"])
    position, timeline_key, completion_key = select.call_args.args
    assert timeline_key is None and position.last_processed_key is None
    assert completion_key.occurred_at is gap.plan.prepared_request.completion_candidate_at
    assert completion_key.source_order == gap.plan.plan_sequence


@pytest.mark.parametrize("failure", ["frontier", "service"])
def test_real_errors_propagate_without_success_or_insufficiency(gap, failure):
    error = SQLAlchemyError("database failed")
    if failure == "frontier": gap.latest.side_effect = error
    else: gap.mocks["complete_refund_with_connection"].side_effect = error
    with pytest.raises(SQLAlchemyError) as caught: gap.run_gap()
    assert caught.value is error
    assert not gap.plan.completion_attempted and gap.plan.completion_succeeded is None


@pytest.mark.parametrize("failure", [False, True])
def test_runner_requests_then_completes_before_next_execute_and_never_retries_skipped(gap, monkeypatch, failure):
    g = gap
    g.previous.session_id = None
    g.state.actual_session_timings.clear()
    g.state.last_session_ended_at = None
    trace = []
    monkeypatch.setattr(owner, "_refresh_daily_event_plan", Mock())
    monkeypatch.setattr(owner, "_run_due_analysis_refund_requests", lambda c, s, at: trace.append(("requests", at)))
    def execute(c, state, session):
        trace.append(("execute", session))
        session.session_id = 7 + len(state.actual_session_timings)
        state.actual_session_timings.append(owner._analysis_session_timing(session))
        state.last_session_ended_at = session.record["ended_at"]
        return SimpleNamespace(), None
    monkeypatch.setattr(owner, "_execute_analysis_session", execute)
    monkeypatch.setattr(owner, "_save_analysis_session_events", lambda c, s, session, r: trace.append(("saved", session)))
    original = owner._run_analysis_refund_completion_between_sessions
    def complete(c, s, previous, future):
        trace.append(("complete", previous))
        if failure: raise SQLAlchemyError("completion failed")
        return original(c, s, previous, future)
    monkeypatch.setattr(owner, "_run_analysis_refund_completion_between_sessions", complete)
    if failure:
        with pytest.raises(SQLAlchemyError): owner._run_daily_analysis_sessions(g.context, g.state, g.day, [g.previous, g.next])
        assert g.next.session_id is None
    else:
        owner._run_daily_analysis_sessions(g.context, g.state, g.day, [g.previous, g.next])
        assert g.plan.completion_succeeded is True
    names = [item[0] for item in trace]
    assert names[:6] == ["requests", "execute", "saved", "requests", "requests", "complete"]
    if not failure: assert names[6:] == ["execute", "saved", "requests"]
