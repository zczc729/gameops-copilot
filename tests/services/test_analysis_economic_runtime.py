"""Only sealed source proofs may dispatch a completion; delivery is not success."""
from dataclasses import replace
from datetime import timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.models.analysis_refund_models import AnalysisRefundCompletionOutcome as Outcome
from src.services import data_generation_service as owner
from test_analysis_refund_completion import completing
from test_analysis_refund_gap_completion import gap


@pytest.fixture
def running(gap):
    g = gap
    g.runtime = owner._AnalysisEconomicRuntime(
        g.context.connection, g.context.user_profile.user_id,
        source_boundaries={"sessions": g.next.record["started_at"],
                           "mission_daily_and_refund_discovery": g.next.record["started_at"]},
        pending_completions=(g.plan,), previous_end=g.previous.record["ended_at"], input_closed=True)
    g.state.economic_runtime = g.runtime
    g.advance = lambda: owner._advance_analysis_economy(g.context, g.state, g.runtime)
    return g


@pytest.mark.parametrize("outcome", list(Outcome), ids=lambda value: value.value)
def test_one_delivery_preserves_real_outcome_flags_and_drains_without_retry(running, outcome):
    g, r = running, running.runtime
    if outcome is Outcome.SKIPPED:
        g.saved["status"] = "requested"
    elif outcome is Outcome.INSUFFICIENT_RESOURCES:
        g.mocks["fetch_refund_resource_balances_for_update"].return_value["gold"] = 0
    assert g.advance() == "progressed"
    assert r.completion_outcomes == {g.plan.plan_sequence: outcome}
    assert r.position.dispatched_completion_sequences == {g.plan.plan_sequence}
    assert r.position.last_processed_key.occurred_at is g.plan.prepared_request.completion_candidate_at
    assert r.position.last_processed_key.event_kind == "refund_completion"
    assert r.pending_completions == () and r.wait_reason is None and r.phase == "ready"
    assert g.plan.completion_attempted is (outcome is not Outcome.SKIPPED)
    assert g.plan.completion_succeeded is (
        None if outcome is Outcome.SKIPPED else outcome is Outcome.COMPLETED)
    before = list(g.pipeline.mock_calls)
    assert g.advance() == "drained" and g.advance() == "drained"
    assert g.pipeline.mock_calls == before
    assert g.state.actual_payment_count == 0 and g.state.required_refund_id == g.plan.refund_id


@pytest.mark.parametrize("case,reason", [
    ("missing", "request_only_unproven_position"),
    ("unknown", "request_only_unproven_position"),
    ("earlier-source", "request_only_unproven_position"),
    ("boundary-tie", "request_only_unproven_position"),
    ("last-tie", "request_only_unproven_position"),
    ("no-lower-bound", "gap_boundary_unconfirmed"),
    ("lower-bound-tie", "request_only_same_time"),
    ("no-candidate", "completion_candidate_unconfirmed"),
])
def test_unproved_inputs_wait_without_queries_consumption_or_false_drain(running, case, reason):
    g, r = running, running.runtime
    candidate = g.plan.prepared_request.completion_candidate_at
    if case == "missing": r.source_boundaries.clear()
    elif case == "unknown": r.source_boundaries["mission"] = None
    elif case == "earlier-source": r.source_boundaries["mission"] = candidate - timedelta(microseconds=1)
    elif case == "boundary-tie": r.source_boundaries["mission"] = candidate
    elif case == "last-tie":
        r.position.last_processed_key = owner._AnalysisEconomicEventKey(candidate, "mission", 0, g.previous)
    elif case == "no-lower-bound": r.previous_end = None
    elif case == "lower-bound-tie": r.previous_end = candidate
    else: g.plan.prepared_request = replace(g.plan.prepared_request, completion_candidate_at=None)
    original_pending = r.pending_completions
    assert g.advance() == "wait" and r.wait_reason == reason
    assert r.pending_completions is original_pending and r.phase == "ready"
    assert g.pipeline.mock_calls == []
    assert not r.position.dispatched_completion_sequences and not r.completion_outcomes
    assert not g.plan.completion_attempted


def test_known_before_is_minimum_of_all_proofs_using_absolute_time_and_original_reference(running):
    g, r = running, running.runtime
    candidate = g.plan.prepared_request.completion_candidate_at
    earliest = (candidate + timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=-5)))
    r.source_boundaries["mission"] = earliest
    r.position.known_before = candidate + timedelta(days=100)  # Never inherit an old, wider proof.
    assert g.advance() == "progressed"
    assert r.position.known_before is earliest


@pytest.mark.parametrize("closed", [False, True])
def test_no_candidates_is_not_input_closure(running, closed):
    g, r = running, running.runtime
    r.pending_completions, r.input_closed = (), closed
    assert g.advance() == ("drained" if closed else "wait")
    assert r.wait_reason == (None if closed else "economic_input_open")
    assert r.position.known_before is None and g.pipeline.mock_calls == []


@pytest.mark.parametrize("cursor_name", ["stage_cursor", "timeline_cursor"])
def test_live_session_cursors_are_referenced_without_activating_unsealed_session_economy(running, cursor_name):
    g, r = running, running.runtime
    cursor = Mock()
    setattr(r, cursor_name, cursor)
    assert g.advance() == "wait" and r.wait_reason == "session_internal_sources_unsealed"
    assert getattr(r, cursor_name) is cursor and cursor.mock_calls == []
    assert r.pending_completions == (g.plan,) and g.pipeline.mock_calls == []


def test_equal_time_completion_sources_require_closed_input_before_d2_order(running):
    g, r = running, running.runtime
    second = replace(g.plan, plan_sequence=g.plan.plan_sequence + 1)
    g.state.refund_plans.append(second)
    r.pending_completions = (second, g.plan)
    r.source_boundaries["mission"] = None
    assert g.advance() == "wait" and r.wait_reason == "d2_input_open"
    assert r.pending_completions == (second, g.plan) and g.pipeline.mock_calls == []


def test_past_completion_is_an_error_without_silent_rebasing_or_ledger_queries(running):
    g, r = running, running.runtime
    r.position.last_processed_key = owner._AnalysisEconomicEventKey(
        g.plan.prepared_request.completion_candidate_at + timedelta(microseconds=1), "payment", 1, g.previous)
    with pytest.raises(ValueError, match="must not precede"):
        g.advance()
    assert r.phase == "failed" and not r.position.dispatched_completion_sequences
    assert g.pipeline.mock_calls == []


@pytest.mark.parametrize("fault", ["ledger", "service"])
def test_database_errors_propagate_and_fail_runtime_without_retry_or_consuming_pending_input(running, fault):
    g, r = running, running.runtime
    error = SQLAlchemyError("database failed")
    if fault == "ledger": g.latest.side_effect = error
    else: g.mocks["complete_refund_with_connection"].side_effect = error
    with pytest.raises(SQLAlchemyError) as caught: g.advance()
    assert caught.value is error and r.phase == "failed"
    assert r.pending_completions == (g.plan,)
    assert r.position.last_processed_key is None and not r.position.dispatched_completion_sequences
    assert not r.completion_outcomes and not g.plan.completion_attempted
    before = list(g.pipeline.mock_calls)
    with pytest.raises(RuntimeError, match="cannot resume"): g.advance()
    assert g.pipeline.mock_calls == before


@pytest.mark.parametrize("resource_time", [0, 1], ids=["same-time", "future"])
def test_original_inclusive_ledger_guard_is_reused(running, resource_time):
    g, r = running, running.runtime
    g.latest.return_value = {"stamina": g.plan.prepared_request.completion_candidate_at + timedelta(microseconds=resource_time)}
    assert g.advance() == "wait" and r.wait_reason == "request_only_database_frontier"
    assert [call[0] for call in g.pipeline.mock_calls] == ["latest"]
    assert not g.plan.completion_attempted and r.pending_completions == (g.plan,)


def test_unapproved_delivery_is_cached_across_adapters_without_marking_a_completion_attempt(gap):
    g = gap
    g.saved["status"] = "requested"
    assert g.run_gap() == "request_only_saved_request_not_approved"
    r = g.state.economic_runtime
    before = list(g.pipeline.mock_calls)
    result = owner._run_analysis_refund_gap_economy(g.context, g.state, g.plan,
        g.previous.record["ended_at"], g.next.record["started_at"], "cross_day_sessions")
    assert result == "request_only_saved_request_not_approved" and g.pipeline.mock_calls == before
    assert r.completion_outcomes[g.plan.plan_sequence] is Outcome.SKIPPED
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None


@pytest.mark.parametrize("mismatch", ["connection", "user", "state"])
def test_runtime_cannot_be_shared_with_another_owner(running, mismatch):
    g, r = running, running.runtime
    context, state = g.context, g.state
    if mismatch == "connection": context = replace(context, connection=Mock(spec=Connection))
    elif mismatch == "user": context = replace(context, user_profile=replace(context.user_profile, user_id=99))
    else: state = owner._AnalysisPeriodState()
    with pytest.raises(RuntimeError, match="must belong"):
        owner._advance_analysis_economy(context, state, r)
    assert r.phase == "ready" and g.pipeline.mock_calls == []


def test_runtime_defaults_are_user_local_and_keep_existing_cursor_position_and_plan_references(running):
    g, r = running, running.runtime
    other = owner._AnalysisEconomicRuntime(g.context.connection, 99)
    assert r.position is not other.position
    assert r.source_boundaries is not other.source_boundaries
    assert r.completion_outcomes is not other.completion_outcomes
    assert r.position.dispatched_completion_sequences is not other.position.dispatched_completion_sequences
    assert r.pending_completions[0] is g.plan and r.connection is g.context.connection


@pytest.mark.parametrize("handled", [False, True])
def test_reentry_cannot_dispatch_twice_and_uncaught_failure_is_not_retried(running, handled):
    g, r = running, running.runtime
    def service(**kwargs):
        if handled:
            with pytest.raises(RuntimeError, match="executing"):
                g.advance()
            return g.plan.refund_id
        g.advance()
    g.mocks["complete_refund_with_connection"].side_effect = service
    if handled:
        assert g.advance() == "progressed" and r.phase == "ready"
        assert r.position.dispatched_completion_sequences == {g.plan.plan_sequence}
    else:
        with pytest.raises(RuntimeError, match="executing"): g.advance()
        assert r.phase == "failed" and not r.position.dispatched_completion_sequences
        assert not g.plan.completion_attempted
    g.mocks["complete_refund_with_connection"].assert_called_once()


def test_source_failure_never_constructs_a_runtime_or_reaches_economic_dispatch(gap, monkeypatch):
    g = gap
    g.daily.mission_reward_ticket = None
    dispatch = Mock(side_effect=AssertionError("source proof must precede runtime dispatch"))
    monkeypatch.setattr(owner, "_advance_analysis_economy", dispatch)
    assert g.run_gap() == "request_only_unresolved_mission" and g.state.economic_runtime is None
    dispatch.assert_not_called()
    assert g.pipeline.mock_calls == []
