"""난이도 사건의 실제 시작 시각·승률·스냅샷과 비대상 RNG 계약."""
import copy
import random
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState

START = datetime(2026, 9, 27, tzinfo=GAME_TIMEZONE)


@pytest.fixture
def rule():
    return dict(starts_at=START, ends_at=None, target_stage_id=4,
                target_platform=None, target_version_id=None,
                parameter_config={'recommended_power_multiplier': 1.2, 'enemy_attack_multiplier': 1.25})


def arguments(start=START, stage_id=4):
    return dict(session_id=1, stage_id=stage_id, earliest_attempted_at=start,
                session_ended_at=start + timedelta(hours=1), user_power=1200,
                recommended_power=1200, previous_attempt_count=0, has_cleared_stage=False,
                retry_stamina_cost=20, has_adena_bonus=False, current_stamina=120,
                is_interrupted=False, platform='ios', game_version_id=1)


@pytest.mark.parametrize('seconds,power', [(-1, 1200), (0, 1440), (1, 1440), (86400, 1440)])
@pytest.mark.parametrize('platform', ['ios', 'android'])
def test_actual_battle_start_controls_probability_and_snapshot(monkeypatch, rule, seconds, power, platform):
    when = START + timedelta(seconds=seconds)
    monkeypatch.setattr(stage, 'determine_stage_attempt_duration', Mock(return_value=60))
    monkeypatch.setattr(stage, 'generate_stage_attempt_timing', Mock(return_value=(when, when + timedelta(seconds=60))))
    calculate = stage.calculate_base_win_probability
    probability = Mock(wraps=calculate)
    monkeypatch.setattr(stage, 'calculate_base_win_probability', probability)
    battle = Mock(wraps=stage.determine_stage_battle_result)
    monkeypatch.setattr(stage, 'determine_stage_battle_result', battle)
    rng = Mock(spec=random.Random)
    rng.random.return_value = .5
    kwargs = {**arguments(when), 'platform': platform}
    before = copy.deepcopy(rule)
    record, crash = stage.generate_stage_attempt_record(**kwargs, rng=rng, difficulty_incident_rule=rule)
    assert record['recommended_power_snapshot'] == power
    probability.assert_called_once_with(user_power=1200, recommended_power=power)
    base = calculate(user_power=1200, recommended_power=power)
    expected = base / (base + 1.25 * (1 - base)) if power == 1440 else base
    assert battle.call_args.kwargs['win_probability'] == pytest.approx(expected)
    # 승패 난수 .5는 그대로이며 기존 확률식에 따른 결과만 달라진다.
    assert record['result'] == ('win' if power == 1200 else 'loss')
    assert crash is False and rule == before
    rng.random.assert_called_once_with()
    # 시간 추첨에는 기존 기준값과 호출 순서를 유지한다.
    stage.determine_stage_attempt_duration.assert_called_once_with(
        user_power=1200, recommended_power=1200, is_first_attempt=True, rng=rng)


@pytest.mark.parametrize('earliest,delay,power', [(-1, 0, 1200), (-1, 1, 1440), (-1, 2, 1440)])
def test_delay_crossing_midnight_uses_actual_start_not_session_start(monkeypatch, rule, earliest, delay, power):
    start = START + timedelta(seconds=earliest)
    actual = start + timedelta(seconds=delay)
    monkeypatch.setattr(stage, 'generate_stage_attempt_timing', Mock(return_value=(actual, actual + timedelta(seconds=60))))
    modifier = Mock(wraps=stage.apply_enemy_attack_win_probability_modifier)
    monkeypatch.setattr(stage, 'apply_enemy_attack_win_probability_modifier', modifier)
    record, _ = stage.generate_stage_attempt_record(**arguments(start), rng=random.Random(42), difficulty_incident_rule=rule)
    assert record['recommended_power_snapshot'] == power
    assert modifier.call_count == (1 if power == 1440 else 0)


@pytest.mark.parametrize('offset,power', [(-1, 1440), (0, 1200), (1, 1200)])
def test_optional_end_is_exclusive_and_timezone_equivalent(monkeypatch, rule, offset, power):
    rule['ends_at'] = START + timedelta(days=1)
    when = (rule['ends_at'] + timedelta(microseconds=offset)).astimezone(timezone.utc)
    monkeypatch.setattr(stage, 'generate_stage_attempt_timing', Mock(return_value=(when, when + timedelta(seconds=60))))
    modifier = Mock(wraps=stage.apply_enemy_attack_win_probability_modifier)
    monkeypatch.setattr(stage, 'apply_enemy_attack_win_probability_modifier', modifier)
    record, _ = stage.generate_stage_attempt_record(**arguments(when), rng=random.Random(42), difficulty_incident_rule=rule)
    assert record['recommended_power_snapshot'] == power
    assert modifier.call_count == (1 if power == 1440 else 0)


class TracedRandom:
    def __init__(self, seed):
        self.inner = random.Random(seed)
        self.calls = []

    def randint(self, a, b):
        self.calls.append(('randint', a, b))
        return self.inner.randint(a, b)

    def random(self):
        self.calls.append(('random',))
        return self.inner.random()


@pytest.mark.parametrize('case', ['none', 'before', 'stage', 'platform', 'version', 'after'])
@pytest.mark.parametrize('seed', [7, 42, 1729])
def test_unaffected_battles_preserve_complete_record_rng_calls_and_state(monkeypatch, rule, case, seed):
    kwargs = arguments(START - timedelta(days=1) if case == 'before' else START)
    if case == 'stage':
        kwargs['stage_id'] = 3
    elif case == 'platform':
        rule['target_platform'] = 'android'
    elif case == 'version':
        rule['target_version_id'] = 99
    elif case == 'after':
        rule['ends_at'] = START
        rule['starts_at'] -= timedelta(days=1)
    # 비대상 전투는 공격력 설정을 읽거나 보정 함수를 호출하지 않는다.
    rule['parameter_config'].pop('enemy_attack_multiplier')
    modifier = Mock(wraps=stage.apply_enemy_attack_win_probability_modifier)
    monkeypatch.setattr(stage, 'apply_enemy_attack_win_probability_modifier', modifier)
    left, right = TracedRandom(seed), TracedRandom(seed)
    original = stage.generate_stage_attempt_record(**kwargs, rng=left)
    current = stage.generate_stage_attempt_record(**kwargs, rng=right,
        difficulty_incident_rule=None if case == 'none' else rule)
    assert original == current
    assert left.calls == right.calls
    assert left.inner.getstate() == right.inner.getstate()
    modifier.assert_not_called()


@pytest.mark.parametrize('multiplier', [1.0, 1.25, 1.5])
@pytest.mark.parametrize('has_adena', [False, True])
def test_attack_odds_precedes_adena_and_uses_actual_rule(monkeypatch, rule, multiplier, has_adena):
    rule['parameter_config']['enemy_attack_multiplier'] = multiplier
    battle = Mock(wraps=stage.determine_stage_battle_result)
    monkeypatch.setattr(stage, 'determine_stage_battle_result', battle)
    rng = Mock(spec=random.Random)
    rng.randint.return_value = 0
    # b=.7에서 m=1.25일 때 .675는 기존 win / 보정 후 loss이다.
    rng.random.return_value = .675 if not has_adena else .82
    monkeypatch.setattr(stage, 'determine_stage_attempt_duration', Mock(return_value=60))
    kwargs = {**arguments(), 'user_power': 1440, 'has_adena_bonus': has_adena}
    record, crash = stage.generate_stage_attempt_record(**kwargs, rng=rng, difficulty_incident_rule=rule)
    adjusted = .7 / (.7 + multiplier * .3)
    expected = min(.95, adjusted + (.15 if has_adena else 0))
    battle.assert_called_once_with(win_probability=pytest.approx(expected), rng=rng)
    assert record['result'] == ('win' if rng.random.return_value < expected else 'loss')
    assert record['recommended_power_snapshot'] == 1440 and crash is False
    rng.random.assert_called_once_with()


def test_attack_keeps_existing_adena_probability_cap(monkeypatch, rule):
    rule['parameter_config']['enemy_attack_multiplier'] = 1.01
    battle = Mock(wraps=stage.determine_stage_battle_result)
    monkeypatch.setattr(stage, 'determine_stage_battle_result', battle)
    stage.generate_stage_attempt_record(**{**arguments(), 'user_power': 3000, 'has_adena_bonus': True},
        rng=random.Random(42), difficulty_incident_rule=rule)
    assert battle.call_args.kwargs['win_probability'] == .95


@pytest.mark.parametrize('seed', [7, 42, 1729])
@pytest.mark.parametrize('has_adena', [False, True])
def test_neutral_attack_matches_power_only_path_exactly(monkeypatch, rule, seed, has_adena):
    rule['parameter_config']['enemy_attack_multiplier'] = 1.0
    left, right = TracedRandom(seed), TracedRandom(seed)
    kwargs = {**arguments(), 'has_adena_bonus': has_adena}
    current = stage.generate_stage_attempt_record(**kwargs, rng=left, difficulty_incident_rule=rule)
    # 연결 전에는 odds 보정 없이 같은 기본 승률을 아데나 함수로 전달했다.
    monkeypatch.setattr(stage, 'apply_enemy_attack_win_probability_modifier',
                        lambda base_win_probability, enemy_attack_multiplier: base_win_probability)
    original = stage.generate_stage_attempt_record(**kwargs, rng=right, difficulty_incident_rule=rule)
    assert current == original
    assert left.calls == right.calls
    assert left.inner.getstate() == right.inner.getstate()


def test_attack_changes_probability_without_changing_timing_or_rng(rule, monkeypatch):
    draws = []
    battle = stage.determine_stage_battle_result
    def observe(win_probability, rng):
        draws.append(win_probability)
        return battle(win_probability, rng)
    monkeypatch.setattr(stage, 'determine_stage_battle_result', observe)
    observations = []
    for multiplier in (1.0, 1.25, 1.25):
        rule['parameter_config']['enemy_attack_multiplier'] = multiplier
        rng = TracedRandom(42)
        record, crash = stage.generate_stage_attempt_record(**arguments(), rng=rng, difficulty_incident_rule=rule)
        observations.append((record, crash, rng.calls, rng.inner.getstate()))
    assert draws[0] > draws[1] == draws[2]
    assert observations[1] == observations[2]
    assert observations[0][2:] == observations[1][2:]
    assert [item[0]['attempted_at'] for item in observations] == [observations[0][0]['attempted_at']] * 3
    assert [item[0]['ended_at'] for item in observations] == [observations[0][0]['ended_at']] * 3
    assert all(item[0]['recommended_power_snapshot'] == 1440 for item in observations)
    assert observations[0][2] == [('randint', 90, 140), ('randint', 0, 30), ('random',)]


def test_recommended_power_uses_its_own_multiplier(rule):
    rule['parameter_config']['recommended_power_multiplier'] = 1.1
    assert stage.generate_stage_attempt_record(**arguments(), rng=random.Random(42),
        difficulty_incident_rule=rule)[0]['recommended_power_snapshot'] == 1320


@pytest.mark.parametrize('value', [None, '1.25', True, 0, -1, float('nan'), float('inf')])
def test_invalid_attack_multiplier_is_rejected_before_battle_draw(monkeypatch, rule, value):
    rule['parameter_config']['enemy_attack_multiplier'] = value
    rng = TracedRandom(42)
    with pytest.raises(ValueError, match='enemy_attack_multiplier'):
        stage.generate_stage_attempt_record(**arguments(), rng=rng, difficulty_incident_rule=rule)
    assert ('random',) not in rng.calls


def test_missing_active_attack_multiplier_is_not_replaced(rule):
    rule['parameter_config'].pop('enemy_attack_multiplier')
    with pytest.raises(KeyError, match='enemy_attack_multiplier'):
        stage.generate_stage_attempt_record(**arguments(), rng=random.Random(42), difficulty_incident_rule=rule)


def test_crash_does_not_calculate_attack_or_draw_a_battle_result(monkeypatch, rule):
    monkeypatch.setattr(stage, 'determine_crash_probability', Mock(return_value=1.0))
    modifier = Mock(wraps=stage.apply_enemy_attack_win_probability_modifier)
    monkeypatch.setattr(stage, 'apply_enemy_attack_win_probability_modifier', modifier)
    battle = Mock(wraps=stage.determine_stage_battle_result)
    monkeypatch.setattr(stage, 'determine_stage_battle_result', battle)
    left, right = TracedRandom(42), TracedRandom(42)
    current = stage.generate_stage_attempt_record(**arguments(), rng=left,
        difficulty_incident_rule=rule, incident_rule={})
    modifier.assert_not_called()
    battle.assert_not_called()
    rule['parameter_config']['enemy_attack_multiplier'] = 1.0
    neutral = stage.generate_stage_attempt_record(**arguments(), rng=right,
        difficulty_incident_rule=rule, incident_rule={})
    assert current == neutral and current[1] is True
    assert current[0]['result'] == 'interrupted' and current[0]['stamina_spent'] == 0
    assert left.calls == right.calls and left.inner.getstate() == right.inner.getstate()
    assert left.calls.count(('random',)) == 1  # Crash draw만 수행한다.


def test_normal_battle_with_crash_rule_keeps_crash_then_single_battle_draw(monkeypatch, rule):
    monkeypatch.setattr(stage, 'determine_crash_probability', Mock(return_value=0.0))
    observations = []
    for multiplier in (1.0, 1.25):
        rule['parameter_config']['enemy_attack_multiplier'] = multiplier
        rng = TracedRandom(42)
        record, crash = stage.generate_stage_attempt_record(**arguments(), rng=rng,
            difficulty_incident_rule=rule, incident_rule={})
        assert crash is False and record['recommended_power_snapshot'] == 1440
        observations.append((rng.calls, rng.inner.getstate()))
    assert observations[0] == observations[1]
    assert observations[0][0] == [
        ('randint', 90, 140), ('randint', 0, 30), ('random',), ('random',)]


@pytest.mark.parametrize('value', [None, '1.2', True, 0, -1, float('nan'), float('inf')])
def test_invalid_multiplier_is_not_silently_ignored(rule, value):
    rule['parameter_config']['recommended_power_multiplier'] = value
    with pytest.raises(ValueError, match='recommended_power_multiplier'):
        stage.generate_stage_attempt_record(**arguments(), rng=random.Random(42), difficulty_incident_rule=rule)


@pytest.mark.parametrize('problem', ['missing_multiplier', 'naive_time', 'invalid_interval', 'missing_platform', 'missing_version'])
def test_invalid_or_incomplete_rule_is_not_replaced_by_defaults(rule, problem):
    kwargs = arguments()
    if problem == 'missing_multiplier':
        rule['parameter_config'].pop('recommended_power_multiplier')
    elif problem == 'naive_time':
        rule['starts_at'] = START.replace(tzinfo=None)
    elif problem == 'invalid_interval':
        rule['ends_at'] = START
    elif problem == 'missing_platform':
        rule['target_platform'], kwargs['platform'] = 'ios', None
    else:
        rule['target_version_id'], kwargs['game_version_id'] = 1, None
    with pytest.raises(KeyError if problem == 'missing_multiplier' else ValueError):
        stage.generate_stage_attempt_record(**kwargs, rng=random.Random(42), difficulty_incident_rule=rule)


def test_session_forwards_same_rule_without_mutating_master_state_or_inputs(monkeypatch, rule):
    config = StageConfig(4, 4, 1200, 20, 100, 10, 5, 1, 10)
    state = PlayerSimulationState(4, [1, 2, 3], {}, 120, 1200, 100, 10, 0, 1)
    before = copy.deepcopy((config, state, rule))
    monkeypatch.setattr(stage, 'determine_stage_attempt_count', Mock(return_value=1))
    monkeypatch.setattr(stage, 'select_stage_id_for_attempt', Mock(return_value=4))
    battle = Mock(wraps=stage.generate_stage_attempt_record)
    monkeypatch.setattr(stage, 'generate_stage_attempt_record', battle)
    kwargs = dict(session_id=1, player_type='normal', session_started_at=START,
        session_ended_at=START + timedelta(hours=1), player_state=state, stage_configs_by_id={4: config},
        required_exp_by_level={1: 0, 2: 10000}, party_character_ids=[1, 2, 3],
        power_contribution_by_character_id={1: 400, 2: 400, 3: 400},
        breakthrough_level_by_character_id={1: 0, 2: 0, 3: 0}, has_adena_bonus=False,
        interrupted_attempt_number=None, difficulty_incident_rule=rule)
    first_rng, second_rng = random.Random(42), random.Random(42)
    first = stage.generate_stage_attempts_for_session(**kwargs, rng=first_rng)
    second = stage.generate_stage_attempts_for_session(**kwargs, rng=second_rng)
    assert first == second and first_rng.getstate() == second_rng.getstate()
    assert first.stage_attempt_records[0]['recommended_power_snapshot'] == 1440
    assert battle.call_args.kwargs['difficulty_incident_rule'] is rule
    assert (config, state, rule) == before
