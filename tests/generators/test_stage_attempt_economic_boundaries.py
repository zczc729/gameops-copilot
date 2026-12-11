"""Explicit battle start/end boundaries retain the legacy projection path."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import pytest

from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from test_stage_session_advance import START, PHASE, controlled, execution


def test_start_applies_one_cost_and_record_but_not_end_payments_rewards_or_rng(controlled):
    run = controlled
    run.cursor.result.updated_player_state.cleared_stage_ids.append(2)
    end = START + timedelta(minutes=1)
    run.context = replace(run.context, ordered_payment_grants=[StagePaymentGrant(end, 100, 10)])
    step = generator._prepare_stage_attempt_step(run.context, run.cursor)
    rng_before = run.inner.getstate()
    generator._start_stage_attempt_step(run.context, run.cursor)
    result = run.cursor.result
    assert run.cursor.phase is PHASE.STARTED and run.cursor.pending_attempt is step
    assert result.stage_attempt_records[0] is step.attempt_record
    assert result.party_power_snapshots[0] is step.party_power_snapshot
    assert result.updated_player_state.current_stamina == 115
    assert result.updated_player_state.current_gold == 10000
    assert result.stage_reward_records == result.growth_retry_records == []
    assert run.cursor.payment_grant_cursor == 0 and run.inner.getstate() == rng_before
    before = deepcopy(run.cursor)
    generator._start_stage_attempt_step(run.context, run.cursor)
    assert run.cursor == before and run.inner.getstate() == rng_before
    with pytest.raises(RuntimeError, match="already in progress"):
        generator._prepare_stage_attempt_step(run.context, run.cursor)
    assert run.cursor == before
    generator._finish_stage_attempt_step(run.context, run.cursor)
    assert run.cursor.phase is PHASE.READY and run.cursor.pending_attempt is None
    assert result.updated_player_state.current_stamina == 115
    assert result.updated_player_state.current_gold == 10120
    assert run.cursor.payment_grant_cursor == 1 and run.inner.getstate() == rng_before
    after = deepcopy(run.cursor)
    generator._finish_stage_attempt_step(run.context, run.cursor)
    assert run.cursor == after


@pytest.mark.parametrize("entry", ["resume", "advance"])
def test_legacy_entry_can_finish_a_started_attempt_without_starting_or_drawing_again(controlled, monkeypatch, entry):
    run = controlled
    step = generator._prepare_stage_attempt_step(run.context, run.cursor)
    generator._start_stage_attempt_step(run.context, run.cursor)
    start = Mock(side_effect=AssertionError("start already applied"))
    monkeypatch.setattr(generator, "_start_stage_attempt_step", start)
    method = generator._resume_stage_attempt_step if entry == "resume" else generator._advance_stage_session_once
    method(run.context, run.cursor)
    assert run.cursor.result.stage_attempt_records == [step.attempt_record]
    assert run.battle.call_count == 1 and run.cursor.phase is PHASE.READY
    start.assert_not_called()


def test_finish_before_start_is_rejected_without_losing_preparation(controlled):
    run = controlled
    step = generator._prepare_stage_attempt_step(run.context, run.cursor)
    before, rng_before = deepcopy(run.cursor), run.inner.getstate()
    with pytest.raises(RuntimeError, match="requires a started attempt"):
        generator._finish_stage_attempt_step(run.context, run.cursor)
    assert run.cursor == before and run.cursor.pending_attempt is step
    assert run.inner.getstate() == rng_before


@pytest.mark.parametrize("crash", [False, True])
def test_fixed_interrupted_cost_is_zero_at_start_and_end_boundary_is_preserved(controlled, monkeypatch, crash):
    run = controlled
    run.cursor.result.updated_player_state.cleared_stage_ids.append(2)
    end = START + timedelta(minutes=1)
    run.context = replace(run.context, platform="ios", game_version_id=1, incident_rule={},
        interrupted_attempt_number=None if crash else 1,
        ordered_payment_grants=[StagePaymentGrant(end, 100, 10)])
    monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=1.0))
    step = generator._prepare_stage_attempt_step(run.context, run.cursor)
    generator._start_stage_attempt_step(run.context, run.cursor)
    assert step.attempt_record["result"] == "interrupted" and step.attempt_record["stamina_spent"] == 0
    assert run.cursor.result.updated_player_state.current_stamina == 120
    generator._finish_stage_attempt_step(run.context, run.cursor)
    assert run.cursor.phase is PHASE.STOPPED
    assert run.cursor.payment_grant_cursor == int(not crash)


def test_timeline_mode_requires_due_actual_payments_instead_of_projecting_them(controlled):
    run = controlled
    run.context = replace(run.context, ordered_payment_grants=[StagePaymentGrant(START, 100, 10)])
    run.cursor.payments_from_timeline = True
    generator._prepare_stage_attempt_step(run.context, run.cursor)
    generator._start_stage_attempt_step(run.context, run.cursor)
    with pytest.raises(RuntimeError, match="due timeline payments must be stored"):
        generator._finish_stage_attempt_step(run.context, run.cursor)
    assert run.cursor.phase is PHASE.FAILED and run.cursor.pending_attempt is None
    assert run.cursor.payment_grant_cursor == 0
    assert run.cursor.result.updated_player_state.current_gold == 10000
    assert run.cursor.result.stage_reward_records == []


def test_start_failure_preserves_party_append_and_does_not_apply_end_effects(controlled):
    run = controlled
    step = generator._prepare_stage_attempt_step(run.context, run.cursor)
    failure = ValueError("invalid cost")
    class BadCost:
        def __int__(self): raise failure
    step.attempt_record["stamina_spent"] = BadCost()
    rng_before = run.inner.getstate()
    with pytest.raises(ValueError) as caught:
        generator._start_stage_attempt_step(run.context, run.cursor)
    assert caught.value is failure and run.cursor.phase is PHASE.FAILED
    assert run.cursor.pending_attempt is None
    assert run.cursor.result.party_power_snapshots == [step.party_power_snapshot]
    assert run.cursor.result.stage_attempt_records == [] and run.inner.getstate() == rng_before
