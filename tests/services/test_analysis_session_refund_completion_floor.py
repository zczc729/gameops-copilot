"""A completed Session payment plan supplies only a conservative refund floor."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
from itertools import permutations
import random
from typing import Optional, get_type_hints
from unittest.mock import Mock, call
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.engine import Connection, Engine

from src.generation_config import GAME_TIMEZONE, REFUND_COMPLETION_DELAY_HOURS_RANGE
from src.generators import refund_generator as generator
from src.models.payment_models import PreparedPaymentRecord
from src.services import analysis_session_timeline_service as timeline
from src.services import data_generation_service as owner
from test_analysis_payment_observation_flow import configure, flow
from test_analysis_session_timeline_service import context


FLOOR = owner._calculate_analysis_session_refund_completion_floor
LOWER = owner._calculate_analysis_refund_completion_lower_bound
KST = GAME_TIMEZONE
UTC = timezone.utc
WEST = timezone(timedelta(hours=-7))
FRACTIONAL = timezone(timedelta(hours=5, minutes=45))
NY = ZoneInfo("America/New_York")
AT = datetime(2026, 9, 30, 12, 0, 0, 123456, tzinfo=KST)
TICK = timedelta(microseconds=1)
MINIMUM = timedelta(hours=REFUND_COMPLETION_DELAY_HOURS_RANGE[0])
LIMIT = datetime(2026, 10, 1, 23, 59, 59, 999999, tzinfo=KST)


def payment(paid_at, sequence=1, **changes):
    prepared = PreparedPaymentRecord(42, 7, paid_at, sequence, 3, 1200,
                                     f"session-floor-{sequence}", 120, 0, 0, 0)
    return replace(prepared, **changes)


def session(payments=()):
    return owner._PlannedAnalysisSession(
        record=dict(user_id=42, started_at=AT - timedelta(hours=1),
                    ended_at=AT + timedelta(hours=3), end_reason="logout"),
        session_id=7, prepared_payments=tuple(payments),
    )


def clock_fields(value):
    return (value.year, value.month, value.day, value.hour, value.minute, value.second,
            value.microsecond, value.tzinfo, value.fold, value.utcoffset())


def test_signature_uses_existing_session_and_python39_optional_datetime():
    assert get_type_hints(FLOOR) == {"session": owner._PlannedAnalysisSession,
                                    "completion_limit": datetime, "return": Optional[datetime]}
    assert list(inspect.signature(FLOOR).parameters) == ["session", "completion_limit"]


@pytest.mark.parametrize("paid_offsets,limit_offset,expected_offset", [
    ((), 0, None),
    ((0,), 1, 0),
    ((0, 2, 1), 3, 0),
    ((0, 0, 0), 0, 0),
    ((1, -1, 0), 0, -1),
    ((0, 1, 2), -1, None),
    ((1,), 0, None),
    ((0,), 0, 0),
    ((-1, 1), 0, -1),
], ids=["empty", "single", "multiple", "same-instant", "only-some-fit", "all-exceed-limit",
        "one-microsecond-too-late", "inclusive-limit", "one-microsecond-earlier"])
def test_plan_floor_and_none_conditions_preserve_all_input_references(paid_offsets, limit_offset, expected_offset):
    planned = tuple(payment(AT + offset * TICK, index + 1) for index, offset in enumerate(paid_offsets))
    current = session(planned)
    limit = AT + MINIMUM + limit_offset * TICK
    before_session, before_record = vars(current).copy(), deepcopy(current.record)
    before_payments = [vars(item).copy() for item in planned]
    before_times = [clock_fields(item.paid_at) for item in planned] + [clock_fields(limit)]

    result = FLOOR(current, limit)

    assert result == (None if expected_offset is None else AT + MINIMUM + expected_offset * TICK)
    if result is not None: assert result.tzinfo is KST
    assert all(getattr(current, name) is value for name, value in before_session.items())
    assert current.prepared_payments is planned and current.record == before_record
    for item, original in zip(planned, before_payments):
        assert all(getattr(item, name) is value for name, value in original.items())
    assert [clock_fields(item.paid_at) for item in planned] + [clock_fields(limit)] == before_times


@pytest.mark.parametrize("order", list(permutations((0, 1, 2))))
def test_minimum_is_independent_of_input_order_payment_sequence_and_wall_time(order):
    originals = (payment(AT.astimezone(KST), 30), payment((AT + TICK).astimezone(WEST), 10),
                 payment((AT + 2 * TICK).astimezone(FRACTIONAL), 20))
    planned = tuple(originals[index] for index in order)
    current = session(planned)
    assert FLOOR(current, LIMIT.astimezone(UTC)) == AT + MINIMUM
    assert current.prepared_payments is planned
    assert all(actual is originals[index] for actual, index in zip(planned, order))


@pytest.mark.parametrize("paid_times,limit", [
    ((datetime(2026, 3, 8, 1, 30, tzinfo=NY), datetime(2026, 3, 8, 3, 15, tzinfo=NY)),
     datetime(2026, 3, 8, 4, 30, tzinfo=NY)),
    ((datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1), datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0)),
     datetime(2026, 11, 1, 3, tzinfo=NY)),
    ((datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1), datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0)),
     datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1)),
    ((datetime(2026, 9, 30, 23, 30, tzinfo=KST), datetime(2026, 10, 1, 0, 15, tzinfo=KST)), LIMIT),
    ((datetime(2026, 12, 31, 23, 30, tzinfo=KST), datetime(2026, 12, 31, 14, 45, tzinfo=UTC)),
     datetime(2027, 1, 1, 0, 30, tzinfo=KST)),
    ((LIMIT - MINIMUM + TICK, LIMIT - MINIMUM, LIMIT), LIMIT),
    ((LIMIT, LIMIT - MINIMUM + TICK), LIMIT),
], ids=["spring-gap", "fold-reversed-wall-order", "same-wall-distinct-folds", "midnight-month-end",
        "year-end-mixed-offsets", "last-day-exact-limit", "last-day-all-too-late"])
def test_dst_date_and_microsecond_boundaries_match_each_existing_single_payment_result(paid_times, limit):
    current = session(payment(at, index + 1) for index, at in enumerate(paid_times))
    expected_bounds = [LOWER(item.paid_at, limit) for item in current.prepared_payments]
    candidates = [item for item in expected_bounds if item is not None]
    expected = min(candidates, key=lambda at: at.astimezone(UTC)) if candidates else None
    before = [clock_fields(item.paid_at) for item in current.prepared_payments]
    result = FLOOR(current, limit)
    assert result == expected
    if result is not None:
        assert result.tzinfo is KST and result.astimezone(UTC) == expected.astimezone(UTC)
    assert [clock_fields(item.paid_at) for item in current.prepared_payments] == before


@pytest.mark.parametrize("required_product", [2, 4], ids=["ineligible-candidate", "eligible-candidate"])
def test_earlier_natural_payment_is_included_while_later_required_candidate_may_still_be_pending(required_product):
    natural = payment(AT, 1)
    required = payment(AT + timedelta(minutes=20), 2, product_id=required_product)
    if required_product == 2:
        required = replace(required, amount_krw=4900, grant_diamonds=100,
                           grant_gold=100000, grant_material=1200, grant_tickets=10)
    else:
        required = replace(required, amount_krw=11900, grant_diamonds=1300)
    current = session((required, natural))
    state = owner._AnalysisPeriodState(required_refund_prepared_payment_sequence=required.payment_sequence)
    before_state = deepcopy(state)
    assert FLOOR(current, LIMIT) == LOWER(natural.paid_at, LIMIT)
    assert FLOOR(current, LIMIT) < LOWER(required.paid_at, LIMIT)
    assert state == before_state and state.required_payment_id is None


def test_no_product_eligibility_or_crash_payment_filter_is_applied():
    early = payment(AT, 1, product_id=1, amount_krw=9900, grant_diamonds=300)
    later = payment(AT + timedelta(minutes=10), 2)
    current = session((later, early))
    # Conservative plan inspection does not remove even a payment beyond a Crash cutoff.
    current.record.update(end_reason="crash", ended_at=AT - TICK)
    assert FLOOR(current, LIMIT) == LOWER(early.paid_at, LIMIT)
    assert current.prepared_payments == (later, early)


@pytest.mark.parametrize("bounds", ["all-none", "mixed", "equal", "fold", "offsets"])
def test_delegates_each_original_paid_at_in_plan_order_and_returns_original_minimum_object(monkeypatch, bounds):
    planned = (payment(AT, 9), payment(AT + TICK, 3), payment(AT + 2 * TICK, 6))
    first, second = AT + MINIMUM, AT + MINIMUM + TICK
    if bounds == "all-none": results = [None, None, None]
    elif bounds == "mixed": results = [second, None, first]
    elif bounds == "equal": results = [first, first.replace(), None]
    elif bounds == "fold":
        results = [datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1),
                   datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0), None]
    else: results = [second.astimezone(WEST), first.astimezone(KST), None]
    expected = next((item for item in results if item is not None), None)
    if bounds in ("mixed", "offsets"): expected = results[2] if bounds == "mixed" else results[1]
    elif bounds == "fold": expected = results[1]
    delegate = Mock(side_effect=results)
    monkeypatch.setattr(owner, "_calculate_analysis_refund_completion_lower_bound", delegate)
    current = session(planned)

    assert FLOOR(current, LIMIT) is expected

    assert delegate.call_args_list == [call(item.paid_at, LIMIT) for item in planned]
    for args, original in zip(delegate.call_args_list, planned):
        assert args.args[0] is original.paid_at and args.args[1] is LIMIT
    assert current.prepared_payments is planned


def test_empty_plan_returns_none_without_invoking_single_payment_calculation(monkeypatch):
    forbidden = Mock(side_effect=AssertionError("there is no payment to calculate"))
    monkeypatch.setattr(owner, "_calculate_analysis_refund_completion_lower_bound", forbidden)
    assert FLOOR(session(), LIMIT) is None
    forbidden.assert_not_called()


@pytest.mark.parametrize("invalid,error", [(None, TypeError), (AT.replace(tzinfo=None), ValueError)])
def test_invalid_later_payment_propagates_single_payment_error_without_early_success(invalid, error):
    current = session((payment(AT, 1), payment(invalid, 2)))
    planned = current.prepared_payments
    with pytest.raises(error, match="^paid_at must be"):
        FLOOR(current, LIMIT)
    assert current.prepared_payments is planned and planned[1].paid_at is invalid


def test_later_delegate_failure_is_not_hidden_by_an_already_found_floor(monkeypatch):
    current = session((payment(AT, 1), payment(AT + TICK, 2)))
    error = RuntimeError("single-payment calculation failed")
    delegate = Mock(side_effect=[AT + MINIMUM, error])
    monkeypatch.setattr(owner, "_calculate_analysis_refund_completion_lower_bound", delegate)
    with pytest.raises(RuntimeError) as caught:
        FLOOR(current, LIMIT)
    assert caught.value is error and delegate.call_count == 2


@pytest.mark.parametrize("outcome", ["minimum", "all-none", "empty", "error"])
def test_no_db_rng_generation_state_or_economic_position_changes(monkeypatch, outcome):
    current = session((payment(AT, 1), payment(AT + TICK, 2)))
    limit = LIMIT
    if outcome == "all-none": limit = AT
    elif outcome == "empty": current.prepared_payments = ()
    elif outcome == "error": current.prepared_payments += (payment(None, 3),)
    last = owner._AnalysisEconomicEventKey(AT, "payment", 1, current)
    dispatched = {2, 7}
    position = owner._AnalysisEconomicExecutionPosition(last, LIMIT, dispatched)
    state = owner._AnalysisPeriodState(required_refund_prepared_payment_sequence=2)
    before_session, before_state = vars(current).copy(), deepcopy(state)
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    forbidden = Mock(side_effect=AssertionError("Session floor must only delegate and compare times"))
    delegate = Mock(wraps=LOWER)
    with monkeypatch.context() as patch:
        patch.setattr(owner, "engine", forbidden)
        patch.setattr(owner, "_calculate_analysis_refund_completion_lower_bound", delegate)
        for target, names in (
            (Connection, ("execute", "begin", "begin_nested", "commit", "rollback")),
            (Engine, ("connect", "begin")),
            (owner, ("_confirm_required_refund_payment", "_observe_saved_analysis_payment", "_plan_required_analysis_refund",
                     "prepare_refund_request", "_complete_analysis_refund_if_due", "_run_due_analysis_refund_requests",
                     "complete_refund_with_connection", "save_prepared_refund_request_with_connection",
                     "fetch_payment_product_for_save", "fetch_refund_payment_context", "_select_next_analysis_economic_event",
                     "_AnalysisPeriodState", "_AnalysisEconomicEventKey", "_AnalysisEconomicExecutionPosition",
                     "_create_analysis_timeline_cursor", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
            (generator, ("prepare_refund_request", "generate_refund_requested_at", "generate_refund_completed_at",
                         "should_complete_refund", "is_eligible_refund_payment")),
            (random, ("Random", "random", "choice", "choices", "randint", "randrange", "uniform", "getrandbits", "seed", "getstate", "setstate")),
            (owned, ("random", "choice", "choices", "randint", "randrange", "uniform", "getrandbits", "seed", "getstate", "setstate")),
        ):
            for name in names: patch.setattr(target, name, forbidden)
        if outcome == "error":
            with pytest.raises(TypeError, match="^paid_at must be a datetime$"): FLOOR(current, limit)
        else:
            assert FLOOR(current, limit) == (AT + MINIMUM if outcome == "minimum" else None)
    assert forbidden.mock_calls == []
    assert delegate.call_args_list == [call(item.paid_at, limit) for item in current.prepared_payments]
    assert all(getattr(current, name) is value for name, value in before_session.items())
    assert state == before_state and state.required_refund_id is None
    assert position.last_processed_key is last and position.known_before is LIMIT
    assert position.dispatched_completion_sequences is dispatched and dispatched == {2, 7}
    assert owned.getstate() == owned_before and random.getstate() == global_before


def test_existing_public_timeline_does_not_use_session_floor(context, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("Session floor must not be connected to Timeline"))
    monkeypatch.setattr(owner, "_calculate_analysis_session_refund_completion_floor", forbidden)
    result = timeline.save_analysis_session_timeline_with_connection(
        context.connection, context.saved, [context.payment], [context.mission])
    assert [entry[0] for entry in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times",
        "save_prepared_payment_with_connection", "save_stage_reward_transactions", "save_completed_daily_mission",
        "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions", "update_player_progress_state",
        "fetch_timeline_stage_totals", "fetch_user_character_state"]
    assert result.stage_records is context.saved and result.payments[0].prepared is context.payment
    assert result.missions[0].planned is context.mission
    forbidden.assert_not_called()


def test_existing_owner_keeps_payment_observation_and_plan_without_session_floor(flow, monkeypatch):
    setup = flow
    configure(setup, "payment_error", "required")
    forbidden = Mock(side_effect=AssertionError("Session floor must not be connected to owner"))
    monkeypatch.setattr(owner, "_calculate_analysis_session_refund_completion_floor", forbidden)
    owner._save_analysis_session_events(setup.context, setup.state, setup.session, setup.records.prepared.result)
    assert setup.state.actual_payment_count == 1 and len(setup.state.refund_plans) == 1
    assert setup.state.required_refund_id is None
    forbidden.assert_not_called()
