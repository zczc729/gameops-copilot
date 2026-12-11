"""Victory application preserves record timing, aliases and partial failures."""
from copy import deepcopy
from datetime import datetime, timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.user_models import PlayerSimulationState, copy_player_simulation_state


@pytest.fixture
def victory():
    original = PlayerSimulationState(3, [1, 2], {1: 2, 2: 1, 3: 1}, 120, 900, 0, 0, 90, 1)
    state = copy_player_simulation_state(original)
    at = datetime(2026, 9, 30, 10, 1, 0, 123456, tzinfo=GAME_TIMEZONE)
    previous = dict(attempt_index=0, reward_gold=20, reward_growth_material=2,
                    occurred_at=at - timedelta(minutes=1))
    setup = SimpleNamespace(original=original, state=state, attempt=dict(result='win', ended_at=at),
        records=[previous], levels={4: 300, 1: 0, 3: 200, 2: 100})
    global_before = random.getstate()
    yield setup
    assert random.getstate() == global_before


def apply(victory, rewards=(100, 10, 10), index=1, attempt=None):
    return generator._apply_stage_win_rewards(
        player_state=victory.state, rewards=rewards, required_exp_by_level=victory.levels,
        attempt_record=victory.attempt if attempt is None else attempt, attempt_index=index,
        stage_reward_records=victory.records,
    )


@pytest.mark.parametrize('has_cleared', [False, True])
@pytest.mark.parametrize('gold,material', [(0, 0), (500, 12)])
def test_first_and_repeat_rewards_preserve_owned_state_record_list_and_source_time(
    victory, has_cleared, gold, material,
):
    v = victory
    v.state.current_gold, v.state.current_growth_material = gold, material
    state_alias, records_alias, previous = v.state, v.records, v.records[0]
    before, original_before, levels_before, attempt_before = deepcopy((v.state, v.original, v.levels, v.attempt))
    rewards = generator.determine_stage_clear_rewards(has_cleared, 100, 20, 10, 2, 10)

    assert apply(v, rewards) is None

    expected_gold, expected_material = (20, 2) if has_cleared else (100, 10)
    assert v.state is state_alias and v.records is records_alias
    assert v.state.current_gold == gold + expected_gold
    assert v.state.current_growth_material == material + expected_material
    assert (v.state.account_exp_total, v.state.account_level) == (100, 2)
    assert v.records == [previous, dict(attempt_index=1, reward_gold=expected_gold,
        reward_growth_material=expected_material, occurred_at=v.attempt['ended_at'])]
    assert v.records[0] is previous and v.records[1]['occurred_at'] is v.attempt['ended_at']
    for name in set(vars(before)) - {'current_gold', 'current_growth_material', 'account_exp_total', 'account_level'}:
        assert getattr(v.state, name) == getattr(before, name)
    assert v.original == original_before and v.levels == levels_before and v.attempt == attempt_before


@pytest.mark.parametrize('exp,level,reward,expected_exp,expected_level', [
    (90, 1, 9, 99, 1), (90, 1, 10, 100, 2), (99, 1, 1, 100, 2),
    (100, 2, 0, 100, 2), (90, 1, 210, 300, 4), (300, 4, 40, 340, 4),
    (0, 1, 0, 0, 1), (999, 4, 999, 1998, 4),
])
def test_exp_threshold_multiple_levels_zero_reward_and_max_level(
    victory, exp, level, reward, expected_exp, expected_level,
):
    v = victory
    v.state.account_exp_total, v.state.account_level = exp, level
    original_before = deepcopy(v.original)

    assert apply(v, (0, 0, reward)) is None

    assert (v.state.account_exp_total, v.state.account_level) == (expected_exp, expected_level)
    assert v.state.current_gold == v.state.current_growth_material == 0
    assert len(v.records) == 2 and v.records[-1]['reward_gold'] == v.records[-1]['reward_growth_material'] == 0
    assert v.original == original_before


def test_consecutive_wins_accumulate_without_changing_clear_history_or_stage(victory):
    v = victory
    prior = deepcopy(v.records[0])
    for index in range(1, 4):
        rewards = generator.determine_stage_clear_rewards(index > 1, 100, 20, 10, 2, 10)
        attempt = dict(v.attempt, ended_at=v.attempt['ended_at'] + timedelta(minutes=index - 1))
        assert apply(v, rewards, index, attempt) is None

    assert (v.state.current_gold, v.state.current_growth_material) == (140, 14)
    assert (v.state.account_exp_total, v.state.account_level) == (120, 2)
    assert v.state.current_stage_id == 3 and v.state.cleared_stage_ids == [1, 2]
    assert v.state.attempt_counts_by_stage_id == {1: 2, 2: 1, 3: 1}
    assert (v.state.current_stamina, v.state.user_power) == (120, 900)
    assert [record['attempt_index'] for record in v.records] == [0, 1, 2, 3]
    assert [record['occurred_at'] for record in v.records[1:]] == [
        v.attempt['ended_at'] + timedelta(minutes=index) for index in range(3)]
    assert len({id(record) for record in v.records}) == 4 and v.records[0] == prior


def test_record_then_resources_then_exp_use_the_original_state_and_master(victory, monkeypatch):
    v = victory
    resources, exp = generator.apply_stage_clear_resource_rewards, generator.apply_account_exp_reward
    observed = []
    def apply_resources(**kwargs):
        observed.append('resources')
        assert len(v.records) == 2
        assert (v.state.current_gold, v.state.current_growth_material) == (0, 0)
        assert (v.state.account_exp_total, v.state.account_level) == (90, 1)
        return resources(**kwargs)
    def apply_exp(**kwargs):
        observed.append('exp')
        assert len(v.records) == 2
        assert (v.state.current_gold, v.state.current_growth_material) == (100, 10)
        assert (v.state.account_exp_total, v.state.account_level) == (90, 1)
        assert kwargs['required_exp_by_level'] is v.levels
        return exp(**kwargs)
    monkeypatch.setattr(generator, 'apply_stage_clear_resource_rewards', apply_resources)
    monkeypatch.setattr(generator, 'apply_account_exp_reward', apply_exp)

    apply(v)

    assert observed == ['resources', 'exp']


@pytest.mark.parametrize('failure,error_type,message,appended,resources_applied', [
    ('missing_time', KeyError, 'ended_at', False, False),
    ('negative_gold', ValueError, 'stage clear resource values cannot be negative', True, False),
    ('negative_material', ValueError, 'stage clear resource values cannot be negative', True, False),
    ('negative_reward_gold', ValueError, 'stage clear resource values cannot be negative', True, False),
    ('negative_reward_material', ValueError, 'stage clear resource values cannot be negative', True, False),
    ('negative_exp', ValueError, 'current_account_exp_total cannot be negative', True, True),
    ('negative_exp_reward', ValueError, 'reward_account_exp cannot be negative', True, True),
    ('empty_levels', ValueError, 'required_exp_by_level cannot be empty', True, True),
    ('no_level_matches', ValueError, 'no account level matches account_exp_total', True, True),
])
def test_exceptions_preserve_record_and_partial_resource_changes(
    victory, monkeypatch, failure, error_type, message, appended, resources_applied,
):
    v = victory
    rewards = (100, 10, 10)
    if failure == 'missing_time':
        v.attempt.pop('ended_at')
    elif failure == 'negative_gold':
        v.state.current_gold = -1
    elif failure == 'negative_material':
        v.state.current_growth_material = -1
    elif failure == 'negative_reward_gold':
        rewards = (-1, 10, 10)
    elif failure == 'negative_reward_material':
        rewards = (100, -1, 10)
    elif failure == 'negative_exp':
        v.state.account_exp_total = -1
    elif failure == 'negative_exp_reward':
        rewards = (100, 10, -1)
    elif failure == 'empty_levels':
        v.levels.clear()
    else:
        v.levels = {2: 1000}
    before, original_before, records_before = deepcopy((v.state, v.original, v.records))
    resources = Mock(wraps=generator.apply_stage_clear_resource_rewards)
    exp = Mock(wraps=generator.apply_account_exp_reward)
    monkeypatch.setattr(generator, 'apply_stage_clear_resource_rewards', resources)
    monkeypatch.setattr(generator, 'apply_account_exp_reward', exp)

    with pytest.raises(error_type, match=message):
        apply(v, rewards)

    assert v.records[:1] == records_before and len(v.records) == 1 + int(appended)
    assert v.state.current_gold == before.current_gold + (rewards[0] if resources_applied else 0)
    assert v.state.current_growth_material == before.current_growth_material + (rewards[1] if resources_applied else 0)
    assert (v.state.account_exp_total, v.state.account_level) == (before.account_exp_total, before.account_level)
    assert v.original == original_before
    assert resources.call_count == int(appended) and exp.call_count == int(resources_applied)
