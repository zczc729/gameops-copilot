"""Shared initialization preserves validation order, aliases and execution boundaries."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import random
from unittest.mock import Mock, call

import pytest
from sqlalchemy.exc import SQLAlchemyError

from src.services import analysis_session_timeline_service as service
from test_analysis_session_timeline_service import AT, END, START, context
from test_analysis_timeline_collection import empty_saved


PHASE = service._AnalysisTimelinePhase


@pytest.mark.parametrize("container", [list, tuple])
def test_initialization_retains_collected_plan_and_payloads_and_sorts_after_preflight(context, monkeypatch, container):
    result = context.saved.prepared.result
    result.stage_reward_records.append(dict(result.stage_reward_records[0], attempt_index=1))
    result.growth_retry_records.append(dict(result.growth_retry_records[0], character_id=2))
    payments = container(replace(context.payment, payment_sequence=seq, provider_reference=f"p-{seq}")
                         for seq in (3, 1, 2))
    missions = container([context.mission])
    collected, original_events = [], []
    original_collect, cursor_type = service._collect_analysis_session_timeline_events, service._AnalysisTimelineCursor

    def collect(**kwargs):
        plan = original_collect(**kwargs)
        collected.append(plan)
        original_events.extend(plan.events)
        return plan

    collector = Mock(side_effect=collect)
    constructor = Mock(wraps=cursor_type)
    monkeypatch.setattr(service, "_collect_analysis_session_timeline_events", collector)
    monkeypatch.setattr(service, "_AnalysisTimelineCursor", constructor)
    context.pipeline.attach_mock(collector, "collect")
    context.pipeline.attach_mock(constructor, "construct")

    def preflight(connection, user_id, session_id, ids, dates):
        assert connection is context.connection and (user_id, session_id) == (42, 7)
        assert ids is context.saved.stage_attempt_ids and dates is collected[0].mission_dates
        assert collected[0].events == original_events  # No early sort.

    def latest(connection, user_id, resources):
        assert resources == list(collected[0].earliest_by_resource)
        assert collected[0].events == original_events
        return {}

    context.mocks["validate_timeline_storage"].side_effect = preflight
    context.mocks["fetch_latest_timeline_resource_times"].side_effect = latest
    before = deepcopy((context.saved, payments, missions))

    cursor = service._create_analysis_timeline_cursor(context.connection, context.saved, payments, missions)

    assert [entry[0] for entry in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "collect", "validate_timeline_storage",
        "fetch_latest_timeline_resource_times", "construct"]
    collector.assert_called_once_with(stage_records=context.saved, started_at=START, ended_at=END,
                                     end_reason="logout", prepared_payments=payments, mission_events=missions)
    assert collector.call_args.kwargs["prepared_payments"] is payments
    assert collector.call_args.kwargs["mission_events"] is missions
    assert cursor.plan is collected[0] and cursor.plan.events is collected[0].events
    assert all(any(event is original for original in original_events) for event in cursor.plan.events)
    assert [event[3] for event in cursor.plan.events] == [
        "payment"] * 3 + ["reward"] * 2 + ["mission"] + ["growth"] * 2 + ["stamina"]
    assert all(event[4] is record for event, record in zip(cursor.plan.events[:3], (payments[1], payments[2], payments[0])))
    assert cursor.plan.events[3][4] is result.stage_reward_records[0]
    assert cursor.plan.events[4][4] is result.stage_reward_records[1]
    assert cursor.plan.events[5][4] is context.mission
    assert cursor.plan.events[6][4] is result.growth_retry_records[0]
    assert cursor.plan.events[7][4] is result.growth_retry_records[1]
    assert cursor.plan.events[-1][4] == 0
    assert cursor.next_event_index == 0 and cursor.phase is PHASE.READY
    assert cursor.payments == cursor.missions == [] and cursor.payments is not cursor.missions
    assert cursor.finalized_result is None and "finalized_result" not in constructor.call_args.kwargs
    assert (context.saved, payments, missions) == before


def test_public_service_uses_the_shared_initializer_once_before_advance_and_finalize(context, monkeypatch):
    original_create, original_advance, original_finalize = (
        service._create_analysis_timeline_cursor, service._advance_analysis_timeline_once,
        service._finalize_analysis_timeline)
    cursors, steps = [], []
    payments, missions = [context.payment], [context.mission]

    def create(*args):
        assert args[0] is context.connection and args[1] is context.saved
        assert args[2] is payments and args[3] is missions
        cursor = original_create(*args)
        cursors.append(cursor)
        steps.append("create")
        return cursor

    def advance(connection, records, cursor):
        assert cursor is cursors[0] and cursor.phase is PHASE.READY
        steps.append("advance")
        return original_advance(connection, records, cursor)

    def finalize(connection, records, cursor):
        assert cursor is cursors[0] and cursor.phase is PHASE.DRAINED
        steps.append("finalize")
        return original_finalize(connection, records, cursor)

    monkeypatch.setattr(service, "_create_analysis_timeline_cursor", create)
    monkeypatch.setattr(service, "_advance_analysis_timeline_once", advance)
    monkeypatch.setattr(service, "_finalize_analysis_timeline", finalize)
    returned = service.save_analysis_session_timeline_with_connection(context.connection, context.saved, payments, missions)
    assert steps == ["create"] + ["advance"] * 5 + ["finalize"]
    assert len(cursors) == 1 and cursors[0].finalized_result is returned
    assert returned.stage_records is context.saved and returned.payments[0].prepared is payments[0]
    assert returned.missions[0].planned is missions[0]
    context.mocks["validate_timeline_storage"].assert_called_once()


def test_empty_defaults_start_ready_and_only_advance_marks_drained(context):
    records = empty_saved(context)
    cursor = service._create_analysis_timeline_cursor(context.connection, records)
    assert cursor.plan.events == cursor.plan.cancelled_payments == cursor.plan.mission_dates == []
    assert cursor.plan.earliest_by_resource == {}
    assert cursor.next_event_index == 0 and cursor.phase is PHASE.READY and cursor.finalized_result is None
    calls = list(context.pipeline.mock_calls)
    assert service._advance_analysis_timeline_once(context.connection, records, cursor) is None
    assert cursor.phase is PHASE.DRAINED and cursor.next_event_index == 0
    assert context.pipeline.mock_calls == calls


def test_different_sessions_get_independent_plans_and_result_lists(context):
    first = service._create_analysis_timeline_cursor(context.connection, context.saved, [context.payment], [context.mission])
    second_result = deepcopy(context.saved.prepared.result)
    second_result.stage_attempt_records[0]["session_id"] = 8
    second_records = replace(context.saved, prepared=replace(context.saved.prepared, session_id=8, result=second_result),
                             stage_attempt_ids=[902])
    second = service._create_analysis_timeline_cursor(context.connection, second_records,
                                                     [replace(context.payment, session_id=8)], [context.mission])
    assert first is not second and first.plan is not second.plan
    for field in ("events", "earliest_by_resource", "cancelled_payments", "mission_dates"):
        assert getattr(first.plan, field) is not getattr(second.plan, field)
    assert first.payments is not second.payments and first.missions is not second.missions
    first.payments.append(object())
    first.missions.append(object())
    first.plan.events.clear()
    first.phase, first.next_event_index = PHASE.FAILED, 1
    assert len(second.plan.events) == 5 and second.payments == second.missions == []
    assert second.phase is PHASE.READY and second.next_event_index == 0 and second.finalized_result is None


@pytest.mark.parametrize("reason", ["logout", "crash"])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_normal_and_crash_payment_boundary_preserves_original_objects(context, reason, offset):
    if reason == "crash":
        result = context.saved.prepared.result
        result.crash_attempt_index = 0
        result.stage_attempt_records[0].update(ended_at=END, result="interrupted")
        context.saved = replace(context.saved, crash_event_id=801)
    context.mocks["fetch_analysis_session_for_timeline"].return_value = START, END, reason
    payment = replace(context.payment, paid_at=END + timedelta(microseconds=offset))
    cursor = service._create_analysis_timeline_cursor(context.connection, context.saved, [payment])
    actual = [event[4] for event in cursor.plan.events if event[3] == "payment"]
    included = offset < 0 or (offset == 0 and reason == "logout")
    assert actual == ([payment] if included else [])
    assert cursor.plan.cancelled_payments == ([] if included else [payment])
    assert (actual if included else cursor.plan.cancelled_payments)[0] is payment
    assert cursor.phase is PHASE.READY


@pytest.mark.parametrize("case", ["missing", "bool", "zero", "negative", "text", "duplicate"])
def test_invalid_id_mapping_precedes_session_query_and_other_invalid_inputs(context, case):
    ids = {"missing": [], "bool": [True], "zero": [0], "negative": [-1],
           "text": ["901"], "duplicate": [901, 901]}[case]
    if case == "duplicate":
        context.saved.prepared.result.stage_attempt_records *= 2
    records = replace(context.saved, stage_attempt_ids=ids)
    with pytest.raises(ValueError, match="^invalid timeline stage attempt ID mapping$"):
        service._create_analysis_timeline_cursor(context.connection, records, [replace(context.payment, user_id=99)])
    assert context.pipeline.mock_calls == []


@pytest.mark.parametrize("which", ["start", "end"])
def test_session_time_validation_precedes_crash_and_collection(context, which):
    context.mocks["fetch_analysis_session_for_timeline"].return_value = (
        START.replace(tzinfo=None) if which == "start" else START,
        END.replace(tzinfo=None) if which == "end" else END, "crash")
    with pytest.raises(ValueError, match="^timeline times must be timezone-aware datetimes$"):
        service._create_analysis_timeline_cursor(context.connection, context.saved, [replace(context.payment, user_id=99)])
    assert context.pipeline.mock_calls == [call.fetch_analysis_session_for_timeline(context.connection, 42, 7)]


@pytest.mark.parametrize("case,message", [
    ("id-without-index", "timeline crash ID and index must be present together"),
    ("index-without-id", "timeline crash ID and index must be present together"),
    ("negative-index", "timeline crash must be the final saved attempt"),
    ("nonfinal-index", "timeline crash must be the final saved attempt"),
    ("noncrash-session", "timeline crash must be the final saved attempt"),
    ("wrong-end", "timeline Crash end does not match saved session"),
    ("wrong-result", "timeline Crash end does not match saved session"),
    ("unreported-crash", "timeline Stage result must include the actual Crash"),
])
def test_crash_link_validation_precedes_invalid_collection_inputs(context, case, message):
    result = context.saved.prepared.result
    result.crash_attempt_index = 0
    result.stage_attempt_records[0]["result"] = "interrupted"
    context.saved = replace(context.saved, crash_event_id=801)
    context.mocks["fetch_analysis_session_for_timeline"].return_value = START, AT, "crash"
    if case in ("id-without-index", "unreported-crash"):
        result.crash_attempt_index = None
    if case in ("index-without-id", "unreported-crash"):
        context.saved = replace(context.saved, crash_event_id=None)
    if case == "negative-index": result.crash_attempt_index = -1
    elif case == "nonfinal-index": result.crash_attempt_index = 1
    elif case == "noncrash-session": context.mocks["fetch_analysis_session_for_timeline"].return_value = START, AT, "logout"
    elif case == "wrong-end": result.stage_attempt_records[0]["ended_at"] = END
    elif case == "wrong-result": result.stage_attempt_records[0]["result"] = "loss"
    with pytest.raises(ValueError) as caught:
        service._create_analysis_timeline_cursor(context.connection, context.saved, [replace(context.payment, user_id=99)])
    assert str(caught.value) == message
    assert context.pipeline.mock_calls == [call.fetch_analysis_session_for_timeline(context.connection, 42, 7)]


@pytest.mark.parametrize("failure", ["collect", "storage", "latest"])
def test_python_validation_preflight_and_latest_transaction_checks_keep_failure_order(context, failure):
    payments = [context.payment]
    marker = RuntimeError("existing storage validation failed")
    if failure == "collect":
        payments = [replace(context.payment, user_id=99)]
    if failure in ("collect", "storage"):
        context.mocks["validate_timeline_storage"].side_effect = marker
        context.mocks["fetch_latest_timeline_resource_times"].side_effect = AssertionError("must not run")
    else:
        context.mocks["fetch_latest_timeline_resource_times"].return_value = {"gold": END}
    with pytest.raises(RuntimeError if failure == "storage" else ValueError) as caught:
        service._create_analysis_timeline_cursor(context.connection, context.saved, payments)
    expected = {"collect": "timeline Payment user/session does not match",
                "storage": str(marker), "latest": "timeline event precedes an already saved transaction for the same resource"}
    assert str(caught.value) == expected[failure]
    if failure == "storage": assert caught.value is marker
    assert [entry[0] for entry in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times"
    ][:1 if failure == "collect" else 2 if failure == "storage" else 3]


@pytest.mark.parametrize("dependency", ["fetch_analysis_session_for_timeline", "validate_timeline_storage",
                                        "fetch_latest_timeline_resource_times"])
def test_existing_database_error_is_propagated_without_execution_or_transaction_control(context, dependency):
    marker = SQLAlchemyError("initialization query failed")
    context.mocks[dependency].side_effect = marker
    with pytest.raises(SQLAlchemyError) as caught:
        service._create_analysis_timeline_cursor(context.connection, context.saved, [context.payment], [context.mission])
    assert caught.value is marker
    assert context.pipeline.mock_calls[-1][0] == dependency
    assert not any(entry[0].startswith("save_") or entry[0] == "update_player_progress_state"
                   for entry in context.pipeline.mock_calls)


def test_initialization_consumes_no_rng_and_leaves_prepared_inputs_unchanged(context, monkeypatch):
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    before = deepcopy((context.saved, context.payment, context.mission))
    forbidden = Mock(side_effect=AssertionError("initialization must not consume RNG"))
    with monkeypatch.context() as patch:
        for target in (random, owned):
            for name in ("random", "randint", "randrange", "choice", "choices", "uniform", "getrandbits", "seed", "setstate"):
                patch.setattr(target, name, forbidden)
        patch.setattr(random, "Random", forbidden)
        service._create_analysis_timeline_cursor(context.connection, context.saved, [context.payment], [context.mission])
    forbidden.assert_not_called()
    assert owned.getstate() == owned_before and random.getstate() == global_before
    assert (context.saved, context.payment, context.mission) == before
    assert [entry[0] for entry in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times"]
