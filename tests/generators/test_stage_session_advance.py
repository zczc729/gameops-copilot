"""One-battle advancement preserves chronology, references and partial failures."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE, GROWTH_RESOURCE_COSTS
from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState


START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
PHASE = generator._StageSessionPhase


@pytest.fixture
def execution():
    inner = random.Random(42)
    rng = Mock(wraps=inner, spec=random.Random)
    context = generator._StageSessionExecutionContext(
        session_id=7, player_type="normal", session_started_at=START,
        session_ended_at=START + timedelta(minutes=10),
        stage_configs_by_id={sid: StageConfig(sid, sid, 900, 5, 100, 20, 10, 2, 40)
                             for sid in (1, 2, 3)},
        required_exp_by_level={1: 0, 2: 100, 3: 160},
        party_character_ids=[101, 102, 103], has_adena_bonus=False,
        interrupted_attempt_number=None, platform=None, game_version_id=None,
        incident_rule=None, difficulty_incident_rule=None,
        ordered_payment_grants=[], final_stage_id=3, rng=rng,
    )
    source = PlayerSimulationState(2, [1], {1: 2, 2: 4}, 120, 900, 10000, 1000, 90, 1)
    powers, levels = {101: 300, 102: 300, 103: 300}, {101: 0, 102: 1, 103: 5}
    cursor = generator._create_stage_session_cursor("normal", START, source, powers, levels, rng)
    cursor.target_attempt_count = 3
    cursor.next_stage_id_override = 2
    return SimpleNamespace(context=context, cursor=cursor, inner=inner, rng=rng,
                           source=source, source_before=deepcopy(source), powers=powers, levels=levels)


@pytest.fixture
def controlled(execution, monkeypatch):
    run = execution
    run.outcome, run.action = "win", "immediate_retry"
    monkeypatch.setattr(generator, "determine_stage_attempt_duration", Mock(return_value=60))

    def timing(earliest_attempted_at, session_ended_at, duration_seconds, rng):
        ended_at = earliest_attempted_at + timedelta(seconds=duration_seconds)
        return (earliest_attempted_at, ended_at) if ended_at <= session_ended_at else None

    def battle(win_probability, rng):
        rng.random()
        return run.outcome

    def action(action_probabilities, rng):
        rng.random()
        return run.action

    def progress(player_type, rng):
        rng.random()
        return True

    run.battle, run.decision = Mock(side_effect=battle), Mock(side_effect=action)
    monkeypatch.setattr(generator, "generate_stage_attempt_timing", timing)
    monkeypatch.setattr(generator, "determine_stage_battle_result", run.battle)
    monkeypatch.setattr(generator, "determine_post_loss_action", run.decision)
    monkeypatch.setattr(generator, "should_attempt_new_stage", Mock(side_effect=progress))
    return run


def advance(run):
    return generator._advance_stage_session_once(run.context, run.cursor)


def public_arguments(run):
    values = dict(vars(run.context))
    values.pop("final_stage_id")
    values["payment_grants"] = values.pop("ordered_payment_grants")
    values.update(player_state=run.source, power_contribution_by_character_id=run.powers,
                  breakthrough_level_by_character_id=run.levels)
    return values


@pytest.mark.parametrize("cleared", [False, True])
def test_one_win_updates_one_attempt_rewards_progress_and_cursor(controlled, monkeypatch, cleared):
    run = controlled
    result, cursor = run.cursor.result, run.cursor
    if cleared:
        result.updated_player_state.cleared_stage_ids.append(2)
    cursor.consecutive_loss_count = 2
    aliases = {name: getattr(result, name) for name in (
        "stage_attempt_records", "party_power_snapshots", "stage_reward_records", "growth_retry_records")}
    reward = Mock(wraps=generator._apply_stage_win_rewards)
    monkeypatch.setattr(generator, "_apply_stage_win_rewards", reward)

    assert advance(run) is None

    assert cursor.result is result and cursor.phase is PHASE.READY
    for name, original in aliases.items():
        assert getattr(result, name) is original
    assert len(result.stage_attempt_records) == len(result.party_power_snapshots) == 1
    record = result.stage_attempt_records[0]
    assert record["stage_id"] == 2 and record["attempt_number"] == 5
    assert record["attempted_at"] == START and record["ended_at"] == START + timedelta(minutes=1)
    assert record["result"] == "win" and record["stamina_spent"] == (5 if cleared else 0)
    state = result.updated_player_state
    assert state.current_stamina == 120 - record["stamina_spent"]
    assert (state.current_gold, state.current_growth_material) == ((10020, 1002) if cleared else (10100, 1010))
    assert (state.account_exp_total, state.account_level) == (130, 2)
    assert state.current_stage_id == 3 and state.cleared_stage_ids == [1, 2]
    assert state.attempt_counts_by_stage_id == {1: 2, 2: 5}
    assert cursor.earliest_attempted_at == record["ended_at"]
    assert cursor.consecutive_loss_count == cursor.payment_grant_cursor == 0
    assert cursor.next_stage_id_override is None and result.crash_attempt_index is None
    assert result.party_power_snapshots == [run.powers]
    assert len(result.stage_reward_records) == reward.call_count == run.battle.call_count == 1
    assert reward.call_args.kwargs["required_exp_by_level"] is run.context.required_exp_by_level
    assert result.growth_retry_records == [] and run.decision.call_count == 0
    assert run.source == run.source_before


@pytest.mark.parametrize("action,override,phase", [
    ("immediate_retry", 2, PHASE.READY),
    ("previous_stage_repeat", 1, PHASE.READY),
    ("session_end", None, PHASE.STOPPED),
])
def test_post_loss_action_updates_override_and_stop_state(controlled, action, override, phase):
    run = controlled
    run.outcome, run.action = "loss", action

    assert advance(run) is None

    assert run.cursor.consecutive_loss_count == 1
    assert run.cursor.next_stage_id_override == override and run.cursor.phase is phase
    assert run.cursor.earliest_attempted_at == START + timedelta(minutes=1)
    assert len(run.cursor.result.stage_attempt_records) == len(run.cursor.result.party_power_snapshots) == 1
    assert run.cursor.result.stage_attempt_records[0]["result"] == "loss"
    assert run.cursor.result.updated_player_state.current_stage_id == 2
    assert run.cursor.result.stage_reward_records == run.cursor.result.growth_retry_records == []


def test_growth_rebinds_result_mapping_and_next_battle_uses_updated_snapshot(controlled, monkeypatch):
    run = controlled
    run.outcome, run.action = "loss", "growth_retry"
    run.cursor.consecutive_loss_count = 1
    run.context = replace(run.context, ordered_payment_grants=[StagePaymentGrant(START + timedelta(minutes=1), 500, 50)])
    result = run.cursor.result
    old_mapping = result.updated_power_contribution_by_character_id
    old_before = old_mapping.copy()
    original_growth = generator._execute_stage_growth_retry
    produced = []

    def grow(**values):
        assert values["power_contribution_by_character_id"] is old_mapping
        outcome = original_growth(**values)
        produced.append(outcome)
        return outcome

    growth = Mock(side_effect=grow)
    monkeypatch.setattr(generator, "_execute_stage_growth_retry", growth)

    advance(run)

    powers, record = produced[0]
    assert growth.call_count == 1 and result.updated_power_contribution_by_character_id is powers
    assert powers is not old_mapping and old_mapping == old_before
    assert result.growth_retry_records == [record] and result.growth_retry_records[0] is record
    assert result.updated_player_state.current_gold == 10500 - record["gold_cost"]
    assert result.updated_player_state.current_growth_material == 1050 - record["growth_material_cost"]
    assert result.updated_player_state.user_power == 900 + record["power_delta"]
    assert result.party_power_snapshots == [old_before]
    assert powers[record["character_id"]] == old_before[record["character_id"]] + record["power_delta"]
    assert run.cursor.consecutive_loss_count == 2 and run.cursor.next_stage_id_override == 2
    assert run.cursor.payment_grant_cursor == 1 and run.cursor.phase is PHASE.READY
    run.action = "immediate_retry"

    advance(run)

    assert len(result.stage_attempt_records) == 2 and growth.call_count == 1
    assert result.party_power_snapshots == [old_before, powers]
    assert result.stage_attempt_records[1]["user_power_snapshot"] == 900 + record["power_delta"]
    assert run.cursor.consecutive_loss_count == 3 and run.cursor.payment_grant_cursor == 1
    assert run.source == run.source_before


def test_actual_crash_stops_before_equal_time_grant_and_skips_win_draw(controlled, monkeypatch):
    run = controlled
    ended = START + timedelta(minutes=1)
    run.context = replace(run.context, incident_rule={}, platform="ios", game_version_id=1,
        ordered_payment_grants=[StagePaymentGrant(ended - timedelta(microseconds=1), 100, 10),
                                StagePaymentGrant(ended, 200, 20),
                                StagePaymentGrant(ended + timedelta(seconds=1), 300, 30)])
    run.cursor.result.updated_player_state.cleared_stage_ids.append(2)
    run.cursor.consecutive_loss_count = 2
    monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=1.0))
    crash = Mock(wraps=generator.should_generate_crash)
    monkeypatch.setattr(generator, "should_generate_crash", crash)

    advance(run)

    result = run.cursor.result
    assert run.cursor.phase is PHASE.STOPPED and result.crash_attempt_index == 0
    assert result.stage_attempt_records[0]["result"] == "interrupted"
    assert result.stage_attempt_records[0]["stamina_spent"] == 0
    assert run.cursor.earliest_attempted_at == ended and run.cursor.payment_grant_cursor == 1
    assert run.cursor.consecutive_loss_count == 2 and run.cursor.next_stage_id_override is None
    assert (result.updated_player_state.current_gold, result.updated_player_state.current_growth_material) == (10100, 1010)
    assert result.updated_player_state.current_stamina == 120
    assert crash.call_count == 1 and run.battle.call_count == run.decision.call_count == 0
    assert result.stage_reward_records == result.growth_retry_records == []
    before, rng_before, calls_before = deepcopy(run.cursor), run.inner.getstate(), len(run.rng.mock_calls)
    assert advance(run) is None
    assert run.cursor == before and run.inner.getstate() == rng_before
    assert len(run.rng.mock_calls) == calls_before


@pytest.mark.parametrize("ordinal", [1, 2])
def test_manual_interruption_uses_session_ordinal_not_stage_attempt_number(controlled, monkeypatch, ordinal):
    run = controlled
    ended = START + timedelta(minutes=ordinal)
    run.context = replace(run.context, interrupted_attempt_number=ordinal, incident_rule={},
                          platform="ios", game_version_id=1,
                          ordered_payment_grants=[StagePaymentGrant(ended, 100, 10)])
    monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=0.0))
    crash = Mock(wraps=generator.should_generate_crash)
    monkeypatch.setattr(generator, "should_generate_crash", crash)
    for _ in range(ordinal):
        advance(run)

    records = run.cursor.result.stage_attempt_records
    assert len(records) == ordinal and records[-1]["result"] == "interrupted"
    assert records[-1]["attempt_number"] == (5 if ordinal == 1 else 1)
    assert run.cursor.phase is PHASE.STOPPED and run.cursor.result.crash_attempt_index is None
    assert run.cursor.earliest_attempted_at == ended and run.cursor.payment_grant_cursor == 1
    assert crash.call_count == ordinal - 1 and run.battle.call_count == ordinal


def test_no_time_stops_after_duration_rng_without_attempt_or_repeated_draw(execution):
    run = execution
    run.context = replace(run.context, session_ended_at=START + timedelta(seconds=1))
    before = deepcopy(run.cursor.result)
    rng_before, calls_before = run.inner.getstate(), len(run.rng.mock_calls)

    assert advance(run) is None

    assert run.cursor.phase is PHASE.STOPPED and run.cursor.result == before
    assert run.cursor.next_stage_id_override is None and run.cursor.earliest_attempted_at == START
    assert run.cursor.payment_grant_cursor == 0
    assert run.inner.getstate() != rng_before and len(run.rng.mock_calls) == calls_before + 1
    stopped_rng = run.inner.getstate()
    advance(run)
    assert run.inner.getstate() == stopped_rng and len(run.rng.mock_calls) == calls_before + 1


def test_no_stamina_stops_without_battle_rng_or_attempt(execution):
    run = execution
    run.cursor.result.updated_player_state.cleared_stage_ids.append(2)
    run.cursor.result.updated_player_state.current_stamina = 0
    before, rng_before, calls_before = deepcopy(run.cursor.result), run.inner.getstate(), len(run.rng.mock_calls)

    advance(run)

    assert run.cursor.phase is PHASE.STOPPED and run.cursor.result == before
    assert run.cursor.next_stage_id_override is None
    assert run.inner.getstate() == rng_before and len(run.rng.mock_calls) == calls_before


@pytest.mark.parametrize("phase", [PHASE.STOPPED, PHASE.FINALIZED, PHASE.FAILED])
def test_non_ready_phase_is_a_noop_without_generation_or_rng(execution, monkeypatch, phase):
    run = execution
    run.cursor.phase = phase
    before, rng_before, calls_before = deepcopy(run.cursor), run.inner.getstate(), len(run.rng.mock_calls)
    generate = Mock(side_effect=AssertionError("A terminal Cursor must not regenerate an attempt"))
    monkeypatch.setattr(generator, "generate_stage_attempt_record", generate)

    assert advance(run) is None

    assert run.cursor == before and run.inner.getstate() == rng_before
    assert len(run.rng.mock_calls) == calls_before
    generate.assert_not_called()


def test_last_allowed_attempt_stops_and_cannot_exceed_target(controlled):
    run = controlled
    run.cursor.target_attempt_count = 1
    advance(run)
    assert len(run.cursor.result.stage_attempt_records) == 1 and run.cursor.phase is PHASE.STOPPED
    before, rng_before = deepcopy(run.cursor), run.inner.getstate()

    advance(run)

    assert run.cursor == before and run.inner.getstate() == rng_before
    assert run.battle.call_count == 1


def test_already_exhausted_ready_cursor_stops_without_rng(execution, monkeypatch):
    run = execution
    run.cursor.target_attempt_count = 0
    rng_before = run.inner.getstate()
    generate = Mock(side_effect=AssertionError("The target is already exhausted"))
    monkeypatch.setattr(generator, "generate_stage_attempt_record", generate)

    advance(run)

    assert run.cursor.phase is PHASE.STOPPED and run.inner.getstate() == rng_before
    assert run.cursor.next_stage_id_override == 2
    generate.assert_not_called()


def test_payment_cursor_applies_each_arrived_grant_once_and_leaves_future_grants(controlled):
    run = controlled
    run.cursor.target_attempt_count = 2
    run.context = replace(run.context, ordered_payment_grants=[
        StagePaymentGrant(START, 100, 10),
        StagePaymentGrant(START + timedelta(minutes=1), 200, 20),
        StagePaymentGrant(START + timedelta(minutes=1), 300, 30),
        StagePaymentGrant(START + timedelta(minutes=2), 400, 40),
        StagePaymentGrant(START + timedelta(minutes=2, seconds=1), 500, 50),
    ])

    advance(run)
    assert run.cursor.payment_grant_cursor == 3
    assert (run.cursor.result.updated_player_state.current_gold,
            run.cursor.result.updated_player_state.current_growth_material) == (10700, 1070)
    advance(run)

    assert run.cursor.payment_grant_cursor == 4 and run.cursor.phase is PHASE.STOPPED
    assert (run.cursor.result.updated_player_state.current_gold,
            run.cursor.result.updated_player_state.current_growth_material) == (11200, 1120)
    before, rng_before = deepcopy(run.cursor), run.inner.getstate()
    advance(run)
    assert run.cursor == before and run.inner.getstate() == rng_before


def test_invalid_override_is_consumed_before_existing_error_and_failed_cannot_retry(execution):
    run = execution
    run.cursor.next_stage_id_override = 999
    rng_before = run.inner.getstate()

    with pytest.raises(ValueError, match="selected_stage_id must exist in stage_configs_by_id"):
        advance(run)

    assert run.cursor.phase is PHASE.FAILED and run.cursor.next_stage_id_override is None
    assert run.cursor.result.stage_attempt_records == [] and run.inner.getstate() == rng_before
    assert advance(run) is None


def test_stamina_conversion_error_preserves_party_append_and_consumed_rng(controlled, monkeypatch):
    run = controlled
    original = generator.generate_stage_attempt_record
    before, rng_before = deepcopy(run.cursor.result.updated_player_state), run.inner.getstate()

    def invalid_record(**values):
        record, crashed = original(**values)
        record["stamina_spent"] = "invalid"
        return record, crashed

    monkeypatch.setattr(generator, "generate_stage_attempt_record", invalid_record)
    with pytest.raises(ValueError, match="invalid literal for int"):
        advance(run)

    assert run.cursor.phase is PHASE.FAILED
    assert run.cursor.result.party_power_snapshots == [run.powers]
    assert run.cursor.result.stage_attempt_records == []
    assert run.cursor.result.updated_player_state == before
    assert run.inner.getstate() != rng_before
    failed_rng = run.inner.getstate()
    advance(run)
    assert run.inner.getstate() == failed_rng


def test_grant_error_keeps_attempt_stamina_counts_time_and_partial_credit(controlled, monkeypatch):
    run = controlled
    run.cursor.result.updated_player_state.cleared_stage_ids.append(2)
    failure = RuntimeError("grant storage unavailable")

    def fail_grants(**values):
        values["player_state"].current_gold += 7
        raise failure

    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", fail_grants)
    with pytest.raises(RuntimeError) as caught:
        advance(run)

    assert caught.value is failure and run.cursor.phase is PHASE.FAILED
    result = run.cursor.result
    assert len(result.stage_attempt_records) == len(result.party_power_snapshots) == 1
    assert result.updated_player_state.current_stamina == 115
    assert result.updated_player_state.attempt_counts_by_stage_id[2] == 5
    assert result.updated_player_state.current_gold == 10007
    assert run.cursor.earliest_attempted_at == START + timedelta(minutes=1)
    assert run.cursor.payment_grant_cursor == 0
    assert result.stage_reward_records == []


def test_win_exp_error_preserves_reward_append_currency_and_pre_progress_state(controlled, monkeypatch):
    run = controlled
    run.cursor.consecutive_loss_count = 2
    failure = ValueError("experience master unavailable")
    monkeypatch.setattr(generator, "apply_account_exp_reward", Mock(side_effect=failure))
    rng_before = run.inner.getstate()

    with pytest.raises(ValueError) as caught:
        advance(run)

    result = run.cursor.result
    assert caught.value is failure and run.cursor.phase is PHASE.FAILED
    assert len(result.stage_attempt_records) == len(result.stage_reward_records) == 1
    assert (result.updated_player_state.current_gold, result.updated_player_state.current_growth_material) == (10100, 1010)
    assert (result.updated_player_state.account_exp_total, result.updated_player_state.account_level) == (90, 1)
    assert result.updated_player_state.current_stage_id == 2 and result.updated_player_state.cleared_stage_ids == [1]
    assert run.cursor.consecutive_loss_count == 0 and run.inner.getstate() != rng_before


def test_growth_error_preserves_debit_and_rng_without_rebinding_power_or_appending_growth(controlled, monkeypatch):
    run = controlled
    run.outcome, run.action = "loss", "growth_retry"
    old_mapping = run.cursor.result.updated_power_contribution_by_character_id
    failure = ValueError("growth power unavailable")
    monkeypatch.setattr(generator, "select_growth_type", Mock(return_value="character_level"))

    def fail_gain(growth_type, rng):
        rng.randint(1, 2)
        raise failure

    monkeypatch.setattr(generator, "determine_growth_power_gain", fail_gain)
    rng_before = run.inner.getstate()
    with pytest.raises(ValueError) as caught:
        advance(run)

    costs = GROWTH_RESOURCE_COSTS["character_level"]
    result = run.cursor.result
    assert caught.value is failure and run.cursor.phase is PHASE.FAILED
    assert result.updated_player_state.current_gold == 10000 - costs["gold"]
    assert result.updated_player_state.current_growth_material == 1000 - costs["growth_material"]
    assert result.updated_player_state.user_power == 900
    assert result.updated_power_contribution_by_character_id is old_mapping
    assert result.growth_retry_records == [] and run.cursor.next_stage_id_override is None
    assert run.cursor.consecutive_loss_count == 1 and run.inner.getstate() != rng_before
    before, failed_rng = deepcopy(run.cursor), run.inner.getstate()
    advance(run)
    assert run.cursor == before and run.inner.getstate() == failed_rng


def test_public_driver_finishes_remaining_grants_and_marks_finalized_without_attempt(execution, monkeypatch):
    run = execution
    run.context = replace(run.context, session_ended_at=START + timedelta(seconds=1),
                          ordered_payment_grants=[StagePaymentGrant(START, 100, 10)])
    initialize, created = generator._create_stage_session_cursor, []

    def capture(**values):
        cursor = initialize(**values)
        created.append(cursor)
        return cursor

    monkeypatch.setattr(generator, "_create_stage_session_cursor", capture)
    result = generator.generate_stage_attempts_for_session(**public_arguments(run))

    cursor = created[0]
    assert result is cursor.result and cursor.phase is PHASE.FINALIZED
    assert result.stage_attempt_records == [] and cursor.earliest_attempted_at == START
    assert cursor.payment_grant_cursor == 1
    assert (result.updated_player_state.current_gold, result.updated_player_state.current_growth_material) == (10100, 1010)
    rng_before = run.inner.getstate()
    generator._advance_stage_session_once(run.context, cursor)
    assert run.inner.getstate() == rng_before and cursor.payment_grant_cursor == 1


def test_public_finalization_error_propagates_with_partial_credit_and_failed_phase(execution, monkeypatch):
    run = execution
    run.context = replace(run.context, session_ended_at=START + timedelta(seconds=1))
    initialize, created = generator._create_stage_session_cursor, []
    failure = RuntimeError("remaining grant unavailable")

    def capture(**values):
        cursor = initialize(**values)
        created.append(cursor)
        return cursor

    def fail_grants(**values):
        values["player_state"].current_gold += 7
        raise failure

    monkeypatch.setattr(generator, "_create_stage_session_cursor", capture)
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", fail_grants)
    with pytest.raises(RuntimeError) as caught:
        generator.generate_stage_attempts_for_session(**public_arguments(run))

    assert caught.value is failure and created[0].phase is PHASE.FAILED
    assert created[0].result.stage_attempt_records == []
    assert created[0].result.updated_player_state.current_gold == 10007
    assert run.source == run.source_before
