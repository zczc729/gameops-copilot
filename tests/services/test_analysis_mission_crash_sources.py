"""Source proofs describe unknown input, separately from published unexecuted events."""
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import pytest

from src.services import data_generation_service as owner
from test_analysis_refund_completion import completing
from test_analysis_refund_gap_completion import gap
from test_analysis_session_economic_sources import session_sources


@pytest.mark.parametrize("kind,known,events", [
    ("unplanned", False, 0), ("zero", True, 0), ("saved", True, 0),
    ("survives", True, 1), ("later", True, 0), ("cancelled-unresolved", False, 0),
])
def test_mission_state_distinguishes_known_prefix_absence_and_unexecuted_input(session_sources, kind, known, events):
    g = session_sources
    if kind == "unplanned":
        assert g.prepare_session() is None
        g.daily.mission_reward_ticket = None
    elif kind == "cancelled-unresolved":
        assert g.prepare_session() is None
        g.daily.mission_reward_ticket = 1
        g.daily.mission_session = None
    else:
        if kind != "zero":
            g.daily.mission_reward_ticket = 1
            g.daily.mission_session = g.current
            g.daily.mission_completed_at = g.current.record["started_at"]+timedelta(seconds=600 if kind == "later" else 10)
            if kind == "saved": g.daily.mission_saved = True
        assert g.prepare_session() is None
    runtime = g.state.economic_runtime
    end = g.current.record["started_at"]+timedelta(seconds=90)
    result = owner._update_analysis_mission_sources(g.context, g.state, runtime, end)
    assert len(result) == events
    assert (runtime.source_boundaries["mission_calendar"] is not None) is known
    if events:
        assert result[0] is runtime.mission_events[g.day]
        assert not g.daily.mission_saved  # Publishing is not storing.
        assert g.daily.mission_known_before == end
        g.daily.mission_saved = True
        assert owner._update_analysis_mission_sources(g.context, g.state, runtime, end)[0] is result[0]
    assert g.pipeline.mock_calls == []


def test_changed_published_mission_is_rejected_without_replacing_payload(session_sources):
    g = session_sources
    g.daily.mission_reward_ticket, g.daily.mission_session = 1, g.current
    g.daily.mission_completed_at = g.current.record["started_at"]+timedelta(seconds=10)
    assert g.prepare_session() is None
    runtime = g.state.economic_runtime
    end = g.current.record["started_at"]+timedelta(seconds=90)
    original, = owner._update_analysis_mission_sources(g.context, g.state, runtime, end)
    g.daily.mission_revision += 1
    with pytest.raises(ValueError, match="published Mission source changed"):
        owner._update_analysis_mission_sources(g.context, g.state, runtime, end)
    assert runtime.mission_events[g.day] is original and g.pipeline.mock_calls == []


@pytest.mark.parametrize("retrograde", [False, True])
def test_original_replan_advances_version_once_and_never_backdates_a_proved_source(session_sources, monkeypatch, retrograde):
    g = session_sources
    began = g.current.record["started_at"]
    old = owner._PlannedAnalysisSession(dict(started_at=began-timedelta(minutes=20), ended_at=began), session_id=7)
    next_start = began+timedelta(seconds=-10 if retrograde else 10)
    future = owner._PlannedAnalysisSession(dict(started_at=next_start, ended_at=began+timedelta(minutes=20)))
    g.daily.mission_reward_ticket, g.daily.mission_session = 1, old
    g.daily.mission_completed_at = began+timedelta(minutes=10)
    g.daily.mission_known_before = began
    draw = Mock(return_value=next_start+timedelta(seconds=1))
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", draw)
    if retrograde:
        with pytest.raises(ValueError, match="proved source boundary"):
            owner._refresh_daily_mission_plan(g.context, g.daily, g.day, [old, future])
    else:
        owner._refresh_daily_mission_plan(g.context, g.daily, g.day, [old, future])
    assert g.daily.mission_revision == 1 and g.daily.mission_session is future
    assert g.daily.mission_completed_at == draw.return_value  # Failure keeps partial mutation.
    assert g.daily.mission_known_before == began
    draw.assert_called_once()
    assert g.pipeline.mock_calls == []


def test_old_crash_requires_resolved_effects_not_just_a_history_boolean(session_sources):
    g = session_sources
    g.state.pending_crash_effects = (123, g.previous.record["ended_at"])
    assert g.prepare_session() == "request_only_crash_followups_unresolved"
    g.state.pending_crash_effects = None
    old_day = g.day
    g.state.stopped_dates.add(old_day)
    g.state.crash_cs_ticket_checked = True
    g.state.last_resolved_crash_at = g.previous.record["ended_at"]
    g.current.record["started_at"] += timedelta(days=1)
    g.current.record["ended_at"] += timedelta(days=1)
    g.plan.prepared_request = replace(g.plan.prepared_request,
        completion_candidate_at=g.plan.prepared_request.completion_candidate_at+timedelta(days=1))
    g.state.event_plans[old_day] = owner._DailyAnalysisEventPlan(mission_reward_ticket=0,
        growth_session=g.previous, growth_processed=True, gacha_session=g.previous, gacha_processed=True)
    g.state.event_plans[g.current.record["started_at"].date()] = g.daily
    assert g.prepare_session() is None
    assert g.state.economic_runtime.active_session is g.current


def test_a2_cross_midnight_starts_with_only_first_day_proof(session_sources):
    g = session_sources
    g.current.record["ended_at"] += timedelta(days=1)
    assert g.prepare_session() is None
    runtime = g.state.economic_runtime
    assert runtime.mission_activity_at == g.current.record["started_at"]
    assert runtime.position.known_before is None and g.pipeline.mock_calls == []


def test_crash_effect_marker_is_not_resolved_without_actual_post_behavior_evidence(session_sources):
    g = session_sources
    ended = g.previous.record["ended_at"]
    g.state.pending_crash_effects = (123, ended)
    owner._resolve_analysis_crash_sources(g.context, g.state, g.previous, 123, [g.current])
    assert g.state.pending_crash_effects == (123, ended)
    assert g.state.last_resolved_crash_at is None
    assert g.pipeline.mock_calls == []
