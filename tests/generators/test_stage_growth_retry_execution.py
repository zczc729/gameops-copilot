"""Growth Retry execution preserves caller-owned state, snapshots and RNG order."""
from copy import deepcopy
from datetime import datetime
import random
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.user_models import PlayerSimulationState, copy_player_simulation_state


@pytest.fixture
def growth():
    original = PlayerSimulationState(3, [1, 2], {1: 1, 2: 2, 3: 1}, 120, 600, 10000, 1000, 80, 1)
    state = copy_player_simulation_state(original)
    party = [101, 102, 103]
    powers = {101: 100, 102: 200, 103: 300}
    attempt = dict(result='loss', ended_at=datetime(2026, 9, 30, 10, 1, tzinfo=GAME_TIMEZONE))
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.0
    rng.randint.return_value = 50
    rng.choice.return_value = 102
    return SimpleNamespace(original=original, state=state, party=party, powers=powers, attempt=attempt, rng=rng)


def execute(growth, candidates=None):
    return generator._execute_stage_growth_retry(
        available_growth_types={'character_level'} if candidates is None else candidates,
        player_state=growth.state, party_character_ids=growth.party,
        power_contribution_by_character_id=growth.powers, attempt_record=growth.attempt, rng=growth.rng,
    )


@pytest.mark.parametrize('growth_type', list(generator.GROWTH_RESOURCE_COSTS))
@pytest.mark.parametrize('upper_bound', [False, True])
def test_each_growth_type_charges_exact_budget_and_preserves_state_and_mapping_references(
    growth, growth_type, upper_bound,
):
    costs = generator.GROWTH_RESOURCE_COSTS[growth_type]
    limits = generator.GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type]
    gain = limits[int(upper_bound)]
    growth.rng.randint.return_value = gain
    growth.state.current_gold, growth.state.current_growth_material = costs['gold'], costs['growth_material']
    state_alias, original_before = growth.state, deepcopy(growth.original)
    state_before = deepcopy(vars(growth.state))
    powers_before, party_before, attempt_before = deepcopy((growth.powers, growth.party, growth.attempt))

    powers, record = execute(growth, {growth_type})

    assert growth.state is state_alias
    assert growth.state.current_gold == growth.state.current_growth_material == 0
    assert growth.state.user_power == 600 + gain
    assert powers == {101: 100, 102: 200 + gain, 103: 300}
    assert powers is not growth.powers and growth.powers == powers_before
    assert growth.original == original_before
    assert growth.party == party_before and growth.attempt == attempt_before
    for name in set(state_before) - {'current_gold', 'current_growth_material', 'user_power'}:
        assert getattr(growth.state, name) == state_before[name]
    assert record == dict(character_id=102, growth_type=growth_type, power_delta=gain,
        gold_cost=costs['gold'], growth_material_cost=costs['growth_material'], occurred_at=growth.attempt['ended_at'])
    assert growth.rng.mock_calls == [call.random(), call.randint(*limits), call.choice(growth.party)]


@pytest.mark.parametrize('growth_type', list(generator.GROWTH_RESOURCE_COSTS))
@pytest.mark.parametrize('seed', [0, 42, 1729])
def test_real_rng_consumes_only_kind_gain_and_target_draws(growth, growth_type, seed):
    expected = random.Random(seed)
    expected.random()  # A single available growth kind still consumes its existing draw.
    limits = generator.GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type]
    gain, target = expected.randint(*limits), expected.choice(growth.party)
    actual = random.Random(seed)
    growth.rng = Mock(spec=random.Random, wraps=actual)
    global_before = random.getstate()

    _, record = execute(growth, {growth_type})

    assert (record['power_delta'], record['character_id']) == (gain, target)
    assert actual.getstate() == expected.getstate() and random.getstate() == global_before
    assert growth.rng.mock_calls == [call.random(), call.randint(*limits), call.choice(growth.party)]


def test_consecutive_growth_keeps_earlier_power_snapshots_and_records_independent(growth):
    first_input = growth.powers
    first_powers, first_record = execute(growth)
    growth.powers = first_powers
    first_snapshot = first_powers.copy()
    growth.rng.choice.return_value = 103
    growth.rng.randint.return_value = 20

    second_powers, second_record = execute(growth)

    assert first_input == {101: 100, 102: 200, 103: 300}
    assert first_powers == first_snapshot == {101: 100, 102: 250, 103: 300}
    assert second_powers == {101: 100, 102: 250, 103: 320}
    assert second_powers is not first_powers and first_record is not second_record
    assert first_record['character_id'] == 102 and first_record['power_delta'] == 50
    assert second_record['character_id'] == 103 and second_record['power_delta'] == 20
    assert growth.state.user_power == 670
    assert (growth.state.current_gold, growth.state.current_growth_material) == (8000, 940)
    assert growth.original.user_power == 600


@pytest.mark.parametrize('failure,error_type,message,charged,draws,power', [
    ('empty', RuntimeError, 'growth_retry selected without an available growth type', False, 0, 600),
    ('unsupported_type', ValueError, 'at least one growth type must be available', False, 0, 600),
    ('missing_cost', KeyError, 'growth_material', False, 1, 600),
    ('gain_error', ValueError, 'injected gain failure', True, 1, 600),
    ('invalid_party', ValueError, 'party_character_ids must contain exactly 3 unique characters', True, 2, 600),
    ('missing_character', ValueError, 'character_id is missing from power contribution mapping', True, 3, 600),
    ('missing_time', KeyError, 'ended_at', True, 3, 650),
])
def test_errors_keep_existing_validation_order_and_partial_state_changes(
    growth, monkeypatch, failure, error_type, message, charged, draws, power,
):
    candidates = {'character_level'}
    if failure == 'empty':
        candidates = set()
        growth.state.current_gold = growth.state.current_growth_material = 0
    elif failure == 'unsupported_type':
        candidates = {'breakthrough'}
    elif failure == 'missing_cost':
        monkeypatch.setattr(generator, 'GROWTH_RESOURCE_COSTS', {'character_level': {'gold': 1000}})
    elif failure == 'gain_error':
        def fail_gain(**kwargs):
            raise ValueError('injected gain failure')
        monkeypatch.setattr(generator, 'determine_growth_power_gain', fail_gain)
    elif failure == 'invalid_party':
        growth.party[:] = [101, 102]
    elif failure == 'missing_character':
        growth.powers.pop(102)
    else:
        growth.attempt.pop('ended_at')
    state_before, powers_before, original_before = deepcopy((growth.state, growth.powers, growth.original))

    with pytest.raises(error_type, match=message):
        execute(growth, candidates)

    assert growth.state.current_gold == state_before.current_gold - (1000 if charged else 0)
    assert growth.state.current_growth_material == state_before.current_growth_material - (30 if charged else 0)
    assert growth.state.user_power == power
    assert growth.powers == powers_before and growth.original == original_before
    assert len(growth.rng.mock_calls) == draws
