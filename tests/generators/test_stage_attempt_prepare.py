"""One draw per attempt; preparation preserves the original post-processing boundary."""
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields, replace
from datetime import timedelta
from unittest.mock import Mock

import pytest

from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from test_stage_session_advance import START, PHASE, controlled, execution


@pytest.mark.parametrize("cleared,outcome", [(False, "win"), (True, "win"), (False, "loss")])
def test_prepare_returns_original_record_and_snapshot_without_economic_or_history_changes(controlled, monkeypatch, cleared, outcome):
    run = controlled
    run.outcome = outcome
    cursor, result = run.cursor, run.cursor.result
    if cleared: result.updated_player_state.cleared_stage_ids.append(2)
    run.context = replace(run.context, ordered_payment_grants=[StagePaymentGrant(START, 100, 10)])
    before, rng_before = deepcopy(cursor), run.inner.getstate()
    draw = generator.generate_stage_attempt_record
    produced = []
    def generate(**kwargs):
        value = draw(**kwargs)
        produced.append(value)
        return value
    mocked_draw = Mock(side_effect=generate)
    monkeypatch.setattr(generator, "generate_stage_attempt_record", mocked_draw)
    forbidden = Mock(side_effect=AssertionError("preparation cannot apply economic or post-loss effects"))
    for name in ("_apply_stage_payment_grants_until", "_apply_stage_win_rewards",
                 "_determine_stage_post_loss_action", "_execute_stage_growth_retry"):
        monkeypatch.setattr(generator, name, forbidden)

    prepared = generator._prepare_stage_attempt_step(run.context, cursor)

    assert prepared.attempt_record is produced[0][0]
    assert prepared.party_power_snapshot == {101: 300, 102: 300, 103: 300}
    assert prepared.party_power_snapshot is not result.updated_power_contribution_by_character_id
    assert prepared.has_cleared_stage is cleared and prepared.crash_occurred is False
    assert prepared.selected_stage_id == 2 and prepared.previous_attempt_count == 4
    assert prepared.stage_order == 2 and prepared.reward_inputs == (100, 20, 10, 2, 40)
    assert prepared.attempt_record["result"] == outcome
    assert cursor.result == before.result and cursor.result is result
    assert cursor.phase is PHASE.PREPARED and cursor.next_stage_id_override is None
    assert cursor.pending_attempt is prepared
    assert (cursor.earliest_attempted_at, cursor.consecutive_loss_count, cursor.payment_grant_cursor) == (
        before.earliest_attempted_at, before.consecutive_loss_count, before.payment_grant_cursor)
    assert mocked_draw.call_count == run.battle.call_count == 1
    assert run.decision.call_count == 0 and run.inner.getstate() != rng_before
    assert mocked_draw.call_args.kwargs["rng"] is run.context.rng
    assert mocked_draw.call_args.kwargs["previous_attempt_count"] == 4
    assert run.source == run.source_before
    forbidden.assert_not_called()


def test_model_is_frozen_and_keeps_nested_record_and_snapshot_references(controlled):
    run = controlled
    prepared = generator._prepare_stage_attempt_step(run.context, run.cursor)
    assert {field.name for field in fields(prepared)} == {
        "attempt_record", "party_power_snapshot", "has_cleared_stage", "crash_occurred",
        "selected_stage_id", "previous_attempt_count", "stage_order", "reward_inputs",
    }
    before_calls, before_rng = list(run.rng.mock_calls), run.inner.getstate()
    same = replace(prepared)
    assert same.attempt_record is prepared.attempt_record
    assert same.party_power_snapshot is prepared.party_power_snapshot
    with pytest.raises(FrozenInstanceError): prepared.crash_occurred = True
    prepared.attempt_record["test-reference"] = 1
    assert same.attempt_record["test-reference"] == 1
    assert run.rng.mock_calls == before_calls and run.inner.getstate() == before_rng


@pytest.mark.parametrize("reason", ["time", "stamina"])
def test_prepare_none_preserves_result_but_does_not_undo_override_or_rng(execution, reason):
    run = execution
    if reason == "time":
        run.context = replace(run.context, session_ended_at=START + timedelta(seconds=1))
    else:
        run.cursor.result.updated_player_state.cleared_stage_ids.append(2)
        run.cursor.result.updated_player_state.current_stamina = 0
    before, rng_before = deepcopy(run.cursor.result), run.inner.getstate()
    calls_before = len(run.rng.mock_calls)

    assert generator._prepare_stage_attempt_step(run.context, run.cursor) is None

    assert run.cursor.result == before and run.cursor.next_stage_id_override is None
    assert run.cursor.phase is PHASE.STOPPED and run.cursor.pending_attempt is None
    assert run.cursor.earliest_attempted_at == START and run.cursor.payment_grant_cursor == 0
    assert (run.inner.getstate() != rng_before) is (reason == "time")
    assert len(run.rng.mock_calls) == calls_before + int(reason == "time")
    stopped_rng, stopped_calls = run.inner.getstate(), list(run.rng.mock_calls)
    assert generator._prepare_stage_attempt_step(run.context, run.cursor) is None
    assert run.inner.getstate() == stopped_rng and run.rng.mock_calls == stopped_calls


def test_advance_processes_the_exact_prepared_objects_once_in_original_order(controlled, monkeypatch):
    run = controlled
    run.cursor.target_attempt_count = 1
    result = run.cursor.result
    result.updated_player_state.cleared_stage_ids.append(2)
    end = START + timedelta(minutes=1)
    run.context = replace(run.context, ordered_payment_grants=[StagePaymentGrant(end, 100, 10)])
    prepare, grants, reward = (generator._prepare_stage_attempt_step,
        generator._apply_stage_payment_grants_until, generator._apply_stage_win_rewards)
    steps, order = [], []
    def prepared(c, cursor):
        assert cursor.result.stage_attempt_records == cursor.result.party_power_snapshots == []
        value = prepare(c, cursor)
        steps.append(value)
        assert cursor.result.updated_player_state.current_stamina == 120
        assert cursor.payment_grant_cursor == 0
        order.append("prepared")
        return value
    def pay(**kwargs):
        assert result.stage_attempt_records[0] is steps[0].attempt_record
        assert result.party_power_snapshots[0] is steps[0].party_power_snapshot
        assert result.updated_player_state.current_stamina == 115
        assert result.updated_player_state.attempt_counts_by_stage_id[2] == 5
        assert run.cursor.earliest_attempted_at == end and result.stage_reward_records == []
        assert kwargs["cutoff"] == end and kwargs["include_end"] is True
        order.append("grant")
        return grants(**kwargs)
    def win(**kwargs):
        assert run.cursor.payment_grant_cursor == 1
        assert result.updated_player_state.current_gold == 10100
        assert kwargs["attempt_record"] is steps[0].attempt_record
        order.append("reward")
        return reward(**kwargs)
    prepare_spy, grant_spy, reward_spy = Mock(side_effect=prepared), Mock(side_effect=pay), Mock(side_effect=win)
    monkeypatch.setattr(generator, "_prepare_stage_attempt_step", prepare_spy)
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", grant_spy)
    monkeypatch.setattr(generator, "_apply_stage_win_rewards", reward_spy)

    assert generator._advance_stage_session_once(run.context, run.cursor) is None

    assert order == ["prepared", "grant", "reward"]
    assert prepare_spy.call_count == grant_spy.call_count == reward_spy.call_count == run.battle.call_count == 1
    assert run.cursor.phase is PHASE.STOPPED
    before, rng_before, calls_before = deepcopy(run.cursor), run.inner.getstate(), list(run.rng.mock_calls)
    generator._advance_stage_session_once(run.context, run.cursor)
    assert run.cursor == before and run.inner.getstate() == rng_before and run.rng.mock_calls == calls_before
    assert prepare_spy.call_count == grant_spy.call_count == reward_spy.call_count == 1


def test_ready_reentry_generates_a_new_step_instead_of_reusing_the_previous_preparation(controlled, monkeypatch):
    run = controlled
    run.cursor.target_attempt_count = 2
    prepare = generator._prepare_stage_attempt_step
    steps = []
    def capture(c, cursor):
        value = prepare(c, cursor)
        steps.append(value)
        return value
    monkeypatch.setattr(generator, "_prepare_stage_attempt_step", capture)
    generator._advance_stage_session_once(run.context, run.cursor)
    assert run.cursor.phase is PHASE.READY
    generator._advance_stage_session_once(run.context, run.cursor)
    assert run.cursor.phase is PHASE.STOPPED and len(steps) == run.battle.call_count == 2
    assert steps[0] is not steps[1]
    assert steps[0].attempt_record is not steps[1].attempt_record
    assert all(step.attempt_record is run.cursor.result.stage_attempt_records[i] for i, step in enumerate(steps))
    assert all(step.party_power_snapshot is run.cursor.result.party_power_snapshots[i] for i, step in enumerate(steps))
    assert not any(isinstance(value, generator._PreparedStageAttemptStep) for value in vars(run.cursor).values())


def test_actual_crash_is_prepared_once_before_any_crash_or_payment_state_is_applied(controlled, monkeypatch):
    run = controlled
    end = START + timedelta(minutes=1)
    run.context = replace(run.context, incident_rule={}, platform="ios", game_version_id=1,
        ordered_payment_grants=[StagePaymentGrant(end, 100, 10)])
    monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=1.0))
    before = deepcopy(run.cursor.result)
    prepared = generator._prepare_stage_attempt_step(run.context, run.cursor)
    assert prepared.crash_occurred is True and prepared.attempt_record["result"] == "interrupted"
    assert prepared.attempt_record["stamina_spent"] == 0
    assert run.cursor.result == before and run.cursor.result.crash_attempt_index is None
    assert run.cursor.phase is PHASE.PREPARED and run.cursor.payment_grant_cursor == 0
    assert run.cursor.pending_attempt is prepared
    run.battle.assert_not_called()


def test_original_read_values_are_preserved_without_reinterpreting_record_or_master(controlled, monkeypatch):
    run = controlled
    record = generator.generate_stage_attempt_record
    config = run.context.stage_configs_by_id[2]
    def changed_after_draw(**kwargs):
        attempt, crash = record(**kwargs)
        # These fault probes verify the original local-value contract, not a game rule.
        attempt["stage_id"], attempt["attempt_number"] = 999, 99
        run.context.stage_configs_by_id[2] = replace(config, stage_order=99, first_clear_gold=999)
        run.cursor.result.updated_player_state.attempt_counts_by_stage_id[2] = 99
        return attempt, crash
    monkeypatch.setattr(generator, "generate_stage_attempt_record", changed_after_draw)
    generator._advance_stage_session_once(run.context, run.cursor)
    result = run.cursor.result
    assert result.stage_attempt_records[0]["stage_id"] == 999
    assert result.updated_player_state.attempt_counts_by_stage_id[2] == 5
    assert result.stage_reward_records[0]["reward_gold"] == 100
    assert result.updated_player_state.current_stage_id == 3


@pytest.mark.parametrize("missing", ["stage_order", "account_exp"])
def test_master_attribute_error_precedes_attempt_rng_and_preserves_consumed_override(execution, monkeypatch, missing):
    run = execution
    failure = AttributeError("missing " + missing)
    class FaultyMaster:
        def __getattr__(self, name):
            if name == missing: raise failure
            return getattr(original, name)
    original = run.context.stage_configs_by_id[2]
    run.context.stage_configs_by_id[2] = FaultyMaster()
    draw = Mock(side_effect=AssertionError("master failure must precede battle generation"))
    monkeypatch.setattr(generator, "generate_stage_attempt_record", draw)
    before, rng_before = deepcopy(run.cursor.result), run.inner.getstate()
    with pytest.raises(AttributeError) as caught:
        generator._advance_stage_session_once(run.context, run.cursor)
    assert caught.value is failure and run.cursor.result == before
    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_stage_id_override is None
    assert run.inner.getstate() == rng_before
    draw.assert_not_called()


def test_preparation_exception_propagates_without_rng_or_cursor_restoration(controlled, monkeypatch):
    run = controlled
    failure = RuntimeError("attempt draw failed")
    def draw(**kwargs):
        kwargs["rng"].random()
        raise failure
    draw_spy = Mock(side_effect=draw)
    monkeypatch.setattr(generator, "generate_stage_attempt_record", draw_spy)
    before, rng_before = deepcopy(run.cursor.result), run.inner.getstate()
    with pytest.raises(RuntimeError) as caught:
        generator._advance_stage_session_once(run.context, run.cursor)
    assert caught.value is failure and run.cursor.result == before
    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_stage_id_override is None
    assert run.inner.getstate() != rng_before
    failed_rng = run.inner.getstate()
    generator._advance_stage_session_once(run.context, run.cursor)
    assert draw_spy.call_count == 1 and run.inner.getstate() == failed_rng


@pytest.mark.parametrize("boundary", ["stamina", "grant", "experience"])
def test_postprocessing_failure_retains_original_partial_effects_and_cannot_repeat(controlled, monkeypatch, boundary):
    run = controlled
    record = generator.generate_stage_attempt_record
    failure = ValueError("postprocessing failed at " + boundary)
    if boundary == "stamina":
        class BadStamina:
            def __int__(self): raise failure
        def invalid(**kwargs):
            attempt, crash = record(**kwargs)
            attempt["stamina_spent"] = BadStamina()
            return attempt, crash
        monkeypatch.setattr(generator, "generate_stage_attempt_record", invalid)
    elif boundary == "grant":
        def grant(**kwargs):
            kwargs["player_state"].current_gold += 7
            raise failure
        monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", grant)
    else: monkeypatch.setattr(generator, "apply_account_exp_reward", Mock(side_effect=failure))
    prepare = Mock(wraps=generator._prepare_stage_attempt_step)
    monkeypatch.setattr(generator, "_prepare_stage_attempt_step", prepare)
    with pytest.raises(ValueError) as caught:
        generator._advance_stage_session_once(run.context, run.cursor)
    result = run.cursor.result
    assert caught.value is failure and run.cursor.phase is PHASE.FAILED
    assert len(result.party_power_snapshots) == 1
    assert len(result.stage_attempt_records) == int(boundary != "stamina")
    assert result.updated_player_state.current_gold == {"stamina": 10000, "grant": 10007, "experience": 10100}[boundary]
    assert len(result.stage_reward_records) == int(boundary == "experience")
    assert result.updated_player_state.account_exp_total == 90
    failed, rng_before = deepcopy(run.cursor), run.inner.getstate()
    generator._advance_stage_session_once(run.context, run.cursor)
    assert run.cursor == failed and run.inner.getstate() == rng_before and prepare.call_count == 1


@pytest.mark.parametrize("phase", [PHASE.STOPPED, PHASE.FINALIZED, PHASE.FAILED])
def test_terminal_advance_does_not_enter_preparation(execution, monkeypatch, phase):
    run = execution
    run.cursor.phase = phase
    prepare = Mock(side_effect=AssertionError("terminal cursor cannot prepare again"))
    monkeypatch.setattr(generator, "_prepare_stage_attempt_step", prepare)
    before, rng_before = deepcopy(run.cursor), run.inner.getstate()
    generator._advance_stage_session_once(run.context, run.cursor)
    assert run.cursor == before and run.inner.getstate() == rng_before
    prepare.assert_not_called()
