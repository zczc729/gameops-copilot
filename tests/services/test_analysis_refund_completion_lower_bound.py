"""Completion lower bounds follow the Analysis owner's KST-normalized contract.

Raw Generator calls in DST zones retain their existing wall-clock semantics;
they are characterized separately and are not the contract of this helper.
"""
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import inspect
import random
from typing import Optional, get_type_hints
from unittest.mock import Mock, call
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.engine import Connection, Engine

from src import generation_config as config
from src.generators import refund_generator as generator
from src.services import analysis_session_timeline_service as timeline
from src.services import data_generation_service as owner
from test_analysis_payment_observation_flow import configure, flow
from test_analysis_session_timeline_service import context


LOWER = owner._calculate_analysis_refund_completion_lower_bound
KST = config.GAME_TIMEZONE
UTC = timezone.utc
WEST = timezone(timedelta(hours=-7))
FRACTIONAL = timezone(timedelta(hours=5, minutes=45))
NY = ZoneInfo("America/New_York")
BERLIN = ZoneInfo("Europe/Berlin")
AT = datetime(2026, 9, 30, 12, 0, 0, 123456, tzinfo=KST)
TICK = timedelta(microseconds=1)
MINIMUM = timedelta(hours=config.REFUND_COMPLETION_DELAY_HOURS_RANGE[0])
LIMIT = datetime(2026, 10, 1, 23, 59, 59, 999999, tzinfo=KST)


def clock_fields(value):
    return (value.year, value.month, value.day, value.hour, value.minute, value.second,
            value.microsecond, value.tzinfo, value.fold, value.utcoffset())


def test_signature_uses_python39_datetime_and_optional_return():
    assert get_type_hints(LOWER) == {"paid_at": datetime, "completion_limit": datetime,
                                     "return": Optional[datetime]}
    assert list(inspect.signature(LOWER).parameters) == ["paid_at", "completion_limit"]


@pytest.mark.parametrize("paid,limit,expected", [
    (AT, AT + MINIMUM + timedelta(days=1), AT + MINIMUM),
    (AT, AT + MINIMUM, AT + MINIMUM),
    (AT, AT + MINIMUM - TICK, None),
    (AT, AT + MINIMUM + TICK, AT + MINIMUM),
    (AT, AT, None),
    (AT, AT - TICK, None),
    (LIMIT, LIMIT, None),
    (LIMIT - MINIMUM, LIMIT, LIMIT),
    (LIMIT - MINIMUM - TICK, LIMIT, LIMIT - TICK),
    (LIMIT - MINIMUM + TICK, LIMIT, None),
    (datetime(2026, 10, 1, 23, tzinfo=KST), LIMIT, None),
    (datetime(2026, 9, 29, 23, 30, tzinfo=KST), LIMIT, datetime(2026, 9, 30, 0, 30, tzinfo=KST)),
    (datetime(2026, 9, 30, 23, 30, tzinfo=KST), LIMIT, datetime(2026, 10, 1, 0, 30, tzinfo=KST)),
    (datetime(2026, 12, 31, 23, 30, tzinfo=KST), datetime(2027, 1, 2, tzinfo=KST),
     datetime(2027, 1, 1, 0, 30, tzinfo=KST)),
    (datetime(2024, 2, 28, 23, 30, tzinfo=KST), datetime(2024, 3, 1, tzinfo=KST),
     datetime(2024, 2, 29, 0, 30, tzinfo=KST)),
], ids=["later-limit", "inclusive-limit", "one-microsecond-short", "one-microsecond-left",
        "limit-is-payment", "limit-before-payment", "last-instant-payment", "last-instant-exact-bound",
        "last-instant-one-microsecond-left", "last-instant-one-microsecond-short", "last-hour-payment",
        "midnight", "month-end", "year-end", "leap-day"])
def test_kst_bounds_boundaries_none_meaning_and_input_immutability(paid, limit, expected):
    before = clock_fields(paid), clock_fields(limit)
    zones = paid.tzinfo, limit.tzinfo
    result = LOWER(paid, limit)
    assert result == expected
    if result is not None:
        assert result.tzinfo is KST
        assert result - paid == MINIMUM
        assert result.microsecond == paid.microsecond
    assert (clock_fields(paid), clock_fields(limit)) == before
    assert paid.tzinfo is zones[0] and limit.tzinfo is zones[1]


@pytest.mark.parametrize("paid_zone,limit_zone", [
    (KST, UTC), (UTC, KST), (WEST, KST), (KST, WEST), (FRACTIONAL, WEST), (NY, FRACTIONAL),
], ids=["kst-utc", "utc-kst", "west-kst", "kst-west", "fractional-west", "dst-zone-fractional"])
def test_different_offsets_preserve_instant_and_return_existing_owner_kst_result(paid_zone, limit_zone):
    paid = AT.astimezone(paid_zone)
    limit = (AT + MINIMUM).astimezone(limit_zone)
    before = clock_fields(paid), clock_fields(limit)
    result = LOWER(paid, limit)
    assert result == AT + MINIMUM and result.tzinfo is KST
    assert result.astimezone(UTC) - paid.astimezone(UTC) == MINIMUM
    assert (clock_fields(paid), clock_fields(limit)) == before


@pytest.mark.parametrize("paid,limit", [
    (datetime(2026, 3, 8, 1, 30, tzinfo=NY), datetime(2026, 3, 8, 3, 30, tzinfo=NY)),
    (datetime(2026, 3, 8, 1, 30, tzinfo=NY), datetime(2026, 3, 8, 3, 15, tzinfo=NY)),
    (datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0), datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1)),
    (datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1), datetime(2026, 11, 1, 2, 30, tzinfo=NY)),
    (datetime(2026, 11, 1, 0, 30, tzinfo=NY), datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1)),
    (datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0), datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0)),
    (datetime(2026, 3, 29, 1, 30, tzinfo=BERLIN), datetime(2026, 3, 29, 3, 30, tzinfo=BERLIN)),
    (datetime(2026, 10, 25, 2, 30, tzinfo=BERLIN, fold=0), datetime(2026, 10, 25, 2, 30, tzinfo=BERLIN, fold=1)),
], ids=["spring-gap-exact", "spring-gap-short", "fall-same-wall-different-fold", "fall-second-fold",
        "fall-earlier-wall-later-limit", "fall-same-fold-short", "berlin-spring", "berlin-fall"])
def test_dst_inputs_match_generator_after_the_existing_owner_normalization(paid, limit):
    normalized_paid, normalized_limit = paid.astimezone(KST), limit.astimezone(KST)
    minimum, maximum = config.REFUND_COMPLETION_DELAY_HOURS_RANGE
    reference_rng = Mock(spec=random.Random)
    reference_rng.uniform.return_value = minimum * 3600
    before = clock_fields(paid), clock_fields(limit)
    # Only the reference Generator receives a mock draw; LOWER never receives/uses RNG.
    expected = generator.generate_refund_completed_at(normalized_paid, normalized_limit, reference_rng)
    result = LOWER(paid, limit)
    assert result == expected
    if result is not None:
        assert result.tzinfo is KST
        assert result.astimezone(UTC) - paid.astimezone(UTC) == MINIMUM
        assert result.astimezone(UTC) <= limit.astimezone(UTC)
    else:
        assert normalized_paid.astimezone(UTC) + MINIMUM > limit.astimezone(UTC)
    assert reference_rng.mock_calls == [call.uniform(minimum * 3600, maximum * 3600)]
    assert (clock_fields(paid), clock_fields(limit)) == before


def test_raw_fall_generator_wall_arithmetic_remains_outside_the_owner_contract():
    paid = datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0)
    limit = datetime(2026, 11, 2, tzinfo=NY)
    reference_rng = Mock(spec=random.Random)
    reference_rng.uniform.return_value = MINIMUM.total_seconds()
    raw = generator.generate_refund_completed_at(paid, limit, reference_rng)
    result = LOWER(paid, limit)
    assert raw.astimezone(UTC) - paid.astimezone(UTC) == MINIMUM + timedelta(hours=1)
    assert result.astimezone(UTC) - paid.astimezone(UTC) == MINIMUM
    assert raw.astimezone(UTC) != result.astimezone(UTC)


def test_raw_spring_request_can_break_raw_paid_plus_delay_but_not_normalized_owner_bound():
    paid = datetime(2026, 3, 8, 1, 30, tzinfo=NY)
    limit = datetime(2026, 3, 9, tzinfo=NY)
    request_rng = Mock(spec=random.Random)
    request_rng.uniform.return_value = MINIMUM.total_seconds() / 2
    completion_rng = Mock(spec=random.Random)
    completion_rng.uniform.return_value = MINIMUM.total_seconds()
    raw_request = generator.generate_refund_requested_at(paid, limit, request_rng)
    raw_completed = generator.generate_refund_completed_at(raw_request, limit, completion_rng)
    raw_paid_plus_delay = generator.generate_refund_completed_at(paid, limit, completion_rng)
    assert raw_completed.astimezone(UTC) < raw_paid_plus_delay.astimezone(UTC)
    normalized_request = generator.generate_refund_requested_at(paid.astimezone(KST), limit.astimezone(KST), request_rng)
    normalized_completed = generator.generate_refund_completed_at(normalized_request, limit.astimezone(KST), completion_rng)
    assert LOWER(paid, limit).astimezone(UTC) <= normalized_completed.astimezone(UTC)


def test_uses_the_same_config_object_as_generator_and_current_minimum():
    assert owner.REFUND_COMPLETION_DELAY_HOURS_RANGE is config.REFUND_COMPLETION_DELAY_HOURS_RANGE
    assert owner.REFUND_COMPLETION_DELAY_HOURS_RANGE is generator.REFUND_COMPLETION_DELAY_HOURS_RANGE
    result = LOWER(AT, LIMIT)
    assert result - AT == timedelta(hours=config.REFUND_COMPLETION_DELAY_HOURS_RANGE[0])


def test_calculation_reads_configured_minimum_instead_of_hardcoding_one_hour(monkeypatch):
    # A test-local override only; the real config file and existing rules are unchanged.
    changed_range = (2, 72)
    monkeypatch.setattr(owner, "REFUND_COMPLETION_DELAY_HOURS_RANGE", changed_range)
    monkeypatch.setattr(generator, "REFUND_COMPLETION_DELAY_HOURS_RANGE", changed_range)
    result = LOWER(AT, LIMIT)
    assert result == AT + timedelta(hours=changed_range[0])
    reference_rng = Mock(spec=random.Random)
    reference_rng.uniform.return_value = changed_range[0] * 3600
    assert result == generator.generate_refund_completed_at(AT, LIMIT, reference_rng)


class OffsetlessTimezone(tzinfo):
    def utcoffset(self, dt):
        return None


class UntouchedTimezone(tzinfo):
    def utcoffset(self, dt):
        raise AssertionError("paid_at must be validated first")


@pytest.mark.parametrize("field", ["paid_at", "completion_limit"])
@pytest.mark.parametrize("value", [None, date(2026, 9, 30), time(12, tzinfo=UTC), "2026-09-30T12:00:00+09:00",
                                 0, 1.5, True, [], object()],
                         ids=["none", "date", "time", "text", "int", "float", "bool", "list", "object"])
def test_wrong_types_raise_field_specific_type_error(field, value):
    paid, limit = (value, LIMIT) if field == "paid_at" else (AT, value)
    with pytest.raises(TypeError) as caught:
        LOWER(paid, limit)
    assert str(caught.value) == field + " must be a datetime"


@pytest.mark.parametrize("field", ["paid_at", "completion_limit"])
@pytest.mark.parametrize("value", [AT.replace(tzinfo=None), AT.replace(tzinfo=OffsetlessTimezone())],
                         ids=["no-tzinfo", "no-offset"])
def test_naive_inputs_raise_field_specific_value_error(field, value):
    paid, limit = (value, LIMIT) if field == "paid_at" else (AT, value)
    before = clock_fields(value)
    with pytest.raises(ValueError) as caught:
        LOWER(paid, limit)
    assert str(caught.value) == field + " must be a timezone-aware datetime"
    assert clock_fields(value) == before


@pytest.mark.parametrize("paid,error", [(None, TypeError), (AT.replace(tzinfo=None), ValueError)])
def test_payment_validation_precedes_limit_access(paid, error):
    limit = LIMIT.replace(tzinfo=UntouchedTimezone())
    with pytest.raises(error, match="^paid_at must be"):
        LOWER(paid, limit)


def test_datetime_overflow_propagates_like_existing_generator_addition():
    paid = datetime.max.replace(tzinfo=KST) - timedelta(minutes=30)
    limit = datetime.max.replace(tzinfo=KST)
    reference_rng = Mock(spec=random.Random)
    reference_rng.uniform.return_value = MINIMUM.total_seconds()
    with pytest.raises(OverflowError): generator.generate_refund_completed_at(paid, limit, reference_rng)
    with pytest.raises(OverflowError): LOWER(paid, limit)


@pytest.mark.parametrize("outcome", ["future-limit", "equal-limit", "too-late", "invalid"])
def test_no_db_rng_generation_execution_or_position_mutation(monkeypatch, outcome):
    last = owner._AnalysisEconomicEventKey(AT, "payment", 1, None)
    boundary, dispatched = LIMIT, {2, 7}
    position = owner._AnalysisEconomicExecutionPosition(last, boundary, dispatched)
    owned_rng = random.Random(1729)
    owned_before, global_before = owned_rng.getstate(), random.getstate()
    paid, limit = AT, AT + MINIMUM
    if outcome == "future-limit": limit += TICK
    elif outcome == "too-late": limit -= TICK
    elif outcome == "invalid": paid = None
    forbidden = Mock(side_effect=AssertionError("lower bound calculation must only use input times and config"))
    with monkeypatch.context() as patch:
        patch.setattr(owner, "engine", forbidden)
        for target, names in (
            (Connection, ("execute", "begin", "begin_nested", "commit", "rollback")),
            (Engine, ("connect", "begin")),
            (owner, ("prepare_refund_request", "_plan_required_analysis_refund", "_observe_saved_analysis_payment",
                     "_run_due_analysis_refund_requests", "_complete_analysis_refund_if_due",
                     "complete_refund_with_connection", "save_prepared_refund_request_with_connection",
                     "fetch_refund_payment_context", "fetch_analysis_refund_request_for_update",
                     "fetch_refund_resource_balances_for_update", "_select_next_analysis_economic_event",
                     "_AnalysisEconomicEventKey", "_AnalysisEconomicExecutionPosition",
                     "_create_analysis_timeline_cursor", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
            (generator, ("generate_refund_requested_at", "generate_refund_completed_at", "prepare_refund_request",
                         "should_complete_refund", "determine_refund_review_status")),
            (random, ("Random", "random", "choice", "choices", "randint", "randrange", "uniform", "getrandbits", "seed", "getstate", "setstate")),
            (owned_rng, ("random", "choice", "choices", "randint", "randrange", "uniform", "getrandbits", "seed", "getstate", "setstate")),
        ):
            for name in names: patch.setattr(target, name, forbidden)
        if outcome == "invalid":
            with pytest.raises(TypeError, match="^paid_at must be a datetime$"): LOWER(paid, limit)
        else:
            assert LOWER(paid, limit) == (None if outcome == "too-late" else AT + MINIMUM)
    assert forbidden.mock_calls == []
    assert position.last_processed_key is last and position.known_before is boundary
    assert position.dispatched_completion_sequences is dispatched and dispatched == {2, 7}
    assert owned_rng.getstate() == owned_before and random.getstate() == global_before


def test_public_timeline_does_not_use_lower_bound_and_preserves_existing_order(context, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("lower bound must not be connected to Timeline"))
    monkeypatch.setattr(owner, "_calculate_analysis_refund_completion_lower_bound", forbidden)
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


def test_owner_keeps_existing_refund_planning_without_lower_bound_connection(flow, monkeypatch):
    setup = flow
    configure(setup, "payment_error", "required")
    forbidden = Mock(side_effect=AssertionError("lower bound must not be connected to owner execution"))
    monkeypatch.setattr(owner, "_calculate_analysis_refund_completion_lower_bound", forbidden)
    owner._save_analysis_session_events(setup.context, setup.state, setup.session, setup.records.prepared.result)
    assert setup.state.actual_payment_count == 1 and len(setup.state.refund_plans) == 1
    assert setup.state.required_refund_id is None
    forbidden.assert_not_called()
