"""Cross-day source evidence only: no dispatch, watermark, SQL, or RNG."""
import copy
import random
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.engine import Connection

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as owner
from test_analysis_refund_completion import completing
from test_analysis_refund_gap_completion import gap


def session(start, session_id=None):
    return owner._PlannedAnalysisSession(
        dict(user_id=42, started_at=start, ended_at=start + timedelta(minutes=30), end_reason="logout"),
        session_id=session_id,
    )


def inputs(g):
    """Compare values and the original mutable/reference graph around each check."""
    sessions = [g.previous] + list(g.queue)
    return (
        copy.deepcopy(asdict(g.state)), [copy.deepcopy(asdict(s)) for s in sessions],
        tuple((id(s), id(s.record), id(s.prepared_payments), id(s.stage_records)) for s in sessions),
        tuple((id(d), id(d.mission_session), id(d.growth_session), id(d.gacha_session))
              for d in g.state.event_plans.values()),
        tuple((id(p), id(p.prepared_request)) for p in g.state.refund_plans),
        id(g.state.refund_plans), id(g.state.actual_session_timings), id(g.state.event_plans),
        id(g.state.pending_reconnections), id(g.state.last_completed_session_economy), id(g.queue),
        vars(g.context).copy(),
    )


@pytest.fixture
def sources(monkeypatch):
    day = date(2026, 10, 1)
    midnight = datetime.combine(day, time.min, tzinfo=GAME_TIMEZONE)
    previous = session(midnight - timedelta(minutes=90), 7)
    queue = [session(midnight + timedelta(hours=10)), session(midnight + timedelta(hours=15))]
    request = PreparedRefundRequest(
        user_id=42, payment_id=501, refund_source="payment_error", reason="payment_error",
        amount_krw=1200, requested_at=midnight - timedelta(minutes=75),
        review_status="approved", completion_candidate_at=midnight + timedelta(hours=1),
    )
    plan = PlannedAnalysisRefund(request, 1, refund_id=601, is_required=True)
    original_rng = random.Random(1729)
    rng_before, global_before = original_rng.getstate(), random.getstate()
    context = owner._AnalysisPeriodContext(
        connection=Mock(spec=Connection), user_profile=SessionUserProfile(42, "ios", "normal", .8, 1729),
        start_date=day - timedelta(days=1), end_date=day + timedelta(days=5),
        stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={}, game_versions=[],
        incident_rule={}, behavior_probabilities={}, next_day_login_penalty_pp={},
        rng=Mock(spec=random.Random, wraps=original_rng),
        required_refund_available_from=midnight - timedelta(days=1), required_refund_source="payment_error",
    )
    past = owner._DailyAnalysisEventPlan(
        mission_reward_ticket=1, mission_session=previous,
        mission_completed_at=previous.record["started_at"] + timedelta(minutes=5), mission_saved=True,
        growth_session=previous, growth_processed=True, gacha_session=previous, gacha_processed=True,
    )
    today = owner._DailyAnalysisEventPlan(
        mission_reward_ticket=1, mission_session=queue[0],
        mission_completed_at=queue[0].record["started_at"] + timedelta(minutes=5),
        growth_session=queue[0], gacha_session=queue[1],
    )
    state = owner._AnalysisPeriodState(
        recovered_dates={day - timedelta(days=1)}, event_plans={day - timedelta(days=1): past, day: today},
        actual_session_timings=[owner._analysis_session_timing(previous)],
        last_session_ended_at=previous.record["ended_at"], payer_profile="middle", target_payment_count=7,
        actual_payment_count=1, next_payment_sequence=2, required_refund_session_id=7,
        required_refund_prepared_payment_sequence=1, required_payment_id=501,
        refund_plans=[plan], next_refund_plan_sequence=2, required_refund_id=601,
        last_completed_session_economy=(7, previous.record["ended_at"]),
    )
    forbidden = Mock(side_effect=AssertionError("source checking must not call participants or execute events"))
    for name in (
        "_refresh_daily_event_plan", "_generate_daily_analysis_sessions", "_execute_analysis_session",
        "_run_due_analysis_refund_requests", "_plan_required_analysis_refund", "_confirm_required_refund_payment",
        "_complete_analysis_refund_if_due", "_select_next_analysis_economic_event",
        "_calculate_analysis_session_refund_completion_floor", "fetch_latest_timeline_resource_times",
        "fetch_refund_payment_context", "fetch_analysis_refund_request_for_update",
        "save_prepared_refund_request_with_connection", "complete_refund_with_connection",
    ):
        monkeypatch.setattr(owner, name, forbidden)
    g = SimpleNamespace(context=context, state=state, day=day, midnight=midnight, previous=previous,
                        queue=queue, plan=plan, past=past, today=today)

    def check():
        before = inputs(g)
        result = owner._check_analysis_cross_day_refund_sources(g.context, g.state, g.day, g.queue)
        assert inputs(g) == before
        return result

    g.check = check
    yield g
    forbidden.assert_not_called()
    context.connection.assert_not_called()
    assert context.connection.mock_calls == [] and context.rng.mock_calls == []
    assert original_rng.getstate() == rng_before and random.getstate() == global_before


def test_normal_registered_source_passes_without_authorizing_database_execution(sources):
    g = sources
    assert g.check() is None
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None
    assert g.state.actual_payment_count == 1 and g.state.required_refund_id == 601
    # No original Payment plans survive economy completion; future plans are not prepared yet.
    assert g.previous.prepared_payments == () and all(s.prepared_payments == () for s in g.queue)


@pytest.mark.parametrize("target,field,value,reason", [
    ("state", "last_completed_session_economy", None, "missing_economy_snapshot"),
    ("state", "last_completed_session_economy", (8, datetime(2026, 9, 30, 23, tzinfo=GAME_TIMEZONE)), "economy_snapshot_mismatch"),
    ("state", "last_completed_session_economy", (7, datetime(2026, 9, 30, 23, 1, tzinfo=GAME_TIMEZONE)), "economy_snapshot_mismatch"),
    ("state", "last_completed_session_economy", (True, datetime(2026, 9, 30, 23, tzinfo=GAME_TIMEZONE)), "economy_snapshot_mismatch"),
    ("state", "last_session_ended_at", None, "economy_snapshot_mismatch"),
    ("state", "actual_session_timings", [], "economy_snapshot_mismatch"),
    ("state", "stopped_dates", {date(2026, 9, 29)}, "crash_history_present"),
    ("state", "crash_cs_ticket_checked", True, "crash_history_present"),
    ("previous", "reconnect_crash_event_id", 12, "reconnection_possible"),
    ("previous", "stage_records", "unconsumed", "economy_snapshot_mismatch"),
    ("previous", "prepared_payments", ("unconsumed",), "economy_snapshot_mismatch"),
    ("state", "refund_plans", [], "refund_plan_unconfirmed"),
    ("plan", "is_required", False, "refund_plan_unconfirmed"),
    ("plan", "plan_sequence", 0, "refund_plan_unconfirmed"),
    ("plan", "completion_attempted", True, "refund_plan_unconfirmed"),
    ("plan", "completion_succeeded", False, "refund_plan_unconfirmed"),
    ("state", "required_payment_id", None, "unresolved_refund_fallback"),
    ("state", "required_payment_id", 502, "unresolved_refund_fallback"),
    ("state", "required_refund_prepared_payment_sequence", None, "unresolved_refund_fallback"),
    ("state", "required_refund_prepared_payment_sequence", 2, "unresolved_refund_fallback"),
    ("state", "required_refund_session_id", None, "unresolved_refund_fallback"),
    ("plan", "refund_id", None, "refund_request_unconfirmed"),
    ("state", "required_refund_id", None, "refund_request_unconfirmed"),
    ("state", "required_refund_id", 602, "refund_request_unconfirmed"),
])
def test_state_and_registered_plan_blockers(sources, target, field, value, reason):
    setattr(getattr(sources, target), field, value)
    assert sources.check() == reason


@pytest.mark.parametrize("case,reason", [
    ("no-reference", "previous_session_unverifiable"),
    ("unknown-end", "previous_session_unverifiable"),
    ("snapshot-id-conflict", "economy_snapshot_mismatch"),
    ("different-start", "economy_snapshot_mismatch"),
    ("history-ahead", "economy_snapshot_mismatch"),
    ("pending", "reconnection_possible"),
    ("popped-reconnect", "reconnection_possible"),
    ("no-queue", "upcoming_sessions_unavailable"),
    ("unsorted", "upcoming_session_frontier_invalid"),
    ("overlap", "upcoming_session_frontier_invalid"),
    ("inserted", "upcoming_session_frontier_invalid"),
    ("prepared", "upcoming_session_frontier_invalid"),
    ("wrong-user", "upcoming_session_frontier_invalid"),
    ("wrong-day", "upcoming_session_frontier_invalid"),
    ("crash-candidate", "upcoming_session_frontier_invalid"),
    ("recovery-already-run", "upcoming_session_frontier_invalid"),
    ("multiple-plans", "refund_plan_unconfirmed"),
])
def test_session_tracking_and_full_queue_are_required(sources, case, reason):
    g = sources
    if case == "no-reference": g.state.event_plans.pop(g.day - timedelta(days=1))
    elif case == "unknown-end": g.previous.record.pop("end_reason")
    elif case == "snapshot-id-conflict": g.previous.session_id = 8
    elif case == "different-start": g.previous.record["started_at"] -= timedelta(seconds=1)
    elif case == "history-ahead":
        g.state.actual_session_timings.insert(0, (g.midnight, g.midnight + timedelta(minutes=1), 1))
    elif case == "pending": g.state.pending_reconnections[g.day] = [session(g.midnight)]
    elif case == "popped-reconnect":
        g.state.pending_reconnections[g.day] = [g.queue[0]]
        popped = g.state.pending_reconnections.pop(g.day)
        popped[0].reconnect_crash_event_id = 13
        assert not g.state.pending_reconnections and popped[0] is g.queue[0]
    elif case == "no-queue": g.queue.clear()
    elif case == "unsorted": g.queue.reverse()
    elif case == "overlap": g.queue[1].record.update(g.queue[0].record)
    elif case == "inserted": g.queue[0].session_id = 8
    elif case == "prepared": g.queue[0].prepared_payments = ("already-prepared",)
    elif case == "wrong-user": g.queue[0].record["user_id"] = 99
    elif case == "wrong-day": g.queue[1].record["started_at"] += timedelta(days=1)
    elif case == "crash-candidate": g.queue[0].record["end_reason"] = "crash"
    elif case == "recovery-already-run": g.state.recovered_dates.add(g.day)
    elif case == "multiple-plans": g.state.refund_plans.append(replace(g.plan, plan_sequence=2))
    assert g.check() == reason


@pytest.mark.parametrize("field,value,reason", [
    ("user_id", 99, "refund_plan_unconfirmed"),
    ("refund_source", "additional", "refund_plan_unconfirmed"),
    ("review_status", "requested", "refund_plan_unconfirmed"),
    ("completion_candidate_at", None, "refund_plan_unconfirmed"),
    ("completion_candidate_at", datetime(2026, 10, 1, 1), "refund_plan_unconfirmed"),
    ("requested_at", datetime(2026, 9, 30, 23), "refund_plan_unconfirmed"),
    ("requested_at", datetime(2026, 10, 1, 2, tzinfo=GAME_TIMEZONE), "cross_day_time_window_invalid"),
])
def test_only_the_existing_matching_request_and_candidate_are_accepted(sources, field, value, reason):
    sources.plan.prepared_request = replace(sources.plan.prepared_request, **{field: value})
    assert sources.check() == reason


@pytest.mark.parametrize("offset", [timedelta(microseconds=-1), timedelta(), timedelta(hours=10), timedelta(hours=11)])
def test_candidate_outside_strict_midnight_to_first_start_window_is_blocked(sources, offset):
    g = sources
    g.plan.prepared_request = replace(g.plan.prepared_request, completion_candidate_at=g.midnight + offset)
    assert g.check() == "cross_day_time_window_invalid"


@pytest.mark.parametrize("case", ["two-days-ago", "cross-midnight", "outside-period"])
def test_both_previous_times_must_belong_to_immediately_previous_analysis_day(sources, case):
    g = sources
    if case == "outside-period": g.context = replace(g.context, end_date=g.day - timedelta(days=1))
    elif case == "two-days-ago":
        for name in ("started_at", "ended_at"): g.previous.record[name] -= timedelta(days=1)
    else: g.previous.record["ended_at"] = g.midnight + timedelta(seconds=1)
    g.state.actual_session_timings = [owner._analysis_session_timing(g.previous)]
    g.state.last_session_ended_at = g.previous.record["ended_at"]
    g.state.last_completed_session_economy = (7, g.previous.record["ended_at"])
    assert g.check() == "cross_day_time_window_invalid"


@pytest.mark.parametrize("case", [
    "missing-current-plan", "reward-unknown", "unassigned-positive", "past-unassigned",
    "unsaved-previous", "carry-mission", "gap-time", "wrong-date", "cancelled-target",
])
def test_unresolved_mission_sources_are_not_inferred_absent(sources, case):
    g = sources
    if case == "missing-current-plan": g.state.event_plans.pop(g.day)
    elif case == "reward-unknown": g.today.mission_reward_ticket = None
    elif case == "unassigned-positive":
        g.today.mission_session = g.today.mission_completed_at = None
    elif case == "past-unassigned":
        g.state.event_plans[g.day - timedelta(days=2)] = owner._DailyAnalysisEventPlan()
    elif case == "unsaved-previous": g.past.mission_saved = False
    elif case == "carry-mission":
        g.today.mission_saved = True  # A future saved Mission is not certified by yesterday's snapshot.
    elif case == "gap-time": g.today.mission_completed_at = g.midnight + timedelta(minutes=10)
    elif case == "wrong-date": g.today.mission_completed_at += timedelta(days=1)
    elif case == "cancelled-target": g.today.mission_session = session(g.queue[0].record["started_at"])
    assert g.check() == "unresolved_mission_source"


@pytest.mark.parametrize("case", ["zero-reward", "selected-later", "future-unplanned"])
def test_confirmed_no_reward_and_proven_future_sources_are_distinguished(sources, case):
    g = sources
    if case == "zero-reward":
        g.today.mission_reward_ticket = 0
        g.today.mission_session = g.today.mission_completed_at = None
    elif case == "selected-later":
        g.today.mission_session = g.queue[1]
        g.today.mission_completed_at = g.queue[1].record["started_at"]
    else: g.state.event_plans[g.day + timedelta(days=1)] = owner._DailyAnalysisEventPlan()
    assert g.check() is None


@pytest.mark.parametrize("participant", ["growth", "gacha"])
@pytest.mark.parametrize("case", ["past-unprocessed", "current-unknown", "detached-target", "current-processed"])
def test_daily_actions_must_be_closed_or_attached_to_unexecuted_future_queue(sources, participant, case):
    g = sources
    if case == "past-unprocessed": setattr(g.past, participant + "_processed", False)
    elif case == "current-unknown": setattr(g.today, participant + "_session", None)
    elif case == "detached-target": setattr(g.today, participant + "_session", session(g.midnight))
    else: setattr(g.today, participant + "_processed", True)
    assert g.check() == "unresolved_daily_action_source"


@pytest.mark.parametrize("day", [date(2026, 10, 1), date(2027, 1, 1)])
@pytest.mark.parametrize("zone", [timezone.utc, timezone(timedelta(hours=-4)), ZoneInfo("America/New_York")])
def test_absolute_time_reference_preservation_and_calendar_microsecond_boundaries(sources, day, zone):
    g = sources
    delta = day - g.day
    g.context = replace(g.context, start_date=day - timedelta(days=1), end_date=day + timedelta(days=5))
    g.day, g.midnight = day, g.midnight + delta
    for s in [g.previous] + g.queue:
        for name in ("started_at", "ended_at"):
            s.record[name] = (s.record[name] + delta).astimezone(zone)
    g.state.event_plans = {key + delta: daily for key, daily in g.state.event_plans.items()}
    for daily in g.state.event_plans.values():
        daily.mission_completed_at = (daily.mission_completed_at + delta).astimezone(zone)
    g.state.recovered_dates = {day - timedelta(days=1)}
    g.state.actual_session_timings = [owner._analysis_session_timing(g.previous)]
    g.state.last_session_ended_at = g.previous.record["ended_at"].astimezone(timezone.utc)
    g.state.last_completed_session_economy = (7, g.previous.record["ended_at"].astimezone(GAME_TIMEZONE))
    g.plan.prepared_request = replace(g.plan.prepared_request,
        requested_at=(g.plan.prepared_request.requested_at + delta).astimezone(zone),
        completion_candidate_at=(g.midnight + timedelta(microseconds=1)).astimezone(zone))
    assert g.check() is None
    g.plan.prepared_request = replace(g.plan.prepared_request,
        completion_candidate_at=(g.queue[0].record["started_at"] - timedelta(microseconds=1)))
    assert g.check() is None


def test_missing_empty_and_foreign_snapshot_evidence_is_not_reconstructed(sources):
    g = sources
    # Retain only a genuine saved Mission reference: no new Session tracking field is invented.
    g.past.growth_session = g.past.gacha_session = None
    assert g.check() == "unresolved_daily_action_source"
    g.past.mission_reward_ticket = 0
    g.past.mission_session = None
    assert g.check() == "previous_session_unverifiable"


def test_blocker_precedence_is_stable_and_does_not_replan(sources):
    g = sources
    g.state.last_completed_session_economy = None
    g.state.stopped_dates.add(g.day - timedelta(days=1))
    g.queue.clear()
    assert g.check() == "missing_economy_snapshot"
    g.state.last_completed_session_economy = (7, g.previous.record["ended_at"])
    assert g.check() == "crash_history_present"
    g.state.stopped_dates.clear()
    assert g.check() == "upcoming_sessions_unavailable"


def test_source_checker_does_not_change_or_intercept_same_day_completion(gap, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("cross-day checking is not connected to execution"))
    monkeypatch.setattr(owner, "_check_analysis_cross_day_refund_sources", forbidden)
    assert gap.run_gap() == "completed"
    forbidden.assert_not_called()
