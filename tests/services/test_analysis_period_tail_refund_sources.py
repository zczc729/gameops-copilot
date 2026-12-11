"""Period-tail source evidence only, using states produced by the existing owner."""
import copy
import random
import sys
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from src.generation_config import GAME_TIMEZONE
from src.models.refund_models import RefundPaymentContext
from src.services import data_generation_service as owner
from test_analysis_period_crash import RANDOM_CLASS, orchestration, required_orchestration, record
from test_analysis_refund_completion import completing
from test_analysis_refund_gap_completion import gap

REAL_PLAN = owner._plan_required_analysis_refund
REAL_PREPARE = owner.prepare_refund_request


@pytest.fixture(autouse=True)
def isolate_tail_execution(monkeypatch):
    """Keep these source-only tests' existing opaque DB fixtures at dispatch boundary.

    The owner now reaches this boundary; real ledger/completion execution is covered
    by the PostgreSQL suite. Leave the original owner_case fixture and its unattempted
    source states unchanged, without inventing a completion result or success flags.
    """
    dispatch = Mock(return_value="skipped_source_only_unit")
    monkeypatch.setattr(owner, "_run_analysis_period_tail_refund_completion", dispatch)
    return dispatch


def graph(g):
    refs = [s for daily in g.state.event_plans.values()
            for s in (daily.mission_session, daily.growth_session, daily.gacha_session) if s is not None]
    state = asdict(g.state)
    if g.state.economic_runtime is not None:
        # asdict deep-copies opaque Mock connections into unequal objects. Track
        # the actual reference here; check() separately compares all SQL calls.
        state["economic_runtime"]["connection"] = id(g.state.economic_runtime.connection)
    if g.state.period_barrier is not None:
        state["period_barrier"]["connection"] = id(g.state.period_barrier.connection)
        state["period_barrier"]["transaction"] = id(g.state.period_barrier.transaction)
    return (
        copy.deepcopy(state),
        tuple((id(s), id(s.record), id(s.stage_records), id(s.prepared_payments)) for s in refs),
        tuple((id(d), id(d.mission_session), id(d.growth_session), id(d.gacha_session))
              for d in g.state.event_plans.values()),
        tuple((id(p), id(p.prepared_request)) for p in g.state.refund_plans),
        id(g.state.event_plans), id(g.state.refund_plans), id(g.state.actual_session_timings),
        id(g.state.pending_reconnections), id(g.state.last_completed_session_economy),
        tuple((name, id(value)) for name, value in vars(g.context).items()), g.processing_date,
    )


@pytest.fixture
def owner_case(required_orchestration, monkeypatch):
    """Execute real owner control flow with existing unit participant stubs.

    No completion flags, calendar-closure flag, or Session snapshot is fabricated.
    Capture the actual return-frame loop variable without adding a production hook.
    """
    setup = required_orchestration
    # These source-only fixtures already replace Stage preparation and storage.
    # A planned positive Mission can now enter incremental preparation; reuse the
    # same opaque prepared result (the existing deferred-Stage contract), rather
    # than issuing real resource queries against this fixture's Mock connection.
    monkeypatch.setattr(owner, "_prepare_incremental_stage_session_with_connection",
                        owner.prepare_stage_session_with_connection)

    def build(mode="normal", final_day=date(2026, 10, 1), user_id=1, candidate_delta=None, hour=18):
        setup.arguments.update(start_date=final_day - timedelta(days=6), end_date=final_day)
        setup.arguments["user_profile"] = replace(setup.arguments["user_profile"], user_id=user_id)
        begun = datetime.combine(final_day, time(hour), tzinfo=GAME_TIMEZONE)
        setup.records = [] if mode == "special" else [record(begun, 20)]
        if mode == "stale-special": setup.records = [record(begun - timedelta(days=6), 20)]
        if mode == "two-sessions": setup.records.insert(0, record(begun.replace(hour=12), 20))
        if mode == "carry":
            setup.records.insert(0, record(datetime.combine(final_day - timedelta(days=2), time(23, 50), tzinfo=GAME_TIMEZONE), 20))
        for row in setup.records: row["user_id"] = user_id
        g = SimpleNamespace(setup=setup, snapshots=[])
        monkeypatch.setattr(owner, "generate_session_timing", Mock(return_value=(begun, begun + timedelta(minutes=20), 20)))
        # Both choices are valid existing outcomes. Keep an earlier opportunity reference
        # and a real Mission reference to the final Session in the two-Session case.
        monkeypatch.setattr(RANDOM_CLASS, "choice", lambda self, values: values[0])
        setup.completion.side_effect = lambda **kw: kw["session_time_ranges"][-1][0] + timedelta(seconds=1)
        fetch = Mock()
        monkeypatch.setattr(owner, "fetch_refund_payment_context", fetch)
        def prepare(**kwargs):
            prepared = REAL_PREPARE(**kwargs)  # Preserve the existing dedicated seed/draw contract.
            candidate = (begun + timedelta(minutes=20, hours=1, microseconds=1)
                         if candidate_delta is None else begun + timedelta(minutes=20) + candidate_delta)
            return replace(prepared, requested_at=g.planning_end + timedelta(microseconds=1),
                           review_status="approved", completion_candidate_at=candidate)
        monkeypatch.setattr(owner, "prepare_refund_request", prepare)
        def plan(c, state, payment):
            p = payment.prepared
            g.planning_end = state.last_session_ended_at
            fetch.return_value = RefundPaymentContext(
                p.user_id, payment.payment_id, p.product_id, p.amount_krw, p.paid_at,
                "succeeded", "gacha_pack", "ADENA_GACHA_PACK", state.payer_profile,
                {key: value for key, value in (("diamond", p.grant_diamonds), ("gold", p.grant_gold),
                    ("growth_material", p.grant_material), ("gacha_ticket", p.grant_tickets)) if value},
                0, 0, {},
            )
            return REAL_PLAN(c, state, payment)
        monkeypatch.setattr(owner, "_plan_required_analysis_refund", plan)
        owner_code = owner.generate_and_save_user_analysis_period.__code__
        daily_code = owner._run_daily_analysis_sessions.__code__
        previous_profile = sys.getprofile()
        def capture(frame, event, arg):
            if event == "return" and frame.f_code is owner_code:
                g.context = frame.f_locals["context"]
                g.state = frame.f_locals["state"]
                g.processing_date = frame.f_locals["processing_date"]
            elif event == "return" and frame.f_code is daily_code:
                snapshot = frame.f_locals["state"].last_completed_session_economy
                if snapshot is not None and snapshot not in g.snapshots: g.snapshots.append(snapshot)
            if previous_profile is not None: previous_profile(frame, event, arg)
        sys.setprofile(capture)
        try: setup.run()
        finally: sys.setprofile(previous_profile)
        assert g.processing_date == final_day + timedelta(days=1)
        assert len(g.state.refund_plans) == 1
        g.plan = g.state.refund_plans[0]
        g.last = next(s for daily in g.state.event_plans.values()
                      for s in (daily.mission_session, daily.growth_session, daily.gacha_session)
                      if s is not None and s.session_id == g.state.last_completed_session_economy[0])
        g.day, g.end = final_day, g.state.last_completed_session_economy[1]
        g.limit = datetime.combine(final_day, time.max, tzinfo=GAME_TIMEZONE)
        g.horizon = datetime.combine(g.processing_date, time.min, tzinfo=GAME_TIMEZONE)
        g.daily = g.state.event_plans[final_day]

        def check():
            before, shared, global_state = graph(g), g.context.rng.getstate(), random.getstate()
            calls = list(g.context.connection.mock_calls)
            forbidden = Mock(side_effect=AssertionError("source checking cannot query, draw, plan, or dispatch"))
            with monkeypatch.context() as patch:
                for name in (
                    "_refresh_daily_event_plan", "_generate_daily_analysis_sessions", "_build_required_refund_session",
                    "_run_due_analysis_refund_requests", "_plan_required_analysis_refund", "_confirm_required_refund_payment",
                    "_check_analysis_cross_day_refund_sources", "_check_analysis_refund_gap_ledger_safety",
                    "_complete_analysis_refund_if_due", "_select_next_analysis_economic_event",
                    "fetch_refund_payment_context", "fetch_analysis_refund_request_for_update",
                    "fetch_latest_timeline_resource_times", "save_prepared_refund_request_with_connection",
                    "complete_refund_with_connection", "prepare_refund_request",
                ):
                    patch.setattr(owner, name, forbidden)
                patch.setattr(owner.random, "Random", forbidden)
                result = owner._check_analysis_period_tail_refund_sources(g.context, g.state, g.processing_date)
                forbidden.assert_not_called()
            assert graph(g) == before
            assert g.context.connection.mock_calls == calls
            assert g.context.rng.getstate() == shared and random.getstate() == global_state
            return result
        g.check = check
        return g
    return build


@pytest.fixture
def tail(owner_case):
    return owner_case()


@pytest.mark.parametrize("mode", ["normal", "special", "two-sessions", "carry"])
def test_real_owner_final_state_and_actual_next_date_pass_without_new_execution(owner_case, mode):
    g = owner_case(mode)
    assert g.check() is None
    assert g.state.required_refund_id == g.plan.refund_id
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None
    assert g.daily.mission_saved and g.daily.growth_processed and g.daily.gacha_processed
    if mode == "special":
        assert g.state.required_refund_session_id == g.last.session_id
        assert len(g.setup.inserted) == 1  # The original last-day branch actually executed it.


@pytest.mark.parametrize("offset", [-1, 1])
def test_processing_date_is_the_actual_post_loop_date_not_the_final_analysis_day(tail, offset):
    tail.processing_date += timedelta(days=offset)
    assert tail.check() == "period_tail_not_finalized"


@pytest.mark.parametrize("case,reason", [
    ("missing", "missing_economy_snapshot"), ("wrong-id", "economy_snapshot_mismatch"),
    ("wrong-end", "economy_snapshot_mismatch"), ("legacy-ahead", "economy_snapshot_mismatch"),
    ("missing-history", "economy_snapshot_mismatch"), ("history-ahead", "economy_snapshot_mismatch"),
    ("unconsumed-stage", "economy_snapshot_mismatch"), ("unconsumed-payments", "economy_snapshot_mismatch"),
    ("no-reference", "last_session_unverifiable"), ("unknown-end-reason", "last_session_unverifiable"),
    ("non-logout", "last_session_unverifiable"),
    ("missing-calendar", "period_tail_not_finalized"),
])
def test_snapshot_and_retained_last_session_evidence_are_required(tail, case, reason):
    g = tail
    if case == "missing": g.state.last_completed_session_economy = None
    elif case == "wrong-id": g.state.last_completed_session_economy = (999, g.end)
    elif case == "wrong-end": g.state.last_completed_session_economy = (g.last.session_id, g.end + timedelta(microseconds=1))
    elif case == "legacy-ahead": g.state.last_session_ended_at += timedelta(microseconds=1)
    elif case == "missing-history": g.state.actual_session_timings.clear()
    elif case == "history-ahead": g.state.actual_session_timings.append((g.end, g.end + timedelta(minutes=1), 1))
    elif case == "unconsumed-stage": g.last.stage_records = "unconsumed"
    elif case == "unconsumed-payments": g.last.prepared_payments = ("unconsumed",)
    elif case == "no-reference":
        g.daily.mission_session = g.daily.growth_session = g.daily.gacha_session = None
    elif case == "unknown-end-reason": g.last.record.pop("end_reason")
    elif case == "non-logout": g.last.record["end_reason"] = "crash"
    else: g.state.event_plans.pop(g.context.start_date)
    assert g.check() == reason


@pytest.mark.parametrize("case", ["previous-day", "cross-midnight"])
def test_last_session_must_start_and_end_on_the_final_kst_date(tail, case):
    g = tail
    if case == "previous-day":
        g.last.record["started_at"] -= timedelta(days=1)
        g.last.record["ended_at"] -= timedelta(days=1)
    else: g.last.record["ended_at"] = g.horizon + timedelta(microseconds=1)
    g.state.actual_session_timings = [owner._analysis_session_timing(g.last)]
    g.state.last_session_ended_at = g.last.record["ended_at"]
    g.state.last_completed_session_economy = (g.last.session_id, g.last.record["ended_at"])
    assert g.check() == "last_session_not_in_final_day"


@pytest.mark.parametrize("case,reason", [
    ("crash-history", "crash_history_present"), ("crash-checked", "crash_history_present"),
    ("pending", "reconnection_possible"), ("outside-pending", "reconnection_possible"),
    ("popped-reference", "reconnection_possible"), ("special-unknown", "period_tail_not_finalized"),
    ("opportunity-unverifiable", "period_tail_not_finalized"),
])
def test_crash_reconnections_and_unclosed_required_session_branch_are_blocked(tail, case, reason):
    g = tail
    if case == "crash-history": g.state.stopped_dates.add(g.context.start_date)
    elif case == "crash-checked": g.state.crash_cs_ticket_checked = True
    elif case in ("pending", "outside-pending"):
        g.state.pending_reconnections[g.processing_date + timedelta(days=int(case == "outside-pending"))] = [g.last]
    elif case == "popped-reference": g.last.reconnect_crash_event_id = 901
    elif case == "special-unknown": g.state.required_refund_session_id = None
    else: g.state.required_refund_session_id = 999
    assert g.check() == reason


def test_executed_special_session_without_its_economy_snapshot_is_not_closed(owner_case):
    g = owner_case("stale-special")
    assert len(g.state.actual_session_timings) == 2 and g.check() is None
    assert len(g.snapshots) == 2
    g.state.last_completed_session_economy = g.snapshots[0]
    assert g.check() == "economy_snapshot_mismatch"


def test_retained_earlier_reconnection_blocks_even_with_empty_pending_queue(owner_case):
    g = owner_case("carry")
    earlier = next(s for daily in g.state.event_plans.values()
                   for s in (daily.mission_session, daily.growth_session, daily.gacha_session)
                   if s is not None and s is not g.last)
    earlier.reconnect_crash_event_id = 901
    assert not g.state.pending_reconnections
    assert g.check() == "reconnection_possible"


@pytest.mark.parametrize("target,field,value,reason", [
    ("state", "refund_plans", [], "refund_plan_unconfirmed"),
    ("plan", "is_required", False, "refund_plan_unconfirmed"),
    ("plan", "plan_sequence", 0, "refund_plan_unconfirmed"),
    ("plan", "completion_attempted", True, "refund_plan_unconfirmed"),
    ("plan", "completion_succeeded", False, "refund_plan_unconfirmed"),
    ("state", "required_payment_id", None, "unresolved_refund_fallback"),
    ("state", "required_payment_id", 999, "unresolved_refund_fallback"),
    ("state", "required_refund_prepared_payment_sequence", None, "unresolved_refund_fallback"),
    ("state", "required_refund_prepared_payment_sequence", 999, "unresolved_refund_fallback"),
    ("state", "actual_payment_count", 0, "unresolved_refund_fallback"),
    ("plan", "refund_id", None, "refund_request_unconfirmed"),
    ("state", "required_refund_id", None, "refund_request_unconfirmed"),
    ("state", "required_refund_id", 999, "refund_request_unconfirmed"),
])
def test_required_plan_payment_and_saved_request_links(tail, target, field, value, reason):
    setattr(getattr(tail, target), field, value)
    assert tail.check() == reason


@pytest.mark.parametrize("field,value", [("user_id", 999), ("refund_source", "additional"),
                                       ("review_status", "requested"), ("completion_candidate_at", None)])
def test_request_must_belong_to_the_confirmed_required_source(tail, field, value):
    tail.plan.prepared_request = replace(tail.plan.prepared_request, **{field: value})
    assert tail.check() == "refund_plan_unconfirmed"


def test_multiple_plans_remain_unsupported(tail):
    tail.state.refund_plans.append(replace(tail.plan, plan_sequence=2, refund_id=None))
    assert tail.check() == "refund_plan_unconfirmed"


@pytest.mark.parametrize("case,expected", [
    ("before-end", "period_tail_time_window_invalid"), ("equal-end", "period_tail_time_window_invalid"),
    ("after-end", None), ("equal-limit", None), ("horizon", "period_tail_time_window_invalid"),
])
def test_open_end_and_inclusive_microsecond_limit_use_actual_earlier_payment(owner_case, case, expected):
    # A real earlier Session's payment permits C=E or E+1us without violating
    # the Generator's >=1 hour delay; the last Session is still unattempted at C.
    delta = {"before-end": timedelta(microseconds=-1), "equal-end": timedelta(),
             "after-end": timedelta(microseconds=1)}.get(case, timedelta(hours=1))
    g = owner_case("two-sessions", candidate_delta=delta)
    if case in ("equal-limit", "horizon"):
        g.plan.prepared_request = replace(g.plan.prepared_request,
            completion_candidate_at=g.limit if case == "equal-limit" else g.horizon)
    assert g.limit < g.horizon and g.horizon - g.limit == timedelta(microseconds=1)
    assert g.check() == expected


@pytest.mark.parametrize("case", ["positive-unsaved", "unassigned-positive", "unknown-with-activity", "future-target", "invalid-saved-time"])
def test_unresolved_missions_are_not_treated_as_absent(tail, case):
    g = tail
    if case == "invalid-saved-time": g.daily.mission_completed_at = g.end
    else:
        g.daily.mission_saved = False
        if case == "unassigned-positive": g.daily.mission_session = g.daily.mission_completed_at = None
        elif case == "unknown-with-activity":
            g.daily.mission_reward_ticket = None
            g.daily.mission_session = g.daily.mission_completed_at = None
        elif case == "future-target":
            g.daily.mission_session = owner._PlannedAnalysisSession(record(g.end + timedelta(minutes=1), 20))
            g.daily.mission_completed_at = g.end + timedelta(minutes=2)
    assert g.check() == "unresolved_mission_source"


def test_zero_reward_and_closed_empty_days_differ_from_unprepared_active_days(tail):
    g = tail
    empty = g.state.event_plans[g.context.start_date]
    assert empty.mission_reward_ticket is None and not empty.mission_saved
    assert not empty.growth_processed and not empty.gacha_processed
    assert g.check() is None  # Closed generation plus no actual eligible activity, not None alone.
    g.daily.mission_reward_ticket = 0
    g.daily.mission_saved = False
    g.daily.mission_session = g.daily.mission_completed_at = None
    assert g.check() is None


def test_cross_midnight_activity_is_not_mistaken_for_an_empty_calendar_day(owner_case):
    g = owner_case("carry")
    day = g.day - timedelta(days=1)
    daily = g.state.event_plans[day]
    assert daily.mission_saved and not daily.growth_processed and not daily.gacha_processed
    assert not any(start.astimezone(GAME_TIMEZONE).date() == day for start, _, _ in g.state.actual_session_timings)
    assert g.check() is None
    daily.mission_saved, daily.mission_reward_ticket = False, None
    daily.mission_session = daily.mission_completed_at = None
    assert g.check() == "unresolved_mission_source"


@pytest.mark.parametrize("field", ["requested_at", "completion_candidate_at"])
def test_naive_request_or_candidate_is_not_normalized_as_local_time(tail, field):
    value = getattr(tail.plan.prepared_request, field).replace(tzinfo=None)
    tail.plan.prepared_request = replace(tail.plan.prepared_request, **{field: value})
    assert tail.check() == "refund_plan_unconfirmed"


@pytest.mark.parametrize("action", ["growth", "gacha"])
@pytest.mark.parametrize("case", ["unprocessed-target", "unassigned-active-day", "processed-without-target"])
def test_daily_actions_require_processed_target_or_proven_absence(tail, action, case):
    g = tail
    setattr(g.daily, action + "_processed", case == "processed-without-target")
    if case != "unprocessed-target": setattr(g.daily, action + "_session", None)
    assert g.check() == "unresolved_daily_action_source"


@pytest.mark.parametrize("final_day,zone,hour", [
    (date(2026, 10, 1), timezone.utc, 18),
    (date(2026, 12, 31), timezone(timedelta(hours=5, minutes=45)), 18),
    (date(2026, 11, 1), ZoneInfo("America/New_York"), 14),
])
def test_calendar_offset_and_dst_representations_preserve_absolute_time(owner_case, final_day, zone, hour):
    g = owner_case(final_day=final_day, hour=hour)
    refs = {s for daily in g.state.event_plans.values()
            for s in (daily.mission_session, daily.growth_session, daily.gacha_session) if s is not None}
    for s in refs:
        for field in ("started_at", "ended_at"): s.record[field] = s.record[field].astimezone(zone)
    for daily in g.state.event_plans.values():
        if daily.mission_completed_at is not None: daily.mission_completed_at = daily.mission_completed_at.astimezone(zone)
    g.state.actual_session_timings = [(s.astimezone(zone), e.astimezone(zone), n)
                                     for s, e, n in g.state.actual_session_timings]
    g.state.last_session_ended_at = g.state.last_session_ended_at.astimezone(timezone.utc)
    g.plan.prepared_request = replace(g.plan.prepared_request,
        requested_at=g.plan.prepared_request.requested_at.astimezone(zone),
        completion_candidate_at=g.plan.prepared_request.completion_candidate_at.astimezone(zone))
    assert g.check() is None


def test_distinct_real_owner_states_and_references_are_not_shared(owner_case):
    first, second = owner_case(user_id=1), owner_case(user_id=2)
    assert first.state is not second.state and first.last is not second.last
    assert first.state.refund_plans is not second.state.refund_plans
    assert first.check() is second.check() is None
    first.state.required_refund_id = None
    assert first.check() == "refund_request_unconfirmed" and second.check() is None


def test_owner_reaches_new_execution_boundary_after_generation(owner_case, isolate_tail_execution):
    g = owner_case()
    isolate_tail_execution.assert_called_once_with(g.context, g.state, g.processing_date)
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None


def test_new_checker_is_not_connected_to_existing_same_day_path(gap, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("tail source checker is not connected yet"))
    monkeypatch.setattr(owner, "_check_analysis_period_tail_refund_sources", forbidden)
    assert gap.run_gap() == "completed"
    forbidden.assert_not_called()
