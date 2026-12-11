"""Pure backdating checks do not authorize equal-time execution or touch state."""
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import random
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.engine import Connection, Engine

from src.services import data_generation_service as owner


UTC = timezone.utc
KST = timezone(timedelta(hours=9))
WEST = timezone(timedelta(hours=-7))
EAST_EDGE = timezone(timedelta(hours=14))
WEST_EDGE = timezone(timedelta(hours=-14))
NY = ZoneInfo("America/New_York")
AT = datetime(2026, 9, 26, 3, 0, 0, 123456, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)


class OffsetlessTimezone(tzinfo):
    def utcoffset(self, dt):
        return None


class UntouchedTimezone(tzinfo):
    def utcoffset(self, dt):
        raise AssertionError("last_processed_at must not be inspected before candidate validation")


VALID = [
    ("no-previous-utc", AT, None),
    ("no-previous-kst", AT.astimezone(KST), None),
    ("no-previous-negative-offset", AT.astimezone(WEST), None),
    ("same-object", AT, AT),
    ("equal-distinct-object", AT.replace(), AT),
    ("same-instant-kst-utc", AT.astimezone(KST), AT),
    ("same-instant-fractional-offsets", AT.astimezone(timezone(timedelta(hours=5, minutes=45))),
     AT.astimezone(timezone(timedelta(hours=-3, minutes=-30)))),
    ("future-second", AT + timedelta(seconds=1), AT),
    ("future-microsecond", AT + MICROSECOND, AT),
    ("future-despite-earlier-wall-time", (AT + MICROSECOND).astimezone(WEST), AT.astimezone(KST)),
    ("next-date", datetime(2026, 9, 27, tzinfo=UTC), datetime(2026, 9, 26, 23, 59, 59, 999999, tzinfo=UTC)),
    ("next-month", datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 9, 30, 23, 59, 59, 999999, tzinfo=UTC)),
    ("next-year", datetime(2027, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)),
    ("leap-day-start", datetime(2024, 2, 29, tzinfo=UTC), datetime(2024, 2, 28, 23, 59, 59, 999999, tzinfo=UTC)),
    ("leap-day-end", datetime(2024, 3, 1, tzinfo=UTC), datetime(2024, 2, 29, 23, 59, 59, 999999, tzinfo=UTC)),
    ("same-instant-across-year", datetime(2027, 1, 1, 0, 30, tzinfo=KST), datetime(2026, 12, 31, 15, 30, tzinfo=UTC)),
    ("minimum-no-previous", datetime.min.replace(tzinfo=EAST_EDGE), None),
    ("maximum-no-previous", datetime.max.replace(tzinfo=WEST_EDGE), None),
    ("minimum-offset-boundary", datetime.min.replace(tzinfo=timezone(timedelta(hours=13))), datetime.min.replace(tzinfo=EAST_EDGE)),
    ("maximum-offset-boundary", datetime.max.replace(tzinfo=WEST_EDGE), datetime.max.replace(tzinfo=timezone(timedelta(hours=-13)))),
    ("whole-datetime-range", datetime.max.replace(tzinfo=WEST_EDGE), datetime.min.replace(tzinfo=EAST_EDGE)),
    ("dst-fold-future-despite-earlier-wall-time", datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1),
     datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0)),
    ("dst-same-wall-time-later-instant", datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1),
     datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0)),
]

PAST = [
    ("past-microsecond", AT - MICROSECOND, AT),
    ("past-second", AT - timedelta(seconds=1), AT),
    ("past-despite-later-wall-time", (AT - MICROSECOND).astimezone(KST), AT.astimezone(WEST)),
    ("previous-date", datetime(2026, 9, 26, 23, 59, 59, 999999, tzinfo=UTC), datetime(2026, 9, 27, tzinfo=UTC)),
    ("previous-month", datetime(2026, 9, 30, 23, 59, 59, 999999, tzinfo=UTC), datetime(2026, 10, 1, tzinfo=UTC)),
    ("previous-year", datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
    ("previous-leap-day", datetime(2024, 2, 29, 23, 59, 59, 999999, tzinfo=UTC), datetime(2024, 3, 1, tzinfo=UTC)),
    ("minimum-offset-boundary", datetime.min.replace(tzinfo=EAST_EDGE), datetime.min.replace(tzinfo=timezone(timedelta(hours=13)))),
    ("maximum-offset-boundary", datetime.max.replace(tzinfo=timezone(timedelta(hours=-13))), datetime.max.replace(tzinfo=WEST_EDGE)),
    ("whole-datetime-range", datetime.min.replace(tzinfo=EAST_EDGE), datetime.max.replace(tzinfo=WEST_EDGE)),
    ("dst-fold-past-despite-later-wall-time", datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0),
     datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1)),
    ("dst-same-wall-time-earlier-instant", datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0),
     datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1)),
]


def datetime_fields(value):
    return (value.year, value.month, value.day, value.hour, value.minute, value.second,
            value.microsecond, value.tzinfo, value.fold, value.utcoffset())


@pytest.mark.parametrize("case,candidate,processed", VALID, ids=[row[0] for row in VALID])
def test_no_backdating_returns_none_without_modifying_input_datetimes(case, candidate, processed):
    before_candidate = datetime_fields(candidate)
    before_processed = datetime_fields(processed) if processed is not None else None
    candidate_zone, processed_zone = candidate.tzinfo, processed.tzinfo if processed is not None else None

    assert owner._validate_analysis_refund_completion_position(candidate, processed) is None

    assert datetime_fields(candidate) == before_candidate and candidate.tzinfo is candidate_zone
    if processed is not None:
        assert datetime_fields(processed) == before_processed and processed.tzinfo is processed_zone


@pytest.mark.parametrize("case,candidate,processed", PAST, ids=[row[0] for row in PAST])
def test_actual_past_raises_explicit_value_error_without_changing_inputs(case, candidate, processed):
    before = datetime_fields(candidate), datetime_fields(processed)
    candidate_zone, processed_zone = candidate.tzinfo, processed.tzinfo
    with pytest.raises(ValueError) as caught:
        owner._validate_analysis_refund_completion_position(candidate, processed)
    assert str(caught.value) == "completion_candidate_at must not precede last_processed_at"
    assert (datetime_fields(candidate), datetime_fields(processed)) == before
    assert candidate.tzinfo is candidate_zone and processed.tzinfo is processed_zone


INVALID_TYPES = [date(2026, 9, 26), time(12, tzinfo=KST), "2026-09-26T12:00:00+09:00",
                 0, 1.5, True, [], object()]


@pytest.mark.parametrize("field", ["completion_candidate_at", "last_processed_at"])
@pytest.mark.parametrize("value", INVALID_TYPES, ids=["date", "time", "text", "int", "float", "bool", "list", "object"])
def test_invalid_argument_types_raise_field_specific_type_errors(field, value):
    candidate, processed = (value, AT) if field == "completion_candidate_at" else (AT, value)
    with pytest.raises(TypeError) as caught:
        owner._validate_analysis_refund_completion_position(candidate, processed)
    assert str(caught.value) == field + (" must be a datetime" if field == "completion_candidate_at"
                                       else " must be a datetime or None")


def test_none_candidate_is_a_type_error_even_without_previous_event():
    with pytest.raises(TypeError, match="^completion_candidate_at must be a datetime$"):
        owner._validate_analysis_refund_completion_position(None, None)


@pytest.mark.parametrize("field", ["completion_candidate_at", "last_processed_at"])
@pytest.mark.parametrize("value", [AT.replace(tzinfo=None), AT.replace(tzinfo=OffsetlessTimezone())],
                         ids=["missing-tzinfo", "tzinfo-without-offset"])
def test_naive_datetimes_raise_field_specific_value_errors(field, value):
    candidate, processed = (value, None) if field == "completion_candidate_at" else (AT, value)
    before = datetime_fields(value)
    with pytest.raises(ValueError) as caught:
        owner._validate_analysis_refund_completion_position(candidate, processed)
    assert str(caught.value) == field + " must be a timezone-aware datetime"
    assert datetime_fields(value) == before


@pytest.mark.parametrize("candidate,error,message", [
    (None, TypeError, "completion_candidate_at must be a datetime"),
    (date(2026, 9, 26), TypeError, "completion_candidate_at must be a datetime"),
    (AT.replace(tzinfo=None), ValueError, "completion_candidate_at must be a timezone-aware datetime"),
])
def test_candidate_validation_precedes_any_access_to_previous_time(candidate, error, message):
    previous = AT.replace(tzinfo=UntouchedTimezone())
    with pytest.raises(error) as caught:
        owner._validate_analysis_refund_completion_position(candidate, previous)
    assert str(caught.value) == message


@pytest.mark.parametrize("processed,past", [(None, False), (AT, False), (AT + MICROSECOND, True)],
                         ids=["no-previous", "same-time", "past"])
def test_validation_does_not_access_db_rng_or_refund_execution(monkeypatch, processed, past):
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    forbidden = Mock(side_effect=AssertionError("position validation must not use DB, RNG or execution helpers"))
    with monkeypatch.context() as patch:
        patch.setattr(owner, "engine", forbidden)
        for cls, name in ((Engine, "connect"), (Engine, "begin"), (Connection, "execute"),
                          (Connection, "begin"), (Connection, "begin_nested")):
            patch.setattr(cls, name, forbidden)
        for name in ("fetch_refund_payment_context", "fetch_analysis_refund_request_for_update",
                     "fetch_refund_resource_balances_for_update", "_complete_analysis_refund_if_due",
                     "complete_refund_with_connection", "save_prepared_refund_request_with_connection",
                     "_run_due_analysis_refund_requests", "_create_analysis_timeline_cursor",
                     "_advance_analysis_timeline_once", "_finalize_analysis_timeline"):
            patch.setattr(owner, name, forbidden)
        for target in (random, owned):
            for name in ("random", "randint", "randrange", "choice", "choices", "uniform", "getrandbits", "seed", "setstate", "getstate"):
                patch.setattr(target, name, forbidden)
        patch.setattr(random, "Random", forbidden)
        if past:
            with pytest.raises(ValueError, match="^completion_candidate_at must not precede last_processed_at$"):
                owner._validate_analysis_refund_completion_position(AT, processed)
        else:
            assert owner._validate_analysis_refund_completion_position(AT, processed) is None
    forbidden.assert_not_called()
    assert forbidden.mock_calls == []
    assert owned.getstate() == owned_before and random.getstate() == global_before
