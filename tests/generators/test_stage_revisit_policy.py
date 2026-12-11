"""일반 재방문과 최종 Stage 클리어 경계의 RNG·상태 회귀."""

import random
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import Mock, call

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState


@pytest.fixture
def session_args():
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    # 최종 ID=30은 최대 ID=90 및 dict의 마지막 ID=50과 모두 다르다.
    stages = {
        sid: StageConfig(sid, order, 900, 20, 50, 7, 5, 2, 20)
        for sid, order in [(30, 5), (80, 3), (90, 1), (10, 4), (50, 2)]
    }
    return dict(
        session_id=1, player_type="normal", session_started_at=start,
        session_ended_at=start + timedelta(hours=1),
        player_state=PlayerSimulationState(
            30, [90, 50, 80, 10], {sid: 1 for sid in (90, 50, 80, 10)},
            100, 900, 10000, 1000, 0, 1,
        ),
        stage_configs_by_id=stages, required_exp_by_level={1: 0, 2: 100},
        party_character_ids=[101, 102, 103],
        power_contribution_by_character_id={101: 300, 102: 300, 103: 300},
        breakthrough_level_by_character_id={101: 0, 102: 0, 103: 0},
        has_adena_bonus=False, interrupted_attempt_number=None,
    )


@pytest.mark.parametrize("candidates", [[90], [90, 30], [90, 50, 80, 10, 30]])
def test_general_repeat_uses_entire_input_and_one_choice(candidates):
    rng = Mock(spec=random.Random)
    rng.choice.return_value = candidates[0]
    original = candidates.copy()
    assert generator.select_stage_id_for_attempt(30, candidates, False, rng) == candidates[0]
    assert rng.mock_calls == [call.choice(original)]
    assert candidates == original


@pytest.mark.parametrize("attempt_new", [True, False])
def test_first_stage_without_clears_does_not_consume_selection_rng(attempt_new):
    rng = Mock(spec=random.Random)
    assert generator.select_stage_id_for_attempt(1, [], attempt_new, rng) == 1
    assert rng.mock_calls == []


@pytest.mark.parametrize("player_type,probability", [
    ("light", .65), ("normal", .75), ("hardcore", .85), ("churn_risk", .55),
])
@pytest.mark.parametrize("at_threshold", [False, True])
@pytest.mark.parametrize("final_cleared", [False, True])
def test_branch_probabilities_and_rng_calls_before_and_after_final_clear(
    monkeypatch, session_args, player_type, probability, at_threshold, final_cleared,
):
    state = session_args["player_state"]
    # 도전 횟수만으로는 클리어로 판단하지 않는다.
    state.attempt_counts_by_stage_id[30] = 100
    if final_cleared:
        state.cleared_stage_ids.append(30)
    original = deepcopy(session_args)
    rng = Mock(spec=random.Random)
    rng.random.return_value = probability if at_threshold else probability - .000001
    rng.choice.return_value = 90
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=1))
    battle = Mock(return_value=(None, False))
    monkeypatch.setattr(generator, "generate_stage_attempt_record", battle)
    generator.generate_stage_attempts_for_session(**{
        **session_args, "player_type": player_type, "rng": rng,
    })
    repeat = final_cleared or at_threshold
    assert battle.call_args.kwargs["stage_id"] == (90 if repeat else 30)
    assert rng.mock_calls == [call.random()] + (
        [call.choice(state.cleared_stage_ids)] if repeat else []
    )
    assert session_args == original


def test_cleared_current_stage_does_not_imply_master_completion(monkeypatch, session_args):
    session_args["player_state"].cleared_stage_ids.append(30)
    session_args["stage_configs_by_id"][70] = StageConfig(70, 6, 900, 20, 50, 7, 5, 2, 20)
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.0
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=1))
    battle = Mock(return_value=(None, False))
    monkeypatch.setattr(generator, "generate_stage_attempt_record", battle)
    generator.generate_stage_attempts_for_session(**session_args, rng=rng)
    assert battle.call_args.kwargs["stage_id"] == 30
    assert rng.mock_calls == [call.random()]


def test_first_final_clear_switches_next_attempt_to_repeat_in_same_session(monkeypatch, session_args):
    original = deepcopy(session_args)
    rng = Mock(spec=random.Random, wraps=random.Random(42))
    rng.random.return_value = 0.0
    rng.choice.return_value = 90  # 최근 3개 밖의 최초 Stage도 반복할 수 있다.
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=2))
    monkeypatch.setattr(generator, "determine_stage_battle_result", Mock(return_value="win"))
    result = generator.generate_stage_attempts_for_session(**session_args, rng=rng)
    assert [row["stage_id"] for row in result.stage_attempt_records] == [30, 90]
    assert [row["is_first_attempt"] for row in result.stage_attempt_records] == [True, False]
    assert [row["stamina_spent"] for row in result.stage_attempt_records] == [0, 20]
    assert [row["reward_gold"] for row in result.stage_reward_records] == [50, 7]
    assert [row["reward_growth_material"] for row in result.stage_reward_records] == [5, 2]
    state = result.updated_player_state
    assert state.current_stage_id == 30
    assert state.cleared_stage_ids == [90, 50, 80, 10, 30]
    assert state.attempt_counts_by_stage_id == {90: 2, 50: 1, 80: 1, 10: 1, 30: 1}
    assert (state.current_stamina, state.current_gold, state.current_growth_material) == (80, 10057, 1007)
    assert (state.account_exp_total, state.account_level, state.user_power) == (40, 1, 900)
    assert result.party_power_snapshots == [session_args["power_contribution_by_character_id"]] * 2
    assert result.updated_breakthrough_level_by_character_id == session_args["breakthrough_level_by_character_id"]
    assert rng.random.call_count == 2
    rng.choice.assert_called_once_with(state.cleared_stage_ids)
    assert session_args == original


@pytest.mark.parametrize("action,expected_next", [
    ("immediate_retry", 30), ("growth_retry", 30), ("previous_stage_repeat", 10),
])
def test_post_loss_overrides_survive_final_clear_and_keep_recent_three(
    monkeypatch, session_args, action, expected_next,
):
    state = session_args["player_state"]
    state.cleared_stage_ids.append(30)
    state.attempt_counts_by_stage_id[30] = 1
    rng = Mock(spec=random.Random, wraps=random.Random(42))
    rng.random.return_value = 0.0
    rng.choice.side_effect = lambda candidates: 30 if len(candidates) == 5 else candidates[0]
    branch = Mock(wraps=generator.should_attempt_new_stage)
    select = Mock(wraps=generator.select_stage_id_for_attempt)
    monkeypatch.setattr(generator, "should_attempt_new_stage", branch)
    monkeypatch.setattr(generator, "select_stage_id_for_attempt", select)
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=2))
    monkeypatch.setattr(generator, "determine_stage_battle_result", Mock(side_effect=["loss", "win"]))
    monkeypatch.setattr(generator, "determine_post_loss_action", Mock(return_value=action))
    result = generator.generate_stage_attempts_for_session(**session_args, rng=rng)
    assert [row["stage_id"] for row in result.stage_attempt_records] == [30, expected_next]
    branch.assert_called_once_with(player_type="normal", rng=rng)
    assert select.call_count == 1
    assert select.call_args.kwargs["attempt_new_stage"] is False
    assert rng.choice.call_args_list[1] == call([10, 80, 50])
    assert len(result.growth_retry_records) == int(action == "growth_retry")
    assert result.updated_player_state.current_stamina == 60
    if action == "growth_retry":
        gain = result.growth_retry_records[0]["power_delta"]
        assert result.updated_player_state.user_power == state.user_power + gain
        assert sum(result.party_power_snapshots[1].values()) == 900 + gain


@pytest.mark.parametrize("real_crash", [False, True])
def test_repeat_after_final_clear_stops_on_interrupt_without_cost_or_rewards(
    monkeypatch, session_args, real_crash,
):
    session_args["player_state"].cleared_stage_ids.append(30)
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=3))
    monkeypatch.setattr(generator, "should_generate_crash", Mock(return_value=True))
    battle = Mock(return_value="win")
    monkeypatch.setattr(generator, "determine_stage_battle_result", battle)
    branch = Mock(wraps=generator.should_attempt_new_stage)
    monkeypatch.setattr(generator, "should_attempt_new_stage", branch)
    options = dict(
        platform="ios", game_version_id=2, incident_rule=dict(
            starts_at=session_args["session_started_at"], ends_at=session_args["session_ended_at"],
            target_platform="ios", target_version_id=2, target_stage_id=90,
            parameter_config=dict(baseline_crash_probability=.01, incident_crash_probability=.18),
        ),
    ) if real_crash else dict(interrupted_attempt_number=1)
    result = generator.generate_stage_attempts_for_session(**{
        **session_args, **options, "rng": random.Random(42),
    })
    assert len(result.stage_attempt_records) == 1
    assert result.stage_attempt_records[0]["result"] == "interrupted"
    assert result.stage_attempt_records[0]["stamina_spent"] == 0
    assert result.updated_player_state.current_stamina == 100
    assert result.stage_reward_records == result.growth_retry_records == []
    assert result.crash_attempt_index == (0 if real_crash else None)
    assert branch.call_count == 1
    if real_crash:
        battle.assert_not_called()


def test_completed_user_without_stamina_does_not_start_repeat_or_draw_battle_rng(monkeypatch, session_args):
    state = session_args["player_state"]
    state.cleared_stage_ids.append(30)
    state.current_stamina = 0
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.0
    rng.choice.return_value = 90
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=2))
    result = generator.generate_stage_attempts_for_session(**session_args, rng=rng)
    assert result.stage_attempt_records == result.party_power_snapshots == []
    assert result.updated_player_state == state
    assert rng.mock_calls == [call.random(), call.choice(state.cleared_stage_ids)]


@pytest.mark.parametrize("seed", [0, 42, 1729])
def test_completed_user_matches_regular_repeat_path_results_and_rng(monkeypatch, session_args, seed):
    session_args["player_state"].cleared_stage_ids.append(30)
    session_args["player_state"].attempt_counts_by_stage_id[30] = 1
    original = deepcopy(session_args)
    global_state = random.getstate()
    rng = random.Random(seed)
    expected_rng = random.Random(seed)
    actual = generator.generate_stage_attempts_for_session(**session_args, rng=rng)
    # 비교 경로에서도 기존 진행/반복 난수는 소비하고 일반 반복을 선택한다.
    original_branch = generator.should_attempt_new_stage
    def regular_repeat(player_type, rng):
        original_branch(player_type, rng)
        return False
    monkeypatch.setattr(generator, "should_attempt_new_stage", regular_repeat)
    expected = generator.generate_stage_attempts_for_session(**session_args, rng=expected_rng)
    assert actual == expected
    assert rng.getstate() == expected_rng.getstate()
    assert random.getstate() == global_state
    assert session_args == original


@pytest.mark.parametrize("cleared", [False, True])
def test_single_stage_master_final_clear_boundary(monkeypatch, session_args, cleared):
    session_args["stage_configs_by_id"] = {30: session_args["stage_configs_by_id"][30]}
    state = session_args["player_state"]
    state.cleared_stage_ids = [30] if cleared else []
    state.attempt_counts_by_stage_id = {30: 1} if cleared else {}
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=1))
    monkeypatch.setattr(generator, "determine_stage_battle_result", Mock(return_value="win"))
    rng = Mock(spec=random.Random, wraps=random.Random(42))
    rng.random.return_value = 0.0
    result = generator.generate_stage_attempts_for_session(**session_args, rng=rng)
    assert result.stage_attempt_records[0]["stage_id"] == 30
    assert result.stage_attempt_records[0]["stamina_spent"] == (20 if cleared else 0)
    assert rng.choice.call_count == int(cleared)
