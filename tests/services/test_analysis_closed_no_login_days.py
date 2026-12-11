"""A cumulative owner proof is tied to one unchanged economic anchor, not a datetime shortcut."""
from datetime import timedelta

import pytest

from src.services import data_generation_service as owner
from test_analysis_cross_day_refund_sources import sources, inputs


def closed_first_day(g):
    g.state.event_plans[g.day] = owner._DailyAnalysisEventPlan()
    assert owner._check_analysis_no_login_day_activity_sources(g.context, g.state, g.day, ()) is None
    g.state.no_login_day_closure = owner._AnalysisNoLoginDayClosure(
        g.day, g.state.last_completed_session_economy, len(g.state.actual_session_timings))
    g.day += timedelta(days=1)
    g.state.event_plans[g.day] = owner._DailyAnalysisEventPlan()


def test_successor_day_uses_constant_prefix_evidence_without_rescanning_history(sources):
    g = sources
    closed_first_day(g)
    class NoHistoryScan(dict):
        def values(self): raise AssertionError("must not rescan all previous plans")
        def items(self): raise AssertionError("must not rescan all previous plans")
    g.state.event_plans = NoHistoryScan(g.state.event_plans)
    rng, sql = g.context.rng._mock_wraps.getstate(), list(g.context.connection.mock_calls)
    for _ in range(3):
        assert owner._check_analysis_no_login_day_activity_sources(g.context, g.state, g.day, ()) is None
        assert g.state.no_login_day_closure.closed_through == g.day-timedelta(days=1)
    assert g.context.connection.mock_calls == sql and g.context.rng._mock_wraps.getstate() == rng


@pytest.mark.parametrize("fault,reason", [
    ("skipped-date", "no_login_day_time_window_invalid"),
    ("snapshot", "economy_snapshot_mismatch"),
    ("activity", "economy_snapshot_mismatch"),
    ("pending-crash", "crash_history_present"),
    ("pending-reconnect", "reconnection_possible"),
    ("mission", "unresolved_mission_source"),
    ("mission-boolean", "unresolved_mission_source"),
    ("daily", "unresolved_daily_action_source"),
    ("session-queue", "initial_session_queue_not_empty"),
])
def test_successor_cannot_invent_missing_closures_or_ignore_new_sources(sources, fault, reason):
    g = sources
    closed_first_day(g)
    initial = ()
    if fault == "skipped-date":
        g.day += timedelta(days=1)
        g.state.event_plans[g.day] = owner._DailyAnalysisEventPlan()
    elif fault == "snapshot": g.state.last_completed_session_economy = (8, g.state.last_session_ended_at)
    elif fault == "activity": g.state.actual_session_timings.append(owner._analysis_session_timing(g.queue[0]))
    elif fault == "pending-crash": g.state.pending_crash_effects = (1, g.state.last_session_ended_at)
    elif fault == "pending-reconnect": g.state.pending_reconnections[g.day] = g.queue
    elif fault == "mission": g.state.event_plans[g.day].mission_reward_ticket = 1
    elif fault == "mission-boolean": g.state.event_plans[g.day].mission_reward_ticket = False
    elif fault == "daily": g.state.event_plans[g.day].gacha_session = g.queue[0]
    elif fault == "session-queue": initial = tuple(g.queue)
    before = inputs(g)
    assert owner._check_analysis_no_login_day_activity_sources(g.context, g.state, g.day, initial) == reason
    assert inputs(g) == before


def test_user_state_does_not_share_day_closure_or_reconnection_references(sources):
    g = sources
    closed_first_day(g)
    other = owner._AnalysisPeriodState()
    assert other.no_login_day_closure is other.last_completed_session is other.resolved_reconnection is None
    assert g.state.no_login_day_closure.session_economy is g.state.last_completed_session_economy
