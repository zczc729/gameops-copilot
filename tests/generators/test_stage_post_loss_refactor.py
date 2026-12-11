"""Whole-session reference fingerprints captured BEFORE the single extraction.

The small JSON fixture contains hashes of every returned field, derived Party
records, exceptions, complete RNG state and ordered RNG calls. It must not be
regenerated from a changed implementation merely to make a regression pass.
"""
from copy import deepcopy
from dataclasses import fields, is_dataclass
from datetime import datetime, timedelta
import hashlib
import inspect
import json
from pathlib import Path
import random

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
REFERENCE = Path(__file__).with_name('stage_post_loss_before_refactor.json')
CASES = [
    (f'natural-{player}-{seed}', 'natural', player, seed)
    for player in ('light', 'normal', 'hardcore', 'churn_risk')
    for seed in (0, 7, 42, 1729)
] + [
    (scenario, scenario, 'normal', 42) for scenario in (
        'win', 'losses', 'mixed', 'growth', 'previous_repeat', 'session_end',
        'crash_first', 'crash_after_growth', 'manual_interrupted',
        'payment_before', 'payment_exact', 'payment_after',
        'payment_crash_before', 'payment_crash_exact', 'payment_crash_after',
        'payments_unsorted', 'payment_after_last', 'no_stamina', 'no_time',
        'invalid_growth_cost', 'invalid_previous_repeat', 'invalid_growth_retry',
    )
]


class TracedRandom:
    def __init__(self, seed):
        self.inner = random.Random(seed)
        self.calls = []

    def __getattr__(self, name):
        method = getattr(self.inner, name)
        def traced(*args, **kwargs):
            self.calls.append((name, deepcopy(args), deepcopy(kwargs)))
            return method(*args, **kwargs)
        return traced


def normalize(value):
    if is_dataclass(value):
        return {'__type__': type(value).__name__, **{
            field.name: normalize(getattr(value, field.name)) for field in fields(value)}}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): normalize(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [normalize(item) for item in value]
    if isinstance(value, set):
        return sorted(normalize(item) for item in value)
    return value


def fingerprint(value):
    encoded = json.dumps(normalize(value), sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def run_case(case, generate=None):
    _, scenario, player, seed = case
    rng = TracedRandom(seed)
    kwargs = dict(
        session_id=7, player_type=player, session_started_at=START,
        session_ended_at=START + timedelta(minutes=10),
        player_state=PlayerSimulationState(3, [1, 2], {1: 1, 2: 1}, 240, 900, 100000, 10000, 80, 1),
        stage_configs_by_id={sid: StageConfig(sid, sid, 900 + sid * 50, 5, 100, 20, 10, 2, 40)
                                for sid in range(1, 7)},
        required_exp_by_level={1: 0, 2: 100, 3: 160, 4: 300},
        party_character_ids=[101, 102, 103],
        power_contribution_by_character_id={101: 300, 102: 300, 103: 300},
        breakthrough_level_by_character_id={101: 0, 102: 1, 103: 5},
        has_adena_bonus=False, interrupted_attempt_number=None,
    )
    with pytest.MonkeyPatch.context() as patch:
        if scenario != 'natural':
            patch.setattr(generator, 'determine_stage_attempt_count', lambda **kw: 4)
            patch.setattr(generator, 'should_attempt_new_stage', lambda **kw: True)
            patch.setattr(generator, 'determine_stage_attempt_duration', lambda **kw: 60)
            def timing(earliest_attempted_at, session_ended_at, duration_seconds, rng):
                ended = earliest_attempted_at + timedelta(seconds=duration_seconds)
                return (earliest_attempted_at, ended) if ended <= session_ended_at else None
            patch.setattr(generator, 'generate_stage_attempt_timing', timing)
            outcomes = iter(['win', 'loss', 'loss', 'win'] if scenario == 'mixed' else
                            ['win' if scenario == 'win' else 'loss'] * 4)
            def battle(win_probability, rng):
                rng.random()
                return next(outcomes)
            patch.setattr(generator, 'determine_stage_battle_result', battle)
            def action(action_probabilities, rng):
                rng.random()
                if scenario == 'invalid_previous_repeat':
                    return 'previous_stage_repeat'
                if scenario == 'invalid_growth_retry':
                    return 'growth_retry'
                if scenario == 'session_end':
                    return 'session_end'
                if scenario == 'previous_repeat' and action_probabilities['previous_stage_repeat'] > 0:
                    return 'previous_stage_repeat'
                if (scenario == 'growth' or scenario.startswith('payment') or scenario == 'crash_after_growth'):
                    return 'growth_retry' if action_probabilities['growth_retry'] > 0 else 'immediate_retry'
                return 'immediate_retry'
            patch.setattr(generator, 'determine_post_loss_action', action)

        if 'crash' in scenario:
            kwargs.update(platform='ios', game_version_id=1, incident_rule={})
            probabilities = iter([0.0, 0.0, 1.0] if scenario == 'crash_after_growth' else [1.0])
            patch.setattr(generator, 'determine_crash_probability', lambda **kw: next(probabilities))
        if scenario == 'manual_interrupted':
            kwargs['interrupted_attempt_number'] = 2
        if scenario.startswith('payment'):
            kwargs['player_state'].current_gold = kwargs['player_state'].current_growth_material = 0
            offsets = {'before': -1, 'exact': 0, 'after': 1}
            if scenario == 'payments_unsorted':
                kwargs['payment_grants'] = [StagePaymentGrant(START + timedelta(seconds=s), g, m)
                    for s, g, m in ((180, 1000, 30), (60, 400, 20), (60, 600, 10))]
            else:
                paid = (START + timedelta(seconds=300) if scenario == 'payment_after_last' else
                        START + timedelta(seconds=60, microseconds=offsets[scenario.rsplit('_', 1)[1]]))
                kwargs['payment_grants'] = [StagePaymentGrant(paid, 1000, 30)]
        if scenario == 'no_stamina':
            kwargs['player_state'].current_stamina = 0
            kwargs['player_state'].cleared_stage_ids.append(3)
        if scenario == 'no_time':
            kwargs['session_ended_at'] = START + timedelta(seconds=59)
        if scenario == 'invalid_growth_cost':
            patch.setattr(generator, 'GROWTH_RESOURCE_COSTS', {'character_level': {}})
        if scenario == 'invalid_previous_repeat':
            kwargs['player_state'].cleared_stage_ids.clear()
        if scenario == 'invalid_growth_retry':
            kwargs['player_state'].current_gold = kwargs['player_state'].current_growth_material = 0

        before, global_before = deepcopy(kwargs), random.getstate()
        result, error = None, None
        try:
            result = (generate or generator.generate_stage_attempts_for_session)(**kwargs, rng=rng)
        except (ValueError, KeyError, RuntimeError) as caught:
            error = (type(caught).__name__, caught.args)
        assert kwargs == before and random.getstate() == global_before
        party_records = []
        if result is not None:
            for index, snapshot in enumerate(result.party_power_snapshots):
                party_records.extend(generator.build_stage_party_member_records(
                    901 + index, kwargs['party_character_ids'], {101: 11, 102: 12, 103: 13}, snapshot))
        return dict(result=result, party_records=party_records, exception=error,
                    rng_state=rng.inner.getstate(), rng_calls=rng.calls)


@pytest.mark.parametrize('case', CASES, ids=[case[0] for case in CASES])
def test_whole_session_and_rng_match_before_refactor(case):
    reference = json.loads(REFERENCE.read_text())
    assert str(inspect.signature(generator.generate_stage_attempts_for_session)) == reference['public_signature']
    actual = run_case(case)
    assert {name: fingerprint(value) for name, value in actual.items()} == reference['cases'][case[0]]


@pytest.mark.parametrize('gold,material,expected', [
    (0, 0, set()), (1000, 30, {'character_level'}),
    (100000, 10000, set(generator.GROWTH_RESOURCE_COSTS)),
])
def test_decision_reports_affordable_growth_without_mutating_player_or_masters(gold, material, expected):
    state = PlayerSimulationState(3, [1, 2], {1: 1, 2: 1}, 240, 900, gold, material, 0, 1)
    stages = {sid: StageConfig(sid, sid, 900, 5, 100, 20, 10, 2, 40) for sid in range(1, 4)}
    original = deepcopy((state, stages))
    action, previous, affordable = generator._determine_stage_post_loss_action(
        'normal', 2, 3, state, stages, random.Random(42))
    assert affordable == expected and previous in {1, 2}
    assert action in generator.POST_LOSS_ACTIONS
    if not expected:
        assert action != 'growth_retry'
    assert (state, stages) == original
