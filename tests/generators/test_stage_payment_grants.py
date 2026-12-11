"""Stage 전체 생성 구조 안에서 Payment 지급의 시간 경계와 상태 전이를 검증한다."""

import random
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
END = START + timedelta(minutes=10)


def arguments(seed=42):
    return dict(
        session_id=7, player_type="light", session_started_at=START, session_ended_at=END,
        player_state=PlayerSimulationState(
            current_stage_id=1, cleared_stage_ids=[], attempt_counts_by_stage_id={},
            current_stamina=120, user_power=900, current_gold=0,
            current_growth_material=0, account_exp_total=0, account_level=1,
        ),
        stage_configs_by_id={1: StageConfig(1, 1, 1000, 5, 0, 0, 0, 0, 0)},
        required_exp_by_level={1: 0, 2: 100}, party_character_ids=[1, 2, 3],
        power_contribution_by_character_id={1: 300, 2: 300, 3: 300},
        breakthrough_level_by_character_id={1: 0, 2: 0, 3: 0},
        has_adena_bonus=False, interrupted_attempt_number=None, rng=random.Random(seed),
    )


def grant(seconds, gold=1000, material=30):
    return StagePaymentGrant(START + timedelta(seconds=seconds), gold, material)


@pytest.fixture
def controlled(monkeypatch):
    """허용된 전투 시간/횟수를 고정하고 실제 비용·availability·성장 상태 계산을 사용한다."""
    count = Mock(return_value=2)  # light의 실제 범위는 2~4회다.
    battle = Mock(return_value="loss")
    monkeypatch.setattr(generator, "determine_stage_attempt_count", count)
    monkeypatch.setattr(generator, "should_attempt_new_stage", Mock(return_value=True))
    monkeypatch.setattr(generator, "determine_stage_attempt_duration", Mock(return_value=100))
    monkeypatch.setattr(generator, "generate_stage_attempt_timing", lambda **kw: (
        (kw["earliest_attempted_at"], kw["earliest_attempted_at"] + timedelta(seconds=100))
        if kw["earliest_attempted_at"] + timedelta(seconds=100) <= kw["session_ended_at"] else None
    ))
    monkeypatch.setattr(generator, "determine_stage_battle_result", battle)
    actions = []

    def choose_available_action(action_probabilities, rng):
        actions.append(action_probabilities.copy())
        return "growth_retry" if action_probabilities["growth_retry"] > 0 else "immediate_retry"

    action = Mock(side_effect=choose_available_action)
    monkeypatch.setattr(generator, "determine_post_loss_action", action)
    return dict(count=count, battle=battle, action=action, actions=actions)


@pytest.mark.parametrize("seconds,growth_seconds", [
    (0, 100), (99.999999, 100), (100, 100), (100.000001, 200), (200, 200),
])
def test_only_arrived_payments_enable_growth_and_update_next_battle(controlled, seconds, growth_seconds):
    result = generator.generate_stage_attempts_for_session(
        **arguments(), payment_grants=[grant(seconds)],
    )
    assert [record["occurred_at"] for record in result.growth_retry_records] == [
        START + timedelta(seconds=growth_seconds),
    ]
    growth = result.growth_retry_records[0]
    assert growth["growth_type"] == "character_level"
    assert (growth["gold_cost"], growth["growth_material_cost"]) == (1000, 30)
    assert result.updated_player_state.current_gold == 0
    assert result.updated_player_state.current_growth_material == 0
    assert result.updated_player_state.user_power == 900 + growth["power_delta"]
    if growth_seconds == 100:
        assert result.stage_attempt_records[1]["user_power_snapshot"] == 900 + growth["power_delta"]
        assert sum(result.party_power_snapshots[1].values()) == 900 + growth["power_delta"]
    else:
        assert controlled["actions"][0]["growth_retry"] == 0
        assert result.stage_attempt_records[1]["user_power_snapshot"] == 900


def test_multiple_unsorted_and_equal_time_payments_are_accumulated_once(controlled):
    payments = [grant(200), grant(100, 400, 20), grant(100, 600, 10)]
    original = deepcopy(payments)
    result = generator.generate_stage_attempts_for_session(**arguments(), payment_grants=payments)
    assert [r["occurred_at"] for r in result.growth_retry_records] == [
        START + timedelta(seconds=100), START + timedelta(seconds=200),
    ]
    assert result.updated_player_state.current_gold == 0
    assert result.updated_player_state.current_growth_material == 0
    assert payments == original
    with pytest.raises(FrozenInstanceError):
        payments[0].gold = 0


def test_stage_reward_and_later_payment_jointly_fund_growth(controlled):
    kwargs = arguments()
    kwargs["stage_configs_by_id"][1] = replace(kwargs["stage_configs_by_id"][1],
                                             first_clear_gold=500, first_clear_material=20)
    controlled["battle"].side_effect = ["win", "loss"]
    result = generator.generate_stage_attempts_for_session(
        **kwargs, payment_grants=[grant(150, 500, 10)],
    )
    assert len(result.stage_reward_records) == len(result.growth_retry_records) == 1
    assert result.growth_retry_records[0]["occurred_at"] == START + timedelta(seconds=200)
    assert result.updated_player_state.current_gold == result.updated_player_state.current_growth_material == 0
    assert result.updated_player_state.current_stamina == 115


@pytest.mark.parametrize("offset,expected_gold,expected_material", [
    (-1, 123, 45), (0, 0, 0), (1, 0, 0),
])
def test_crash_strictly_excludes_same_time_and_future_grants(
    controlled, monkeypatch, offset, expected_gold, expected_material,
):
    monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=0.18))
    monkeypatch.setattr(generator, "should_generate_crash", Mock(return_value=True))
    payment = StagePaymentGrant(START + timedelta(seconds=100, microseconds=offset), 123, 45)
    result = generator.generate_stage_attempts_for_session(
        **arguments(), platform="ios", game_version_id=1, incident_rule={},
        payment_grants=[payment, grant(500, 99999, 9999)],
    )
    assert result.crash_attempt_index == 0
    assert result.stage_attempt_records[0]["ended_at"] == START + timedelta(seconds=100)
    assert result.stage_attempt_records[0]["result"] == "interrupted"
    assert result.updated_player_state.current_gold == expected_gold
    assert result.updated_player_state.current_growth_material == expected_material
    assert result.growth_retry_records == result.stage_reward_records == []
    controlled["action"].assert_not_called()
    controlled["battle"].assert_not_called()


def test_later_crash_keeps_earlier_growth_but_not_crash_time_grant(controlled, monkeypatch):
    monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=0.18))
    monkeypatch.setattr(generator, "should_generate_crash", Mock(side_effect=[False, True]))
    result = generator.generate_stage_attempts_for_session(
        **arguments(), platform="ios", game_version_id=1, incident_rule={},
        payment_grants=[grant(100), grant(200, 100000, 1200), grant(500)],
    )
    assert result.crash_attempt_index == 1
    assert len(result.growth_retry_records) == 1
    assert result.updated_player_state.current_gold == result.updated_player_state.current_growth_material == 0
    assert result.stage_attempt_records[1]["user_power_snapshot"] > 900


@pytest.mark.parametrize("kind", ["insufficient_time", "insufficient_stamina"])
def test_no_battle_still_receives_grants_through_normal_session_end(controlled, kind):
    kwargs = arguments()
    if kind == "insufficient_time":
        kwargs["session_ended_at"] = START + timedelta(seconds=50)
    else:
        kwargs["player_state"] = replace(kwargs["player_state"], current_stamina=0,
                                          cleared_stage_ids=[1], attempt_counts_by_stage_id={1: 1})
    result = generator.generate_stage_attempts_for_session(**kwargs, payment_grants=[
        grant(0, 10, 1), StagePaymentGrant(kwargs["session_ended_at"], 20, 2),
    ])
    assert result.stage_attempt_records == result.growth_retry_records == []
    assert result.updated_player_state.current_gold == 30
    assert result.updated_player_state.current_growth_material == 3


@pytest.mark.parametrize("seconds", [200.000001, 500, 600])
def test_payment_after_last_battle_updates_final_balance_without_retroactive_growth(controlled, seconds):
    result = generator.generate_stage_attempts_for_session(
        **arguments(), payment_grants=[grant(seconds)],
    )
    assert len(result.stage_attempt_records) == 2
    assert result.growth_retry_records == []
    assert result.updated_player_state.current_gold == 1000
    assert result.updated_player_state.current_growth_material == 30
    assert all(action["growth_retry"] == 0 for action in controlled["actions"])


def test_post_loss_session_end_does_not_shorten_the_session_or_use_future_money(controlled):
    controlled["action"].side_effect = None
    controlled["action"].return_value = "session_end"
    result = generator.generate_stage_attempts_for_session(
        **arguments(), payment_grants=[grant(150), grant(600, 10, 2)],
    )
    assert len(result.stage_attempt_records) == 1
    assert result.growth_retry_records == []
    assert result.updated_player_state.current_gold == 1010
    assert result.updated_player_state.current_growth_material == 32
    assert result.stage_attempt_records[0]["ended_at"] < START + timedelta(seconds=150)


def test_manual_interruption_is_not_crash_and_keeps_normal_session_end(controlled):
    kwargs = arguments()
    kwargs["interrupted_attempt_number"] = 1
    result = generator.generate_stage_attempts_for_session(
        **kwargs, payment_grants=[grant(100, 10, 1), grant(600, 20, 2)],
    )
    assert result.crash_attempt_index is None
    assert result.stage_attempt_records[0]["result"] == "interrupted"
    assert len(result.stage_attempt_records) == 1
    assert result.updated_player_state.current_gold == 30
    assert result.updated_player_state.current_growth_material == 3


@pytest.mark.parametrize("player_type", ["light", "normal", "hardcore", "churn_risk"])
@pytest.mark.parametrize("seed", [1, 42, 1729])
def test_omitted_none_empty_and_zero_grants_preserve_results_and_rng(player_type, seed):
    outputs = []
    for extra in ({}, {"payment_grants": None}, {"payment_grants": []},
                  {"payment_grants": [grant(100, 0, 0)]}):
        kwargs = arguments(seed)
        kwargs["player_type"] = player_type
        kwargs["player_state"].current_gold = 10000
        kwargs["player_state"].current_growth_material = 600
        result = generator.generate_stage_attempts_for_session(**kwargs, **extra)
        outputs.append((result, kwargs["rng"].getstate()))
    assert all(output == outputs[0] for output in outputs)


@pytest.mark.parametrize("seed", [1, 42, 1729])
def test_real_generation_replays_with_payments_and_preserves_inputs(seed):
    outputs = []
    for _ in range(2):
        kwargs = arguments(seed)
        payments = [grant(500, 50, 5), grant(0, 7000, 300), grant(100)]
        original = deepcopy({name: value for name, value in kwargs.items() if name != "rng"})
        original_payments = deepcopy(payments)
        result = generator.generate_stage_attempts_for_session(**kwargs, payment_grants=payments)
        assert {name: value for name, value in kwargs.items() if name != "rng"} == original
        assert payments == original_payments
        assert result.updated_player_state.current_gold == (
            8050 + sum(r["reward_gold"] for r in result.stage_reward_records)
            - sum(r["gold_cost"] for r in result.growth_retry_records)
        )
        assert result.updated_player_state.current_growth_material == (
            335 + sum(r["reward_growth_material"] for r in result.stage_reward_records)
            - sum(r["growth_material_cost"] for r in result.growth_retry_records)
        )
        outputs.append((result, kwargs["rng"].getstate()))
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("payment", [
    grant(-0.000001), grant(600.000001), grant(0, -1, 0), grant(0, 0, -1),
    grant(0, True, 0), grant(0, 0, 1.5),
    StagePaymentGrant(START.replace(tzinfo=None), 1, 1), StagePaymentGrant(None, 1, 1),
])
def test_invalid_grants_fail_before_rng_and_preserve_state(payment):
    kwargs = arguments()
    before_rng = kwargs["rng"].getstate()
    before_state = deepcopy(kwargs["player_state"])
    with pytest.raises(ValueError, match="payment grant"):
        generator.generate_stage_attempts_for_session(**kwargs, payment_grants=[payment])
    assert kwargs["rng"].getstate() == before_rng
    assert kwargs["player_state"] == before_state


def test_payment_plan_requires_aware_session_times_without_changing_legacy_contract():
    kwargs = arguments()
    kwargs["session_started_at"] = START.replace(tzinfo=None)
    kwargs["session_ended_at"] = END.replace(tzinfo=None)
    before_rng = kwargs["rng"].getstate()
    with pytest.raises(ValueError, match="session times must be timezone-aware"):
        generator.generate_stage_attempts_for_session(**kwargs, payment_grants=[grant(0)])
    assert kwargs["rng"].getstate() == before_rng
