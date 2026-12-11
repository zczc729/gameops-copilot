"""Timeline state models retain aliases without executing or transitioning."""
from copy import deepcopy
from dataclasses import FrozenInstanceError, MISSING, fields, replace
from datetime import datetime
import inspect
import random
from typing import Optional, get_type_hints
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection, Engine

from src.models.analysis_session_timeline_models import AnalysisSessionTimelineResult, SavedTimelineMission, SavedTimelinePayment
from src.services import analysis_session_timeline_service as service
from test_analysis_session_timeline_service import AT, END, START, context, save


PHASE = service._AnalysisTimelinePhase
FIELD_TYPES = {
    "plan": service._AnalysisTimelinePlan,
    "next_event_index": int,
    "payments": list[SavedTimelinePayment],
    "missions": list[SavedTimelineMission],
    "phase": PHASE,
}


@pytest.fixture
def plan(context):
    return service._collect_analysis_session_timeline_events(
        context.saved, START, END, "logout", [context.payment], [context.mission])


@pytest.fixture
def cursor(plan):
    return service._AnalysisTimelineCursor(
        plan=plan, next_event_index=0, payments=[], missions=[], phase=PHASE.READY)


def test_model_has_exact_python39_fields_and_requires_explicit_initialization():
    model = service._AnalysisTimelineCursor

    extras = dict(finalized_result=Optional[AnalysisSessionTimelineResult], input_closed=bool,
                  incremental_storage=Optional[service._IncrementalStageRecordsCursor],
                  published_through=Optional[tuple[datetime, int]])
    assert get_type_hints(model) == dict(FIELD_TYPES, **extras)
    assert [field.name for field in fields(model)] == [*FIELD_TYPES, *extras]
    assert all(field.default is MISSING and field.default_factory is MISSING for field in fields(model)[:5])
    cached = fields(model)[5]
    assert cached.default is None and cached.default_factory is MISSING and cached.init is False
    assert all(not field.init and field.default_factory is MISSING for field in fields(model)[5:])
    assert [field.default for field in fields(model)[6:]] == [True, None, None]
    assert list(inspect.signature(model).parameters) == list(FIELD_TYPES)
    assert all(parameter.default is inspect.Parameter.empty
               for parameter in inspect.signature(model).parameters.values())
    assert model.__dataclass_params__.frozen is False


@pytest.mark.parametrize("missing", FIELD_TYPES)
def test_each_field_must_be_supplied(plan, missing):
    arguments = dict(plan=plan, next_event_index=0, payments=[], missions=[], phase=PHASE.READY)
    arguments.pop(missing)

    with pytest.raises(TypeError, match=missing):
        service._AnalysisTimelineCursor(**arguments)


def test_all_fields_and_provided_result_lists_are_stored_by_reference(context, plan):
    payment = SavedTimelinePayment(context.payment, 501)
    mission = SavedTimelineMission(context.mission, 601, 701)
    payments, missions = [payment], [mission]
    cursor = service._AnalysisTimelineCursor(plan, 2, payments, missions, PHASE.DRAINED)

    assert cursor.plan is plan
    assert cursor.next_event_index == 2 and cursor.phase is PHASE.DRAINED
    assert cursor.payments is payments and cursor.missions is missions
    assert cursor.payments[0] is payment and cursor.payments[0].prepared is context.payment
    assert cursor.missions[0] is mission and cursor.missions[0].planned is context.mission
    assert cursor.payments is not cursor.missions


def test_plan_events_tuples_and_payloads_keep_original_references(context, plan, cursor):
    events = plan.events
    tuples = tuple(events)
    result = context.saved.prepared.result

    assert cursor.plan is plan and cursor.plan.events is events
    assert isinstance(cursor.plan.events, list) and "events" not in vars(cursor)
    assert all(actual is original for actual, original in zip(cursor.plan.events, tuples))
    assert all(isinstance(event, tuple) and len(event) == 5 for event in events)
    assert events[0] == (AT, 4, 0, "stamina", 0)
    assert events[1][4] is result.stage_reward_records[0]
    assert events[2][4] is result.growth_retry_records[0]
    assert events[3][4] is context.payment and events[4][4] is context.mission
    assert cursor.plan.earliest_by_resource is plan.earliest_by_resource
    assert cursor.plan.cancelled_payments is plan.cancelled_payments
    assert cursor.plan.mission_dates is plan.mission_dates


def test_creation_does_not_sort_or_copy_and_existing_caller_can_sort_plan_events(plan):
    events = plan.events
    original_tuples = tuple(events)
    cursor = service._AnalysisTimelineCursor(plan, 0, [], [], PHASE.READY)

    assert [event[3] for event in events] == ["stamina", "reward", "growth", "payment", "mission"]
    assert all(actual is original for actual, original in zip(events, original_tuples))
    assert plan.__dataclass_params__.frozen is True
    with pytest.raises(FrozenInstanceError):
        plan.events = []

    events.sort(key=lambda event: event[:3])  # The existing caller still owns sorting.

    assert cursor.plan.events is events
    assert [event[3] for event in events] == ["payment", "reward", "mission", "growth", "stamina"]
    assert all(any(event is original for original in original_tuples) for event in events)
    assert cursor.next_event_index == 0 and cursor.phase is PHASE.READY


def test_payload_mutations_are_visible_through_the_same_plan_without_replacement(context, cursor):
    reward = context.saved.prepared.result.stage_reward_records[0]
    reward["reward_gold"] = 123

    assert cursor.plan.events[1][4] is reward
    assert cursor.plan.events[1][4]["reward_gold"] == 123


def test_index_updates_only_represent_progress_without_running_or_changing_phase(cursor):
    before = deepcopy(cursor.plan)
    cursor.next_event_index = 2

    assert cursor.plan.events[cursor.next_event_index][3] == "growth"
    assert cursor.phase is PHASE.READY and cursor.payments == cursor.missions == []
    assert cursor.plan == before

    cursor.next_event_index = len(cursor.plan.events)
    assert cursor.phase is PHASE.READY  # No implicit DRAINED transition in the model.
    cursor.phase = PHASE.DRAINED
    assert cursor.next_event_index == len(cursor.plan.events) and cursor.plan == before


def test_payment_and_mission_accumulation_uses_separate_lists(context, cursor):
    payments, missions = cursor.payments, cursor.missions
    first = SavedTimelinePayment(context.payment, 501)
    second = SavedTimelinePayment(replace(context.payment, payment_sequence=2, provider_reference="second"), 502)
    completed = SavedTimelineMission(context.mission, 601, 701)

    cursor.payments.append(first)
    assert cursor.missions == []
    cursor.missions.append(completed)
    cursor.payments.append(second)

    assert cursor.payments is payments and cursor.missions is missions and payments is not missions
    assert payments[0] is first and payments[1] is second and missions[0] is completed
    assert cursor.phase is PHASE.READY and cursor.next_event_index == 0


def test_cursors_can_reference_the_same_plan_without_sharing_execution_state(context, plan):
    first = service._AnalysisTimelineCursor(plan, 0, [], [], PHASE.READY)
    second = service._AnalysisTimelineCursor(plan, 0, [], [], PHASE.READY)
    first.payments.append(SavedTimelinePayment(context.payment, 501))
    first.missions.append(SavedTimelineMission(context.mission, 601, 701))
    first.next_event_index, first.phase = 4, PHASE.FAILED

    assert first.plan is second.plan is plan
    assert first.payments is not second.payments and first.missions is not second.missions
    assert second.payments == second.missions == []
    assert second.next_event_index == 0 and second.phase is PHASE.READY


@pytest.mark.parametrize("owner", ["user", "session"])
def test_user_and_session_cursors_have_independent_plans_lists_and_progress(context, plan, owner):
    saved = deepcopy(context.saved)
    user_id = 43 if owner == "user" else 42
    session_id = 8 if owner == "session" else 7
    saved = replace(saved, prepared=replace(saved.prepared, user_id=user_id, session_id=session_id))
    for attempt in saved.prepared.result.stage_attempt_records:
        attempt["session_id"] = session_id
    payment = replace(context.payment, user_id=user_id, session_id=session_id)
    mission = replace(context.mission, user_id=user_id)
    other_plan = service._collect_analysis_session_timeline_events(
        saved, START, END, "logout", [payment], [mission])
    first = service._AnalysisTimelineCursor(plan, 0, [], [], PHASE.READY)
    second = service._AnalysisTimelineCursor(other_plan, 0, [], [], PHASE.READY)
    other_before = deepcopy(second)

    first.next_event_index, first.phase = 1, PHASE.DRAINED
    first.payments.append(SavedTimelinePayment(context.payment, 501))
    first.missions.append(SavedTimelineMission(context.mission, 601, 701))
    first.plan.events.pop()
    first.plan.earliest_by_resource.clear()

    assert second == other_before and second.plan is other_plan
    assert first.plan is not second.plan and first.plan.events is not second.plan.events
    assert first.payments is not second.payments and first.missions is not second.missions
    assert second.plan.events[3][4] is payment and second.plan.events[4][4] is mission


def test_phase_enum_distinguishes_open_input_waiting_from_closed_input_drained():
    assert [(phase.name, phase.value) for phase in PHASE] == [
        ("READY", "ready"), ("WAITING", "waiting"), ("DRAINED", "drained"),
        ("FINALIZED", "finalized"), ("FAILED", "failed"),
    ]
    assert len(PHASE.__members__) == 5


@pytest.mark.parametrize("phase", list(PHASE), ids=lambda phase: phase.value)
def test_phase_can_be_explicitly_stored_and_reassigned_without_execution(plan, phase):
    cursor = service._AnalysisTimelineCursor(plan, 2, [], [], phase)
    before = deepcopy(plan)

    assert cursor.phase is phase is PHASE(phase.value)
    for next_phase in PHASE:
        cursor.phase = next_phase
        assert cursor.phase is next_phase
        assert cursor.next_event_index == 2 and cursor.payments == cursor.missions == []
        assert cursor.plan is plan and plan == before


@pytest.mark.parametrize("phase", list(PHASE), ids=lambda phase: phase.value)
def test_model_creation_never_uses_rng_db_collection_or_execution(context, plan, monkeypatch, phase):
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    before = deepcopy(plan)
    payments, missions = [], []
    forbidden = Mock(side_effect=AssertionError("cursor construction must only store supplied state"))
    with monkeypatch.context() as patch:
        for name in (*context.mocks, "_collect_analysis_session_timeline_events",
                     "save_analysis_session_timeline_with_connection"):
            patch.setattr(service, name, forbidden)
        for target, names in (
            (Connection, ("execute", "begin", "begin_nested")),
            (Engine, ("connect", "begin")),
            (random, ("Random", "random", "choice", "choices", "randint", "uniform",
                      "randrange", "getrandbits", "seed", "getstate", "setstate")),
        ):
            for name in names:
                patch.setattr(target, name, forbidden)
        cursor = service._AnalysisTimelineCursor(plan, 0, payments, missions, phase)

    assert forbidden.call_count == 0 and plan == before
    assert cursor.plan is plan and cursor.payments is payments and cursor.missions is missions
    assert cursor.next_event_index == 0 and cursor.phase is phase
    assert owned.getstate() == owned_before and random.getstate() == global_before


def test_public_timeline_constructs_one_cursor_and_preserves_existing_pipeline(context, monkeypatch):
    cursor_type = service._AnalysisTimelineCursor
    captured = []

    def construct(**kwargs):
        cursor = cursor_type(**kwargs)
        captured.append(cursor)
        return cursor

    factory = Mock(side_effect=construct)
    monkeypatch.setattr(service, "_AnalysisTimelineCursor", factory)
    before = deepcopy((context.saved, context.payment, context.mission))
    global_before = random.getstate()

    returned = save(context)

    assert factory.call_count == 1
    cursor = captured[0]
    assert factory.call_args.kwargs["phase"] is PHASE.READY
    assert cursor.plan is factory.call_args.kwargs["plan"]
    assert cursor.payments is factory.call_args.kwargs["payments"]
    assert cursor.missions is factory.call_args.kwargs["missions"]
    assert cursor.next_event_index == len(cursor.plan.events) == 5 and cursor.phase is PHASE.FINALIZED
    assert cursor.finalized_result is returned
    assert tuple(cursor.payments) == returned.payments and tuple(cursor.missions) == returned.missions
    assert [call[0] for call in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times",
        "save_prepared_payment_with_connection", "save_stage_reward_transactions", "save_completed_daily_mission",
        "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions", "update_player_progress_state",
        "fetch_timeline_stage_totals", "fetch_user_character_state",
    ]
    assert returned.stage_records is context.saved
    assert returned.payments[0].prepared is context.payment and returned.payments[0].payment_id == 501
    assert returned.missions[0].planned is context.mission
    assert (returned.missions[0].daily_mission_event_id, returned.missions[0].resource_transaction_id) == (601, 701)
    assert returned.cancelled_payments == ()
    assert (context.saved, context.payment, context.mission) == before and random.getstate() == global_before
