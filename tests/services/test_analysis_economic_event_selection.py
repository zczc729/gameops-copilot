"""Pure bounded selection applies D2 order; Runtime separately proves input and ledger ownership."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone, tzinfo
import inspect
import random
from typing import Literal, Optional, get_type_hints
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.engine import Connection, Engine

from src.services import analysis_session_timeline_service as timeline
from src.services import data_generation_service as owner
from test_analysis_payment_observation_flow import configure, flow
from test_analysis_session_timeline_service import context


SELECT = owner._select_next_analysis_economic_event
KEY = owner._AnalysisEconomicEventKey
POSITION = owner._AnalysisEconomicExecutionPosition
UTC = timezone.utc
KST = timezone(timedelta(hours=9))
WEST = timezone(timedelta(hours=-7))
NY = ZoneInfo("America/New_York")
AT = datetime(2026, 9, 26, 3, 0, 0, 123456, tzinfo=UTC)
TICK = timedelta(microseconds=1)


def key(at, kind="payment", order=0, scope=None):
    return KEY(at, kind, order, scope)


def test_signature_uses_existing_models_and_python39_literal_results():
    assert get_type_hints(SELECT) == {
        "position": POSITION, "timeline_key": Optional[KEY], "completion_key": Optional[KEY],
        "return": Literal["timeline", "refund_completion", "wait", "empty"],
    }
    assert list(inspect.signature(SELECT).parameters) == ["position", "timeline_key", "completion_key"]


@pytest.mark.parametrize("with_history", [False, True], ids=["unknown-position", "has-history-and-horizon"])
def test_empty_only_means_no_current_candidates_and_does_not_advance_position(with_history):
    last = key(AT) if with_history else None
    horizon = AT + TICK if with_history else None
    dispatched = {4, 8}
    position = POSITION(last, horizon, dispatched)
    assert SELECT(position, None, None) == "empty"
    assert position.last_processed_key is last and position.known_before is horizon
    assert position.dispatched_completion_sequences is dispatched and dispatched == {4, 8}


# Times are microsecond offsets from AT; None is an absent candidate/boundary.
@pytest.mark.parametrize("timeline_offset,completion_offset,horizon,last,expected", [
    (0, None, 1, None, "timeline"),
    (None, 0, 1, None, "refund_completion"),
    (0, 1, 2, None, "timeline"),
    (1, 0, 2, None, "refund_completion"),
    (0, 0, 1, None, "timeline"),
    (0, None, None, None, "wait"),
    (None, 0, None, None, "wait"),
    (0, 1, None, None, "wait"),
    (1, 0, None, None, "wait"),
    (0, None, 0, None, "wait"),
    (None, 0, 0, None, "wait"),
    (0, 1, 0, None, "wait"),
    (1, 0, 0, None, "wait"),
    (0, None, -1, None, "wait"),
    (None, 0, -1, None, "wait"),
    (0, 2, 1, None, "timeline"),  # Only the earlier candidate must be inside the horizon.
    (2, 0, 1, None, "refund_completion"),
    (0, None, 1, -1, "timeline"),
    (None, 0, 1, -1, "refund_completion"),
    (0, 1, 2, 0, "wait"),
    (1, 0, 2, 0, "refund_completion"),
    (0, None, 1, 0, "wait"),
    (None, 0, 1, 0, "refund_completion"),
], ids=["timeline-only", "completion-only", "timeline-first", "completion-first", "candidate-tie",
        "unknown-timeline", "unknown-completion", "unknown-both-timeline-first", "unknown-both-completion-first",
        "timeline-at-horizon", "completion-at-horizon", "earliest-timeline-at-horizon", "earliest-completion-at-horizon",
        "timeline-beyond-horizon", "completion-beyond-horizon", "later-completion-outside", "later-timeline-outside",
        "timeline-after-history", "completion-after-history", "timeline-equals-history", "completion-equals-history",
        "only-timeline-equals-history", "only-completion-equals-history"])
def test_selection_and_strict_known_before_boundary(timeline_offset, completion_offset, horizon, last, expected):
    timeline_key = key(AT + timeline_offset * TICK) if timeline_offset is not None else None
    completion_key = key(AT + completion_offset * TICK, "refund_completion", 9) if completion_offset is not None else None
    position = POSITION(key(AT + last * TICK) if last is not None else None,
                        AT + horizon * TICK if horizon is not None else None, {3})
    before = vars(position).copy()
    assert SELECT(position, timeline_key, completion_key) == expected
    assert all(getattr(position, name) is value for name, value in before.items())
    assert position.dispatched_completion_sequences == {3}


@pytest.mark.parametrize("timeline_at,completion_at,horizon,last,expected", [
    (AT.astimezone(KST), (AT + TICK).astimezone(WEST), AT + 2 * TICK, None, "timeline"),
    ((AT + TICK).astimezone(WEST), AT.astimezone(KST), AT + 2 * TICK, None, "refund_completion"),
    (AT.astimezone(KST), AT.astimezone(WEST), AT + TICK, None, "timeline"),
    (AT, None, AT.astimezone(KST), None, "wait"),
    (None, AT.astimezone(KST), AT.astimezone(WEST), None, "wait"),
    (AT.astimezone(WEST), None, (AT + TICK).astimezone(KST), AT.astimezone(KST), "wait"),
    (datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0), datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1),
     datetime(2026, 11, 1, 7, tzinfo=UTC), None, "timeline"),
    (datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1), datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0),
     datetime(2026, 11, 1, 7, tzinfo=UTC), None, "refund_completion"),
    (datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0), datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1),
     datetime(2026, 11, 1, 7, tzinfo=UTC), None, "timeline"),
    (datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1), None,
     datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0), None, "wait"),
    (None, datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1),
     datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=1), datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0), "refund_completion"),
    (None, datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1), datetime(2026, 11, 1, 7, tzinfo=UTC),
     datetime(2026, 11, 1, 6, 30, tzinfo=UTC), "refund_completion"),
    (datetime.min.replace(tzinfo=timezone(timedelta(hours=14))), None,
     datetime.min.replace(tzinfo=timezone(timedelta(hours=13))), None, "timeline"),
    (None, datetime.max.replace(tzinfo=timezone(timedelta(hours=-13))),
     datetime.max.replace(tzinfo=timezone(timedelta(hours=-14))), None, "refund_completion"),
    (datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC),
     datetime(2027, 1, 1, tzinfo=UTC), None, "timeline"),
], ids=["offsets-timeline-first", "offsets-completion-first", "offsets-same-instant", "offset-horizon-timeline",
        "offset-horizon-completion", "offset-history-tie", "fold-wall-time-reversed", "fold-reverse-candidates",
        "fold-same-wall-distinct-instants", "fold-horizon-is-actually-earlier", "fold-history-is-actually-earlier",
        "fold-history-same-instant-other-zone", "min-without-utc-overflow", "max-without-utc-overflow", "year-microsecond"])
def test_exact_absolute_comparison_including_fold_and_datetime_limits(timeline_at, completion_at, horizon, last, expected):
    timeline_key = key(timeline_at) if timeline_at is not None else None
    completion_key = key(completion_at, "refund_completion", 1) if completion_at is not None else None
    position = POSITION(key(last) if last is not None else None, horizon)
    assert SELECT(position, timeline_key, completion_key) == expected
    assert timeline_key is None or timeline_key.occurred_at is timeline_at
    assert completion_key is None or completion_key.occurred_at is completion_at
    assert position.known_before is horizon


@pytest.mark.parametrize("side", ["timeline", "refund_completion"])
@pytest.mark.parametrize("horizon", [None, AT, AT + TICK], ids=["unknown", "equal", "known"])
def test_backdating_raises_even_when_a_horizon_would_otherwise_require_wait(side, horizon):
    candidate = key(AT - TICK, "payment" if side == "timeline" else side)
    position = POSITION(key(AT), horizon, {1})
    with pytest.raises(ValueError, match="^completion_candidate_at must not precede last_processed_at$"):
        SELECT(position, candidate if side == "timeline" else None, candidate if side != "timeline" else None)
    assert position.dispatched_completion_sequences == {1}
    assert position.last_processed_key.occurred_at is AT and position.known_before is horizon


def test_all_supplied_candidates_are_validated_before_any_wait_or_selection():
    position = POSITION(key(AT), None)
    with pytest.raises(ValueError, match="must not precede last_processed_at"):
        SELECT(position, key(AT + TICK), key(AT - TICK, "refund_completion"))
    with pytest.raises(ValueError, match="must be a timezone-aware datetime"):
        SELECT(position, key(AT), key(AT.replace(tzinfo=None), "refund_completion"))


def test_dst_fold_backdating_is_detected_despite_later_wall_time():
    last = datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1)
    candidate = datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0)
    with pytest.raises(ValueError, match="must not precede last_processed_at"):
        SELECT(POSITION(key(last), None), None, key(candidate, "refund_completion"))


class OffsetlessTimezone(tzinfo):
    def utcoffset(self, dt):
        return None


@pytest.mark.parametrize("field,message_field", [
    ("timeline", "completion_candidate_at"), ("refund_completion", "completion_candidate_at"),
    ("last", "last_processed_at"), ("horizon", "known_before"),
])
@pytest.mark.parametrize("value,error,suffix", [
    (AT.replace(tzinfo=None), ValueError, "must be a timezone-aware datetime"),
    (AT.replace(tzinfo=OffsetlessTimezone()), ValueError, "must be a timezone-aware datetime"),
    (date(2026, 9, 26), TypeError, "must be a datetime"),
    ("2026-09-26T03:00:00Z", TypeError, "must be a datetime"),
])
def test_invalid_time_fields_are_rejected_before_comparison(field, message_field, value, error, suffix):
    position = POSITION(key(AT - TICK), AT + TICK)
    timeline_key, completion_key = key(AT), key(AT + TICK, "refund_completion")
    if field == "timeline": timeline_key = replace(timeline_key, occurred_at=value)
    elif field == "refund_completion": completion_key = replace(completion_key, occurred_at=value)
    elif field == "last": position.last_processed_key = key(value)
    else: position.known_before = value
    if error is TypeError and field in ("last", "horizon"): suffix += " or None"
    with pytest.raises(error) as caught:
        SELECT(position, timeline_key, completion_key)
    assert str(caught.value) == message_field + " " + suffix


@pytest.mark.parametrize("field", ["timeline", "refund_completion", "last"])
def test_a_present_key_cannot_use_none_as_its_event_time(field):
    position = POSITION(key(AT - TICK), AT + TICK)
    timeline_key, completion_key = key(AT), key(AT + TICK, "refund_completion")
    if field == "timeline": timeline_key = replace(timeline_key, occurred_at=None)
    elif field == "refund_completion": completion_key = replace(completion_key, occurred_at=None)
    else: position.last_processed_key = key(None)
    message = ("last_processed_key.occurred_at must be a datetime" if field == "last"
               else "completion_candidate_at must be a datetime")
    with pytest.raises(TypeError) as caught:
        SELECT(position, timeline_key, completion_key)
    assert str(caught.value) == message


@pytest.mark.parametrize("kind", ["payment", "reward", "mission", "growth", "stamina"])
def test_d2_same_time_history_preserves_scope_and_original_timeline_order(kind):
    session = owner._PlannedAnalysisSession(record={})
    last = key(AT, "payment", 4, session)
    # Runtime must additionally seal the actual Cursor input; the pure selector only applies D2.
    candidate = key(AT, kind, 5, session)
    assert SELECT(POSITION(last, AT + TICK), candidate, None) == "timeline"
    assert SELECT(POSITION(last, AT + TICK), replace(candidate, session_scope=None), None) == "wait"


@pytest.mark.parametrize("kind", ["payment", "reward", "mission", "growth", "stamina"])
def test_approved_d2_refund_follows_every_existing_timeline_kind(kind):
    timeline_key = key(AT, kind, 0)
    completion_key = key(AT, "refund_completion", 999)
    assert SELECT(POSITION(known_before=AT + TICK), timeline_key, completion_key) == "timeline"
    assert SELECT(POSITION(known_before=AT + TICK), replace(timeline_key, source_order=9999), completion_key) == "timeline"


@pytest.mark.parametrize("outcome", ["timeline", "refund_completion", "wait", "empty", "error"])
def test_no_input_mutation_no_key_comparison_and_no_sql_rng_or_execution(monkeypatch, outcome):
    session = owner._PlannedAnalysisSession(record={"scope": "original"})
    last = key(AT - TICK, "stamina", 5, session)
    horizon = AT + 3 * TICK
    dispatched = {3, 5}
    position = POSITION(last, horizon, dispatched)
    timeline_key, completion_key = key(AT, scope=session), key(AT + TICK, "refund_completion", 7, session)
    if outcome == "refund_completion": timeline_key = replace(timeline_key, occurred_at=AT + 2 * TICK)
    elif outcome == "wait": position.known_before = AT
    elif outcome == "empty": timeline_key = completion_key = None
    elif outcome == "error": completion_key = replace(completion_key, occurred_at=AT - 2 * TICK)
    original_position, original_session, original_record = vars(position).copy(), vars(session).copy(), session.record.copy()
    keys = [item for item in (last, timeline_key, completion_key) if item is not None]
    original_keys = [vars(item).copy() for item in keys]
    times = [horizon] + [item.occurred_at for item in keys]
    original_times = [(item.isoformat(), item.tzinfo, item.fold) for item in times]
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    validate = Mock(wraps=owner._validate_analysis_refund_completion_position)
    forbidden = Mock(side_effect=AssertionError("selection must be pure and must not order whole Keys"))
    with monkeypatch.context() as patch:
        patch.setattr(owner, "_validate_analysis_refund_completion_position", validate)
        patch.setattr(owner, "engine", forbidden)
        for target, names in (
            (Connection, ("execute", "begin", "begin_nested", "commit", "rollback")),
            (Engine, ("connect", "begin")),
            (owner, ("fetch_refund_payment_context", "fetch_analysis_refund_request_for_update",
                     "fetch_refund_resource_balances_for_update", "_observe_saved_analysis_payment",
                     "_complete_analysis_refund_if_due", "complete_refund_with_connection",
                     "save_prepared_refund_request_with_connection", "_run_due_analysis_refund_requests",
                     "_create_analysis_timeline_cursor", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
            (KEY, ("__lt__", "__le__", "__gt__", "__ge__")),
            (random, ("Random", "random", "randint", "randrange", "choice", "choices", "uniform", "getrandbits", "seed", "setstate", "getstate")),
            (owned, ("random", "randint", "randrange", "choice", "choices", "uniform", "getrandbits", "seed", "setstate", "getstate")),
        ):
            for name in names: patch.setattr(target, name, forbidden)
        if outcome == "error":
            with pytest.raises(ValueError, match="must not precede last_processed_at"):
                SELECT(position, timeline_key, completion_key)
        else:
            assert SELECT(position, timeline_key, completion_key) == outcome
    assert forbidden.mock_calls == []
    assert validate.call_count == (0 if outcome == "empty" else 2)
    assert all(getattr(position, name) is value for name, value in original_position.items())
    assert position.dispatched_completion_sequences is dispatched and dispatched == {3, 5}
    assert all(getattr(session, name) is value for name, value in original_session.items())
    assert session.record == original_record
    for item, original in zip(keys, original_keys):
        assert all(getattr(item, name) is value for name, value in original.items())
    assert [(item.isoformat(), item.tzinfo, item.fold) for item in times] == original_times
    assert owned.getstate() == owned_before and random.getstate() == global_before


def test_existing_public_timeline_is_not_connected_to_selection(context, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("selector must not be wired into Timeline execution"))
    monkeypatch.setattr(owner, "_select_next_analysis_economic_event", forbidden)
    result = timeline.save_analysis_session_timeline_with_connection(
        context.connection, context.saved, [context.payment], [context.mission])
    assert [entry[0] for entry in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times",
        "save_prepared_payment_with_connection", "save_stage_reward_transactions", "save_completed_daily_mission",
        "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions", "update_player_progress_state",
        "fetch_timeline_stage_totals", "fetch_user_character_state"]
    assert result.stage_records is context.saved and result.payments[0].prepared is context.payment
    assert result.missions[0].planned is context.mission
    assert timeline.TIMELINE_PRIORITIES == {"payment": 0, "reward": 1, "mission": 2, "growth": 3, "stamina": 4}
    forbidden.assert_not_called()


def test_existing_owner_payment_observation_is_not_connected_to_selection(flow, monkeypatch):
    setup = flow
    configure(setup, "payment_error", "required")
    forbidden = Mock(side_effect=AssertionError("selector must not be wired into owner execution"))
    monkeypatch.setattr(owner, "_select_next_analysis_economic_event", forbidden)
    owner._save_analysis_session_events(setup.context, setup.state, setup.session, setup.records.prepared.result)
    assert setup.state.actual_payment_count == 1 and len(setup.state.refund_plans) == 1
    assert setup.state.required_refund_id is None
    forbidden.assert_not_called()
