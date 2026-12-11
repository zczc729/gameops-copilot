"""Chunk boundaries reuse public initialization and preserve all participants."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import random
from unittest.mock import Mock

import pytest

from analysis_timeline_resume_support import MODES, PHASE, PUBLIC_SAVE, SplitTimeline
from src.services import analysis_session_timeline_service as service
from test_analysis_session_timeline_service import AT, END, START, context


COUNTS = {"mixed": 7, "crash": 3, "end-payment": 4, "empty": 0, "mission-only": 1}
CASES = [(scenario, mode) for scenario, count in COUNTS.items() for mode in MODES
         if mode not in ("after-one", "after-three") or count >= (1 if mode == "after-one" else 3)]
PARTICIPANTS = {
    "payment": "save_prepared_payment_with_connection", "reward": "save_stage_reward_transactions",
    "mission": "save_completed_daily_mission", "growth": "save_stage_growth_retry_records",
    "stamina": "save_stage_stamina_cost_transactions",
}


def configure(context, scenario):
    payments = [replace(context.payment, payment_sequence=sequence, provider_reference=f"p-{sequence}")
                for sequence in (3, 1, 2)]
    missions = [context.mission]
    if scenario == "crash":
        result = context.saved.prepared.result
        result.crash_attempt_index = 0
        result.stage_attempt_records[0]["result"] = "interrupted"
        result.stage_reward_records.clear()
        result.growth_retry_records.clear()
        context.saved = replace(context.saved, crash_event_id=801)
        context.mocks["fetch_analysis_session_for_timeline"].return_value = START, AT, "crash"
        payments = [replace(item, paid_at=AT + timedelta(microseconds=item.payment_sequence - 2))
                    for item in payments]
        missions = [replace(context.mission, completed_at=AT - timedelta(microseconds=1))]
    elif scenario == "end-payment":
        payments, missions = [replace(context.payment, paid_at=END)], []
    elif scenario in ("empty", "mission-only"):
        result = replace(context.saved.prepared.result, stage_attempt_records=[], party_power_snapshots=[],
                         stage_reward_records=[], growth_retry_records=[])
        context.saved = replace(context.saved, prepared=replace(context.saved.prepared, result=result), stage_attempt_ids=[])
        payments, missions = [], missions if scenario == "mission-only" else []
    context.mocks["save_prepared_payment_with_connection"].side_effect = lambda *, connection, prepared: 500 + prepared.payment_sequence
    return payments, missions


@pytest.mark.parametrize("scenario,mode", CASES, ids=[f"{scenario}-{mode}" for scenario, mode in CASES])
def test_chunked_and_continuous_results_calls_ids_references_and_rng_are_identical(context, monkeypatch, scenario, mode):
    payments, missions = configure(context, scenario)
    before = deepcopy((context.saved, payments, missions))
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    continuous_results, continuous_steps = [], []
    original_advance = service._advance_analysis_timeline_once

    def observe(connection, records, cursor):
        index = cursor.next_event_index
        kind = cursor.plan.events[index][3] if cursor.plan.events else None
        returned = original_advance(connection, records, cursor)
        continuous_results.append(returned)
        continuous_steps.append((index, kind, cursor.next_event_index, cursor.phase))
        return returned

    with monkeypatch.context() as patch:
        patch.setattr(service, "_advance_analysis_timeline_once", observe)
        continuous = PUBLIC_SAVE(context.connection, context.saved, payments, missions)
    continuous_calls = list(context.pipeline.mock_calls)
    context.pipeline.reset_mock()

    def on_pause(run):
        assert run.connection is context.connection and run.records is context.saved
        assert owned.getstate() == owned_before and random.getstate() == global_before

    forbidden = Mock(side_effect=AssertionError("pauses and Timeline execution must not consume RNG"))
    with monkeypatch.context() as patch:
        for name in ("Random", "random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "setstate"):
            patch.setattr(random, name, forbidden)
        run = SplitTimeline(context.connection, context.saved, payments, missions, on_pause)
        assert [call[0] for call in context.pipeline.mock_calls] == [
            "fetch_analysis_session_for_timeline", "validate_timeline_storage", "fetch_latest_timeline_resource_times"]
        assert len(run.cursor.plan.events) == COUNTS[scenario]
        run.drain(mode)
        calls_before_final = list(context.pipeline.mock_calls)
        assert service._advance_analysis_timeline_once(run.connection, run.records, run.cursor) is None
        assert context.pipeline.mock_calls == calls_before_final
        divided = run.finalize()
        assert context.pipeline.mock_calls == continuous_calls
        assert service._finalize_analysis_timeline(run.connection, run.records, run.cursor) is divided
        assert service._advance_analysis_timeline_once(run.connection, run.records, run.cursor) is None
        assert context.pipeline.mock_calls == continuous_calls

    assert forbidden.call_count == 0
    assert divided == continuous and divided.stage_records is continuous.stage_records is context.saved
    assert run.advance_results == continuous_results and run.steps == continuous_steps
    returned_payments = [item for item in run.advance_results if item is not None]
    assert len(returned_payments) == len(divided.payments)
    assert all(actual is original for actual, original in zip(divided.payments, returned_payments))
    assert run.cursor.finalized_result is divided and run.cursor.next_event_index == COUNTS[scenario]
    assert all(actual is original for actual, original in zip(divided.payments, run.cursor.payments))
    assert all(actual is original for actual, original in zip(divided.missions, run.cursor.missions))
    assert [(item.prepared.payment_sequence, item.payment_id) for item in divided.payments] == [
        (item.prepared.payment_sequence, 500 + item.prepared.payment_sequence) for item in divided.payments]
    assert context.mocks["validate_timeline_storage"].call_count == 1
    assert (context.saved, payments, missions) == before
    assert owned.getstate() == owned_before and random.getstate() == global_before
    count = COUNTS[scenario]
    if mode == "before-first":
        expected_pauses = [0]
    elif mode in ("after-one", "after-three"):
        expected_pauses = [1 if mode == "after-one" else 3]
    elif mode == "every-event":
        expected_pauses = list(range(1, count + 1)) or [0]
    else:
        expected_pauses = [count]
    assert [index for index, _ in run.pauses] == expected_pauses
    if scenario == "mixed":
        assert [event[3] for event in run.cursor.plan.events] == ["payment"] * 3 + ["reward", "mission", "growth", "stamina"]
        assert [item.prepared.payment_sequence for item in divided.payments] == [1, 2, 3]
    elif scenario == "crash":
        assert [item.prepared.payment_sequence for item in divided.payments] == [1]
        assert [item.payment_sequence for item in divided.cancelled_payments] == [3, 2]
    if not count:
        assert run.steps == [(0, None, 0, PHASE.DRAINED)]


@pytest.mark.parametrize("kind", PARTICIPANTS)
def test_event_failure_after_pause_preserves_successful_prefix_index_and_exception(context, kind):
    payments, missions = configure(context, "mixed")
    run = SplitTimeline(context.connection, context.saved, payments, missions)
    target = next(index for index, event in enumerate(run.cursor.plan.events) if event[3] == kind)
    run.advance(target)
    run.pause()
    successful = tuple(run.cursor.payments), tuple(run.cursor.missions)
    partial_effects = []
    error = RuntimeError(f"{kind} failed after partial storage")

    def fail(**kwargs):
        partial_effects.append(kwargs)
        raise error

    context.mocks[PARTICIPANTS[kind]].side_effect = fail
    with pytest.raises(RuntimeError) as caught:
        run.advance(1)

    assert caught.value is error and len(partial_effects) == 1
    assert len(run.advance_results) == target
    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_event_index == target
    assert (tuple(run.cursor.payments), tuple(run.cursor.missions)) == successful
    assert run.cursor.finalized_result is None
    calls = list(context.pipeline.mock_calls)
    with pytest.raises(RuntimeError, match="requires a READY cursor"):
        service._advance_analysis_timeline_once(run.connection, run.records, run.cursor)
    with pytest.raises(RuntimeError, match="requires a DRAINED cursor"):
        run.finalize()
    assert context.pipeline.mock_calls == calls


@pytest.mark.parametrize("failure", ["update", "totals", "characters"])
def test_finalization_failure_after_multiple_chunks_keeps_failed_cursor_and_original_error(context, failure):
    payments, missions = configure(context, "mixed")
    run = SplitTimeline(context.connection, context.saved, payments, missions)
    run.drain("every-event")
    if failure == "update":
        error = RuntimeError("progress update failed")
        context.mocks["update_player_progress_state"].side_effect = error
    elif failure == "totals":
        context.mocks["fetch_timeline_stage_totals"].return_value["current_gold"] += 1
    else:
        context.mocks["fetch_user_character_state"].return_value[1][1] += 1
    with pytest.raises(RuntimeError if failure == "update" else ValueError) as caught:
        run.finalize()
    if failure == "update":
        assert caught.value is error
    else:
        assert str(caught.value) == ("timeline final Stage balances/progress/power do not match prepared state"
                                    if failure == "totals" else "timeline final character power/breakthrough does not match prepared state")
    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_event_index == 7
    assert run.cursor.finalized_result is None and len(run.cursor.payments) == 3 and len(run.cursor.missions) == 1
    calls = list(context.pipeline.mock_calls)
    with pytest.raises(RuntimeError, match="requires a DRAINED cursor"):
        run.finalize()
    assert context.pipeline.mock_calls == calls


@pytest.mark.parametrize("failure", ["mapping", "duplicate-payment", "mission-date", "preflight", "future-resource"])
def test_split_initialization_preserves_public_validation_order_and_does_not_create_a_cursor(context, failure):
    payments, missions = configure(context, "mixed")
    if failure == "mapping":
        context.saved = replace(context.saved, stage_attempt_ids=[])
    elif failure == "duplicate-payment":
        payments.append(payments[0])
    elif failure == "mission-date":
        missions = [replace(context.mission, mission_date=AT.date() - timedelta(days=1))]
    elif failure == "preflight":
        context.mocks["validate_timeline_storage"].side_effect = ValueError("existing storage rejected")
    else:
        context.mocks["fetch_latest_timeline_resource_times"].return_value = {"gold": END}
    with pytest.raises(ValueError) as continuous:
        PUBLIC_SAVE(context.connection, context.saved, payments, missions)
    calls = list(context.pipeline.mock_calls)
    context.pipeline.reset_mock()
    with pytest.raises(ValueError) as divided:
        SplitTimeline(context.connection, context.saved, payments, missions)
    assert str(divided.value) == str(continuous.value)
    assert context.pipeline.mock_calls == calls
    assert not any(call[0].startswith("save_") or call[0] == "update_player_progress_state" for call in calls)
