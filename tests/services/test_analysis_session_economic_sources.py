"""A ready queue is not enough: Mission, old economics and refund discovery must close."""
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import pytest

from src.services import data_generation_service as owner
from test_analysis_refund_completion import completing
from test_analysis_refund_gap_completion import gap


@pytest.fixture
def session_sources(gap):
    g = gap
    candidate = g.plan.prepared_request.completion_candidate_at
    g.current = owner._PlannedAnalysisSession(dict(user_id=42, started_at=candidate-timedelta(seconds=40),
        ended_at=candidate+timedelta(minutes=10), end_reason="logout"))
    g.queue = [g.current]
    g.state.last_completed_session_economy = (g.previous.session_id, g.previous.record["ended_at"])
    g.state.required_refund_session_id = g.previous.session_id
    g.daily = owner._DailyAnalysisEventPlan(mission_reward_ticket=0, growth_session=g.current, gacha_session=g.current)
    g.state.event_plans[g.day] = g.daily
    g.prepare_session = lambda: owner._prepare_analysis_session_economy(g.context, g.state, g.current, g.queue)
    return g


def test_actual_owner_style_sources_only_open_runtime_and_do_not_claim_unprepared_battle_boundary(session_sources):
    g = session_sources
    assert g.prepare_session() is None
    runtime = g.state.economic_runtime
    assert runtime.active_session is g.current and runtime.pending_completions == (g.plan,)
    assert runtime.pending_completions[0] is g.plan and runtime.position.known_before is None
    assert runtime.source_boundaries["stage_and_crash"] is None
    assert runtime.source_boundaries["payment_and_refund_discovery"] is None
    assert runtime.stage_cursor is runtime.timeline_cursor is runtime.stage_storage is None
    assert not runtime.input_closed and g.pipeline.mock_calls == []


@pytest.mark.parametrize("case,reason", [
    ("snapshot", "request_only_unclosed_session"),
    ("timing", "request_only_unclosed_session"),
    ("crash", "request_only_crash_history"),
    ("reconnect", "request_only_reconnection_source"),
    ("inserted", "request_only_session_queue_unsealed"),
    ("overlap", "request_only_session_queue_unsealed"),
    ("midnight", None),  # A2 now admits the Session, without claiming its unentered date.
    ("mission-unknown", "request_only_unresolved_mission"),
    ("mission-positive", "request_only_unresolved_mission"),
    ("daily-missing", "request_only_unclosed_daily_action"),
    ("fallback", "request_only_unsealed_refund_source"),
    ("multiple", "request_only_multiple_or_unsealed_plans"),
    ("request-missing", "request_only_request_not_saved"),
    ("candidate-end", "request_only_session_candidate_outside"),
])
def test_unclosed_sources_block_without_creating_runtime_sql_rng_or_attempt_flags(session_sources, case, reason):
    g = session_sources
    if case == "snapshot": g.state.last_completed_session_economy = None
    elif case == "timing": g.state.last_session_ended_at = None
    elif case == "crash": g.state.stopped_dates.add(g.day)
    elif case == "reconnect": g.state.pending_reconnections[g.day] = [g.current]
    elif case == "inserted": g.current.session_id = 8
    elif case == "overlap": g.queue.append(owner._PlannedAnalysisSession(dict(g.current.record)))
    elif case == "midnight": g.current.record["ended_at"] += timedelta(days=1)
    elif case == "mission-unknown": g.daily.mission_reward_ticket = None
    elif case == "mission-positive": g.daily.mission_reward_ticket = 1
    elif case == "daily-missing": g.daily.gacha_session = None
    elif case == "fallback": g.state.required_payment_id = None
    elif case == "multiple": g.state.refund_plans.append(replace(g.plan, plan_sequence=2))
    elif case == "request-missing": g.plan.refund_id = g.state.required_refund_id = None
    else: g.current.record["ended_at"] = g.plan.prepared_request.completion_candidate_at
    assert g.prepare_session() == reason
    if reason is None:
        assert g.state.economic_runtime.active_session is g.current
        assert g.state.economic_runtime.mission_activity_at == g.current.record["started_at"]
        assert g.state.economic_runtime.position.known_before is None
    else:
        assert g.state.economic_runtime is None
    assert g.pipeline.mock_calls == []
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None


def test_saved_additional_request_does_not_enable_additional_probability_or_required_fallback(session_sources):
    g = session_sources
    g.context = replace(g.context, required_refund_source=None)
    g.plan.is_required = False
    g.plan.prepared_request = replace(g.plan.prepared_request, refund_source="additional")
    g.state.required_payment_id = g.state.required_refund_id = None
    g.state.required_refund_prepared_payment_sequence = g.state.required_refund_session_id = None
    g.state.actual_payment_count = 1
    assert g.prepare_session() is None
    assert g.state.economic_runtime.pending_completions == (g.plan,)
    assert g.state.actual_payment_count == 1 and g.pipeline.mock_calls == []


def test_already_delivered_unapproved_request_is_not_retried_inside_a_session(session_sources):
    g = session_sources
    runtime = owner._AnalysisEconomicRuntime(g.context.connection, 42)
    runtime.position.dispatched_completion_sequences.add(g.plan.plan_sequence)
    g.state.economic_runtime = runtime
    assert g.prepare_session() == "skipped_already_dispatched"
    assert runtime.active_session is None and g.pipeline.mock_calls == []


def test_attached_cursor_without_source_proof_still_waits_in_common_coordinator(session_sources):
    g = session_sources
    assert g.prepare_session() is None
    runtime = g.state.economic_runtime
    runtime.stage_cursor = Mock()
    assert owner._advance_analysis_economy(g.context, g.state, runtime) == "wait"
    assert runtime.wait_reason == "session_internal_sources_unsealed" and g.pipeline.mock_calls == []
