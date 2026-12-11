"""One logical economic event advances only after successful existing storage."""
from copy import deepcopy
from dataclasses import replace
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.models.analysis_session_timeline_models import SavedTimelineMission, SavedTimelinePayment
from src.services import analysis_session_timeline_service as service
from test_analysis_session_timeline_service import AT, END, START, context, save


PHASE = service._AnalysisTimelinePhase
PARTICIPANTS = {
    "payment": "save_prepared_payment_with_connection",
    "reward": "save_stage_reward_transactions",
    "mission": "save_completed_daily_mission",
    "growth": "save_stage_growth_retry_records",
    "stamina": "save_stage_stamina_cost_transactions",
}


@pytest.fixture
def execution(context):
    plan = service._collect_analysis_session_timeline_events(
        context.saved, START, END, "logout", [context.payment], [context.mission])
    plan.events.sort(key=lambda event: event[:3])
    cursor = service._AnalysisTimelineCursor(plan, 0, [], [], PHASE.READY)
    return SimpleNamespace(context=context, plan=plan, cursor=cursor)


def advance(run):
    return service._advance_analysis_timeline_once(run.context.connection, run.context.saved, run.cursor)


def isolate(run, kind):
    event = next(event for event in run.plan.events if event[3] == kind)
    run.cursor.plan = replace(run.plan, events=[event])
    return event


@pytest.mark.parametrize("kind", PARTICIPANTS)
def test_one_call_stores_one_event_with_original_mapping_payload_and_connection(execution, kind):
    run, context = execution, execution.context
    event = isolate(run, kind)
    before = deepcopy((context.saved, event))
    payments, missions = run.cursor.payments, run.cursor.missions

    returned = advance(run)

    assert [call[0] for call in context.pipeline.mock_calls] == [PARTICIPANTS[kind]]
    kwargs = context.mocks[PARTICIPANTS[kind]].call_args.kwargs
    assert kwargs["connection"] is context.connection
    assert run.cursor.next_event_index == 1 and run.cursor.phase is PHASE.DRAINED
    assert run.cursor.plan.events[0] is event
    assert run.cursor.payments is payments and run.cursor.missions is missions
    if kind != "payment":
        assert returned is None
    if kind == "payment":
        assert kwargs["prepared"] is context.payment
        assert payments == [SavedTimelinePayment(context.payment, 501)] and missions == []
        assert payments[0].prepared is context.payment
        assert returned is payments[-1]
    elif kind == "mission":
        assert kwargs == dict(connection=context.connection, user_id=42, mission_date=AT.date(),
                              completed_at=AT, reward_ticket=1)
        assert missions == [SavedTimelineMission(context.mission, 601, 701)] and payments == []
        assert missions[0].planned is context.mission
    elif kind == "reward":
        assert kwargs["stage_attempt_ids"] is context.saved.stage_attempt_ids
        assert kwargs["stage_reward_records"][0] is event[4]
    elif kind == "growth":
        assert kwargs["growth_retry_records"][0] is event[4]
        assert kwargs["user_character_id_by_character_id"] is context.saved.prepared.user_character_id_by_character_id
    else:
        assert kwargs["stage_attempt_ids"] == [901]
        assert kwargs["stage_attempt_records"][0] is context.saved.prepared.result.stage_attempt_records[0]
    if kind not in ("payment", "mission"):
        assert payments == missions == [] and kwargs["user_id"] == 42
    assert (context.saved, event) == before


def test_same_time_events_advance_one_at_a_time_and_do_not_repeat_when_drained(execution):
    run, context = execution, execution.context
    aliases = run.cursor.plan, run.cursor.payments, run.cursor.missions
    before = deepcopy(run.plan)
    kinds = ["payment", "reward", "mission", "growth", "stamina"]
    for index, kind in enumerate(kinds):
        returned = advance(run)
        if kind == "payment":
            assert returned is run.cursor.payments[-1]
        else:
            assert returned is None
        assert run.cursor.next_event_index == index + 1
        assert run.cursor.phase is (PHASE.DRAINED if index == 4 else PHASE.READY)
        assert [call[0] for call in context.pipeline.mock_calls] == [PARTICIPANTS[name] for name in kinds[:index + 1]]
        assert len(run.cursor.payments) == 1 and len(run.cursor.missions) == int(index >= 2)
    calls = list(context.pipeline.mock_calls)

    assert advance(run) is None
    assert advance(run) is None

    assert context.pipeline.mock_calls == calls and run.plan == before
    assert run.cursor.plan is aliases[0] and run.cursor.payments is aliases[1] and run.cursor.missions is aliases[2]


def test_multiple_payments_match_sorted_sequences_to_actual_service_ids(execution):
    run, context = execution, execution.context
    payments = [replace(context.payment, payment_sequence=sequence, provider_reference=f"p-{sequence}")
                for sequence in (3, 1, 2)]
    plan = service._collect_analysis_session_timeline_events(context.saved, START, END, "logout", payments)
    plan.events.sort(key=lambda event: event[:3])
    run.cursor.plan = plan
    context.mocks[PARTICIPANTS["payment"]].side_effect = [9011, 7001, 8001]
    returned_payments = []
    for index in range(3):
        returned = advance(run)
        returned_payments.append(returned)
        assert returned is run.cursor.payments[-1]
        assert returned.prepared.payment_sequence == index + 1
        assert returned.payment_id == [9011, 7001, 8001][index]
        assert len(run.cursor.payments) == run.cursor.next_event_index == index + 1
        assert run.cursor.phase is PHASE.READY

    assert [(item.prepared.payment_sequence, item.payment_id) for item in run.cursor.payments] == [
        (1, 9011), (2, 7001), (3, 8001),
    ]
    assert run.cursor.payments[0].prepared is payments[1]
    assert run.cursor.payments[1].prepared is payments[2]
    assert run.cursor.payments[2].prepared is payments[0]
    while run.cursor.phase is PHASE.READY:
        assert advance(run) is None
    assert advance(run) is None
    assert context.mocks[PARTICIPANTS["payment"]].call_count == 3
    assert all(actual is original for actual, original in zip(run.cursor.payments, returned_payments))


@pytest.mark.parametrize("empty", [True, False])
def test_ready_cursor_at_end_becomes_drained_without_queries_or_writes(execution, empty):
    run = execution
    if empty:
        run.cursor.plan = replace(run.plan, events=[])
    run.cursor.next_event_index = len(run.cursor.plan.events)
    before = deepcopy(run.cursor)

    assert advance(run) is None

    assert run.cursor.phase is PHASE.DRAINED and run.context.pipeline.mock_calls == []
    assert run.cursor.next_event_index == before.next_event_index
    assert run.cursor.payments == before.payments and run.cursor.missions == before.missions


@pytest.mark.parametrize("phase", [PHASE.DRAINED, PHASE.FINALIZED])
def test_terminal_phase_is_a_noop_without_touching_saved_context(execution, phase):
    run = execution
    run.cursor.phase = phase
    run.cursor.next_event_index = len(run.plan.events)
    before = deepcopy(run.cursor)

    assert service._advance_analysis_timeline_once(run.context.connection, None, run.cursor) is None

    assert run.cursor == before and run.context.pipeline.mock_calls == []


def test_failed_cursor_cannot_resume_or_change_state(execution):
    run = execution
    run.cursor.phase = PHASE.FAILED
    before = deepcopy(run.cursor)

    with pytest.raises(RuntimeError, match="requires a READY cursor"):
        advance(run)

    assert run.cursor == before and run.context.pipeline.mock_calls == []


@pytest.mark.parametrize("kind", PARTICIPANTS)
def test_storage_error_marks_failed_without_index_or_result_success_and_prevents_retry(execution, kind):
    run, context = execution, execution.context
    isolate(run, kind)
    error = RuntimeError("storage failed")
    context.mocks[PARTICIPANTS[kind]].side_effect = error
    returned = []

    with pytest.raises(RuntimeError) as caught:
        returned.append(advance(run))

    assert caught.value is error
    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_event_index == 0
    assert run.cursor.payments == run.cursor.missions == []
    assert returned == []
    calls = list(context.pipeline.mock_calls)
    with pytest.raises(RuntimeError, match="requires a READY cursor"):
        advance(run)
    assert context.pipeline.mock_calls == calls


def test_failure_preserves_completed_prefix_and_original_result_list_references(execution):
    run, context = execution, execution.context
    advance(run)
    advance(run)
    first_payment = run.cursor.payments[0]
    payments, missions = run.cursor.payments, run.cursor.missions
    context.mocks[PARTICIPANTS["mission"]].side_effect = ValueError("mission storage failed")

    with pytest.raises(ValueError, match="mission storage failed"):
        advance(run)

    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_event_index == 2
    assert run.cursor.payments is payments and payments[0] is first_payment
    assert run.cursor.missions is missions and missions == []
    assert context.mocks[PARTICIPANTS["growth"]].call_count == 0
    assert context.mocks[PARTICIPANTS["stamina"]].call_count == 0


@pytest.mark.parametrize("index", [-1, 99, True, 0.5, "0"])
def test_invalid_internal_index_fails_before_storage(execution, index):
    run = execution
    run.cursor.next_event_index = index

    with pytest.raises(ValueError, match="invalid analysis timeline next event index"):
        advance(run)

    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_event_index == index
    assert run.context.pipeline.mock_calls == []


def test_returned_payments_remain_the_same_objects_in_the_final_result_cache(execution):
    run, context = execution, execution.context
    payments = [replace(context.payment, payment_sequence=sequence, provider_reference=f"p-{sequence}")
                for sequence in (3, 1, 2)]
    run.cursor.plan = service._collect_analysis_session_timeline_events(
        context.saved, START, END, "logout", payments, [context.mission])
    run.cursor.plan.events.sort(key=lambda event: event[:3])
    context.mocks[PARTICIPANTS["payment"]].side_effect = [9011, 7001, 8001]
    returned_payments = []
    while run.cursor.phase is PHASE.READY:
        returned = advance(run)
        if returned is not None:
            returned_payments.append(returned)

    assert len(returned_payments) == 3 and run.cursor.phase is PHASE.DRAINED
    assert run.cursor.finalized_result is None
    final = service._finalize_analysis_timeline(context.connection, context.saved, run.cursor)
    assert len(final.payments) == len(run.cursor.payments) == len(returned_payments) == 3
    assert all(actual is original for actual, original in zip(final.payments, returned_payments))
    assert all(actual is original for actual, original in zip(run.cursor.payments, returned_payments))
    assert [item.payment_id for item in returned_payments] == [9011, 7001, 8001]
    assert run.cursor.phase is PHASE.FINALIZED and run.cursor.finalized_result is final
    calls = list(context.pipeline.mock_calls)
    assert service._finalize_analysis_timeline(context.connection, context.saved, run.cursor) is final
    assert advance(run) is None
    assert context.pipeline.mock_calls == calls


def test_mapping_error_propagates_without_consuming_event(execution):
    run = execution
    isolate(run, "stamina")
    run.context.saved = replace(run.context.saved, stage_attempt_ids=[])

    with pytest.raises(IndexError):
        advance(run)

    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_event_index == 0
    assert run.context.pipeline.mock_calls == []


def test_advance_does_not_sort_preflight_finalize_consume_rng_or_control_transactions(execution, monkeypatch):
    run, context = execution, execution.context
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    forbidden = Mock(side_effect=AssertionError("advance must only call the existing event storage participant"))
    with monkeypatch.context() as patch:
        for name in context.mocks:
            if name not in PARTICIPANTS.values():
                patch.setattr(service, name, forbidden)
        patch.setattr(service, "_collect_analysis_session_timeline_events", forbidden)
        for name in ("Random", "random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "setstate"):
            patch.setattr(random, name, forbidden)
        while run.cursor.phase is PHASE.READY:
            advance(run)

    assert forbidden.call_count == 0 and context.connection.mock_calls == []
    assert owned.getstate() == owned_before and random.getstate() == global_before


@pytest.mark.parametrize("failure", ["progress", "totals", "characters"])
def test_public_final_checks_mark_cursor_failed_on_error(context, monkeypatch, failure):
    captured = []
    cursor_type = service._AnalysisTimelineCursor

    def construct(**kwargs):
        cursor = cursor_type(**kwargs)
        captured.append(cursor)
        return cursor

    monkeypatch.setattr(service, "_AnalysisTimelineCursor", construct)
    if failure == "progress":
        context.mocks["update_player_progress_state"].side_effect = RuntimeError("progress failed")
    elif failure == "totals":
        context.mocks["fetch_timeline_stage_totals"].return_value["current_gold"] += 1
    else:
        context.mocks["fetch_user_character_state"].return_value[1][1] += 1

    with pytest.raises(RuntimeError if failure == "progress" else ValueError):
        save(context)

    cursor = captured[0]
    assert cursor.phase is PHASE.FAILED and cursor.next_event_index == len(cursor.plan.events) == 5
    assert cursor.finalized_result is None
    assert len(cursor.payments) == len(cursor.missions) == 1
    assert context.mocks["validate_timeline_storage"].call_count == 1


def test_empty_public_path_advances_once_then_runs_unchanged_final_checks(context, monkeypatch):
    result = replace(context.saved.prepared.result, stage_attempt_records=[], party_power_snapshots=[],
                     growth_retry_records=[], stage_reward_records=[])
    context.saved = replace(context.saved, prepared=replace(context.saved.prepared, result=result), stage_attempt_ids=[])
    original = service._advance_analysis_timeline_once
    phases = []
    cursors = []

    def observe(connection, stage_records, cursor):
        cursors.append(cursor)
        phases.append(cursor.phase)
        original(connection, stage_records, cursor)
        phases.append(cursor.phase)

    monkeypatch.setattr(service, "_advance_analysis_timeline_once", observe)
    returned = save(context, [], [])

    assert phases == [PHASE.READY, PHASE.DRAINED]
    assert len(cursors) == 1 and cursors[0].phase is PHASE.FINALIZED and cursors[0].next_event_index == 0
    assert cursors[0].finalized_result is returned
    assert returned.payments == returned.missions == returned.cancelled_payments == ()
    assert [call[0] for call in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times",
        "update_player_progress_state", "fetch_timeline_stage_totals", "fetch_user_character_state",
    ]
