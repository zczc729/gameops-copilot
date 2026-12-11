"""First empty day's source evidence, without dispatch or a fabricated closure flag."""
import copy
import random
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta, timezone
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE
from src.services import data_generation_service as owner
from test_analysis_cross_day_refund_sources import inputs, session, sources
from test_analysis_period_crash import orchestration, record, required_orchestration


@pytest.fixture
def no_login(sources):
    g = sources
    # This is what the real empty-queue runner leaves, not a synthetic processed flag.
    g.today = owner._DailyAnalysisEventPlan()
    g.state.event_plans[g.day] = g.today
    g.initial_queue = ()

    def check(day=None):
        before = (inputs(g), [copy.deepcopy(asdict(s)) for s in g.initial_queue],
                  tuple(id(s) for s in g.initial_queue), id(g.initial_queue))
        result = owner._check_analysis_no_login_day_refund_sources(
            g.context, g.state, g.day if day is None else day, g.initial_queue,
        )
        assert (inputs(g), [asdict(s) for s in g.initial_queue],
                tuple(id(s) for s in g.initial_queue), id(g.initial_queue)) == before
        return result

    g.check = check
    return g


def test_first_empty_day_preserves_unprocessed_targetless_daily_state(no_login):
    g = no_login
    assert g.check() is None
    assert g.today == owner._DailyAnalysisEventPlan()
    assert g.state.last_completed_session_economy == (7, g.previous.record["ended_at"])
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None


@pytest.mark.parametrize("case,reason", [
    ("normal", "initial_session_queue_not_empty"),
    ("reconnection", "reconnection_possible"),
    ("consumed-list", "initial_session_queue_unconfirmed"),
    ("recovery", "initial_session_queue_not_empty"),
])
def test_original_full_tuple_is_required(no_login, case, reason):
    g = no_login
    if case == "normal": g.initial_queue = (g.queue[0],)
    elif case == "reconnection":
        g.queue[0].reconnect_crash_event_id = 8
        g.initial_queue = (g.queue[0],)
    elif case == "consumed-list": g.initial_queue = []
    else: g.state.recovered_dates.add(g.day)
    assert g.check() == reason


@pytest.mark.parametrize("target,field,value,reason", [
    ("state", "last_completed_session_economy", None, "missing_economy_snapshot"),
    ("state", "last_session_ended_at", None, "economy_snapshot_mismatch"),
    ("state", "actual_session_timings", [], "economy_snapshot_mismatch"),
    ("previous", "session_id", 8, "economy_snapshot_mismatch"),
    ("previous", "stage_records", "unconsumed", "economy_snapshot_mismatch"),
    ("previous", "prepared_payments", ("unconsumed",), "economy_snapshot_mismatch"),
    ("state", "stopped_dates", {date(2026, 9, 29)}, "crash_history_present"),
    ("state", "crash_cs_ticket_checked", True, "crash_history_present"),
    ("previous", "reconnect_crash_event_id", 8, "reconnection_possible"),
    ("plan", "is_required", False, "refund_plan_unconfirmed"),
    ("plan", "plan_sequence", 2, "refund_plan_unconfirmed"),
    ("plan", "completion_attempted", True, "refund_plan_unconfirmed"),
    ("plan", "completion_succeeded", False, "refund_plan_unconfirmed"),
    ("state", "required_payment_id", None, "unresolved_refund_fallback"),
    ("state", "required_refund_prepared_payment_sequence", None, "unresolved_refund_fallback"),
    ("state", "required_refund_prepared_payment_sequence", 2, "unresolved_refund_fallback"),
    ("state", "required_refund_session_id", None, "unresolved_refund_fallback"),
    ("state", "actual_payment_count", 0, "unresolved_refund_fallback"),
    ("plan", "refund_id", None, "refund_request_unconfirmed"),
    ("state", "required_refund_id", 602, "refund_request_unconfirmed"),
])
def test_snapshot_history_and_single_confirmed_request(no_login, target, field, value, reason):
    setattr(getattr(no_login, target), field, value)
    assert no_login.check() == reason


@pytest.mark.parametrize("case,reason", [
    ("snapshot-time", "economy_snapshot_mismatch"),
    ("snapshot-id", "economy_snapshot_mismatch"),
    ("snapshot-boolean-id", "economy_snapshot_mismatch"),
    ("timing-duration", "economy_snapshot_mismatch"),
    ("future-timing", "economy_snapshot_mismatch"),
    ("no-reference", "previous_session_unverifiable"),
    ("not-logout", "previous_session_unverifiable"),
    ("wrong-user", "economy_snapshot_mismatch"),
    ("pending", "reconnection_possible"),
    ("retained-reconnection", "reconnection_possible"),
    ("no-plan", "refund_plan_unconfirmed"),
    ("multiple-plans", "refund_plan_unconfirmed"),
])
def test_missing_or_conflicting_evidence(no_login, case, reason):
    g = no_login
    if case == "snapshot-time":
        g.state.last_completed_session_economy = (7, g.previous.record["ended_at"] + timedelta(microseconds=1))
    elif case == "snapshot-id": g.state.last_completed_session_economy = (8, g.previous.record["ended_at"])
    elif case == "snapshot-boolean-id": g.state.last_completed_session_economy = (True, g.previous.record["ended_at"])
    elif case == "timing-duration":
        began, ended, minutes = g.state.actual_session_timings[-1]
        g.state.actual_session_timings[-1] = (began, ended, minutes + 1)
    elif case == "future-timing":
        g.state.actual_session_timings.append(owner._analysis_session_timing(g.queue[0]))
    elif case == "no-reference":
        g.past.mission_reward_ticket = 0
        g.past.mission_session = g.past.growth_session = g.past.gacha_session = None
    elif case == "not-logout": g.previous.record["end_reason"] = "interrupted"
    elif case == "wrong-user": g.previous.record["user_id"] = 43
    elif case == "pending": g.state.pending_reconnections[g.day + timedelta(days=1)] = [g.queue[0]]
    elif case == "retained-reconnection":
        g.queue[0].reconnect_crash_event_id = 8
        g.state.event_plans[g.day + timedelta(days=1)] = owner._DailyAnalysisEventPlan(growth_session=g.queue[0])
    elif case == "no-plan": g.state.refund_plans.clear()
    else: g.state.refund_plans.append(replace(g.plan, plan_sequence=2))
    assert g.check() == reason


@pytest.mark.parametrize("field,value,reason", [
    ("payment_id", 502, "unresolved_refund_fallback"),
    ("user_id", 43, "refund_plan_unconfirmed"),
    ("refund_source", "balance_complaint", "refund_plan_unconfirmed"),
    ("review_status", "requested", "refund_plan_unconfirmed"),
    ("completion_candidate_at", None, "refund_plan_unconfirmed"),
    ("completion_candidate_at", datetime(2026, 10, 1, 1), "refund_plan_unconfirmed"),
])
def test_request_identity_and_candidate(no_login, field, value, reason):
    g = no_login
    g.plan.prepared_request = replace(g.plan.prepared_request, **{field: value})
    assert g.check() == reason


@pytest.mark.parametrize("offset,allowed", [
    (timedelta(0), False), (timedelta(microseconds=1), True),
    (timedelta(days=1, microseconds=-1), True), (timedelta(days=1), False),
])
def test_open_midnight_boundaries(no_login, offset, allowed):
    g = no_login
    g.plan.prepared_request = replace(g.plan.prepared_request, completion_candidate_at=g.midnight + offset)
    assert g.check() == (None if allowed else "no_login_day_time_window_invalid")


@pytest.mark.parametrize("case", ["start-day", "last-day", "second-empty-day", "cross-midnight"])
def test_only_middle_day_immediately_after_non_crossing_session(no_login, case):
    g = no_login
    if case == "start-day": g.day = g.context.start_date
    elif case == "last-day": g.day = g.context.end_date
    elif case == "second-empty-day":
        g.day += timedelta(days=1)
        g.state.event_plans[g.day] = owner._DailyAnalysisEventPlan()
        g.plan.prepared_request = replace(g.plan.prepared_request, completion_candidate_at=g.midnight + timedelta(days=1, hours=1))
    else:
        # A fully stored crossing Session still cannot prove this first narrow path.
        g.previous.record["ended_at"] = g.midnight + timedelta(minutes=5)
        g.state.last_session_ended_at = g.previous.record["ended_at"]
        g.state.last_completed_session_economy = (7, g.previous.record["ended_at"])
        g.state.actual_session_timings = [owner._analysis_session_timing(g.previous)]
    assert g.check() == "no_login_day_time_window_invalid"


@pytest.mark.parametrize("day_name,case", [
    ("past", "positive-unsaved"), ("today", "positive-unsaved"),
    ("past", "cancelled-reassignable"), ("today", "cancelled-reassignable"),
    ("past", "none-with-activity"), ("today", "zero-with-target"),
    ("past", "saved-wrong-time"), ("past", "missing-plan"), ("today", "missing-plan"),
])
def test_unsealed_mission_sources(no_login, day_name, case):
    g = no_login
    daily = getattr(g, day_name)
    if case == "missing-plan":
        g.state.event_plans.pop(g.day if day_name == "today" else g.day - timedelta(days=1))
    elif case == "saved-wrong-time": daily.mission_completed_at = g.midnight
    else:
        daily.mission_saved = False
        daily.mission_reward_ticket = 0 if case == "zero-with-target" else 1
        if case != "positive-unsaved":
            daily.mission_session = daily.mission_completed_at = None
        if case == "none-with-activity": daily.mission_reward_ticket = None
        if case == "zero-with-target": daily.mission_session = g.queue[0]
    # Removing the whole previous plan also removes the only retained actual Session.
    reason = "previous_session_unverifiable" if day_name == "past" and case == "missing-plan" else "unresolved_mission_source"
    assert g.check() == reason


def test_zero_reward_and_empty_earlier_dates_are_sealed_without_processed_flags(no_login):
    g = no_login
    g.past.mission_saved = False
    g.past.mission_reward_ticket = 0
    g.past.mission_session = g.past.mission_completed_at = None
    g.context = replace(g.context, start_date=g.context.start_date - timedelta(days=1))
    g.state.event_plans[g.context.start_date] = owner._DailyAnalysisEventPlan()
    assert g.check() is None


@pytest.mark.parametrize("kind,day_name,case", [
    ("growth", "past", "unprocessed-target"), ("gacha", "past", "unprocessed-target"),
    ("growth", "past", "lost-target"), ("gacha", "past", "lost-target"),
    ("growth", "today", "target"), ("gacha", "today", "target"),
])
def test_daily_target_absence_must_be_proved(no_login, kind, day_name, case):
    g = no_login
    daily = getattr(g, day_name)
    if case == "target": setattr(daily, kind + "_session", g.queue[0])
    else:
        setattr(daily, kind + "_processed", False)
        if case == "lost-target": setattr(daily, kind + "_session", None)
    assert g.check() == "unresolved_daily_action_source"


def test_different_offsets_retain_absolute_times_and_references(no_login):
    g = no_login
    for field in ("started_at", "ended_at"):
        g.previous.record[field] = g.previous.record[field].astimezone(timezone(timedelta(hours=-5)))
    g.past.mission_completed_at = g.past.mission_completed_at.astimezone(timezone.utc)
    g.plan.prepared_request = replace(
        g.plan.prepared_request,
        requested_at=g.plan.prepared_request.requested_at.astimezone(timezone.utc),
        completion_candidate_at=g.plan.prepared_request.completion_candidate_at.astimezone(timezone(timedelta(hours=3))),
    )
    assert g.check() is None


def test_guard_accepts_actual_owner_state_after_empty_runner_and_day_request_flush(required_orchestration, monkeypatch):
    """Observe the owner call site; keep this source-only fixture's opaque DB isolated."""
    setup = required_orchestration
    setup.arguments["required_refund_source"] = "payment_error"
    day = date(2026, 9, 27)
    previous_start = datetime.combine(day - timedelta(days=1), time(22, 30), tzinfo=GAME_TIMEZONE)
    setup.records = [record(previous_start, 30)]
    candidate = datetime.combine(day, time(1), tzinfo=GAME_TIMEZONE)
    original_plan = setup.plan_refund.side_effect

    def plan(context, state, payment):
        planned = original_plan(context, state, payment)
        planned.prepared_request = replace(planned.prepared_request, review_status="approved", completion_candidate_at=candidate)
        return planned

    setup.plan_refund.side_effect = plan
    real_daily, real_requests = owner._run_daily_analysis_sessions, owner._run_due_analysis_refund_requests
    initial = {}
    finished = set()
    observed = []

    def daily(context, state, processing_date, sessions):
        initial[processing_date] = tuple(sessions)  # Before the real runner consumes the list.
        real_daily(context, state, processing_date, sessions)
        finished.add(processing_date)

    def requests(context, state, until):
        result = real_requests(context, state, until)
        if until == datetime.combine(day, time.max, tzinfo=GAME_TIMEZONE):
            assert day in finished and initial[day] == ()
            assert state.required_refund_id == state.refund_plans[0].refund_id
            assert state.last_completed_session_economy == (101, previous_start + timedelta(minutes=30))
            assert state.event_plans[day] == owner._DailyAnalysisEventPlan()
            def graph():
                result = asdict(state)
                if state.period_barrier is not None:
                    result["period_barrier"]["connection"] = id(state.period_barrier.connection)
                    result["period_barrier"]["transaction"] = id(state.period_barrier.transaction)
                return copy.deepcopy(result)
            before = graph()
            sql, rng = list(context.connection.mock_calls), context.rng.getstate()
            observed.append(owner._check_analysis_no_login_day_refund_sources(context, state, day, initial[day]))
            assert graph() == before
            assert context.connection.mock_calls == sql and context.rng.getstate() == rng
        return result

    monkeypatch.setattr(owner, "_run_daily_analysis_sessions", daily)
    monkeypatch.setattr(owner, "_run_due_analysis_refund_requests", requests)
    # Actual completion now runs here. Its SQL needs the PostgreSQL suite, not this
    # existing opaque Connection fixture. Preserve every source-evidence assertion.
    dispatch = Mock(return_value="skipped_source_only_unit")
    monkeypatch.setattr(owner, "_run_analysis_no_login_day_refund_completion", dispatch)
    global_before = random.getstate()
    setup.run()
    assert observed == [None]
    calls = [call for call in dispatch.call_args_list if call.args[2] == day]
    assert len(calls) == 1 and calls[0].args[3] == initial[day] == ()
    assert random.getstate() == global_before
    assert len(setup.inserted) == 1 and setup.refund_save.call_count == 1
