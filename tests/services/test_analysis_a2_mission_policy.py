"""A2 keeps the original participation thresholds while moving only causal planning."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.generation_config import DAILY_MISSION_COMPLETION_PROBABILITIES, GAME_TIMEZONE
from src.services import data_generation_service as owner


@pytest.mark.parametrize("player_type", list(DAILY_MISSION_COMPLETION_PROBABILITIES))
@pytest.mark.parametrize("participates", [True, False])
def test_a2_entry_uses_original_probability_and_one_participation_draw(player_type, participates):
    entry = datetime(2026, 10, 1, tzinfo=GAME_TIMEZONE)
    probability = DAILY_MISSION_COMPLETION_PROBABILITIES[player_type]
    rng = Mock()
    rng.random.return_value = probability-1e-9 if participates else probability
    rng.choice.side_effect = lambda ranges: ranges[0]
    rng.randint.return_value = 0
    context = SimpleNamespace(user_profile=SimpleNamespace(player_type=player_type), rng=rng)
    session = owner._PlannedAnalysisSession(dict(started_at=entry-timedelta(minutes=10), ended_at=entry+timedelta(minutes=20)), session_id=7)
    plan = owner._DailyAnalysisEventPlan()
    owner._refresh_daily_mission_plan(context, plan, entry.date(), [session], True, not_before=entry)
    assert plan.mission_reward_ticket == int(participates) and plan.mission_planned_at == entry
    assert plan.mission_completed_at == (entry if participates else None)
    original, revision = plan.mission_completed_at, plan.mission_revision
    owner._refresh_daily_mission_plan(context, plan, entry.date(), [session], True, not_before=entry+timedelta(seconds=1))
    assert plan.mission_completed_at is original and plan.mission_revision == revision
    rng.random.assert_called_once_with()
    assert rng.choice.call_count == rng.randint.call_count == int(participates)


@pytest.mark.parametrize("future", [False, True])
def test_a2_cancelled_mission_only_replans_in_unexecuted_future_without_redrawing_reward(future):
    entry = datetime(2026, 10, 1, tzinfo=GAME_TIMEZONE)
    frontier = entry+timedelta(minutes=10)
    session = owner._PlannedAnalysisSession(dict(started_at=entry, ended_at=frontier), session_id=7)
    plan = owner._DailyAnalysisEventPlan(mission_reward_ticket=1, mission_session=session,
        mission_completed_at=entry+timedelta(minutes=20), mission_planned_at=entry, mission_known_before=frontier)
    queued = owner._PlannedAnalysisSession(dict(started_at=frontier+timedelta(seconds=30), ended_at=entry+timedelta(hours=1)))
    rng = Mock()
    rng.choice.side_effect = lambda ranges: ranges[0]
    rng.randint.return_value = 0
    context = SimpleNamespace(rng=rng)
    owner._refresh_daily_mission_plan(context, plan, entry.date(), [session]+([queued] if future else []),
                                      not_before=frontier)
    assert plan.mission_planned_at == entry and plan.mission_reward_ticket == 1
    assert plan.mission_session is (queued if future else None)
    assert plan.mission_completed_at == (queued.record["started_at"] if future else None)
    if future: assert plan.mission_completed_at > frontier
    rng.random.assert_not_called()


def test_a2_future_crash_cannot_cancel_a_stored_mission():
    entry = datetime(2026, 10, 1, tzinfo=GAME_TIMEZONE)
    plan = owner._DailyAnalysisEventPlan(mission_reward_ticket=1, mission_completed_at=entry,
        mission_saved=True, mission_planned_at=entry, mission_revision=3)
    context = SimpleNamespace(rng=Mock(side_effect=AssertionError("stored Mission is immutable")))
    owner._refresh_daily_mission_plan(context, plan, entry.date(), [], not_before=entry+timedelta(minutes=1))
    assert plan.mission_saved and plan.mission_completed_at is entry and plan.mission_revision == 3
    assert context.rng.mock_calls == []


def test_a2_subsecond_activity_proves_no_mission_without_inventing_a_participation_draw():
    entry = datetime(2026, 10, 1, tzinfo=GAME_TIMEZONE)
    session = owner._PlannedAnalysisSession(dict(started_at=entry-timedelta(minutes=10),
        ended_at=entry+timedelta(microseconds=1)), session_id=7)
    context = SimpleNamespace(rng=Mock(), start_date=entry.date()-timedelta(days=1), end_date=entry.date())
    previous = owner._DailyAnalysisEventPlan(mission_reward_ticket=0)
    today = owner._DailyAnalysisEventPlan()
    state = SimpleNamespace(event_plans={entry.date()-timedelta(days=1): previous, entry.date(): today},
                            pending_crash_effects=None)
    runtime = owner._AnalysisEconomicRuntime(Mock(), 42, active_session=session, mission_activity_at=entry)
    assert owner._update_analysis_mission_sources(context, state, runtime, session.record["ended_at"]) == ()
    assert runtime.source_boundaries["mission_calendar"] == session.record["ended_at"]
    assert today.mission_reward_ticket is None and context.rng.mock_calls == []
