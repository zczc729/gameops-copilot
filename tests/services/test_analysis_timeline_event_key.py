"""Timeline metadata conversion preserves source references and adds no ordering."""
from copy import deepcopy
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
import inspect
import operator
import random
from typing import get_type_hints
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection, Engine

from src.services import analysis_session_timeline_service as timeline
from src.services import data_generation_service as owner
from test_analysis_session_timeline_service import AT, END, START, context
from test_analysis_payment_observation_flow import configure, flow


KINDS = ("payment", "reward", "mission", "growth", "stamina")
BUILD = owner._build_analysis_timeline_event_key


@pytest.fixture
def collected(context):
    session = owner._PlannedAnalysisSession(record=dict(started_at=START, ended_at=END, end_reason="logout"),
        session_id=7, stage_records=context.saved, prepared_payments=(context.payment,))
    plan = timeline._collect_analysis_session_timeline_events(
        context.saved, START, END, "logout", [context.payment], [context.mission])
    return session, plan


def test_signature_uses_existing_python39_session_tuple_and_key_types():
    assert get_type_hints(BUILD) == {
        "session": owner._PlannedAnalysisSession,
        "event": tuple[datetime, int, int, str, object],
        "return": owner._AnalysisEconomicEventKey,
    }
    assert list(inspect.signature(BUILD).parameters) == ["session", "event"]


@pytest.mark.parametrize("kind", KINDS)
def test_all_existing_kinds_preserve_time_kind_order_scope_and_original_event(collected, context, kind):
    session, plan = collected
    events, originals = plan.events, tuple(plan.events)
    event = next(item for item in events if item[3] == kind)
    before = deepcopy((context.saved, context.payment, context.mission))

    key = BUILD(session, event)

    assert isinstance(key, owner._AnalysisEconomicEventKey)
    assert key.occurred_at is event[0] and key.event_kind == event[3] and key.source_order == event[2]
    assert key.session_scope is session and key.session_scope.record is session.record
    assert plan.events is events and all(actual is original for actual, original in zip(events, originals))
    assert event[1] == timeline.TIMELINE_PRIORITIES[kind]
    assert (context.saved, context.payment, context.mission) == before
    assert context.pipeline.mock_calls == []
    assert [field.name for field in fields(key)] == ["occurred_at", "event_kind", "source_order", "session_scope"]


def test_same_time_kinds_remain_distinct_without_reordering_the_collection(collected):
    session, plan = collected
    originals = tuple(plan.events)
    keys = [BUILD(session, event) for event in plan.events]
    assert [key.event_kind for key in keys] == ["stamina", "reward", "growth", "payment", "mission"]
    assert len(set(keys)) == 5 and all(key.occurred_at is AT for key in keys)
    assert all(key.session_scope is session for key in keys)
    assert all(actual is original for actual, original in zip(plan.events, originals))


def test_multiple_payments_keep_original_sequence_instead_of_collection_or_sort_position(context):
    payments = [replace(context.payment, product_id=3, amount_krw=1200, grant_diamonds=120,
        grant_gold=0, grant_material=0, grant_tickets=0, payment_sequence=sequence,
        provider_reference=f"event-key-{sequence}") for sequence in (31, 11, 21)]
    plan = timeline._collect_analysis_session_timeline_events(context.saved, START, END, "logout", payments)
    session = owner._PlannedAnalysisSession(record=dict(started_at=START, ended_at=END, end_reason="logout"),
        session_id=7, stage_records=context.saved, prepared_payments=tuple(payments))
    events = [event for event in plan.events if event[3] == "payment"]
    keys = [BUILD(session, event) for event in events]
    assert [key.source_order for key in keys] == [31, 11, 21]
    assert len(set(keys)) == 3
    assert all(event[4] is payment and key.occurred_at is payment.paid_at
               for event, payment, key in zip(events, payments, keys))
    # The existing producer's ordering remains the original tuple operation.
    ordered = sorted(events, key=lambda event: event[:3])
    assert [BUILD(session, event).source_order for event in ordered] == [11, 21, 31]
    assert [event[4] for event in events] == payments


def test_growth_orders_are_original_list_indices_not_character_ids_or_timestamps(context):
    original = context.saved.prepared.result.growth_retry_records[0]
    later = dict(original, character_id=2, occurred_at=AT + timedelta(seconds=1))
    context.saved.prepared.result.growth_retry_records.append(later)
    plan = timeline._collect_analysis_session_timeline_events(context.saved, START, END, "logout")
    session = owner._PlannedAnalysisSession(record=dict(started_at=START, ended_at=END, end_reason="logout"))
    events = [event for event in plan.events if event[3] == "growth"]
    keys = [BUILD(session, event) for event in events]
    assert [key.source_order for key in keys] == [0, 1]
    assert keys[0] != keys[1] and events[0][4] is original and events[1][4] is later
    assert [event[4]["character_id"] for event in events] == [1, 2]


def test_same_metadata_in_distinct_session_scopes_is_not_collapsed(collected):
    session, plan = collected
    # Existing candidate identity is eq=False even before DB IDs are allocated.
    other = owner._PlannedAnalysisSession(record=session.record.copy())
    event = next(event for event in plan.events if event[3] == "reward")
    first, second = BUILD(session, event), BUILD(other, event)
    assert session.record == other.record and session is not other
    assert first != second and first.session_scope is session and second.session_scope is other
    assert first.occurred_at is second.occurred_at is event[0]
    assert first.source_order == second.source_order == event[2]


@pytest.mark.parametrize("zone", [timezone.utc, START.tzinfo, timezone(timedelta(hours=-7)),
                                 timezone(timedelta(hours=5, minutes=45))],
                         ids=["utc", "kst", "negative-offset", "fractional-offset"])
def test_occurrence_datetime_and_timezone_are_not_normalized(collected, zone):
    session, plan = collected
    original = next(event for event in plan.events if event[3] == "payment")
    at = original[0].astimezone(zone)
    event = (at, *original[1:])
    before = at.isoformat(), at.fold, at.utcoffset()
    key = BUILD(session, event)
    assert key.occurred_at is at and key.occurred_at.tzinfo is zone
    assert (at.isoformat(), at.fold, at.utcoffset()) == before
    assert event[4] is original[4] and key.session_scope is session


def test_priority_and_opaque_payload_are_not_inspected_or_copied():
    class Payload:
        def __copy__(self):
            raise AssertionError("payload must not be copied")
        def __deepcopy__(self, memo):
            raise AssertionError("payload must not be deep-copied")

    class MetadataTuple(tuple):
        def __getitem__(self, index):
            if index in (1, 4):
                raise AssertionError("priority and payload are not part of the key")
            return super().__getitem__(index)

    payload = Payload()
    original = (AT, 0, 11, "payment", payload)
    event = MetadataTuple(original)
    session = owner._PlannedAnalysisSession(record=dict(started_at=START, ended_at=END, end_reason="logout"))
    key = BUILD(session, event)
    assert key.occurred_at is AT and key.event_kind == "payment" and key.source_order == 11
    assert key.session_scope is session
    assert tuple.__getitem__(event, 1) == 0 and tuple.__getitem__(event, 4) is payload
    assert all(actual is expected for actual, expected in zip(event, original))


def test_conversion_does_not_change_existing_execution_position_or_session_state(collected):
    session, plan = collected
    event = plan.events[0]
    existing = owner._AnalysisEconomicEventKey(AT, "refund_completion", 7, None)
    boundary, history = AT - timedelta(seconds=1), {7}
    position = owner._AnalysisEconomicExecutionPosition(existing, boundary, history)
    before_session = vars(session).copy()
    before_record = deepcopy(session.record)
    key = BUILD(session, event)
    assert key is not existing and position.last_processed_key is existing
    assert position.known_before is boundary and position.dispatched_completion_sequences is history
    assert history == {7} and vars(session) == before_session
    assert session.record == before_record


def test_conversion_never_uses_rng_db_validation_or_execution(collected, monkeypatch):
    session, plan = collected
    event = next(event for event in plan.events if event[3] == "payment")
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    original_key = owner._AnalysisEconomicEventKey
    construct = Mock(wraps=original_key)
    forbidden = Mock(side_effect=AssertionError("conversion must only construct a metadata key"))
    with monkeypatch.context() as patch:
        patch.setattr(owner, "engine", forbidden)
        patch.setattr(owner, "_AnalysisEconomicEventKey", construct)
        for target, names in (
            (Connection, ("execute", "begin", "begin_nested")), (Engine, ("connect", "begin")),
            (random, ("Random", "random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "getstate", "setstate")),
            (owner, ("_PlannedAnalysisSession", "_AnalysisEconomicExecutionPosition",
                     "_validate_analysis_refund_completion_position", "_observe_saved_analysis_payment",
                     "_save_analysis_session_events", "_run_daily_analysis_sessions",
                     "_complete_analysis_refund_if_due", "_run_due_analysis_refund_requests",
                     "complete_refund_with_connection", "save_prepared_refund_request_with_connection",
                     "_create_analysis_timeline_cursor", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
            (timeline, ("_collect_analysis_session_timeline_events", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
        ):
            for name in names: patch.setattr(target, name, forbidden)
        key = BUILD(session, event)
    assert forbidden.mock_calls == []
    construct.assert_called_once_with(occurred_at=event[0], event_kind=event[3], source_order=event[2], session_scope=session)
    assert key.session_scope is session and key.occurred_at is event[0]
    assert owned.getstate() == owned_before and random.getstate() == global_before


def test_public_timeline_keeps_priorities_writes_and_results_without_using_the_builder(context, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("builder must not be wired into the existing Timeline"))
    monkeypatch.setattr(owner, "_build_analysis_timeline_event_key", forbidden)
    returned = timeline.save_analysis_session_timeline_with_connection(
        context.connection, context.saved, [context.payment], [context.mission])
    assert [entry[0] for entry in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times",
        "save_prepared_payment_with_connection", "save_stage_reward_transactions", "save_completed_daily_mission",
        "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions", "update_player_progress_state",
        "fetch_timeline_stage_totals", "fetch_user_character_state"]
    assert returned.stage_records is context.saved and returned.payments[0].prepared is context.payment
    assert returned.missions[0].planned is context.mission
    assert timeline.TIMELINE_PRIORITIES == {"payment": 0, "reward": 1, "mission": 2, "growth": 3, "stamina": 4}
    forbidden.assert_not_called()


def test_owner_keeps_original_payment_observation_without_using_the_builder(flow, monkeypatch):
    setup = flow
    configure(setup, "payment_error", "required")
    forbidden = Mock(side_effect=AssertionError("builder must not be wired into owner execution"))
    monkeypatch.setattr(owner, "_build_analysis_timeline_event_key", forbidden)
    owner._save_analysis_session_events(setup.context, setup.state, setup.session, setup.records.prepared.result)
    assert setup.state.actual_payment_count == 1 and len(setup.state.refund_plans) == 1
    assert setup.state.required_refund_id is None
    writes = [entry[0] for entry in setup.base.pipeline.mock_calls if entry[0].startswith("save_")]
    assert writes == ["save_prepared_payment_with_connection", "save_stage_reward_transactions",
                      "save_completed_daily_mission", "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions"]
    forbidden.assert_not_called()


@pytest.mark.parametrize("compare", [operator.lt, operator.le, operator.gt, operator.ge], ids=["lt", "le", "gt", "ge"])
def test_conversion_does_not_define_order_against_an_equal_time_refund_completion(collected, compare):
    session, plan = collected
    key = BUILD(session, next(event for event in plan.events if event[3] == "payment"))
    refund = owner._AnalysisEconomicEventKey(key.occurred_at, "refund_completion", 7, None)
    assert not hasattr(key, "priority") and not hasattr(refund, "priority")
    assert owner._AnalysisEconomicEventKey.__dataclass_params__.order is False
    with pytest.raises(TypeError, match="not supported"):
        compare(key, refund)
