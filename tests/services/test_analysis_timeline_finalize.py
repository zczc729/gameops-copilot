"""Final checks preserve SQL participants, aliases and caller-owned failures."""
from copy import deepcopy
from dataclasses import replace
import random
from unittest.mock import Mock

import pytest

from src.models.analysis_session_timeline_models import SavedTimelineMission, SavedTimelinePayment
from src.services import analysis_session_timeline_service as service
from test_analysis_session_timeline_service import END, START, context, save


PHASE = service._AnalysisTimelinePhase
FINAL_PARTICIPANTS = [
    "update_player_progress_state", "fetch_timeline_stage_totals", "fetch_user_character_state",
]


@pytest.fixture
def cursor(context):
    plan = service._collect_analysis_session_timeline_events(
        context.saved, START, END, "logout", [context.payment], [context.mission])
    plan.events.sort(key=lambda event: event[:3])
    return service._AnalysisTimelineCursor(
        plan, len(plan.events), [SavedTimelinePayment(context.payment, 501)],
        [SavedTimelineMission(context.mission, 601, 701)], PHASE.DRAINED)


def finalize(context, cursor):
    return service._finalize_analysis_timeline(context.connection, context.saved, cursor)


def test_normal_finalization_preserves_update_values_order_and_result_references(context, cursor):
    cancelled = replace(context.payment, paid_at=END, payment_sequence=2, provider_reference="cancelled")
    cursor.plan.cancelled_payments.append(cancelled)
    plan, payments, missions = cursor.plan, cursor.payments, cursor.missions
    before = deepcopy((context.saved, plan, payments, missions))
    state = context.saved.prepared.result.updated_player_state

    returned = finalize(context, cursor)

    assert [entry[0] for entry in context.pipeline.mock_calls] == FINAL_PARTICIPANTS
    context.mocks["update_player_progress_state"].assert_called_once_with(
        connection=context.connection, user_id=42, current_stage_id=state.current_stage_id,
        account_exp_total=state.account_exp_total, account_level=state.account_level)
    context.mocks["fetch_timeline_stage_totals"].assert_called_once_with(context.connection, 42)
    context.mocks["fetch_user_character_state"].assert_called_once_with(connection=context.connection, user_id=42)
    assert cursor.phase is PHASE.FINALIZED and cursor.finalized_result is returned
    assert cursor.next_event_index == len(plan.events) == 5
    assert cursor.plan is plan and cursor.payments is payments and cursor.missions is missions
    assert returned.stage_records is context.saved
    assert returned.payments[0] is payments[0] and returned.missions[0] is missions[0]
    assert returned.payments[0].prepared is context.payment and returned.missions[0].planned is context.mission
    assert returned.cancelled_payments[0] is cancelled
    assert (context.saved, plan, payments, missions) == before


def test_repeated_finalization_returns_identical_result_without_any_sql(context, cursor, monkeypatch):
    returned = finalize(context, cursor)
    before = deepcopy(cursor)
    context.pipeline.reset_mock()
    forbidden = Mock(side_effect=AssertionError("a finalized cursor must not perform any work"))
    for name in (*context.mocks, "_collect_analysis_session_timeline_events", "_advance_analysis_timeline_once"):
        monkeypatch.setattr(service, name, forbidden)

    for _ in range(3):
        assert finalize(context, cursor) is returned

    assert cursor == before and cursor.finalized_result is returned
    assert forbidden.call_count == 0 and context.pipeline.mock_calls == []


def test_empty_drained_cursor_runs_same_final_checks_and_returns_empty_tuples(context):
    result = replace(context.saved.prepared.result, stage_attempt_records=[], party_power_snapshots=[],
                     growth_retry_records=[], stage_reward_records=[])
    context.saved = replace(context.saved, prepared=replace(context.saved.prepared, result=result), stage_attempt_ids=[])
    plan = service._collect_analysis_session_timeline_events(context.saved, START, END, "logout")
    cursor = service._AnalysisTimelineCursor(plan, 0, [], [], PHASE.DRAINED)

    returned = finalize(context, cursor)

    assert plan.events == [] and cursor.next_event_index == 0
    assert cursor.phase is PHASE.FINALIZED and cursor.finalized_result is returned
    assert returned.stage_records is context.saved
    assert returned.payments == returned.missions == returned.cancelled_payments == ()
    assert [entry[0] for entry in context.pipeline.mock_calls] == FINAL_PARTICIPANTS


@pytest.mark.parametrize("phase", [PHASE.READY, PHASE.FAILED])
def test_unfinished_and_failed_phases_refuse_finalization_without_work(context, cursor, phase):
    cursor.phase = phase
    before = deepcopy(cursor)

    with pytest.raises(RuntimeError, match="requires a DRAINED cursor"):
        finalize(context, cursor)

    assert cursor == before and cursor.finalized_result is None
    assert context.pipeline.mock_calls == []


def test_finalized_without_cached_result_is_an_explicit_state_error(context, cursor):
    cursor.phase = PHASE.FINALIZED

    with pytest.raises(RuntimeError, match="requires a cached result"):
        finalize(context, cursor)

    assert cursor.phase is PHASE.FINALIZED and cursor.finalized_result is None
    assert context.pipeline.mock_calls == []


def test_cached_result_cannot_be_reused_with_another_stage_context(context, cursor):
    returned = finalize(context, cursor)
    context.pipeline.reset_mock()
    other_records = deepcopy(context.saved)
    assert other_records == context.saved and other_records is not context.saved

    with pytest.raises(ValueError, match="context does not match cached result"):
        service._finalize_analysis_timeline(context.connection, other_records, cursor)

    assert cursor.phase is PHASE.FINALIZED and cursor.finalized_result is returned
    assert context.pipeline.mock_calls == []


def test_drained_cursor_with_unexecuted_events_fails_before_update(context, cursor):
    cursor.next_event_index -= 1

    with pytest.raises(RuntimeError, match="requires all events to be drained"):
        finalize(context, cursor)

    assert cursor.phase is PHASE.FAILED and cursor.finalized_result is None
    assert cursor.next_event_index == 4 and context.pipeline.mock_calls == []


def test_unfinalized_cursor_cannot_replace_a_stale_success_cache(context, cursor):
    returned = finalize(context, cursor)
    cursor.phase = PHASE.DRAINED
    context.pipeline.reset_mock()

    with pytest.raises(RuntimeError, match="already has a cached result"):
        finalize(context, cursor)

    assert cursor.phase is PHASE.FAILED and cursor.finalized_result is returned
    assert context.pipeline.mock_calls == []


@pytest.mark.parametrize("participant", FINAL_PARTICIPANTS)
def test_participant_errors_preserve_identity_prior_effects_index_and_results(context, cursor, participant):
    error = RuntimeError("original finalization failure")
    effects = []
    context.mocks["update_player_progress_state"].side_effect = lambda **kwargs: effects.append(kwargs)
    context.mocks[participant].side_effect = error
    before = deepcopy((cursor.plan, cursor.payments, cursor.missions))

    with pytest.raises(RuntimeError) as caught:
        finalize(context, cursor)

    assert caught.value is error
    assert cursor.phase is PHASE.FAILED and cursor.finalized_result is None
    assert cursor.next_event_index == 5 and (cursor.plan, cursor.payments, cursor.missions) == before
    assert [entry[0] for entry in context.pipeline.mock_calls] == FINAL_PARTICIPANTS[:FINAL_PARTICIPANTS.index(participant) + 1]
    assert len(effects) == int(participant != "update_player_progress_state")
    calls = list(context.pipeline.mock_calls)
    with pytest.raises(RuntimeError, match="requires a DRAINED cursor"):
        finalize(context, cursor)
    assert context.pipeline.mock_calls == calls


@pytest.mark.parametrize("name", [
    "current_stage_id", "account_exp_total", "account_level", "user_power",
    "current_gold", "current_growth_material", "current_stamina",
])
def test_each_stage_balance_progress_and_power_mismatch_keeps_original_error(context, cursor, name):
    context.mocks["fetch_timeline_stage_totals"].return_value[name] += 1

    with pytest.raises(ValueError) as caught:
        finalize(context, cursor)

    assert str(caught.value) == "timeline final Stage balances/progress/power do not match prepared state"
    assert cursor.phase is PHASE.FAILED and cursor.finalized_result is None and cursor.next_event_index == 5
    assert [entry[0] for entry in context.pipeline.mock_calls] == FINAL_PARTICIPANTS[:2]


@pytest.mark.parametrize("mapping,missing", [(0, False), (0, True), (1, False), (1, True)])
def test_character_breakthrough_and_power_mismatches_keep_original_error(context, cursor, mapping, missing):
    actual = context.mocks["fetch_user_character_state"].return_value[mapping]
    if missing:
        actual.pop(1)
    else:
        actual[1] += 1

    with pytest.raises(ValueError) as caught:
        finalize(context, cursor)

    assert str(caught.value) == "timeline final character power/breakthrough does not match prepared state"
    assert cursor.phase is PHASE.FAILED and cursor.finalized_result is None
    assert cursor.next_event_index == 5 and [entry[0] for entry in context.pipeline.mock_calls] == FINAL_PARTICIPANTS


def test_result_construction_failure_does_not_record_finalization_success(context, cursor, monkeypatch):
    error = RuntimeError("result construction failed after all checks")
    factory = Mock(side_effect=error)
    monkeypatch.setattr(service, "AnalysisSessionTimelineResult", factory)

    with pytest.raises(RuntimeError) as caught:
        finalize(context, cursor)

    assert caught.value is error and cursor.phase is PHASE.FAILED and cursor.finalized_result is None
    assert cursor.next_event_index == 5 and len(cursor.payments) == len(cursor.missions) == 1
    assert [entry[0] for entry in context.pipeline.mock_calls] == FINAL_PARTICIPANTS
    factory.assert_called_once_with(context.saved, tuple(cursor.payments), tuple(cursor.missions), ())


def test_result_cache_is_not_a_constructor_input_and_is_independent_per_cursor(context, cursor):
    other = service._AnalysisTimelineCursor(cursor.plan, 5, [], [], PHASE.DRAINED)
    assert cursor.finalized_result is other.finalized_result is None
    returned = finalize(context, cursor)

    assert cursor.finalized_result is returned and other.finalized_result is None
    assert other.phase is PHASE.DRAINED and other.payments == other.missions == []
    with pytest.raises(TypeError, match="finalized_result"):
        service._AnalysisTimelineCursor(cursor.plan, 5, [], [], PHASE.DRAINED, finalized_result=returned)


def test_finalize_does_not_preflight_collect_advance_consume_rng_or_control_transactions(context, cursor, monkeypatch):
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    forbidden = Mock(side_effect=AssertionError("finalization only runs the three existing participants"))
    with monkeypatch.context() as patch:
        for name in (*context.mocks, "_collect_analysis_session_timeline_events", "_advance_analysis_timeline_once"):
            if name not in FINAL_PARTICIPANTS:
                patch.setattr(service, name, forbidden)
        for name in ("Random", "random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "setstate"):
            patch.setattr(random, name, forbidden)
        returned = finalize(context, cursor)
        assert finalize(context, cursor) is returned

    assert forbidden.call_count == 0 and context.connection.mock_calls == []
    assert owned.getstate() == owned_before and random.getstate() == global_before


def test_public_driver_delegates_once_after_drain_and_never_revalidates(context, monkeypatch):
    original = service._finalize_analysis_timeline
    observed = []

    def observe(connection, records, cursor):
        assert connection is context.connection and records is context.saved
        assert cursor.phase is PHASE.DRAINED and cursor.next_event_index == len(cursor.plan.events) == 5
        assert cursor.finalized_result is None
        observed.append(cursor)
        return original(connection, records, cursor)

    monkeypatch.setattr(service, "_finalize_analysis_timeline", observe)
    returned = save(context)

    assert len(observed) == 1 and observed[0].finalized_result is returned
    assert observed[0].phase is PHASE.FINALIZED
    context.mocks["validate_timeline_storage"].assert_called_once()
    assert [entry[0] for entry in context.pipeline.mock_calls][-3:] == FINAL_PARTICIPANTS
