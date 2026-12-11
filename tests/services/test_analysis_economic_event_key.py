"""Economic keys store owner-local identity without introducing event ordering."""
from copy import deepcopy
from dataclasses import FrozenInstanceError, MISSING, fields, replace
from datetime import datetime, timedelta, timezone
import inspect
import operator
import random
from typing import Optional, get_type_hints
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.engine import Connection, Engine

from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.services import analysis_session_timeline_service as timeline
from src.services import data_generation_service as owner
from test_analysis_session_timeline_service import AT, END, START, context


KEY = owner._AnalysisEconomicEventKey
FIELD_TYPES = dict(occurred_at=datetime, event_kind=str, source_order=int,
                   session_scope=Optional[owner._PlannedAnalysisSession])
KINDS = [("payment", 11), ("reward", 0), ("mission", 0), ("growth", 2), ("stamina", 3),
         ("refund_request", 7), ("refund_completion", 7)]


@pytest.fixture
def session():
    return owner._PlannedAnalysisSession(record=dict(user_id=42, platform="ios", game_version_id=1,
        started_at=START, ended_at=END, end_reason="logout"))


def test_exact_python39_fields_are_explicit_and_no_ordering_or_priority_is_added():
    assert get_type_hints(KEY) == FIELD_TYPES
    assert [field.name for field in fields(KEY)] == list(FIELD_TYPES)
    assert all(field.default is MISSING and field.default_factory is MISSING for field in fields(KEY))
    assert list(inspect.signature(KEY).parameters) == list(FIELD_TYPES)
    assert all(parameter.default is inspect.Parameter.empty for parameter in inspect.signature(KEY).parameters.values())
    assert KEY.__dataclass_params__.frozen is True and KEY.__dataclass_params__.order is False
    assert "__post_init__" not in KEY.__dict__
    assert all(getattr(KEY, name) is getattr(object, name) for name in ("__lt__", "__le__", "__gt__", "__ge__"))


@pytest.mark.parametrize("missing", FIELD_TYPES)
def test_each_field_including_optional_scope_must_be_supplied(session, missing):
    arguments = dict(occurred_at=AT, event_kind="payment", source_order=11, session_scope=session)
    arguments.pop(missing)
    with pytest.raises(TypeError, match=missing):
        KEY(**arguments)


@pytest.mark.parametrize("kind,source_order", KINDS)
def test_same_time_event_kinds_store_exact_fields_and_original_scope(session, kind, source_order):
    scope = None if kind.startswith("refund_") else session
    key = KEY(AT, kind, source_order, scope)
    assert key.occurred_at is AT and key.event_kind == kind and key.source_order == source_order
    assert key.session_scope is scope
    assert vars(key) == dict(occurred_at=AT, event_kind=kind, source_order=source_order, session_scope=scope)
    different = replace(key, event_kind="refund_completion" if kind != "refund_completion" else "payment")
    assert key != different and different.occurred_at is key.occurred_at
    assert not hasattr(key, "priority") and not hasattr(key, "session_sequence")


@pytest.mark.parametrize("field", FIELD_TYPES)
def test_frozen_fields_cannot_be_reassigned_or_deleted(session, field):
    key = KEY(AT, "payment", 11, session)
    before = vars(key).copy()
    with pytest.raises(FrozenInstanceError):
        setattr(key, field, None)
    with pytest.raises(FrozenInstanceError):
        delattr(key, field)
    assert vars(key) == before and key.session_scope is session


@pytest.mark.parametrize("source_order", [1, 3, 7])
def test_same_kind_distinct_original_orders_remain_distinct_without_renumbering(session, source_order):
    first, second = KEY(AT, "growth", 0, session), KEY(AT, "growth", source_order, session)
    assert first != second and first.source_order == 0 and second.source_order == source_order
    assert second.session_scope is first.session_scope is session


def test_session_candidates_with_equal_records_remain_distinct_by_existing_identity(session):
    other = owner._PlannedAnalysisSession(record=session.record.copy())
    assert other.record == session.record and other is not session and other != session
    first, second = KEY(AT, "reward", 0, session), KEY(AT, "reward", 0, other)
    assert first != second and len({first, second}) == 2
    assert first.session_scope is session and second.session_scope is other
    assert session.session_id is other.session_id is None  # No invented DB IDs or Session ordinals.


def test_scope_alias_and_key_identity_survive_actual_id_assignment_crash_and_cleanup(session):
    key = KEY(AT, "payment", 11, session)
    old_hash = hash(key)
    session.session_id = 901
    session.record.update(ended_at=AT, end_reason="crash")
    session.prepared_payments = ()
    session.stage_records = None
    assert key.session_scope is session and key.session_scope.session_id == 901
    assert key.session_scope.record["end_reason"] == "crash"
    assert key.occurred_at is AT and key.source_order == 11
    assert key == KEY(AT, "payment", 11, session) and hash(key) == old_hash
    assert "session_id" not in vars(key)  # Stored identity is never a logical sort key.


@pytest.mark.parametrize("first_at,second_at", [
    (datetime(2026, 9, 30, 23, 59, 59, tzinfo=START.tzinfo), datetime(2026, 10, 1, tzinfo=START.tzinfo)),
    (datetime(2026, 10, 1, 23, 59, 59, tzinfo=START.tzinfo), datetime(2026, 10, 2, tzinfo=START.tzinfo)),
    (datetime(2026, 12, 31, 23, 59, 59, tzinfo=START.tzinfo), datetime(2027, 1, 1, tzinfo=START.tzinfo)),
], ids=["month", "date", "year"])
def test_dates_and_overnight_session_scope_are_preserved_without_grouping(first_at, second_at):
    session = owner._PlannedAnalysisSession(record=dict(started_at=first_at - timedelta(minutes=10),
        ended_at=second_at + timedelta(minutes=10), end_reason="logout"))
    first = KEY(first_at, "mission", 0, session)
    second = KEY(second_at, "mission", 1, session)
    assert first.occurred_at is first_at and second.occurred_at is second_at
    assert first.session_scope is second.session_scope is session
    assert first.occurred_at.date() != second.occurred_at.date()
    # For Session-less events the full occurrence datetime distinguishes dates too.
    assert KEY(first_at, "refund_completion", 7, None) != KEY(second_at, "refund_completion", 7, None)


@pytest.mark.parametrize("zone", [timezone.utc, START.tzinfo, timezone(timedelta(hours=-7)),
                                 timezone(timedelta(hours=5, minutes=45))],
                         ids=["utc", "kst", "negative-offset", "fractional-offset"])
def test_timezone_offset_and_datetime_object_are_preserved(session, zone):
    at = AT.astimezone(zone)
    before = at.isoformat(), at.fold, at.utcoffset()
    key = KEY(at, "payment", 11, session)
    assert key.occurred_at is at and key.occurred_at.tzinfo is zone
    assert (at.isoformat(), at.fold, at.utcoffset()) == before
    assert key.session_scope is session and session.record["started_at"] is START


@pytest.mark.parametrize("fold", [0, 1])
def test_ambiguous_timezone_representation_is_stored_without_normalization(fold):
    at = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"), fold=fold)
    key = KEY(at, "refund_completion", 7, None)
    assert key.occurred_at is at and key.occurred_at.fold == fold
    assert key.occurred_at.utcoffset() == timedelta(hours=-4 if fold == 0 else -5)


def test_refund_request_and_completion_use_existing_plan_sequence_without_database_ids():
    request = PreparedRefundRequest(42, 501, "payment_error", "payment_error", 1200, AT, "approved", AT + timedelta(hours=1))
    plan = PlannedAnalysisRefund(request, plan_sequence=7, is_required=True)
    requested = KEY(request.requested_at, "refund_request", plan.plan_sequence, None)
    completed = KEY(request.completion_candidate_at, "refund_completion", plan.plan_sequence, None)
    plan.refund_id = 601
    assert requested.source_order == completed.source_order == plan.plan_sequence == 7
    assert requested.occurred_at is request.requested_at and completed.occurred_at is request.completion_candidate_at
    assert requested.session_scope is completed.session_scope is None
    assert completed == KEY(plan.prepared_request.completion_candidate_at, "refund_completion", plan.plan_sequence, None)
    assert not hasattr(completed, "refund_id") and not hasattr(completed, "payment_id")


def test_reusing_an_original_order_cannot_distinguish_different_payloads(session):
    # A future window producer must retain the original Session order, not restart at 0.
    first_event = (AT, 1, 0, "reward", {"reward_gold": 100})
    different_payload = (AT, 1, 0, "reward", {"reward_gold": 200})
    first = KEY(first_event[0], first_event[3], first_event[2], session)
    second = KEY(different_payload[0], different_payload[3], different_payload[2], session)
    assert first == second and first_event[4] != different_payload[4]
    assert not hasattr(first, "payload")  # Identity storage is not duplicate validation.


def test_reconstructed_session_objects_are_not_a_persistent_cross_execution_identity(session):
    reconstructed = owner._PlannedAnalysisSession(record=session.record, session_id=session.session_id)
    assert reconstructed.record is session.record
    assert KEY(AT, "payment", 11, session) != KEY(AT, "payment", 11, reconstructed)


def test_sessionless_keys_are_owner_local_not_globally_unique():
    requests = [PreparedRefundRequest(uid, pid, "payment_error", "payment_error", 1200, AT, "approved", None)
                for uid, pid in ((42, 501), (43, 502))]
    plans = [PlannedAnalysisRefund(request, plan_sequence=1) for request in requests]
    keys = [KEY(plan.prepared_request.requested_at, "refund_request", plan.plan_sequence, None) for plan in plans]
    assert requests[0].user_id != requests[1].user_id and keys[0] == keys[1]
    # The existing user/period context owns key collections; the key does not replace it.


@pytest.mark.parametrize("compare", [operator.lt, operator.le, operator.gt, operator.ge], ids=["lt", "le", "gt", "ge"])
@pytest.mark.parametrize("kinds", [("payment", "reward"), ("payment", "refund_completion"),
                                  ("refund_request", "refund_completion")])
def test_even_known_priority_pairs_have_no_model_level_ordering(session, compare, kinds):
    orders = dict(KINDS)
    first, second = KEY(AT, kinds[0], orders[kinds[0]], session), KEY(AT, kinds[1], orders[kinds[1]], session)
    with pytest.raises(TypeError, match="not supported"):
        compare(first, second)


def test_model_cannot_be_implicitly_sorted_by_time_or_refund_kind():
    keys = [KEY(AT + timedelta(seconds=1), "refund_completion", 1, None), KEY(AT, "payment", 11, None)]
    with pytest.raises(TypeError, match="not supported"):
        sorted(keys)


@pytest.mark.parametrize("kind", ["payment", "reward", "mission", "growth", "stamina"])
def test_existing_timeline_tuple_maps_to_metadata_without_replacing_events_or_payloads(context, kind):
    plan = timeline._collect_analysis_session_timeline_events(context.saved, START, END, "logout", [context.payment], [context.mission])
    session = owner._PlannedAnalysisSession(record=dict(started_at=START, ended_at=END, end_reason="logout"),
        session_id=7, stage_records=context.saved, prepared_payments=(context.payment,))
    before, events, original = deepcopy((context.saved, context.payment, context.mission)), plan.events, tuple(plan.events)
    event = next(item for item in events if item[3] == kind)
    at, priority, order, event_kind, payload = event
    key = KEY(at, event_kind, order, session)
    assert key.occurred_at is at and key.event_kind == kind and key.source_order == order
    assert priority == timeline.TIMELINE_PRIORITIES[kind] and "priority" not in vars(key)
    assert plan.events is events and all(actual is previous for actual, previous in zip(events, original))
    assert any(item is event and item[4] is payload for item in plan.events)
    assert (context.saved, context.payment, context.mission) == before and context.pipeline.mock_calls == []


@pytest.mark.parametrize("kind", ["payment", "refund_request", "refund_completion"])
def test_creation_only_stores_references_without_db_rng_or_execution(session, monkeypatch, kind):
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    before = deepcopy(vars(session))
    forbidden = Mock(side_effect=AssertionError("economic key creation must only store fields"))
    with monkeypatch.context() as patch:
        patch.setattr(owner, "engine", forbidden)
        for target, names in (
            (Connection, ("execute", "begin", "begin_nested")), (Engine, ("connect", "begin")),
            (random, ("Random", "random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "getstate", "setstate")),
            (owner, ("_validate_analysis_refund_completion_position", "_complete_analysis_refund_if_due",
                     "_save_analysis_session_events", "_run_daily_analysis_sessions", "_observe_saved_analysis_payment",
                     "_create_analysis_timeline_cursor", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
            (timeline, ("_collect_analysis_session_timeline_events", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
        ):
            for name in names: patch.setattr(target, name, forbidden)
        key = KEY(AT, kind, 11, session)
    assert forbidden.mock_calls == [] and key.session_scope is session and key.occurred_at is AT
    assert vars(session) == before and owned.getstate() == owned_before and random.getstate() == global_before


def test_public_timeline_keeps_original_order_results_and_never_constructs_economic_keys(context, monkeypatch):
    session = owner._PlannedAnalysisSession(record=dict(started_at=START, ended_at=END, end_reason="logout"))
    model = KEY(AT, "refund_completion", 1, session)
    forbidden = Mock(side_effect=AssertionError("Event Key must not be wired into current execution"))
    monkeypatch.setattr(owner, "_AnalysisEconomicEventKey", forbidden)
    returned = timeline.save_analysis_session_timeline_with_connection(
        context.connection, context.saved, [context.payment], [context.mission])
    assert [entry[0] for entry in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times",
        "save_prepared_payment_with_connection", "save_stage_reward_transactions", "save_completed_daily_mission",
        "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions", "update_player_progress_state",
        "fetch_timeline_stage_totals", "fetch_user_character_state"]
    assert returned.stage_records is context.saved and returned.payments[0].prepared is context.payment
    assert returned.missions[0].planned is context.mission and model.session_scope is session
    forbidden.assert_not_called()
    assert timeline.TIMELINE_PRIORITIES == {"payment": 0, "reward": 1, "mission": 2, "growth": 3, "stamina": 4}
