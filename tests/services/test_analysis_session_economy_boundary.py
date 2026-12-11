"""Session economy completion is a pending-transaction snapshot, not a watermark."""
from dataclasses import replace
from datetime import timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import GAME_TIMEZONE
from src.services import data_generation_service as owner
from test_analysis_session_timeline_service import START, END, context
from test_analysis_payment_observation_flow import configure, flow
from test_analysis_period_crash import DAY, at, record, orchestration


@pytest.fixture
def economy(flow, monkeypatch):
    g = flow
    configure(g, "payment_error", "required")
    # This fixture exercises Daily Growth as well as the shared Timeline stub.
    for attempt in g.records.prepared.result.stage_attempt_records:
        attempt["stage_id"] = g.records.prepared.result.updated_player_state.current_stage_id
    g.expected_previous = None
    g.trace = []
    g.after_requests = None
    daily = g.state.event_plans[START.date()]
    daily.growth_session = daily.gacha_session = g.session
    g.daily = daily
    monkeypatch.setattr(owner, "_refresh_daily_event_plan", Mock())
    def unchanged(phase):
        assert g.state.last_completed_session_economy is g.expected_previous
        g.trace.append(phase)
    def execute(c, state, session):
        state.actual_session_timings.append(owner._analysis_session_timing(session))
        state.last_session_ended_at = session.record["ended_at"]
        unchanged("stage-records")
        return g.records.prepared.result, None
    monkeypatch.setattr(owner, "_execute_analysis_session", Mock(side_effect=execute))
    create = owner._create_analysis_timeline_cursor
    def creating(**kwargs):
        unchanged("before-timeline")
        return create(**kwargs)
    monkeypatch.setattr(owner, "_create_analysis_timeline_cursor", creating)
    finalize = owner._finalize_analysis_timeline
    def finalizing(**kwargs):
        unchanged("before-finalize")
        result = finalize(**kwargs)
        unchanged("after-finalize")
        return result
    monkeypatch.setattr(owner, "_finalize_analysis_timeline", finalizing)
    def growth(**kwargs):
        assert g.cursors[0].phase is owner._AnalysisTimelinePhase.FINALIZED
        unchanged("growth")
    def gacha(**kwargs):
        assert daily.growth_processed
        unchanged("gacha")
    g.growth, g.gacha = Mock(side_effect=growth), Mock(side_effect=gacha)
    monkeypatch.setattr(owner, "generate_and_save_daily_growth_action_with_connection", g.growth)
    monkeypatch.setattr(owner, "generate_and_save_gacha_pull_results_with_connection", g.gacha)
    def requests(c, state, until):
        if until == g.session.record["ended_at"]:
            assert daily.growth_processed and daily.gacha_processed
            unchanged("end-requests")
            if g.after_requests is not None: g.after_requests()
        else: unchanged("start-requests")
        return 0
    g.requests = Mock(side_effect=requests)
    monkeypatch.setattr(owner, "_run_due_analysis_refund_requests", g.requests)
    g.run = lambda: owner._run_daily_analysis_sessions(g.context, g.state, START.date(), [g.session])
    return g


def test_default_is_independent_per_user_and_presence_is_the_completion_evidence():
    first, second = owner._AnalysisPeriodState(), owner._AnalysisPeriodState()
    assert first.last_completed_session_economy is second.last_completed_session_economy is None
    first.last_completed_session_economy = (7, END)
    assert second.last_completed_session_economy is None
    assert first.last_session_ended_at is None
    first.last_completed_session_economy = (8, END + timedelta(days=1))
    assert second.last_completed_session_economy is None


def test_records_only_after_finalized_timeline_growth_gacha_and_end_request_boundary(economy):
    g = economy
    assert g.state.last_completed_session_economy is None
    g.run()
    assert g.trace == ["start-requests", "stage-records", "before-timeline", "before-finalize",
                       "after-finalize", "growth", "gacha", "end-requests"]
    assert g.state.last_completed_session_economy == (7, END)
    assert g.state.last_completed_session_economy[1].tzinfo is GAME_TIMEZONE
    assert g.state.last_session_ended_at == END
    assert g.session.stage_records is None and not g.session.prepared_payments
    assert g.state.actual_payment_count == 1


def test_save_events_alone_does_not_claim_the_post_request_completion_boundary(economy):
    g = economy
    owner._save_analysis_session_events(g.context, g.state, g.session, g.records.prepared.result)
    assert g.cursors[0].phase is owner._AnalysisTimelinePhase.FINALIZED
    assert g.daily.growth_processed and g.daily.gacha_processed
    assert g.state.last_completed_session_economy is None
    g.requests.assert_not_called()


@pytest.mark.parametrize("existing", [False, True], ids=["first-session", "keep-previous-session"])
@pytest.mark.parametrize("failure", ["stage", "collection", "final-update", "final-mismatch", "growth", "gacha", "end-requests", "opportunity"])
def test_any_session_failure_preserves_previous_boundary_without_new_success(economy, monkeypatch, existing, failure):
    g = economy
    g.expected_previous = (6, START - timedelta(minutes=1)) if existing else None
    g.state.last_completed_session_economy = g.expected_previous
    error = SQLAlchemyError("economy failed")
    if failure == "stage": monkeypatch.setattr(owner, "_execute_analysis_session", Mock(side_effect=error))
    elif failure == "collection": monkeypatch.setattr(owner, "_create_analysis_timeline_cursor", Mock(side_effect=error))
    elif failure == "final-update": g.base.mocks["update_player_progress_state"].side_effect = error
    elif failure == "final-mismatch":
        totals = g.base.mocks["fetch_timeline_stage_totals"].return_value.copy()
        totals["current_gold"] += 1
        g.base.mocks["fetch_timeline_stage_totals"].return_value = totals
    elif failure == "growth": g.growth.side_effect = error
    elif failure == "gacha": g.gacha.side_effect = error
    elif failure == "end-requests":
        def fail(): raise error
        g.after_requests = fail
    else:
        g.context = replace(g.context, required_refund_available_from=START)
        monkeypatch.setattr(owner, "_has_required_refund_session_opportunity", Mock(side_effect=error))
    with pytest.raises(ValueError if failure == "final-mismatch" else SQLAlchemyError): g.run()
    assert g.state.last_completed_session_economy is g.expected_previous
    if failure not in ("stage", "collection", "final-update", "final-mismatch"):
        assert g.state.last_session_ended_at == END  # Stage completion is not economy completion.


@pytest.mark.parametrize("zone", [timezone.utc, timezone(timedelta(hours=5, minutes=45))], ids=["utc", "fractional-offset"])
def test_boundary_is_kst_snapshot_of_actual_end_and_does_not_follow_session_mutation(economy, zone):
    g = economy
    g.session.record["started_at"] = START.astimezone(zone)
    g.session.record["ended_at"] = END.astimezone(zone)
    original_end = g.session.record["ended_at"]
    g.run()
    completed = g.state.last_completed_session_economy
    assert completed == (7, END) and completed[1].tzinfo is GAME_TIMEZONE
    assert g.session.record["ended_at"] is original_end
    g.session.session_id = 99
    g.session.record["ended_at"] = END + timedelta(days=1)
    assert g.state.last_completed_session_economy is completed
    assert completed == (7, END)


@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["advance", "same-instant", "reject-backward"])
@pytest.mark.parametrize("zone", [GAME_TIMEZONE, timezone.utc], ids=["kst", "utc"])
def test_only_non_decreasing_actual_time_replaces_previous_atomic_pair(economy, offset, zone):
    g = economy
    g.expected_previous = (6, (END + timedelta(microseconds=offset)).astimezone(zone))
    g.state.last_completed_session_economy = g.expected_previous
    if offset > 0:
        with pytest.raises(RuntimeError, match="session economy completion boundary must not move backwards"): g.run()
        assert g.state.last_completed_session_economy is g.expected_previous
    else:
        g.run()
        assert g.state.last_completed_session_economy == (7, END)


@pytest.mark.parametrize("bad_id", [None, True])
def test_missing_or_non_actual_id_cannot_be_recorded_after_other_processing(economy, bad_id):
    g = economy
    g.after_requests = lambda: setattr(g.session, "session_id", bad_id)
    with pytest.raises(RuntimeError, match="requires a saved positive session ID"): g.run()
    assert g.state.last_completed_session_economy is None


def test_naive_actual_end_cannot_be_silently_normalized_after_processing(economy):
    g = economy
    g.after_requests = lambda: g.session.record.update(ended_at=END.replace(tzinfo=None))
    with pytest.raises(ValueError, match="requires a timezone-aware ended_at"): g.run()
    assert g.state.last_completed_session_economy is None


def capture_days(setup, monkeypatch):
    original = owner._run_daily_analysis_sessions
    seen = SimpleNamespace(states=[], entries=[], exits=[])
    def run(c, state, day, sessions):
        seen.states.append(state)
        seen.entries.append((day, state.last_completed_session_economy))
        try: return original(c, state, day, sessions)
        finally: seen.exits.append((day, state.last_completed_session_economy))
    monkeypatch.setattr(owner, "_run_daily_analysis_sessions", run)
    return seen


def test_same_user_keeps_latest_evidence_across_sessions_dates_and_empty_days(orchestration, monkeypatch):
    s = orchestration
    s.records = [record(at(hour=10), 20), record(at(hour=14), 20),
                 record(at(DAY + timedelta(days=1), hour=11), 20)]
    seen = capture_days(s, monkeypatch)
    s.run()
    first_end, last_end = s.records[1]["ended_at"], s.records[2]["ended_at"]
    assert len({id(state) for state in seen.states}) == 1
    assert seen.entries == [(DAY, None), (DAY + timedelta(days=1), (102, first_end)),
                            (DAY + timedelta(days=2), (103, last_end))]
    assert seen.exits[-1][1] is seen.exits[-2][1]
    assert seen.states[0].last_completed_session_economy == (103, last_end)
    assert len(s.inserted) == 3  # No completion is invented on the no-login day.


def test_crash_boundary_uses_actual_shortened_end_not_original_plan(orchestration, monkeypatch):
    s = orchestration
    s.records = [record(at(), 60)]
    s.crashes[0] = 120
    s.behaviors = ["stop_playing_same_day"]
    seen = capture_days(s, monkeypatch)
    s.run()
    assert seen.states[0].last_completed_session_economy == (101, at() + timedelta(seconds=120))
    assert seen.states[0].last_completed_session_economy[1] != s.records[0]["ended_at"]


def test_owner_state_is_fresh_for_another_user(orchestration, monkeypatch):
    s = orchestration
    s.records = [record(at(), 20)]
    seen = capture_days(s, monkeypatch)
    s.run()
    first = seen.states[0]
    s.arguments["user_profile"] = replace(s.arguments["user_profile"], user_id=2)
    s.records = [dict(s.records[0], user_id=2)]
    s.run()
    second = seen.states[3]
    assert second is not first
    assert seen.entries[0][1] is seen.entries[3][1] is None
    assert first.last_completed_session_economy == (101, s.records[0]["ended_at"])
    assert second.last_completed_session_economy == (102, s.records[0]["ended_at"])


def test_rollback_does_not_rewind_memory_and_a_new_owner_does_not_reuse_failed_state(orchestration, monkeypatch):
    s = orchestration
    s.records = [record(at(), 20), record(at(DAY + timedelta(days=1)), 20)]
    seen = capture_days(s, monkeypatch)
    s.gacha.side_effect = [([], [], 0), SQLAlchemyError("second Session failed")]
    with pytest.raises(SQLAlchemyError): s.run()
    failed_state = seen.states[0]
    assert failed_state.last_completed_session_economy == (101, s.records[0]["ended_at"])
    assert s.transaction.__exit__.call_args.args[0] is SQLAlchemyError
    s.gacha.side_effect = None
    s.run()
    fresh_state = seen.states[2]
    assert fresh_state is not failed_state and seen.entries[2][1] is None
    assert failed_state.last_completed_session_economy == (101, s.records[0]["ended_at"])


def test_no_sessions_never_create_a_completed_boundary(orchestration, monkeypatch):
    seen = capture_days(orchestration, monkeypatch)
    orchestration.run()
    assert all(value is None for _, value in seen.entries + seen.exits)
    assert orchestration.inserted == []
