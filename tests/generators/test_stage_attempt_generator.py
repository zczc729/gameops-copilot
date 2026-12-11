import copy
import random
from datetime import datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

import src.generators.stage_attempt_generator as stage_attempt_generator
from src.generation_config import (
    ADENA_PARTY_SELECTION_PROBABILITIES,
    GROWTH_RESOURCE_COSTS,
    GROWTH_ACTION_TYPE_PROBABILITIES,
    GROWTH_ACTION_POWER_INCREASE_RANGES,
    MAX_BREAKTHROUGH_LEVEL,
)
from src.generators.stage_attempt_generator import (
    MAX_STAGE_ATTEMPT_START_DELAY_SECONDS,
    MAX_WIN_PROBABILITY,
    POST_LOSS_ACTION_PROBABILITIES,
    POST_LOSS_ACTIONS,
    apply_account_exp_reward,
    apply_adena_win_probability_bonus,
    apply_growth_retry,
    apply_growth_retry_to_character_power,
    apply_interrupted_stage_result,
    apply_post_loss_action_availability,
    apply_stage_clear_resource_rewards,
    build_stage_attempt_record,
    build_stage_party_member_records,
    calculate_base_win_probability,
    calculate_post_loss_action_probabilities,
    can_start_stage_attempt,
    determine_account_level,
    determine_eligible_stage_party_character_ids,
    determine_growth_power_gain,
    determine_initial_cleared_stage_ids,
    determine_initial_stage_attempt_count,
    determine_initial_stage_attempt_results,
    determine_initial_stage_party_power_snapshots,
    determine_initial_stage_user_power,
    determine_post_loss_action,
    determine_stage_attempt_count,
    determine_stage_attempt_duration,
    determine_stage_attempt_metadata,
    determine_stage_attempt_stamina_spent,
    determine_stage_battle_result,
    determine_stage_clear_rewards,
    determine_unavailable_post_loss_actions,
    generate_initial_stage_attempt_end_times,
    generate_initial_stage_attempt_histories,
    generate_initial_stage_attempt_history,
    generate_initial_stage_attempt_start_times,
    generate_initial_stage_clear_times,
    generate_initial_stage_party_member_records,
    generate_stage_attempt_record,
    generate_stage_attempt_timing,
    generate_stage_attempts_for_session,
    generate_stage_session_party,
    select_initial_party_character_ids,
    select_previous_stage_for_repeat,
    select_growth_retry_character_id,
    select_growth_type,
    select_stage_party_character_ids,
    select_stage_id_for_attempt,
    should_attempt_new_stage,
    apply_enemy_attack_win_probability_modifier,
)
from src.models.stage_attempt_models import StageSessionGenerationResult
from src.models.stage_models import StageConfig
from src.models.user_models import (
    PlayerSimulationState,
    copy_player_simulation_state,
)

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")

DEFAULT_STAGE_CLEAR_REWARD_CONFIG = {
    "first_clear_gold": 0,
    "repeat_clear_gold": 0,
    "first_clear_material": 0,
    "repeat_clear_material": 0,
    "account_exp": 0,
}

DEFAULT_REQUIRED_EXP_BY_LEVEL = {
    1: 0,
    2: 100,
    3: 400,
}

DEFAULT_PARTY_CHARACTER_IDS = [101, 102, 103]
DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID = {
    101: 300,
    102: 300,
    103: 300,
}
DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID = {
    101: 0,
    102: 0,
    103: 0,
}

def _stage_config(
    stage_id: int,
    stage_order: int,
    base_recommended_power: int = 1,
    retry_stamina_cost: int = 0,
    first_clear_gold: int = 0,
    repeat_clear_gold: int = 0,
    first_clear_material: int = 0,
    repeat_clear_material: int = 0,
    account_exp: int = 0,
) -> StageConfig:
    return StageConfig(
        stage_id=stage_id,
        stage_order=stage_order,
        base_recommended_power=base_recommended_power,
        retry_stamina_cost=retry_stamina_cost,
        first_clear_gold=first_clear_gold,
        repeat_clear_gold=repeat_clear_gold,
        first_clear_material=first_clear_material,
        repeat_clear_material=repeat_clear_material,
        account_exp=account_exp,
    )


def test_determine_stage_attempt_count_returns_value_within_range():
    player_type = 'normal'
    rng = random.Random(42)

    result = determine_stage_attempt_count(
        player_type,
        rng
    )

    assert 4 <= result <= 7

def test_determine_stage_attempt_count_raises_value_error_for_unknown_player_type():
    player_type = 'unknown'
    rng = random.Random(42)

    with pytest.raises(ValueError):
        determine_stage_attempt_count(
            player_type,
            rng
        )

def test_determine_stage_attempt_count_is_reproducible_with_same_seed():
    player_type = 'hardcore'

    rng1 = random.Random(42)
    rng2 = random.Random(42)

    result1 = determine_stage_attempt_count(player_type, rng1)
    result2 = determine_stage_attempt_count(player_type, rng2)

    assert result1 == result2

def test_should_attempt_new_stage_returns_true_when_random_value_is_below_probability():

    player_type = 'normal'
    rng = MagicMock()
    rng.random.return_value = 0.74

    assert should_attempt_new_stage(player_type, rng) == True


def test_should_attempt_new_stage_returns_false_when_random_value_equals_probability():

    player_type = 'normal'
    rng = MagicMock()
    rng.random.return_value = 0.75

    assert should_attempt_new_stage(player_type, rng) == False




def test_should_attempt_new_stage_raises_value_error_for_unknown_player_type():

    player_type = 'unknown'
    rng = random.Random(42)

    with pytest.raises(ValueError):
        should_attempt_new_stage(player_type, rng)

def test_determine_stage_attempt_metadata_returns_first_attempt_metadata():

    assert determine_stage_attempt_metadata(0, 20) == (True, 1, 0)


def test_determine_stage_attempt_metadata_returns_second_attempt_metadata():

    assert determine_stage_attempt_metadata(1, 20) == (False, 2, 20)


def test_determine_stage_attempt_metadata_increments_attempt_number():

    assert determine_stage_attempt_metadata(4, 20) == (False, 5, 20)


def test_determine_stage_attempt_metadata_raises_error_for_negative_previous_attempt_count():

    with pytest.raises(ValueError):
        determine_stage_attempt_metadata(-1, 20)


def test_determine_stage_attempt_metadata_raises_error_for_negative_retry_stamina_cost():

    with pytest.raises(ValueError):
        determine_stage_attempt_metadata(5, -1)

def test_select_stage_id_for_attempt_returns_current_stage_for_new_attempt():

    current_stage_id = 5
    cleared_stage_ids = [1, 2, 3, 4]
    attempt_new_stage = True
    rng = random.Random(42)

    assert select_stage_id_for_attempt(
        current_stage_id=current_stage_id,
        cleared_stage_ids=cleared_stage_ids,
        attempt_new_stage=attempt_new_stage,
        rng=rng
    ) == current_stage_id

def test_select_stage_id_for_attempt_returns_first_stage_when_cleared_stages_are_empty():
    current_stage_id = 1
    cleared_stage_ids = []
    attempt_new_stage = False
    rng = random.Random(42)

    assert select_stage_id_for_attempt(
        current_stage_id=current_stage_id,
        cleared_stage_ids=cleared_stage_ids,
        attempt_new_stage=attempt_new_stage,
        rng=rng
    ) == current_stage_id

def test_select_stage_id_for_attempt_raises_value_error_when_progressed_user_has_no_cleared_stages():
    current_stage_id = 5
    cleared_stage_ids = []
    attempt_new_stage = False
    rng = random.Random(42)


    with pytest.raises(ValueError):
        select_stage_id_for_attempt(
            current_stage_id=current_stage_id,
            cleared_stage_ids=cleared_stage_ids,
            attempt_new_stage=attempt_new_stage,
            rng=rng
        )

def test_select_stage_id_for_attempt_selects_from_all_cleared_stages():
    current_stage_id = 7
    cleared_stage_ids = [1, 2, 3, 4, 5, 6]
    attempt_new_stage = False
    rng = MagicMock()
    rng.choice.return_value = 1

    result = select_stage_id_for_attempt(
        current_stage_id=7,
        cleared_stage_ids=[1, 2, 3, 4, 5, 6],
        attempt_new_stage=False,
        rng=rng,
    )

    assert result == 1
    rng.choice.assert_called_once_with(cleared_stage_ids)

def test_select_stage_id_for_attempt_raises_value_error_when_current_stage_id_is_not_positive():
    current_stage_id = 0
    cleared_stage_ids = []
    attempt_new_stage = True
    rng = random.Random(42)

    with pytest.raises(ValueError):
        select_stage_id_for_attempt(
            current_stage_id=current_stage_id,
            cleared_stage_ids=cleared_stage_ids,
            attempt_new_stage=attempt_new_stage,
            rng=rng
        )

def test_select_stage_id_for_attempt_raises_value_error_when_cleared_stage_id_is_not_positive():
    current_stage_id = 5
    cleared_stage_ids = [1, 2, -3, 4]
    attempt_new_stage = True
    rng = random.Random(42)

    with pytest.raises(ValueError):
        select_stage_id_for_attempt(
            current_stage_id=current_stage_id,
            cleared_stage_ids=cleared_stage_ids,
            attempt_new_stage=attempt_new_stage,
            rng=rng
        )

def test_select_stage_id_for_attempt_does_not_modify_cleared_stage_ids():
    current_stage_id = 7
    cleared_stage_ids = [1, 2, 3, 4, 5, 6]
    attempt_new_stage = True
    rng = random.Random(42)

    original_cleared_stage_ids = cleared_stage_ids.copy()

    select_stage_id_for_attempt(
        current_stage_id=current_stage_id,
        cleared_stage_ids=cleared_stage_ids,
        attempt_new_stage=False,
        rng=rng,
    )

    assert cleared_stage_ids == original_cleared_stage_ids

def test_calculate_base_win_probability_returns_minimum_probability_below_first_point():
    user_power = 600
    recommended_power = 1000

    result = calculate_base_win_probability(user_power, recommended_power)

    assert result == pytest.approx(0.15)


@pytest.mark.parametrize(
    ("user_power", "expected_probability"),
    [
        (700, 0.15),
        (850, 0.40),
        (1000, 0.70),
        (1200, 0.90),
    ],
)
def test_calculate_base_win_probability_returns_probability_at_each_boundary(
    user_power,
    expected_probability,
):
    result = calculate_base_win_probability(
        user_power=user_power,
        recommended_power=1000,
    )

    assert result == pytest.approx(expected_probability)


def test_calculate_base_win_probability_interpolates_between_points():
    user_power = 925
    recommended_power = 1000

    result = calculate_base_win_probability(user_power, recommended_power)

    assert result == pytest.approx(0.55)


def test_calculate_base_win_probability_returns_maximum_probability_above_last_point():
    user_power = 1500
    recommended_power = 1000

    result = calculate_base_win_probability(user_power, recommended_power)

    assert result == pytest.approx(0.90)

@pytest.mark.parametrize("user_power", [0, -1])
def test_calculate_base_win_probability_raises_value_error_when_user_power_is_not_positive(
    user_power: int,
):
    recommended_power = 1000

    with pytest.raises(ValueError):
        calculate_base_win_probability(
            user_power=user_power,
            recommended_power=recommended_power,
        )


@pytest.mark.parametrize("recommended_power", [0, -1])
def test_calculate_base_win_probability_raises_value_error_when_recommended_power_is_not_positive(
    recommended_power: int,
):
    user_power = 600

    with pytest.raises(ValueError):
        calculate_base_win_probability(
            user_power=user_power,
            recommended_power=recommended_power,
        )

def test_apply_adena_win_probability_bonus_returns_base_probability_when_has_adena_is_false():
    base_probability = 0.70
    has_adena = False
    expected_probability = 0.70

    result = apply_adena_win_probability_bonus(base_probability, has_adena)

    assert result == pytest.approx(expected_probability)


def test_apply_adena_win_probability_bonus_adds_bonus_when_has_adena_is_true():
    base_probability = 0.70
    has_adena = True
    expected_probability = 0.85

    result = apply_adena_win_probability_bonus(base_probability, has_adena)

    assert result == pytest.approx(expected_probability)


def test_apply_adena_win_probability_bonus_caps_probability_at_maximum():
    base_probability = 0.90
    has_adena = True
    expected_probability = 0.95

    result = apply_adena_win_probability_bonus(base_probability, has_adena)

    assert result == pytest.approx(expected_probability)



@pytest.mark.parametrize(
    ("base_probability", "has_adena", "expected_probability"),
    [
        (0.0, False, 0.0),
        (0.0, True, 0.15),
        (MAX_WIN_PROBABILITY, False, MAX_WIN_PROBABILITY),
        (MAX_WIN_PROBABILITY, True, MAX_WIN_PROBABILITY),
    ],
)
def test_apply_adena_win_probability_bonus_accepts_boundary_probabilities(
    base_probability: float,
    has_adena: bool,
    expected_probability: float
):
    result = apply_adena_win_probability_bonus(base_probability, has_adena)

    assert result == pytest.approx(expected_probability)



@pytest.mark.parametrize(
    "base_probability",
    [-0.01, MAX_WIN_PROBABILITY + 0.01],
)
def test_apply_adena_win_probability_bonus_raises_value_error_when_probability_is_out_of_range(
    base_probability: float
):
    has_adena = True

    with pytest.raises(ValueError):
        apply_adena_win_probability_bonus(base_probability, has_adena)

def test_determine_stage_battle_result_returns_win_when_random_value_is_below_probability():
    rng = MagicMock()
    rng.random.return_value = 0.69

    result = determine_stage_battle_result(
        win_probability= 0.70,
        rng=rng
    )

    assert result == 'win'
    rng.random.assert_called_once_with()


def test_determine_stage_battle_result_returns_loss_when_random_value_equals_probability():
    rng = MagicMock()
    rng.random.return_value = 0.70

    result = determine_stage_battle_result(
        win_probability=0.70,
        rng=rng
    )

    assert result == 'loss'
    rng.random.assert_called_once_with()


def test_determine_stage_battle_result_returns_loss_when_random_value_is_above_probability():
    rng = MagicMock()
    rng.random.return_value = 0.80

    result = determine_stage_battle_result(
        win_probability=0.70,
        rng=rng
    )

    assert result == 'loss'
    rng.random.assert_called_once_with()



@pytest.mark.parametrize(
    ("win_probability", "random_value", "expected_result"),
    [
        (0.0, 0.0, "loss"),
        (1.0, 0.999, "win"),
    ],
)
def test_determine_stage_battle_result_handles_boundary_probabilities(
    win_probability: float,
    random_value: float,
    expected_result: str
):

    rng = MagicMock()
    rng.random.return_value = random_value

    assert determine_stage_battle_result(
        win_probability=win_probability,
        rng=rng
    ) == expected_result
    rng.random.assert_called_once_with()




@pytest.mark.parametrize("win_probability", [-0.01, 1.01])
def test_determine_stage_battle_result_raises_value_error_when_probability_is_out_of_range(
    win_probability: float,
):
    rng = MagicMock()

    with pytest.raises(ValueError):
        determine_stage_battle_result(
            win_probability=win_probability,
            rng=rng,
        )

    rng.random.assert_not_called()


@pytest.mark.parametrize(
    ("battle_result", "is_interrupted", "expected_result"),
    [
        ("win", False, "win"),
        ("loss", False, "loss"),
        ("win", True, "interrupted"),
        ("loss", True, "interrupted"),
    ],
)
def test_apply_interrupted_stage_result_returns_expected_result(
    battle_result: str,
    is_interrupted: bool,
    expected_result: str,
):
    result = apply_interrupted_stage_result(
        battle_result=battle_result,
        is_interrupted=is_interrupted
    )

    assert result == expected_result


@pytest.mark.parametrize(
    "battle_result",
    ["lose", "interrupted", "", "draw"],
)
def test_apply_interrupted_stage_result_raises_value_error_when_battle_result_is_invalid(
    battle_result: str,
):

    is_interrupted = True

    with pytest.raises(ValueError):
        apply_interrupted_stage_result(
            battle_result=battle_result,
            is_interrupted=is_interrupted
        )




@pytest.mark.parametrize(
    (
        "user_power",
        "expected_min_seconds",
        "expected_max_seconds",
        "random_duration",
    ),
    [
        (600, 140, 180, 150),
        (700, 140, 180, 160),
        (800, 110, 160, 120),
        (850, 110, 160, 130),
        (900, 90, 140, 110),
        (1000, 90, 140, 120),
        (1100, 70, 110, 90),
        (1200, 70, 110, 100),
        (1300, 50, 90, 70),
        (3000, 50, 90, 60),
    ],
)
def test_determine_stage_attempt_duration_selects_correct_range(
    user_power: int,
    expected_min_seconds: int,
    expected_max_seconds: int,
    random_duration: int,
):
    rng = MagicMock()
    rng.randint.return_value = random_duration

    result = determine_stage_attempt_duration(
        user_power=user_power,
        recommended_power=1000,
        is_first_attempt=True,
        rng=rng,
    )

    assert result == random_duration
    rng.randint.assert_called_once_with(
        expected_min_seconds,
        expected_max_seconds,
    )


def test_determine_stage_attempt_duration_applies_retry_multiplier():
    rng = MagicMock()
    rng.randint.return_value = 120

    result = determine_stage_attempt_duration(
        user_power=900,
        recommended_power=1000,
        is_first_attempt=False,
        rng=rng,
    )

    assert result == 108
    rng.randint.assert_called_once_with(90, 140)


@pytest.mark.parametrize("user_power", [0, -1])
def test_determine_stage_attempt_duration_raises_value_error_when_user_power_is_not_positive(
    user_power: int,
):
    rng = MagicMock()

    with pytest.raises(ValueError):
        determine_stage_attempt_duration(
            user_power=user_power,
            recommended_power=1000,
            is_first_attempt=True,
            rng=rng,
        )

    rng.randint.assert_not_called()


@pytest.mark.parametrize("recommended_power", [0, -1])
def test_determine_stage_attempt_duration_raises_value_error_when_recommended_power_is_not_positive(
    recommended_power: int,
):
    rng = MagicMock()

    with pytest.raises(ValueError):
        determine_stage_attempt_duration(
            user_power=1000,
            recommended_power=recommended_power,
            is_first_attempt=True,
            rng=rng,
        )

    rng.randint.assert_not_called()


def test_determine_stage_attempt_duration_raises_value_error_when_no_range_matches(
    monkeypatch,
):
    rng = MagicMock()

    monkeypatch.setattr(
        stage_attempt_generator,
        "STAGE_ATTEMPT_DURATION_RANGES_BY_POWER_RATIO",
        (
            (0.70, (140, 180)),
            (1.20, (70, 110)),
        ),
    )

    with pytest.raises(
        ValueError,
        match="no stage attempt duration range matches",
    ):
        stage_attempt_generator.determine_stage_attempt_duration(
            user_power=1500,
            recommended_power=1000,
            is_first_attempt=True,
            rng=rng,
        )

    rng.randint.assert_not_called()



@pytest.mark.parametrize("duration_seconds", [0, -1])
def test_generate_stage_attempt_timing_raises_value_error_when_duration_is_not_positive(
    duration_seconds: int,
):
    rng = MagicMock()

    with pytest.raises(
        ValueError,
        match="duration_seconds must be greater than 0",
    ):
        generate_stage_attempt_timing(
            earliest_attempted_at=datetime(
                2026,
                9,
                25,
                19,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            session_ended_at=datetime(
                2026,
                9,
                25,
                19,
                2,
                tzinfo=GAME_TIMEZONE,
            ),
            duration_seconds=duration_seconds,
            rng=rng,
        )

    rng.randint.assert_not_called()


def test_generate_stage_attempt_timing_raises_value_error_when_session_ends_before_earliest_attempt():
    rng = MagicMock()

    with pytest.raises(
        ValueError,
        match=(
            "session_ended_at must not be earlier than "
            "earliest_attempted_at"
        ),
    ):
        generate_stage_attempt_timing(
            earliest_attempted_at=datetime(
                2026,
                9,
                25,
                19,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            session_ended_at=datetime(
                2026,
                9,
                25,
                18,
                2,
                tzinfo=GAME_TIMEZONE,
            ),
            duration_seconds=60,
            rng=rng,
        )

    rng.randint.assert_not_called()


def test_generate_stage_attempt_timing_returns_none_when_duration_does_not_fit():
    rng = MagicMock()

    result = generate_stage_attempt_timing(
        earliest_attempted_at=datetime(
            2026,
            9,
            25,
            19,
            0,
            tzinfo=GAME_TIMEZONE,
        ),
        session_ended_at=datetime(
            2026,
            9,
            25,
            19,
            1,
            tzinfo=GAME_TIMEZONE,
        ),
        duration_seconds=61,
        rng=rng,
    )

    assert result is None
    rng.randint.assert_not_called()


def test_generate_stage_attempt_timing_places_attempt_without_delay_when_duration_exactly_fits():
    rng = MagicMock()
    rng.randint.return_value = 0

    earliest_attempted_at = datetime(
        2026,
        9,
        25,
        19,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        19,
        1,
        tzinfo=GAME_TIMEZONE,
    )

    result = generate_stage_attempt_timing(
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        duration_seconds=60,
        rng=rng,
    )

    assert result == (
        earliest_attempted_at,
        session_ended_at,
    )
    rng.randint.assert_called_once_with(0, 0)


def test_generate_stage_attempt_timing_limits_delay_to_configured_maximum():
    rng = MagicMock()
    rng.randint.return_value = 20

    earliest_attempted_at = datetime(
        2026,
        9,
        25,
        19,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        19,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    result = generate_stage_attempt_timing(
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        duration_seconds=60,
        rng=rng,
    )

    assert result == (
        earliest_attempted_at + timedelta(seconds=20),
        earliest_attempted_at + timedelta(seconds=80),
    )
    rng.randint.assert_called_once_with(
        0,
        MAX_STAGE_ATTEMPT_START_DELAY_SECONDS,
    )


def test_generate_stage_attempt_timing_limits_delay_to_available_session_time():
    rng = MagicMock()
    rng.randint.return_value = 7

    earliest_attempted_at = datetime(
        2026,
        9,
        25,
        19,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        19,
        1,
        10,
        tzinfo=GAME_TIMEZONE,
    )

    result = generate_stage_attempt_timing(
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        duration_seconds=60,
        rng=rng,
    )

    assert result == (
        earliest_attempted_at + timedelta(seconds=7),
        earliest_attempted_at + timedelta(seconds=67),
    )
    rng.randint.assert_called_once_with(0, 10)


def test_build_stage_attempt_record_returns_first_attempt_record():
    is_first_attempt=True
    attempt_number=1
    stamina_spent=0
    result="win"

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    result = build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=True,
        attempt_number=1,
        stamina_spent=0,
    )

    assert result == {
        "session_id": 1,
        "stage_id": 2,
        "attempted_at": attempted_at,
        "ended_at": ended_at,
        "result": "win",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

def test_build_stage_attempt_record_returns_retry_record():
    is_first_attempt=False
    attempt_number=2
    stamina_spent=20
    result="loss"

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    result = build_stage_attempt_record(
        session_id=2,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=800,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )

    assert result == {
        "session_id": 2,
        "stage_id": 2,
        "attempted_at": attempted_at,
        "ended_at": ended_at,
        "result": "loss",
        "user_power_snapshot": 800,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": False,
        "attempt_number": 2,
        "stamina_spent": 20,
    }



@pytest.mark.parametrize(
    ("session_id", "stage_id"),
    [
        (0, 1),
        (-1, 1),
        (1, 0),
        (1, -1),
    ],
)
def test_build_stage_attempt_record_raises_value_error_when_id_is_not_positive(
    session_id: int,
    stage_id: int,
):
    is_first_attempt=True
    attempt_number=1
    stamina_spent=0
    result="win"

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(
        ValueError,
        match="session_id and stage_id must be greater than 0",
    ):
        build_stage_attempt_record(
        session_id=session_id,
        stage_id=stage_id,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=1000,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )

def test_build_stage_attempt_record_raises_value_error_when_ended_at_is_earlier():
    is_first_attempt=True
    attempt_number=1
    stamina_spent=0
    result="win"

    attempted_at = datetime(2026, 9, 27, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(
        ValueError,
        match="ended_at must not be earlier than attempted_at",
    ):
        build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=1000,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )



@pytest.mark.parametrize(
    "battle_result",
    ["lose", "draw", "", "WIN"],
)
def test_build_stage_attempt_record_raises_value_error_for_invalid_result(
    battle_result: str,
):
    is_first_attempt=True
    attempt_number=1
    stamina_spent=0
    result=battle_result

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(
        ValueError,
        match="result must be one of: win, loss, interrupted",
    ):
        build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=1000,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )



@pytest.mark.parametrize(
    ("user_power", "recommended_power"),
    [
        (0, 1000),
        (-1, 1000),
        (1000, 0),
        (1000, -1),
    ],
)
def test_build_stage_attempt_record_raises_value_error_when_power_is_not_positive(
    user_power: int,
    recommended_power: int,
):
    is_first_attempt=True
    attempt_number=1
    stamina_spent=0
    result="loss"

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(
        ValueError,
        match="user_power_snapshot and recommended_power_snapshot must be greater than 0",
    ):
        build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=user_power,
        recommended_power_snapshot=recommended_power,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )



@pytest.mark.parametrize("attempt_number", [0, -1])
def test_build_stage_attempt_record_raises_value_error_when_attempt_number_is_invalid(
    attempt_number: int,
):
    is_first_attempt=True
    stamina_spent=0
    result="loss"

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(
        ValueError,
        match="attempt_number must be greater than or equal to 1",
    ):
        build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )



@pytest.mark.parametrize(
    "attempt_number",
    [2, 3],
)
def test_build_stage_attempt_record_raises_value_error_for_invalid_first_attempt_metadata(
    attempt_number: int,
):
    is_first_attempt=True
    result="loss"
    attempt_number=attempt_number
    stamina_spent=0

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(ValueError,
        match="first attempt must have attempt_number 1"
    ):
        build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )



def test_build_stage_attempt_record_raises_value_error_for_invalid_retry_metadata(
):
    is_first_attempt=False
    result="loss"
    attempt_number=1
    stamina_spent=0

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(ValueError,
        match="retry attempt must have attempt_number 2 or greater"
    ):
        build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )


def test_build_stage_attempt_record_allows_zero_stamina_for_non_first_attempt():
    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    result = build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result="loss",
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=False,
        attempt_number=2,
        stamina_spent=0,
    )

    assert result["stamina_spent"] == 0

def test_build_stage_attempt_record_raises_value_error_when_stamina_spent_is_negative():
    is_first_attempt=True
    result="loss"
    attempt_number=1
    stamina_spent=-1

    attempted_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    with pytest.raises(ValueError,
        match="stamina_spent must be greater than or equal to 0"
    ):
        build_stage_attempt_record(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=result,
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )


def test_generate_stage_attempt_record_returns_completed_first_attempt_record(
    monkeypatch,
):
    earliest_attempted_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )
    attempted_at = earliest_attempted_at + timedelta(seconds=10)
    ended_at = attempted_at + timedelta(seconds=120)

    rng = random.Random(42)

    expected_record = {
        "session_id": 1,
        "stage_id": 2,
        "attempted_at": attempted_at,
        "ended_at": ended_at,
        "result": "win",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

    metadata_mock = MagicMock(return_value=(True, 1, 0))
    duration_mock = MagicMock(return_value=120)
    timing_mock = MagicMock(
        return_value=(attempted_at, ended_at)
    )
    probability_mock = MagicMock(return_value=0.70)
    bonus_mock = MagicMock(return_value=0.85)
    battle_mock = MagicMock(return_value="win")
    interrupted_mock = MagicMock(return_value="win")
    record_mock = MagicMock(return_value=expected_record)

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_metadata",
        metadata_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_duration",
        duration_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_timing",
        timing_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "calculate_base_win_probability",
        probability_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_adena_win_probability_bonus",
        bonus_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_battle_result",
        battle_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_interrupted_stage_result",
        interrupted_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "build_stage_attempt_record",
        record_mock,
    )

    result, crash_occurred = generate_stage_attempt_record(
        session_id=1,
        stage_id=2,
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        user_power=900,
        recommended_power=1000,
        previous_attempt_count=0,
        retry_stamina_cost=20,
        has_adena_bonus=True,
        is_interrupted=False,
        rng=rng,
        has_cleared_stage=False,
        current_stamina=0,
    )
    assert crash_occurred is False

    assert result == expected_record

    metadata_mock.assert_called_once_with(
        previous_attempt_count=0,
        retry_stamina_cost=20,
    )
    duration_mock.assert_called_once_with(
        user_power=900,
        recommended_power=1000,
        is_first_attempt=True,
        rng=rng,
    )
    timing_mock.assert_called_once_with(
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        duration_seconds=120,
        rng=rng,
    )
    probability_mock.assert_called_once_with(
        user_power=900,
        recommended_power=1000,
    )
    bonus_mock.assert_called_once_with(
        base_probability=0.70,
        has_adena=True,
    )
    battle_mock.assert_called_once_with(
        win_probability=0.85,
        rng=rng,
    )
    interrupted_mock.assert_called_once_with(
        battle_result="win",
        is_interrupted=False,
    )
    record_mock.assert_called_once_with(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result="win",
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=True,
        attempt_number=1,
        stamina_spent=0,
    )



def test_generate_stage_attempt_record_returns_none_when_attempt_does_not_fit_in_session(
    monkeypatch,
):
    earliest_attempted_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        1,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    metadata_mock = MagicMock(return_value=(True, 1, 0))
    duration_mock = MagicMock(return_value=120)
    timing_mock = MagicMock(return_value=None)

    probability_mock = MagicMock()
    bonus_mock = MagicMock()
    battle_mock = MagicMock()
    interrupted_mock = MagicMock()
    record_mock = MagicMock()

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_metadata",
        metadata_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_duration",
        duration_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_timing",
        timing_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "calculate_base_win_probability",
        probability_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_adena_win_probability_bonus",
        bonus_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_battle_result",
        battle_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_interrupted_stage_result",
        interrupted_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "build_stage_attempt_record",
        record_mock,
    )

    result, crash_occurred = generate_stage_attempt_record(
        session_id=1,
        stage_id=2,
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        user_power=900,
        recommended_power=1000,
        previous_attempt_count=0,
        retry_stamina_cost=20,
        has_adena_bonus=True,
        is_interrupted=False,
        rng=rng,
        has_cleared_stage=False,
        current_stamina=0,
    )
    assert crash_occurred is False

    assert result is None

    metadata_mock.assert_called_once_with(
        previous_attempt_count=0,
        retry_stamina_cost=20,
    )
    duration_mock.assert_called_once_with(
        user_power=900,
        recommended_power=1000,
        is_first_attempt=True,
        rng=rng,
    )
    timing_mock.assert_called_once_with(
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        duration_seconds=120,
        rng=rng,
    )

    probability_mock.assert_not_called()
    bonus_mock.assert_not_called()
    battle_mock.assert_not_called()
    interrupted_mock.assert_not_called()
    record_mock.assert_not_called()


def test_generate_stage_attempt_record_returns_interrupted_free_record_for_uncleared_stage(
    monkeypatch,
):
    earliest_attempted_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )
    attempted_at = earliest_attempted_at + timedelta(seconds=10)
    ended_at = attempted_at + timedelta(seconds=108)

    rng = random.Random(42)

    expected_record = {
        "session_id": 1,
        "stage_id": 2,
        "attempted_at": attempted_at,
        "ended_at": ended_at,
        "result": "interrupted",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": False,
        "attempt_number": 3,
        "stamina_spent": 0,
    }

    metadata_mock = MagicMock(return_value=(False, 3, None))
    duration_mock = MagicMock(return_value=108)
    timing_mock = MagicMock(
        return_value=(attempted_at, ended_at)
    )
    probability_mock = MagicMock(return_value=0.60)
    bonus_mock = MagicMock(return_value=0.60)
    battle_mock = MagicMock(return_value="loss")
    interrupted_mock = MagicMock(return_value="interrupted")
    record_mock = MagicMock(return_value=expected_record)

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_metadata",
        metadata_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_duration",
        duration_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_timing",
        timing_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "calculate_base_win_probability",
        probability_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_adena_win_probability_bonus",
        bonus_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_battle_result",
        battle_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_interrupted_stage_result",
        interrupted_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "build_stage_attempt_record",
        record_mock,
    )

    result, crash_occurred = generate_stage_attempt_record(
        session_id=1,
        stage_id=2,
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        user_power=900,
        recommended_power=1000,
        previous_attempt_count=2,
        retry_stamina_cost=20,
        has_adena_bonus=False,
        is_interrupted=True,
        rng=rng,
        has_cleared_stage=False,
        current_stamina=0,
    )
    assert crash_occurred is False

    assert result == expected_record

    metadata_mock.assert_called_once_with(
        previous_attempt_count=2,
        retry_stamina_cost=20,
    )
    duration_mock.assert_called_once_with(
        user_power=900,
        recommended_power=1000,
        is_first_attempt=False,
        rng=rng,
    )
    timing_mock.assert_called_once_with(
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        duration_seconds=108,
        rng=rng,
    )
    probability_mock.assert_called_once_with(
        user_power=900,
        recommended_power=1000,
    )
    bonus_mock.assert_called_once_with(
        base_probability=0.60,
        has_adena=False,
    )
    battle_mock.assert_called_once_with(
        win_probability=0.60,
        rng=rng,
    )
    interrupted_mock.assert_called_once_with(
        battle_result="loss",
        is_interrupted=True,
    )
    record_mock.assert_called_once_with(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result="interrupted",
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=False,
        attempt_number=3,
        stamina_spent=0,
    )


def test_generate_stage_attempt_record_returns_none_when_cleared_stage_has_insufficient_stamina(
    monkeypatch,
):
    rng = random.Random(42)

    duration_mock = MagicMock()
    timing_mock = MagicMock()
    probability_mock = MagicMock()
    bonus_mock = MagicMock()
    battle_mock = MagicMock()
    interrupted_mock = MagicMock()
    record_mock = MagicMock()

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_duration",
        duration_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_timing",
        timing_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "calculate_base_win_probability",
        probability_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_adena_win_probability_bonus",
        bonus_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_battle_result",
        battle_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_interrupted_stage_result",
        interrupted_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "build_stage_attempt_record",
        record_mock,
    )

    result, crash_occurred = generate_stage_attempt_record(
        session_id=1,
        stage_id=2,
        earliest_attempted_at=datetime(
            2026,
            9,
            25,
            18,
            0,
            tzinfo=GAME_TIMEZONE,
        ),
        session_ended_at=datetime(
            2026,
            9,
            25,
            18,
            30,
            tzinfo=GAME_TIMEZONE,
        ),
        user_power=900,
        recommended_power=1000,
        previous_attempt_count=3,
        has_cleared_stage=True,
        retry_stamina_cost=20,
        has_adena_bonus=False,
        current_stamina=3,
        is_interrupted=False,
        rng=rng,
    )
    assert crash_occurred is False

    assert result is None

    duration_mock.assert_not_called()
    timing_mock.assert_not_called()
    probability_mock.assert_not_called()
    bonus_mock.assert_not_called()
    battle_mock.assert_not_called()
    interrupted_mock.assert_not_called()
    record_mock.assert_not_called()


def test_generate_stage_attempt_record_consumes_stamina_for_cleared_stage(
    monkeypatch,
):
    attempted_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        10,
        tzinfo=GAME_TIMEZONE,
    )

    ended_at = attempted_at + timedelta(seconds=100)

    rng = random.Random(42)

    metadata_mock = MagicMock(
        return_value=(False, 4, 20)
    )
    duration_mock = MagicMock(return_value=100)
    timing_mock = MagicMock(
        return_value=(attempted_at, ended_at)
    )
    probability_mock = MagicMock(return_value=0.5)
    bonus_mock = MagicMock(return_value=0.5)
    battle_mock = MagicMock(return_value="loss")
    interrupted_mock = MagicMock(return_value="loss")

    expected_record = {
        "stamina_spent": 20,
    }

    record_mock = MagicMock(
        return_value=expected_record,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_metadata",
        metadata_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_duration",
        duration_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_timing",
        timing_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "calculate_base_win_probability",
        probability_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_adena_win_probability_bonus",
        bonus_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_battle_result",
        battle_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_interrupted_stage_result",
        interrupted_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "build_stage_attempt_record",
        record_mock,
    )

    result, crash_occurred = generate_stage_attempt_record(
        session_id=1,
        stage_id=2,
        earliest_attempted_at=attempted_at,
        session_ended_at=ended_at,
        user_power=900,
        recommended_power=1000,
        previous_attempt_count=3,
        has_cleared_stage=True,
        retry_stamina_cost=20,
        has_adena_bonus=False,
        current_stamina=20,
        is_interrupted=False,
        rng=rng,
    )
    assert crash_occurred is False

    assert result == expected_record

    record_mock.assert_called_once_with(
        session_id=1,
        stage_id=2,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result="loss",
        user_power_snapshot=900,
        recommended_power_snapshot=1000,
        is_first_attempt=False,
        attempt_number=4,
        stamina_spent=20,
    )


def test_generate_stage_attempts_for_session_raises_value_error_when_session_ends_before_start():
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    session_ended_at = datetime(
        2026,
        9,
        25,
        17,
        59,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match=(
            "session_ended_at must not be earlier than "
            "session_started_at"
        ),
    ):
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            player_state=PlayerSimulationState(
                current_stage_id=1,
                cleared_stage_ids=[],
                attempt_counts_by_stage_id={},
                current_stamina=0,
                user_power=1000,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                1: _stage_config(
                    stage_id=1,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                )
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=rng,
        )

def test_generate_stage_attempts_for_session_raises_value_error_when_current_stage_is_missing():
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match=(
            "current_stage_id must exist in stage_configs_by_id"
        ),
    ):
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            player_state=PlayerSimulationState(
                current_stage_id=2,
                cleared_stage_ids=[],
                attempt_counts_by_stage_id={},
                current_stamina=0,
                user_power=1000,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                1: _stage_config(
                    stage_id=1,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                )
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=rng,
        )


def test_generate_stage_attempts_for_session_returns_one_loss_record(
    monkeypatch,
):
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )

    attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    attempt_record = {
        "session_id": 1,
        "stage_id": 1,
        "attempted_at": session_started_at,
        "ended_at": attempt_ended_at,
        "result": "loss",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

    attempt_count_mock = MagicMock(return_value=1)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=1)
    generate_record_mock = MagicMock(return_value=(attempt_record, False))

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=1,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=900,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            1: _stage_config(
                stage_id=1,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.current_stage_id == 1
    assert updated_player_state.cleared_stage_ids == []
    assert updated_player_state.attempt_counts_by_stage_id == {1: 1}
    assert updated_player_state.current_stamina == 0

    attempt_count_mock.assert_called_once_with(
        player_type="normal",
        rng=rng,
    )

    should_attempt_new_mock.assert_called_once_with(
        player_type="normal",
        rng=rng,
    )

    select_stage_mock.assert_called_once_with(
        current_stage_id=1,
        cleared_stage_ids=[],
        attempt_new_stage=True,
        rng=rng,
    )

    generate_record_mock.assert_called_once_with(
        session_id=1,
        stage_id=1,
        earliest_attempted_at=session_started_at,
        session_ended_at=session_ended_at,
        user_power=900,
        recommended_power=1000,
        previous_attempt_count=0,
        has_cleared_stage=False,
        retry_stamina_cost=20,
        has_adena_bonus=False,
        current_stamina=0,
        is_interrupted=False,
        rng=rng,
        platform=None, game_version_id=None, incident_rule=None,
    )


def test_generate_stage_attempts_for_session_stops_when_attempt_record_is_none(
    monkeypatch,
):
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    attempt_count_mock = MagicMock(return_value=3)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=1)
    generate_record_mock = MagicMock(return_value=(None, False))

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=1,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=900,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            1: _stage_config(
                stage_id=1,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == []
    assert result.party_power_snapshots == []
    assert updated_player_state.current_stage_id == 1
    assert updated_player_state.cleared_stage_ids == []
    assert updated_player_state.attempt_counts_by_stage_id == {}
    assert updated_player_state.current_stamina == 0

    should_attempt_new_mock.assert_called_once()
    select_stage_mock.assert_called_once()

    attempt_count_mock.assert_called_once_with(
        player_type="normal",
        rng=rng,
    )

    generate_record_mock.assert_called_once_with(
        session_id=1,
        stage_id=1,
        earliest_attempted_at=session_started_at,
        session_ended_at=session_ended_at,
        user_power=900,
        recommended_power=1000,
        previous_attempt_count=0,
        has_cleared_stage=False,
        retry_stamina_cost=20,
        has_adena_bonus=False,
        current_stamina=0,
        is_interrupted=False,
        rng=rng,
        platform=None, game_version_id=None, incident_rule=None,
    )

def test_generate_stage_attempts_for_session_uses_previous_end_time_for_next_attempt(
    monkeypatch,
):
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )

    first_attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    second_attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        4,
        tzinfo=GAME_TIMEZONE,
    )

    first_record = {
        "session_id": 1,
        "stage_id": 1,
        "attempted_at": session_started_at,
        "ended_at": first_attempt_ended_at,
        "result": "loss",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

    second_record = {
        "session_id": 1,
        "stage_id": 1,
        "attempted_at": first_attempt_ended_at,
        "ended_at": second_attempt_ended_at,
        "result": "loss",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": False,
        "attempt_number": 2,
        "stamina_spent": 0,
    }

    rng = random.Random(42)

    attempt_count_mock = MagicMock(return_value=2)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=1)
    generate_record_mock = MagicMock(
        side_effect = [(record, False) for record in [
            first_record,
            second_record
        ]]
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=1,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=900,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            1: _stage_config(
                stage_id=1,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [first_record, second_record]
    assert updated_player_state.current_stage_id == 1
    assert updated_player_state.cleared_stage_ids == []
    assert updated_player_state.attempt_counts_by_stage_id == {1: 2}
    assert updated_player_state.current_stamina == 0

    assert generate_record_mock.call_count == 2

    first_call_kwargs = generate_record_mock.call_args_list[0].kwargs
    second_call_kwargs = generate_record_mock.call_args_list[1].kwargs

    assert (
        first_call_kwargs["earliest_attempted_at"]
        == session_started_at
    )
    assert (
        second_call_kwargs["earliest_attempted_at"]
        == first_attempt_ended_at
    )

    assert first_call_kwargs["previous_attempt_count"] == 0
    assert second_call_kwargs["previous_attempt_count"] == 1
    assert first_call_kwargs["current_stamina"] == 0
    assert second_call_kwargs["current_stamina"] == 0

    assert first_call_kwargs["session_ended_at"] == session_ended_at
    assert second_call_kwargs["session_ended_at"] == session_ended_at


def test_generate_stage_attempts_for_session_advances_current_stage_after_win(
    monkeypatch,
):
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )

    attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    attempt_record = {
        "session_id": 1,
        "stage_id": 10,
        "attempted_at": session_started_at,
        "ended_at": attempt_ended_at,
        "result": "win",
        "user_power_snapshot": 1100,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

    attempt_count_mock = MagicMock(return_value=1)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=10)
    generate_record_mock = MagicMock(return_value=(attempt_record, False))

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=10,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=1100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            10: _stage_config(
                stage_id=10,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            ),
            30: _stage_config(
                stage_id=30,
                base_recommended_power=1200,
                retry_stamina_cost=20,
                stage_order=2,
            ),
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.current_stage_id == 30
    assert updated_player_state.cleared_stage_ids == [10]
    assert updated_player_state.attempt_counts_by_stage_id == {10: 1}
    assert updated_player_state.current_stamina == 0


def test_generate_stage_attempts_for_session_keeps_current_stage_after_replay_win(
    monkeypatch,
):
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )

    attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    attempt_record = {
        "session_id": 1,
        "stage_id": 10,
        "attempted_at": session_started_at,
        "ended_at": attempt_ended_at,
        "result": "win",
        "user_power_snapshot": 1300,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": False,
        "attempt_number": 3,
        "stamina_spent": 20,
    }

    attempt_count_mock = MagicMock(return_value=1)
    should_attempt_new_mock = MagicMock(return_value=False)
    select_stage_mock = MagicMock(return_value=10)
    generate_record_mock = MagicMock(return_value=(attempt_record, False))

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=30,
            cleared_stage_ids=[10],
            attempt_counts_by_stage_id={10:2},
            current_stamina=20,
            user_power=1300,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            10: _stage_config(
                stage_id=10,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            ),
            30: _stage_config(
                stage_id=30,
                base_recommended_power=1200,
                retry_stamina_cost=20,
                stage_order=2,
            ),
            50: _stage_config(
                stage_id=50,
                base_recommended_power=1400,
                retry_stamina_cost=20,
                stage_order=3,
            ),
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.current_stage_id == 30
    assert updated_player_state.cleared_stage_ids == [10]
    assert updated_player_state.attempt_counts_by_stage_id == {10: 3}
    assert updated_player_state.current_stamina == 0

    select_stage_mock.assert_called_once_with(
        current_stage_id=30,
        cleared_stage_ids=[10],
        attempt_new_stage=False,
        rng=rng,
    )

    generate_record_mock.assert_called_once_with(
        session_id=1,
        stage_id=10,
        earliest_attempted_at=session_started_at,
        session_ended_at=session_ended_at,
        user_power=1300,
        recommended_power=1000,
        previous_attempt_count=2,
        has_cleared_stage=True,
        retry_stamina_cost=20,
        has_adena_bonus=False,
        current_stamina=20,
        is_interrupted=False,
        rng=rng,
        platform=None, game_version_id=None, incident_rule=None,
    )


def test_generate_stage_attempts_for_session_stops_after_interrupted_result(
    monkeypatch,
):

    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )

    first_attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    second_attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        4,
        tzinfo=GAME_TIMEZONE,
    )

    first_record = {
        "session_id": 1,
        "stage_id": 1,
        "attempted_at": session_started_at,
        "ended_at": first_attempt_ended_at,
        "result": "loss",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

    interrupted_record = {
        "session_id": 1,
        "stage_id": 1,
        "attempted_at": first_attempt_ended_at,
        "ended_at": second_attempt_ended_at,
        "result": "interrupted",
        "user_power_snapshot": 900,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": False,
        "attempt_number": 2,
        "stamina_spent": 0,
    }

    rng = random.Random(42)

    attempt_count_mock = MagicMock(return_value=3)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=1)
    generate_record_mock = MagicMock(
        side_effect = [(record, False) for record in [
            first_record,
            interrupted_record
        ]]
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=1,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=20,
            user_power=900,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            1: _stage_config(
                stage_id=1,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=2,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [first_record, interrupted_record]
    assert updated_player_state.current_stage_id == 1
    assert updated_player_state.cleared_stage_ids == []
    assert updated_player_state.attempt_counts_by_stage_id == {1: 2}
    assert updated_player_state.current_stamina == 20
    assert updated_player_state.account_exp_total == 0
    assert updated_player_state.account_level == 1
    assert result.stage_reward_records == []

    assert generate_record_mock.call_count == 2

    first_call_kwargs = generate_record_mock.call_args_list[0].kwargs
    second_call_kwargs = generate_record_mock.call_args_list[1].kwargs

    assert first_call_kwargs["is_interrupted"] is False
    assert second_call_kwargs["is_interrupted"] is True
    assert first_call_kwargs["current_stamina"] == 20
    assert second_call_kwargs["current_stamina"] == 20
    assert (
        second_call_kwargs["earliest_attempted_at"]
        == first_attempt_ended_at
    )


def test_generate_stage_attempts_for_session_does_not_modify_input_state(
    monkeypatch,
):
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )
    attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    cleared_stage_ids = []
    previous_attempt_counts = {}
    player_state = PlayerSimulationState(
        current_stage_id=10,
        cleared_stage_ids=cleared_stage_ids,
        attempt_counts_by_stage_id=previous_attempt_counts,
        current_stamina=0,
        user_power=1100,
        current_gold=0,
        current_growth_material=0,
        account_exp_total=0,
        account_level=1,
    )
    original_player_state = copy_player_simulation_state(player_state)

    win_record = {
        "session_id": 1,
        "stage_id": 10,
        "attempted_at": session_started_at,
        "ended_at": attempt_ended_at,
        "result": "win",
        "user_power_snapshot": 1100,
        "recommended_power_snapshot": 1000,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

    attempt_count_mock = MagicMock(return_value=1)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=10)
    generate_record_mock = MagicMock(return_value=(win_record, False))

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=player_state,
        stage_configs_by_id={
            10: _stage_config(
                stage_id=10,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            ),
            30: _stage_config(
                stage_id=30,
                base_recommended_power=1200,
                retry_stamina_cost=20,
                stage_order=2,
            ),
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [win_record]
    assert updated_player_state.current_stage_id == 30
    assert updated_player_state.cleared_stage_ids == [10]
    assert updated_player_state.attempt_counts_by_stage_id == {10: 1}
    assert updated_player_state.current_stamina == 0

    assert cleared_stage_ids == []
    assert previous_attempt_counts == {}
    assert player_state == original_player_state
    assert updated_player_state is not player_state

    assert (
        updated_player_state.cleared_stage_ids
        is not player_state.cleared_stage_ids
    )
    assert (
        updated_player_state.attempt_counts_by_stage_id
        is not player_state.attempt_counts_by_stage_id
    )


def test_generate_stage_attempts_for_session_returns_starting_user_power(
    monkeypatch,
):
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=0),
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=10,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=900,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            10: _stage_config(
                stage_id=10,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == []
    assert updated_player_state.current_stage_id == 10
    assert updated_player_state.cleared_stage_ids == []
    assert updated_player_state.attempt_counts_by_stage_id == {}
    assert updated_player_state.current_stamina == 0
    assert updated_player_state.user_power == 900


def test_generate_stage_attempts_for_session_uses_updated_user_power_for_battle(
    monkeypatch,
):
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=10),
    )
    generate_record_mock = MagicMock(return_value=(None, False))
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=10,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=900,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            10: _stage_config(
                stage_id=10,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert updated_player_state.user_power == 900
    assert generate_record_mock.call_args.kwargs["user_power"] == (
        updated_player_state.user_power
    )


def test_generate_stage_attempts_for_session_does_not_modify_original_user_power(
    monkeypatch,
):
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)
    user_power = 900

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=0),
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=10,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=user_power,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            10: _stage_config(
                stage_id=10,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert user_power == 900
    assert updated_player_state.user_power == user_power


def test_generate_stage_attempts_for_session_raises_value_error_when_selected_stage_is_missing(
    monkeypatch,
):

    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    cleared_stage_ids = [5]
    previous_attempt_counts = {}

    attempt_count_mock = MagicMock(return_value=1)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=99)
    generate_record_mock = MagicMock()

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    with pytest.raises(ValueError):
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=cleared_stage_ids,
                attempt_counts_by_stage_id=previous_attempt_counts,
                current_stamina=0,
                user_power=1100,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                ),
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=rng
        )
    generate_record_mock.assert_not_called()

def test_generate_stage_attempts_for_session_keeps_current_stage_when_last_stage_is_cleared(
    monkeypatch,
):

    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    session_ended_at = datetime(
        2026,
        9,
        25,
        18,
        30,
        tzinfo=GAME_TIMEZONE,
    )
    attempt_ended_at = datetime(
        2026,
        9,
        25,
        18,
        2,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    cleared_stage_ids = [10]
    previous_attempt_counts = {}

    win_record = {
        "session_id": 1,
        "stage_id": 30,
        "attempted_at": session_started_at,
        "ended_at": attempt_ended_at,
        "result": "win",
        "user_power_snapshot": 1100,
        "recommended_power_snapshot": 1200,
        "is_first_attempt": True,
        "attempt_number": 1,
        "stamina_spent": 0,
    }

    attempt_count_mock = MagicMock(return_value=1)
    should_attempt_new_mock = MagicMock(return_value=True)
    select_stage_mock = MagicMock(return_value=30)
    generate_record_mock = MagicMock(return_value=(win_record, False))

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        attempt_count_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        should_attempt_new_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=30,
            cleared_stage_ids=cleared_stage_ids,
            attempt_counts_by_stage_id=previous_attempt_counts,
            current_stamina=0,
            user_power=1100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            10: _stage_config(
                stage_id=10,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
            ),
            30: _stage_config(
                stage_id=30,
                base_recommended_power=1200,
                retry_stamina_cost=20,
                stage_order=2,
            ),
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [win_record]
    assert updated_player_state.current_stage_id == 30
    assert updated_player_state.cleared_stage_ids == [10, 30]
    assert updated_player_state.attempt_counts_by_stage_id == {30: 1}
    assert updated_player_state.current_stamina == 0


def test_generate_stage_attempts_for_session_returns_stamina_reduced_after_battle(
    monkeypatch,
):
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)
    rng = random.Random(42)

    attempt_record = {
        "stage_id": 10,
        "ended_at": session_started_at + timedelta(minutes=2),
        "result": "win",
        "stamina_spent": 20,
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=10),
    )

    generate_record_mock = MagicMock(return_value=(attempt_record, False))
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    result = (
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=[10],
                attempt_counts_by_stage_id={10: 1},
                current_stamina=32,
                user_power=1100,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                )
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=rng,
        )
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.attempt_counts_by_stage_id == {10: 2}
    assert updated_player_state.current_stamina == 12
    assert generate_record_mock.call_args.kwargs["current_stamina"] == 32


def test_generate_stage_attempts_for_session_allows_uncleared_stage_with_insufficient_stamina(
    monkeypatch,
):
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)
    rng = random.Random(42)

    attempt_record = {
        "stage_id": 10,
        "ended_at": session_started_at + timedelta(minutes=2),
        "result": "win",
        "stamina_spent": 0,
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=10),
    )

    generate_record_mock = MagicMock(return_value=(attempt_record, False))
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    result = (
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=[],
                attempt_counts_by_stage_id={},
                current_stamina=3,
                user_power=1100,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                )
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=rng,
        )
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.cleared_stage_ids == [10]
    assert updated_player_state.attempt_counts_by_stage_id == {10: 1}
    assert updated_player_state.current_stamina == 3
    assert generate_record_mock.call_args.kwargs["current_stamina"] == 3


def test_generate_stage_attempts_for_session_stops_when_cleared_stage_has_insufficient_stamina(
    monkeypatch,
):
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)
    rng = random.Random(42)

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=3),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=10),
    )

    generate_record_mock = MagicMock(return_value=(None, False))
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    result = (
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=[10],
                attempt_counts_by_stage_id={10: 1},
                current_stamina=3,
                user_power=1100,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                )
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=rng,
        )
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == []
    assert updated_player_state.cleared_stage_ids == [10]
    assert updated_player_state.attempt_counts_by_stage_id == {10: 1}
    assert updated_player_state.current_stamina == 3
    generate_record_mock.assert_called_once()
    assert generate_record_mock.call_args.kwargs["current_stamina"] == 3


def test_generate_stage_attempts_for_session_interrupted_result_does_not_consume_stamina(
    monkeypatch,
):
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 18, 30, tzinfo=GAME_TIMEZONE)
    rng = random.Random(42)

    interrupted_record = {
        "stage_id": 10,
        "ended_at": session_started_at + timedelta(minutes=2),
        "result": "interrupted",
        "stamina_spent": 0,
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=3),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=10),
    )

    generate_record_mock = MagicMock(return_value=(interrupted_record, False))
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_record_mock,
    )

    result = (
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=[10],
                attempt_counts_by_stage_id={10: 1},
                current_stamina=20,
                user_power=1100,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                )
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=1,
            rng=rng,
        )
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [interrupted_record]
    assert updated_player_state.attempt_counts_by_stage_id == {10: 2}
    assert updated_player_state.current_stamina == 20
    assert updated_player_state.account_exp_total == 0
    assert updated_player_state.account_level == 1
    generate_record_mock.assert_called_once()
    assert generate_record_mock.call_args.kwargs["is_interrupted"] is True


def test_calculate_post_loss_action_probabilities_returns_base_probabilities_for_first_loss():
    player_type = "normal"
    consecutive_loss_count = 1
    probability_adjustments = None

    result = calculate_post_loss_action_probabilities(
        player_type=player_type,
        consecutive_loss_count=consecutive_loss_count,
    )

    assert result == pytest.approx({
        "immediate_retry": 0.35,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.20,
        "session_end": 0.10,
    })

    assert sum(result.values()) == pytest.approx(1.0)

def test_calculate_post_loss_action_probabilities_applies_second_loss_adjustment():

    result = calculate_post_loss_action_probabilities(
        player_type="normal",
        consecutive_loss_count=2,
    )

    assert result == pytest.approx({
        "immediate_retry": 0.30,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.15,
        "session_end": 0.20,
    })

    assert sum(result.values()) == pytest.approx(1.0)


def test_calculate_post_loss_action_probabilities_applies_third_loss_adjustment():

    result = calculate_post_loss_action_probabilities(
        player_type="normal",
        consecutive_loss_count=3,
    )

    assert result == pytest.approx({
        "immediate_retry": 0.30 / 1.15,
        "growth_retry": 0.35 / 1.15,
        "previous_stage_repeat": 0.15 / 1.15,
        "session_end": 0.35 / 1.15,
    })

    assert sum(result.values()) == pytest.approx(1.0)


def test_calculate_post_loss_action_probabilities_applies_probability_adjustments():

    probability_adjustments = {
        "session_end": 0.10,
        "growth_retry": 0.05,
        "immediate_retry": -0.05,
    }

    result = calculate_post_loss_action_probabilities(
        player_type="normal",
        consecutive_loss_count=1,
        probability_adjustments=probability_adjustments
    )

    assert result == pytest.approx({
        "immediate_retry": 0.30 / 1.10,
        "growth_retry": 0.40 / 1.10,
        "previous_stage_repeat": 0.20 / 1.10,
        "session_end": 0.20 / 1.10,
    })

    assert sum(result.values()) == pytest.approx(1.0)


def test_calculate_post_loss_action_probabilities_raises_value_error_for_unsupported_player_type():

    with pytest.raises(
        ValueError,
        match="unsupported player_type",
    ):
        calculate_post_loss_action_probabilities(
            player_type="unknown",
            consecutive_loss_count=1,
        )

def test_calculate_post_loss_action_probabilities_raises_value_error_when_consecutive_loss_count_is_less_than_one():
    with pytest.raises(
        ValueError,
        match="consecutive_loss_count must be at least 1",
    ):
        calculate_post_loss_action_probabilities(
            player_type="normal",
            consecutive_loss_count=0,
        )

def test_calculate_post_loss_action_probabilities_raises_value_error_for_unsupported_adjustment_action():
    probability_adjustments = {
        "unknown_action": 0.10,
    }

    with pytest.raises(
        ValueError,
        match="unsupported post-loss action",
    ):
        calculate_post_loss_action_probabilities(
            player_type="normal",
            consecutive_loss_count=1,
            probability_adjustments=probability_adjustments
        )

def test_calculate_post_loss_action_probabilities_raises_value_error_when_probability_becomes_negative():
    probability_adjustments = {
        "immediate_retry": -0.40,
    }

    with pytest.raises(
        ValueError,
        match="post-loss action probability cannot be negative",
    ):
        calculate_post_loss_action_probabilities(
            player_type="normal",
            consecutive_loss_count=1,
            probability_adjustments=probability_adjustments,
        )

def test_calculate_post_loss_action_probabilities_raises_value_error_when_total_probability_is_zero():
    probability_adjustments = {
        "immediate_retry": -0.35,
        "growth_retry": -0.35,
        "previous_stage_repeat": -0.20,
        "session_end": -0.10,
    }

    with pytest.raises(
        ValueError,
        match="total post-loss action probability must be greater than 0",
    ):
        calculate_post_loss_action_probabilities(
            player_type="normal",
            consecutive_loss_count=1,
            probability_adjustments=probability_adjustments,
        )

def test_calculate_post_loss_action_probabilities_does_not_modify_base_probabilities():
    original_probabilities = (
        POST_LOSS_ACTION_PROBABILITIES["normal"].copy()
    )

    calculate_post_loss_action_probabilities(
        player_type="normal",
        consecutive_loss_count=3,
        probability_adjustments={
            "session_end": 0.10,
            "growth_retry": 0.05,
        },
    )

    assert (
        POST_LOSS_ACTION_PROBABILITIES["normal"]
        == original_probabilities
    )



@pytest.mark.parametrize(
    "random_value, expected_action",
    [
        (0.10, "immediate_retry"),
        (0.40, "growth_retry"),
        (0.70, "previous_stage_repeat"),
        (0.90, "session_end"),
    ],
)
def test_determine_post_loss_action_returns_action_for_probability_range(
    random_value,
    expected_action,
):
    action_probabilities = {
        "immediate_retry": 0.30,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.15,
        "session_end": 0.20,
    }

    rng = MagicMock()
    rng.random.return_value = random_value

    result = determine_post_loss_action(
        action_probabilities=action_probabilities,
        rng=rng
    )

    assert result == expected_action




@pytest.mark.parametrize(
    "random_value, expected_action",
    [
        (0.30, "growth_retry"),
        (0.65, "previous_stage_repeat"),
        (0.80, "session_end"),
    ],
)
def test_determine_post_loss_action_uses_next_action_at_probability_boundary(
    random_value,
    expected_action,
):
    action_probabilities = {
        "immediate_retry": 0.30,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.15,
        "session_end": 0.20,
    }

    rng = MagicMock()
    rng.random.return_value = random_value

    result = determine_post_loss_action(
        action_probabilities=action_probabilities,
        rng=rng
    )

    assert result == expected_action

def test_determine_post_loss_action_raises_value_error_for_invalid_action_keys():
    action_probabilities = {
        "immediate_retry": 0.30,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.35,
    }

    rng = MagicMock()

    with pytest.raises(
        ValueError,
        match="invalid post-loss action probabilities",
    ):
        determine_post_loss_action(
            action_probabilities=action_probabilities,
            rng=rng
        )


def test_determine_post_loss_action_raises_value_error_for_negative_probability():
    action_probabilities = {
        "immediate_retry": -0.10,
        "growth_retry": 0.50,
        "previous_stage_repeat": 0.30,
        "session_end": 0.30,
    }

    rng = MagicMock()

    with pytest.raises(
        ValueError,
        match="post-loss action probability cannot be negative",
    ):
        determine_post_loss_action(
            action_probabilities=action_probabilities,
            rng=rng
        )

def test_determine_post_loss_action_raises_value_error_when_total_probability_is_not_one():
    action_probabilities = {
        "immediate_retry": 0.30,
        "growth_retry": 0.30,
        "previous_stage_repeat": 0.15,
        "session_end": 0.15,
    }

    rng = MagicMock()

    with pytest.raises(
        ValueError,
        match="total post-loss action probability must equal 1.0",
    ):
        determine_post_loss_action(
            action_probabilities=action_probabilities,
            rng=rng
        )

def test_determine_post_loss_action_uses_fixed_action_order():
    action_probabilities = {
        "session_end": 0.20,
        "previous_stage_repeat": 0.15,
        "growth_retry": 0.35,
        "immediate_retry": 0.30,
    }

    rng = MagicMock()
    rng.random.return_value = 0.40

    result = determine_post_loss_action(
        action_probabilities=action_probabilities,
        rng=rng,
    )

    assert result == "growth_retry"


def test_apply_post_loss_action_availability_renormalizes_after_disabling_action():
    action_probabilities = {
        "immediate_retry": 0.35,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.20,
        "session_end": 0.10,
    }

    unavailable_actions = {
        "previous_stage_repeat",
    }

    result = apply_post_loss_action_availability(
        action_probabilities=action_probabilities,
        unavailable_actions=unavailable_actions,
    )

    assert result["immediate_retry"] == pytest.approx(0.35 / 0.80)
    assert result["growth_retry"] == pytest.approx(0.35 / 0.80)
    assert result["previous_stage_repeat"] == 0.0
    assert result["session_end"] == pytest.approx(0.10 / 0.80)
    assert sum(result.values()) == pytest.approx(1.0)


def test_apply_post_loss_action_availability_does_not_modify_input_probabilities():
    action_probabilities = {
        "immediate_retry": 0.35,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.20,
        "session_end": 0.10,
    }

    original_probabilities = action_probabilities.copy()

    apply_post_loss_action_availability(
        action_probabilities=action_probabilities,
        unavailable_actions={"previous_stage_repeat"},
    )

    assert action_probabilities == original_probabilities


def test_apply_post_loss_action_availability_raises_value_error_for_invalid_action_keys():
    action_probabilities = {
        "immediate_retry": 0.35,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.30,
    }

    with pytest.raises(
        ValueError,
        match="invalid post-loss action probabilities",
    ):
        apply_post_loss_action_availability(
            action_probabilities=action_probabilities,
            unavailable_actions={"previous_stage_repeat"},
        )


def test_apply_post_loss_action_availability_raises_value_error_for_unsupported_unavailable_action():
    action_probabilities = {
        "immediate_retry": 0.35,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.20,
        "session_end": 0.10,
    }

    with pytest.raises(
        ValueError,
        match="unsupported unavailable post-loss action",
    ):
        apply_post_loss_action_availability(
            action_probabilities=action_probabilities,
            unavailable_actions={"unknown_action"},
        )

def test_apply_post_loss_action_availability_raises_value_error_for_negative_probability():
    action_probabilities = {
        "immediate_retry": -0.10,
        "growth_retry": 0.50,
        "previous_stage_repeat": 0.30,
        "session_end": 0.30,
    }

    with pytest.raises(
        ValueError,
        match="post-loss action probability cannot be negative",
    ):
        apply_post_loss_action_availability(
            action_probabilities=action_probabilities,
            unavailable_actions=set()
        )

def test_apply_post_loss_action_availability_raises_value_error_when_total_probability_is_not_one():
    action_probabilities = {
        "immediate_retry": 0.30,
        "growth_retry": 0.30,
        "previous_stage_repeat": 0.20,
        "session_end": 0.10,
    }

    with pytest.raises(
        ValueError,
        match="total post-loss action probability must equal 1.0",
    ):
        apply_post_loss_action_availability(
            action_probabilities=action_probabilities,
            unavailable_actions=set()
        )

def test_apply_post_loss_action_availability_raises_value_error_when_no_actions_are_available():
    action_probabilities = {
        "immediate_retry": 0.35,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.20,
        "session_end": 0.10,
    }

    with pytest.raises(
        ValueError,
        match="at least one post-loss action must be available",
    ):
        apply_post_loss_action_availability(
            action_probabilities=action_probabilities,
            unavailable_actions=set(POST_LOSS_ACTIONS)
        )


def test_select_previous_stage_for_repeat_selects_from_three_most_recent_cleared_stages():
    stage_configs_by_id = {
        10: _stage_config(
            stage_id=10,
            stage_order=1,
        ),
        50: _stage_config(
            stage_id=50,
            stage_order=2,
        ),
        30: _stage_config(
            stage_id=30,
            stage_order=3,
        ),
        80: _stage_config(
            stage_id=80,
            stage_order=4,
        ),
        20: _stage_config(
            stage_id=20,
            stage_order=5,
        ),
    }

    failed_stage_id = 20
    cleared_stage_ids = [10, 50, 30, 80]

    rng = MagicMock()
    rng.choice.return_value = 30

    result = select_previous_stage_for_repeat(
        failed_stage_id=failed_stage_id,
        cleared_stage_ids=cleared_stage_ids,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    assert result == 30
    rng.choice.assert_called_once_with([80, 30, 50])


def test_select_previous_stage_for_repeat_returns_none_when_no_previous_stage_exists():
    stage_configs_by_id = {
        10: _stage_config(
            stage_id=10,
            stage_order=1,
        ),
        50: _stage_config(
            stage_id=50,
            stage_order=2,
        ),
    }

    failed_stage_id = 10
    cleared_stage_ids = []

    rng = MagicMock()

    result = select_previous_stage_for_repeat(
        failed_stage_id=failed_stage_id,
        cleared_stage_ids=cleared_stage_ids,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    assert result is None
    rng.choice.assert_not_called()

def test_select_previous_stage_for_repeat_raises_value_error_when_failed_stage_is_missing():
    stage_configs_by_id = {
        10: _stage_config(
            stage_id=10,
            stage_order=1,
        ),
        50: _stage_config(
            stage_id=50,
            stage_order=2,
        ),
    }

    failed_stage_id = 20
    cleared_stage_ids = [10, 50]

    rng = MagicMock()

    with pytest.raises(
        ValueError,
        match="failed_stage_id not found in stage configs"
    ):
        select_previous_stage_for_repeat(
            failed_stage_id=failed_stage_id,
            cleared_stage_ids=cleared_stage_ids,
            stage_configs_by_id=stage_configs_by_id,
            rng=rng,
        )
    rng.choice.assert_not_called()


def test_select_previous_stage_for_repeat_raises_value_error_when_cleared_stage_is_missing():
    stage_configs_by_id = {
        10: _stage_config(
            stage_id=10,
            stage_order=1,
        ),
        50: _stage_config(
            stage_id=50,
            stage_order=2,
        ),
    }

    failed_stage_id = 50
    cleared_stage_ids = [10, 99]

    rng = MagicMock()

    with pytest.raises(
        ValueError,
        match="cleared_stage_id not found in stage configs",
    ):
        select_previous_stage_for_repeat(
            failed_stage_id=failed_stage_id,
            cleared_stage_ids=cleared_stage_ids,
            stage_configs_by_id=stage_configs_by_id,
            rng=rng,
        )
    rng.choice.assert_not_called()



@pytest.mark.parametrize(
    "previous_stage_for_repeat, growth_retry_available, expected_actions",
    [
        # previous stage 있음 + growth 가능
        (1, True, set()),

        # previous stage 없음 + growth 가능
        (None, True, {"previous_stage_repeat"}),

        # previous stage 있음 + growth 불가능
        (1, False, {"growth_retry"}),

        # previous stage 없음 + growth 불가능
        (None, False, {"previous_stage_repeat", "growth_retry"}),
    ],
)
def test_determine_unavailable_post_loss_actions_returns_expected_actions(
    previous_stage_for_repeat,
    growth_retry_available,
    expected_actions,
):
    result = determine_unavailable_post_loss_actions(
        previous_stage_for_repeat=previous_stage_for_repeat,
        growth_retry_available=growth_retry_available,
    )

    assert result == expected_actions



def test_generate_stage_attempts_for_session_retries_same_stage_after_immediate_retry(
    monkeypatch,
):
    session_started_at = datetime(2026, 8, 21, 12, 0, 0)
    session_ended_at = datetime(2026, 8, 21, 13, 0, 0)

    stage_configs_by_id = {
        10: _stage_config(
            stage_id=10,
            base_recommended_power=100,
            retry_stamina_cost=20,
            stage_order=1,
        ),
    }

    # 이 테스트에서는 정확히 두 번의 전투만 생성한다.
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        lambda **kwargs: 2,
    )

    # 일반 스테이지 선택은 첫 번째 attempt에서만 사용되어야 한다.
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        lambda **kwargs: True,
    )

    select_stage_mock = MagicMock(return_value=10)

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )

    attempt_records = [
        {
            "stage_id": 10,
            "ended_at": session_started_at + timedelta(minutes=1),
            "result": "loss",
            "stamina_spent": 0,
        },
        {
            "stage_id": 10,
            "ended_at": session_started_at + timedelta(minutes=2),
            "result": "win",
            "stamina_spent": 0,
        },
    ]

    generate_attempt_mock = MagicMock(
        side_effect=[(record, False) for record in attempt_records],
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_attempt_mock,
    )

    # 첫 번째 패배 이후 행동을 immediate_retry로 고정한다.
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        lambda **kwargs: "immediate_retry",
    )

    select_growth_type_mock = MagicMock()
    determine_growth_power_gain_mock = MagicMock()
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_growth_type",
        select_growth_type_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_growth_power_gain",
        determine_growth_power_gain_mock,
    )

    result = stage_attempt_generator.generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=10,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=MagicMock(),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert len(records) == 2
    assert updated_player_state.current_stamina == 0

    # 두 전투 모두 같은 스테이지에서 생성되어야 한다.
    assert generate_attempt_mock.call_args_list[0].kwargs["stage_id"] == 10
    assert generate_attempt_mock.call_args_list[1].kwargs["stage_id"] == 10

    # 두 번째 attempt는 일반 선택이 아니라
    # immediate_retry의 override를 사용해야 한다.
    select_stage_mock.assert_called_once()
    select_growth_type_mock.assert_not_called()
    determine_growth_power_gain_mock.assert_not_called()


def test_generate_stage_attempts_for_session_uses_previous_stage_after_previous_stage_repeat(
    monkeypatch,
):
    session_started_at = datetime(2026, 8, 21, 12, 0, 0)
    session_ended_at = datetime(2026, 8, 21, 13, 0, 0)

    stage_configs_by_id = {
        10: _stage_config(
            stage_id=10,
            base_recommended_power=80,
            retry_stamina_cost=20,
            stage_order=1,
        ),
        30: _stage_config(
            stage_id=30,
            base_recommended_power=100,
            retry_stamina_cost=20,
            stage_order=2,
        ),
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        lambda **kwargs: 2,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        lambda **kwargs: True,
    )

    select_stage_mock = MagicMock(return_value=30)

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )

    # stage 30 패배 후 반복 플레이 대상으로 stage 10을 선택한다.
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_previous_stage_for_repeat",
        lambda **kwargs: 10,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        lambda **kwargs: "previous_stage_repeat",
    )

    attempt_records = [
        {
            "stage_id": 30,
            "ended_at": session_started_at + timedelta(minutes=1),
            "result": "loss",
            "stamina_spent": 0,
        },
        {
            "stage_id": 10,
            "ended_at": session_started_at + timedelta(minutes=2),
            "result": "win",
            "stamina_spent": 20,
        },
    ]

    generate_attempt_mock = MagicMock(
        side_effect=[(record, False) for record in attempt_records],
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_attempt_mock,
    )

    result = stage_attempt_generator.generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=30,
            cleared_stage_ids=[10],
            attempt_counts_by_stage_id={},
            current_stamina=20,
            user_power=100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=MagicMock(),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert len(records) == 2
    assert updated_player_state.current_stamina == 0

    assert (
        generate_attempt_mock.call_args_list[0].kwargs["stage_id"]
        == 30
    )
    assert (
        generate_attempt_mock.call_args_list[1].kwargs["stage_id"]
        == 10
    )

    # 두 번째 attempt는 일반 선택 로직이 아니라
    # previous_stage_repeat에서 지정된 stage override를 사용해야 한다.
    select_stage_mock.assert_called_once()



def test_generate_stage_attempts_for_session_stops_after_session_end_post_loss_action(
    monkeypatch,
):
    session_started_at = datetime(2026, 8, 21, 12, 0, 0)
    session_ended_at = datetime(2026, 8, 21, 13, 0, 0)

    stage_configs_by_id = {
        30: _stage_config(
            stage_id=30,
            base_recommended_power=100,
            retry_stamina_cost=20,
            stage_order=2,
        ),
    }

    # 최대 3번까지 도전할 수 있어도 session_end가 선택되면
    # 첫 번째 패배 직후 생성을 종료해야 한다.
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        lambda **kwargs: 3,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        lambda **kwargs: True,
    )

    select_stage_mock = MagicMock(return_value=30)

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )

    attempt_record = {
        "stage_id": 30,
        "ended_at": session_started_at + timedelta(minutes=1),
        "result": "loss",
        "stamina_spent": 0,
    }

    generate_attempt_mock = MagicMock(
        side_effect=[(record, False) for record in [attempt_record]],
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_attempt_mock,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        lambda **kwargs: "session_end",
    )

    result = stage_attempt_generator.generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=30,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=MagicMock(),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert len(records) == 1
    assert records[0]["result"] == "loss"
    assert updated_player_state.current_stamina == 0

    generate_attempt_mock.assert_called_once()
    select_stage_mock.assert_called_once()


def test_generate_stage_attempts_for_session_passes_updated_consecutive_loss_count(
    monkeypatch,
):
    session_started_at = datetime(2026, 8, 21, 12, 0, 0)
    session_ended_at = datetime(2026, 8, 21, 13, 0, 0)

    stage_configs_by_id = {
        30: _stage_config(
            stage_id=30,
            base_recommended_power=100,
            retry_stamina_cost=20,
            stage_order=1,
        ),
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        lambda **kwargs: 3,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        lambda **kwargs: True,
    )

    select_stage_mock = MagicMock(return_value=30)

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )

    attempt_records = [
        {
            "stage_id": 30,
            "ended_at": session_started_at + timedelta(minutes=1),
            "result": "loss",
            "stamina_spent": 0,
        },
        {
            "stage_id": 30,
            "ended_at": session_started_at + timedelta(minutes=2),
            "result": "loss",
            "stamina_spent": 0,
        },
        {
            "stage_id": 30,
            "ended_at": session_started_at + timedelta(minutes=3),
            "result": "loss",
            "stamina_spent": 0,
        },
    ]

    generate_attempt_mock = MagicMock(
        side_effect=[(record, False) for record in attempt_records],
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_attempt_mock,
    )

    probability_mock = MagicMock(
        return_value={
            "immediate_retry": 0.35,
            "growth_retry": 0.35,
            "previous_stage_repeat": 0.20,
            "session_end": 0.10,
        }
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "calculate_post_loss_action_probabilities",
        probability_mock,
    )

    post_loss_action_mock = MagicMock(
        side_effect=[
            "immediate_retry",
            "immediate_retry",
            "session_end",
        ]
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        post_loss_action_mock,
    )

    result = stage_attempt_generator.generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=30,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=MagicMock(),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert len(records) == 3
    assert updated_player_state.current_stamina == 0

    assert (
        probability_mock.call_args_list[0]
        .kwargs["consecutive_loss_count"]
        == 1
    )
    assert (
        probability_mock.call_args_list[1]
        .kwargs["consecutive_loss_count"]
        == 2
    )
    assert (
        probability_mock.call_args_list[2]
        .kwargs["consecutive_loss_count"]
        == 3
    )

    assert probability_mock.call_count == 3
    assert post_loss_action_mock.call_count == 3

    # 첫 번째 선택 이후 두 번의 immediate_retry는
    # stage override를 사용해야 한다.
    select_stage_mock.assert_called_once()


def test_generate_stage_attempts_for_session_resets_consecutive_loss_count_after_win(
    monkeypatch,
):
    session_started_at = datetime(2026, 8, 21, 12, 0, 0)
    session_ended_at = datetime(2026, 8, 21, 13, 0, 0)

    stage_configs_by_id = {
        30: _stage_config(
            stage_id=30,
            base_recommended_power=100,
            retry_stamina_cost=20,
            stage_order=1,
        ),
        50: _stage_config(
            stage_id=50,
            base_recommended_power=120,
            retry_stamina_cost=20,
            stage_order=2,
        ),
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        lambda **kwargs: 3,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        lambda **kwargs: True,
    )

    # 첫 번째 attempt는 stage 30,
    # 승리 후 일반 선택으로 돌아온 세 번째 attempt는 stage 50을 선택한다.
    select_stage_mock = MagicMock(
        side_effect=[30, 50],
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        select_stage_mock,
    )

    attempt_records = [
        {
            "stage_id": 30,
            "ended_at": session_started_at + timedelta(minutes=1),
            "result": "loss",
            "stamina_spent": 0,
        },
        {
            "stage_id": 30,
            "ended_at": session_started_at + timedelta(minutes=2),
            "result": "win",
            "stamina_spent": 0,
        },
        {
            "stage_id": 50,
            "ended_at": session_started_at + timedelta(minutes=3),
            "result": "loss",
            "stamina_spent": 0,
        },
    ]

    generate_attempt_mock = MagicMock(
        side_effect=[(record, False) for record in attempt_records],
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_attempt_mock,
    )

    # 첫 번째 loss에서는 이전 스테이지가 없고,
    # stage 30을 클리어한 뒤 stage 50에서 패배하면 stage 30이 후보가 된다.
    previous_stage_mock = MagicMock(
        side_effect=[None, 30],
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_previous_stage_for_repeat",
        previous_stage_mock,
    )

    probability_mock = MagicMock(
        return_value={
            "immediate_retry": 0.35,
            "growth_retry": 0.35,
            "previous_stage_repeat": 0.20,
            "session_end": 0.10,
        }
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "calculate_post_loss_action_probabilities",
        probability_mock,
    )

    # 첫 번째 패배 후에는 같은 stage를 재도전하고,
    # 세 번째 패배 후에는 세션을 종료한다.
    post_loss_action_mock = MagicMock(
        side_effect=[
            "immediate_retry",
            "session_end",
        ]
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        post_loss_action_mock,
    )

    result = stage_attempt_generator.generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=30,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=MagicMock(),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert len(records) == 3
    assert updated_player_state.current_stamina == 0

    # 첫 번째 loss는 세션 내 첫 연속 패배다.
    assert (
        probability_mock.call_args_list[0]
        .kwargs["consecutive_loss_count"]
        == 1
    )

    # 두 번째 attempt의 win으로 연속 패배가 0으로 초기화되므로,
    # 세 번째 loss 역시 다시 첫 연속 패배로 계산되어야 한다.
    assert (
        probability_mock.call_args_list[1]
        .kwargs["consecutive_loss_count"]
        == 1
    )

    assert probability_mock.call_count == 2
    assert post_loss_action_mock.call_count == 2

    # 첫 번째 loss 이후 두 번째 attempt는 immediate_retry override를
    # 사용하므로 일반 스테이지 선택은 1·3번째 attempt에서만 호출된다.
    assert select_stage_mock.call_count == 2


@pytest.mark.parametrize(
    "battle_result",

    [
        "win",
        "loss",
        "interrupted",
    ]
)
def test_determine_stage_attempt_stamina_spent_returns_zero_for_uncleared_stage(
    battle_result
):
    result = determine_stage_attempt_stamina_spent(
        has_cleared_stage=False,
        battle_result=battle_result,
        retry_stamina_cost=20,
    )

    assert result == 0



@pytest.mark.parametrize(
    "battle_result",

    [
        "win",
        "loss",
    ]
)
def test_determine_stage_attempt_stamina_spent_consumes_stamina_for_cleared_stage(
    battle_result
):

    retry_stamina_cost = 20

    result = determine_stage_attempt_stamina_spent(
        has_cleared_stage=True,
        battle_result=battle_result,
        retry_stamina_cost=retry_stamina_cost,
    )

    assert result == retry_stamina_cost


def test_determine_stage_attempt_stamina_spent_returns_zero_when_interrupted():

    result = determine_stage_attempt_stamina_spent(
        has_cleared_stage=True,
        battle_result="interrupted",
        retry_stamina_cost=20,
    )

    assert result == 0

def test_determine_stage_attempt_stamina_spent_raises_when_cost_is_negative():

    with pytest.raises(ValueError):
        determine_stage_attempt_stamina_spent(
            has_cleared_stage=True,
            battle_result="win",
            retry_stamina_cost=-1,
        )


def test_determine_stage_attempt_stamina_spent_raises_when_result_is_unsupported():

    with pytest.raises(ValueError):
        determine_stage_attempt_stamina_spent(
            has_cleared_stage=True,
            battle_result="draw",
            retry_stamina_cost=20,
        )


def test_can_start_stage_attempt_returns_true_for_uncleared_stage():

    result = can_start_stage_attempt(
        current_stamina=0,
        has_cleared_stage=False,
        retry_stamina_cost=20,
    )

    assert result is True

def test_can_start_stage_attempt_returns_true_when_cleared_stage_has_enough_stamina():

    result = can_start_stage_attempt(
        current_stamina=20,
        has_cleared_stage=True,
        retry_stamina_cost=20,
    )

    assert result is True

def test_can_start_stage_attempt_returns_false_when_cleared_stage_has_insufficient_stamina():

    result = can_start_stage_attempt(
        current_stamina=3,
        has_cleared_stage=True,
        retry_stamina_cost=20,
    )

    assert result is False

def test_can_start_stage_attempt_raises_when_current_stamina_is_negative():

    with pytest.raises(ValueError):
        can_start_stage_attempt(
            current_stamina=-1,
            has_cleared_stage=True,
            retry_stamina_cost=20,
        )

def test_can_start_stage_attempt_raises_when_retry_stamina_cost_is_negative():

    with pytest.raises(ValueError):
        can_start_stage_attempt(
            current_stamina=20,
            has_cleared_stage=True,
            retry_stamina_cost=-1
        )



@pytest.mark.parametrize(
    ("random_value", "expected_growth_type"),
    [
        (0.0, "character_level"),
        (0.449999, "character_level"),
        (0.45, "equipment_upgrade"),
        (0.749999, "equipment_upgrade"),
        (0.75, "skill_upgrade"),
        (0.899999, "skill_upgrade"),
        (0.90, "rarity_upgrade"),
        (0.999999, "rarity_upgrade"),
    ],
)
def test_select_growth_type_uses_probability_boundaries(
    random_value,
    expected_growth_type,
):
    rng = MagicMock()
    rng.random.return_value = random_value

    result = select_growth_type(
        rng=rng,
    )

    assert result == expected_growth_type
    rng.random.assert_called_once_with()


def test_growth_type_probabilities_match_growth_retry_contract():
    assert GROWTH_ACTION_TYPE_PROBABILITIES == {
        "character_level": 0.45,
        "equipment_upgrade": 0.30,
        "skill_upgrade": 0.15,
        "rarity_upgrade": 0.10,
    }
    assert sum(GROWTH_ACTION_TYPE_PROBABILITIES.values()) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("random_value", "expected_growth_type"),
    [
        (0.0, "character_level"),
        (0.42, "character_level"),
        (0.45, "equipment_upgrade"),
        (0.75, "skill_upgrade"),
        (0.90, "rarity_upgrade"),
        (0.999999, "rarity_upgrade"),
    ],
)
def test_select_growth_type_excludes_breakthrough_from_candidates(
    random_value,
    expected_growth_type,
):
    rng = MagicMock()
    rng.random.return_value = random_value

    result = select_growth_type(
        available_growth_types=set(GROWTH_ACTION_TYPE_PROBABILITIES) | {"breakthrough"},
        rng=rng,
    )

    assert result == expected_growth_type
    rng.random.assert_called_once_with()


@pytest.mark.parametrize(
    ("growth_type", "expected_min_growth", "expected_max_growth"),
    [
        ("character_level", 20, 50),
        ("equipment_upgrade", 40, 100),
        ("skill_upgrade", 30, 70),
        ("rarity_upgrade", 150, 250),
    ],
)
def test_determine_growth_power_gain_uses_growth_type_range(
    growth_type,
    expected_min_growth,
    expected_max_growth,
):
    rng = MagicMock()
    rng.randint.return_value = expected_min_growth

    result = determine_growth_power_gain(
        growth_type=growth_type,
        rng=rng,
    )

    assert GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type] == (
        expected_min_growth,
        expected_max_growth,
    )
    assert result == expected_min_growth
    rng.randint.assert_called_once_with(
        expected_min_growth,
        expected_max_growth,
    )


def test_growth_type_and_power_gain_are_deterministic_with_same_seed():
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    growth_type1 = select_growth_type(
        rng=rng1,
    )
    growth_type2 = select_growth_type(
        rng=rng2,
    )

    result1 = determine_growth_power_gain(
        growth_type=growth_type1,
        rng=rng1
    )
    result2 = determine_growth_power_gain(
        growth_type=growth_type2,
        rng=rng2
    )

    assert growth_type1 == growth_type2
    assert result1 == result2


@pytest.mark.parametrize("growth_type", ["unknown", "breakthrough"])
def test_determine_growth_power_gain_raises_value_error_when_growth_type_is_invalid(growth_type):
    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="unsupported growth_type"
    ):
        determine_growth_power_gain(
            growth_type=growth_type,
            rng=rng
        )


def test_apply_growth_retry_returns_increased_user_power():
    current_user_power = 900
    growth_power_gain = 50

    result = apply_growth_retry(
        current_user_power=current_user_power,
        growth_power_gain=growth_power_gain
    )

    assert result == 950

def test_apply_growth_retry_returns_same_power_when_growth_gain_is_zero():
    current_user_power = 900
    growth_power_gain = 0

    result = apply_growth_retry(
        current_user_power=current_user_power,
        growth_power_gain=growth_power_gain
    )

    assert result == 900



def test_apply_growth_retry_raises_when_current_user_power_is_negative():
    current_user_power = -1
    growth_power_gain = 0

    with pytest.raises(ValueError):
        apply_growth_retry(
            current_user_power=current_user_power,
            growth_power_gain=growth_power_gain,
        )



def test_apply_growth_retry_raises_when_growth_power_gain_is_negative():
    current_user_power = 950
    growth_power_gain = -10

    with pytest.raises(ValueError):
        apply_growth_retry(
            current_user_power=current_user_power,
            growth_power_gain=growth_power_gain,
        )


def test_generate_stage_attempts_for_session_applies_growth_retry_and_retries_same_stage(
    monkeypatch,
):
    stage_id = 2
    user_power = 900

    first_end_time = datetime(
        2026,
        9,
        25,
        18,
        5,
        tzinfo=GAME_TIMEZONE,
    )

    second_end_time = datetime(
        2026,
        9,
        25,
        18,
        10,
        tzinfo=GAME_TIMEZONE,
    )

    first_record = {
        "stage_id": stage_id,
        "result": "loss",
        "ended_at": first_end_time,
        "stamina_spent": 0,
    }

    second_record = {
        "stage_id": stage_id,
        "result": "win",
        "ended_at": second_end_time,
        "stamina_spent": 0,
    }

    determine_attempt_count_mock = MagicMock(
        return_value=2
    )

    post_loss_action_mock = MagicMock(
        return_value="growth_retry"
    )

    select_growth_type_mock = MagicMock(
        return_value="equipment_upgrade"
    )

    growth_power_gain_mock = MagicMock(
        return_value=50
    )

    apply_growth_retry_mock = MagicMock(
        return_value=950
    )

    attempt_record_mock = MagicMock(
        side_effect=[(record, False) for record in [
            first_record,
            second_record,
        ]]
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        determine_attempt_count_mock,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        post_loss_action_mock,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "select_growth_type",
        select_growth_type_mock,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_growth_power_gain",
        growth_power_gain_mock,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_growth_retry",
        apply_growth_retry_mock,
    )

    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        attempt_record_mock,
    )

    rng = random.Random(42)

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=datetime(
            2026,
            9,
            25,
            18,
            0,
            tzinfo=GAME_TIMEZONE,
        ),
        session_ended_at=datetime(
            2026,
            9,
            25,
            19,
            0,
            tzinfo=GAME_TIMEZONE,
        ),
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=900,
            current_gold=1500,
            current_growth_material=40,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            stage_id: _stage_config(
                stage_id=stage_id,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=2,
            ),
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert len(records) == 2
    assert updated_player_state.user_power == 950
    assert updated_player_state.current_gold == 0
    assert updated_player_state.current_growth_material == 0

    select_growth_type_mock.assert_called_once_with(
        available_growth_types={"character_level", "equipment_upgrade"},
        rng=rng,
    )

    growth_power_gain_mock.assert_called_once_with(
        growth_type="equipment_upgrade",
        rng=rng,
    )

    apply_growth_retry_mock.assert_called_once_with(
        current_user_power=900,
        growth_power_gain=50,
    )

    calls = attempt_record_mock.call_args_list

    assert calls[0].kwargs["user_power"] == 900
    assert calls[1].kwargs["user_power"] == 950

    assert calls[1].kwargs["stage_id"] == stage_id
    assert result.growth_retry_records == [
        {
            "character_id": result.growth_retry_records[0]["character_id"],
            "growth_type": "equipment_upgrade",
            "gold_cost": 1500,
            "growth_material_cost": 40,
            "power_delta": 50,
            "occurred_at": first_end_time,
        }
    ]


def test_generate_stage_attempts_for_session_applies_first_clear_rewards(
    monkeypatch,
):
    stage_id = 10
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 19, 0, tzinfo=GAME_TIMEZONE)
    initial_cleared_stage_ids = []
    stage_config = _stage_config(
        stage_id=stage_id,
        base_recommended_power=1000,
        retry_stamina_cost=20,
        stage_order=1,
        first_clear_gold=120,
        repeat_clear_gold=15,
        first_clear_material=9,
        repeat_clear_material=2,
        account_exp=77,
    )
    attempt_record = {
        "stage_id": stage_id,
        "result": "win",
        "ended_at": session_started_at + timedelta(minutes=2),
        "stamina_spent": 0,
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        MagicMock(return_value=(attempt_record, False)),
    )

    determine_rewards_mock = MagicMock(
        wraps=determine_stage_clear_rewards,
    )
    apply_rewards_mock = MagicMock(
        wraps=apply_stage_clear_resource_rewards,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_clear_rewards",
        determine_rewards_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_stage_clear_resource_rewards",
        apply_rewards_mock,
    )

    assert stage_id not in initial_cleared_stage_ids

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=initial_cleared_stage_ids,
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=1100,
            current_gold=1000,
            current_growth_material=50,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={stage_id: stage_config},
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.current_gold == 1120
    assert updated_player_state.current_growth_material == 59
    assert updated_player_state.current_gold != 1000 + stage_config.repeat_clear_gold
    assert (
        updated_player_state.current_growth_material
        != 50 + stage_config.repeat_clear_material
    )
    assert updated_player_state.cleared_stage_ids == [stage_id]
    assert result.stage_reward_records == [
        {
            "attempt_index": 0,
            "reward_gold": 120,
            "reward_growth_material": 9,
            "occurred_at": attempt_record["ended_at"],
        }
    ]

    determine_rewards_mock.assert_called_once_with(
        has_cleared_stage=False,
        first_clear_gold=120,
        repeat_clear_gold=15,
        first_clear_material=9,
        repeat_clear_material=2,
        account_exp=77,
    )
    apply_rewards_mock.assert_called_once_with(
        current_gold=1000,
        current_growth_material=50,
        reward_gold=120,
        reward_growth_material=9,
    )


def test_generate_stage_attempts_for_session_applies_repeat_clear_rewards(
    monkeypatch,
):
    stage_id = 10
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 19, 0, tzinfo=GAME_TIMEZONE)
    initial_cleared_stage_ids = [stage_id]
    stage_config = _stage_config(
        stage_id=stage_id,
        base_recommended_power=1000,
        retry_stamina_cost=20,
        stage_order=1,
        first_clear_gold=120,
        repeat_clear_gold=15,
        first_clear_material=9,
        repeat_clear_material=2,
        account_exp=77,
    )
    attempt_record = {
        "stage_id": stage_id,
        "result": "win",
        "ended_at": session_started_at + timedelta(minutes=2),
        "stamina_spent": 20,
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        MagicMock(return_value=(attempt_record, False)),
    )

    determine_rewards_mock = MagicMock(
        wraps=determine_stage_clear_rewards,
    )
    apply_rewards_mock = MagicMock(
        wraps=apply_stage_clear_resource_rewards,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_clear_rewards",
        determine_rewards_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_stage_clear_resource_rewards",
        apply_rewards_mock,
    )

    assert stage_id in initial_cleared_stage_ids

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=initial_cleared_stage_ids,
            attempt_counts_by_stage_id={stage_id: 3},
            current_stamina=20,
            user_power=1100,
            current_gold=1000,
            current_growth_material=50,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={stage_id: stage_config},
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.current_gold == 1015
    assert updated_player_state.current_growth_material == 52
    assert updated_player_state.current_gold != 1000 + stage_config.first_clear_gold
    assert (
        updated_player_state.current_growth_material
        != 50 + stage_config.first_clear_material
    )
    assert updated_player_state.cleared_stage_ids == [stage_id]
    assert result.stage_reward_records == [
        {
            "attempt_index": 0,
            "reward_gold": 15,
            "reward_growth_material": 2,
            "occurred_at": attempt_record["ended_at"],
        }
    ]

    determine_rewards_mock.assert_called_once_with(
        has_cleared_stage=True,
        first_clear_gold=120,
        repeat_clear_gold=15,
        first_clear_material=9,
        repeat_clear_material=2,
        account_exp=77,
    )
    apply_rewards_mock.assert_called_once_with(
        current_gold=1000,
        current_growth_material=50,
        reward_gold=15,
        reward_growth_material=2,
    )


def test_generate_stage_attempts_for_session_does_not_apply_rewards_when_stage_is_not_cleared(
    monkeypatch,
):
    stage_id = 10
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 19, 0, tzinfo=GAME_TIMEZONE)
    attempt_record = {
        "stage_id": stage_id,
        "result": "loss",
        "ended_at": session_started_at + timedelta(minutes=2),
        "stamina_spent": 0,
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        MagicMock(return_value=(attempt_record, False)),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        MagicMock(return_value="session_end"),
    )

    determine_rewards_mock = MagicMock()
    apply_rewards_mock = MagicMock()
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_clear_rewards",
        determine_rewards_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_stage_clear_resource_rewards",
        apply_rewards_mock,
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=900,
            current_gold=1000,
            current_growth_material=50,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            stage_id: _stage_config(
                stage_id=stage_id,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
                first_clear_gold=120,
                repeat_clear_gold=15,
                first_clear_material=9,
                repeat_clear_material=2,
                account_exp=77,
            ),
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == [attempt_record]
    assert updated_player_state.cleared_stage_ids == []
    assert updated_player_state.current_gold == 1000
    assert updated_player_state.current_growth_material == 50
    assert result.stage_reward_records == []
    determine_rewards_mock.assert_not_called()
    apply_rewards_mock.assert_not_called()


def test_generate_stage_attempts_for_session_accumulates_stage_clear_rewards(
    monkeypatch,
):
    stage_id = 10
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    session_ended_at = datetime(2026, 9, 25, 19, 0, tzinfo=GAME_TIMEZONE)
    attempt_records = [
        {
            "stage_id": stage_id,
            "result": "win",
            "ended_at": session_started_at + timedelta(minutes=2),
            "stamina_spent": 0,
        },
        {
            "stage_id": stage_id,
            "result": "win",
            "ended_at": session_started_at + timedelta(minutes=4),
            "stamina_spent": 0,
        },
    ]

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=2),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    generate_attempt_mock = MagicMock(side_effect=[(record, False) for record in attempt_records])
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        generate_attempt_mock,
    )

    determine_rewards_mock = MagicMock(
        wraps=determine_stage_clear_rewards,
    )
    apply_rewards_mock = MagicMock(
        wraps=apply_stage_clear_resource_rewards,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_clear_rewards",
        determine_rewards_mock,
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "apply_stage_clear_resource_rewards",
        apply_rewards_mock,
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=1100,
            current_gold=1000,
            current_growth_material=50,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            stage_id: _stage_config(
                stage_id=stage_id,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
                first_clear_gold=100,
                repeat_clear_gold=30,
                first_clear_material=7,
                repeat_clear_material=2,
                account_exp=77,
            ),
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    assert records == attempt_records
    assert updated_player_state.cleared_stage_ids == [stage_id]
    assert updated_player_state.current_gold == 1130
    assert updated_player_state.current_growth_material == 59
    assert result.stage_reward_records == [
        {
            "attempt_index": 0,
            "reward_gold": 100,
            "reward_growth_material": 7,
            "occurred_at": attempt_records[0]["ended_at"],
        },
        {
            "attempt_index": 1,
            "reward_gold": 30,
            "reward_growth_material": 2,
            "occurred_at": attempt_records[1]["ended_at"],
        },
    ]

    assert determine_rewards_mock.call_count == 2
    assert (
        determine_rewards_mock.call_args_list[0]
        .kwargs["has_cleared_stage"]
        is False
    )
    assert (
        determine_rewards_mock.call_args_list[1]
        .kwargs["has_cleared_stage"]
        is True
    )
    assert generate_attempt_mock.call_args_list[0].kwargs[
        "has_cleared_stage"
    ] is False
    assert generate_attempt_mock.call_args_list[1].kwargs[
        "has_cleared_stage"
    ] is True

    assert apply_rewards_mock.call_count == 2
    assert apply_rewards_mock.call_args_list[0].kwargs == {
        "current_gold": 1000,
        "current_growth_material": 50,
        "reward_gold": 100,
        "reward_growth_material": 7,
    }
    assert apply_rewards_mock.call_args_list[1].kwargs == {
        "current_gold": 1100,
        "current_growth_material": 57,
        "reward_gold": 30,
        "reward_growth_material": 2,
    }


def test_generate_stage_attempts_for_session_maps_rewards_to_mixed_attempt_indexes(
    monkeypatch,
):
    stage_id = 10
    session_started_at = datetime(2026, 9, 25, 18, 0, tzinfo=GAME_TIMEZONE)
    attempt_records = [
        {
            "stage_id": stage_id,
            "result": "loss",
            "ended_at": session_started_at + timedelta(minutes=2),
            "stamina_spent": 0,
        },
        {
            "stage_id": stage_id,
            "result": "win",
            "ended_at": session_started_at + timedelta(minutes=4),
            "stamina_spent": 0,
        },
        {
            "stage_id": stage_id,
            "result": "interrupted",
            "ended_at": session_started_at + timedelta(minutes=6),
            "stamina_spent": 0,
        },
    ]

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=3),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        MagicMock(side_effect=[(record, False) for record in attempt_records]),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        MagicMock(return_value="immediate_retry"),
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_started_at + timedelta(hours=1),
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=1100,
            current_gold=1000,
            current_growth_material=50,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            stage_id: _stage_config(
                stage_id=stage_id,
                stage_order=1,
                base_recommended_power=1000,
                first_clear_gold=120,
                repeat_clear_gold=15,
                first_clear_material=9,
                repeat_clear_material=2,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=(
            DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID
        ),

        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=3,
        rng=random.Random(42),
    )

    assert result.stage_attempt_records == attempt_records
    assert result.stage_reward_records == [
        {
            "attempt_index": 1,
            "reward_gold": 120,
            "reward_growth_material": 9,
            "occurred_at": attempt_records[1]["ended_at"],
        }
    ]
    reward_record = result.stage_reward_records[0]
    rewarded_attempt = result.stage_attempt_records[
        reward_record["attempt_index"]
    ]
    assert rewarded_attempt["result"] == "win"
    assert reward_record["occurred_at"] == rewarded_attempt["ended_at"]
    assert result.updated_player_state.current_gold == 1120
    assert result.updated_player_state.current_growth_material == 59


def _generate_single_attempt_for_account_progression(
    monkeypatch,
    battle_result,
    account_exp_total,
    account_level,
    reward_account_exp,
    required_exp_by_level,
):
    stage_id = 10
    session_started_at = datetime(
        2026,
        9,
        25,
        18,
        0,
        tzinfo=GAME_TIMEZONE,
    )
    attempt_record = {
        "stage_id": stage_id,
        "result": battle_result,
        "ended_at": session_started_at + timedelta(minutes=2),
        "stamina_spent": 0,
    }

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        MagicMock(return_value=(attempt_record, False)),
    )

    if battle_result == "loss":
        monkeypatch.setattr(
            stage_attempt_generator,
            "determine_post_loss_action",
            MagicMock(return_value="session_end"),
        )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_started_at + timedelta(hours=1),
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=1100,
            current_gold=0,
            current_growth_material=0,
            account_exp_total=account_exp_total,
            account_level=account_level,
        ),
        stage_configs_by_id={
            stage_id: _stage_config(
                stage_id=stage_id,
                base_recommended_power=1000,
                retry_stamina_cost=20,
                stage_order=1,
                first_clear_gold=0,
                repeat_clear_gold=0,
                first_clear_material=0,
                repeat_clear_material=0,
                account_exp=reward_account_exp,
            ),
        },
        required_exp_by_level=required_exp_by_level,
        party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
        power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
        breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )
    records = result.stage_attempt_records
    updated_player_state = result.updated_player_state

    return attempt_record, records, updated_player_state


def test_generate_stage_attempts_for_session_applies_account_exp_reward_on_win(
    monkeypatch,
):
    attempt_record, records, updated_player_state = (
        _generate_single_attempt_for_account_progression(
            monkeypatch=monkeypatch,
            battle_result="win",
            account_exp_total=20,
            account_level=1,
            reward_account_exp=50,
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        )
    )
    assert records == [attempt_record]
    assert updated_player_state.account_exp_total == 70
    assert updated_player_state.account_level == 1


def test_generate_stage_attempts_for_session_levels_up_at_account_exp_threshold(
    monkeypatch,
):
    _, _, updated_player_state = (
        _generate_single_attempt_for_account_progression(
            monkeypatch=monkeypatch,
            battle_result="win",
            account_exp_total=99,
            account_level=1,
            reward_account_exp=1,
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        )
    )

    assert updated_player_state.account_exp_total == 100
    assert updated_player_state.account_level == 2


def test_generate_stage_attempts_for_session_can_gain_multiple_account_levels(
    monkeypatch,
):
    _, _, updated_player_state = (
        _generate_single_attempt_for_account_progression(
            monkeypatch=monkeypatch,
            battle_result="win",
            account_exp_total=0,
            account_level=1,
            reward_account_exp=450,
            required_exp_by_level={
                1: 0,
                2: 100,
                3: 400,
                4: 900,
            },
        )
    )

    assert updated_player_state.account_exp_total == 450
    assert updated_player_state.account_level == 3


def test_generate_stage_attempts_for_session_does_not_apply_account_exp_on_loss(
    monkeypatch,
):
    attempt_record, records, updated_player_state = (
        _generate_single_attempt_for_account_progression(
            monkeypatch=monkeypatch,
            battle_result="loss",
            account_exp_total=100,
            account_level=2,
            reward_account_exp=250,
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        )
    )
    assert records == [attempt_record]
    assert updated_player_state.account_exp_total == 100
    assert updated_player_state.account_level == 2


def test_generate_stage_attempts_for_session_raises_when_account_level_does_not_match_exp():
    with pytest.raises(
        ValueError,
        match="account_level does not match account_exp_total",
    ):
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=datetime(
                2026,
                9,
                25,
                18,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            session_ended_at=datetime(
                2026,
                9,
                25,
                19,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=[],
                attempt_counts_by_stage_id={},
                current_stamina=0,
                user_power=1000,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=500,
                account_level=2,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                ),
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=random.Random(42),
        )


def test_generate_stage_attempts_for_session_raises_when_account_exp_total_is_negative():
    with pytest.raises(
        ValueError,
        match="account_exp_total cannot be negative",
    ):
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=datetime(
                2026,
                9,
                25,
                18,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            session_ended_at=datetime(
                2026,
                9,
                25,
                19,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=[],
                attempt_counts_by_stage_id={},
                current_stamina=0,
                user_power=1000,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=-1,
                account_level=1,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                ),
            },
            required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=random.Random(42),
        )


def test_generate_stage_attempts_for_session_raises_when_required_exp_by_level_is_empty():
    with pytest.raises(
        ValueError,
        match="required_exp_by_level cannot be empty",
    ):
        generate_stage_attempts_for_session(
            session_id=1,
            player_type="normal",
            session_started_at=datetime(
                2026,
                9,
                25,
                18,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            session_ended_at=datetime(
                2026,
                9,
                25,
                19,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            player_state=PlayerSimulationState(
                current_stage_id=10,
                cleared_stage_ids=[],
                attempt_counts_by_stage_id={},
                current_stamina=0,
                user_power=1000,
                current_gold=0,
                current_growth_material=0,
                account_exp_total=0,
                account_level=1,
            ),
            stage_configs_by_id={
                10: _stage_config(
                    stage_id=10,
                    base_recommended_power=1000,
                    retry_stamina_cost=20,
                    stage_order=1,
                ),
            },
            required_exp_by_level={},
            party_character_ids=DEFAULT_PARTY_CHARACTER_IDS,
            power_contribution_by_character_id=DEFAULT_POWER_CONTRIBUTION_BY_CHARACTER_ID,
            breakthrough_level_by_character_id=DEFAULT_BREAKTHROUGH_LEVEL_BY_CHARACTER_ID,
            has_adena_bonus=False,
            interrupted_attempt_number=None,
            rng=random.Random(42),
        )



def test_determine_stage_clear_rewards_returns_first_clear_rewards():
    has_cleared_stage = False

    first_clear_gold = 200
    repeat_clear_gold = 100
    first_clear_material = 200
    repeat_clear_material = 100
    account_exp = 100

    result = determine_stage_clear_rewards(
        has_cleared_stage=has_cleared_stage,
        first_clear_gold=first_clear_gold,
        repeat_clear_gold=repeat_clear_gold,
        first_clear_material=first_clear_material,
        repeat_clear_material=repeat_clear_material,
        account_exp=account_exp,
    )

    assert result == (first_clear_gold, first_clear_material, account_exp)



def test_determine_stage_clear_rewards_returns_repeat_clear_rewards():
    has_cleared_stage = True

    first_clear_gold = 200
    repeat_clear_gold = 100
    first_clear_material = 200
    repeat_clear_material = 100
    account_exp = 100

    result = determine_stage_clear_rewards(
        has_cleared_stage=has_cleared_stage,
        first_clear_gold=first_clear_gold,
        repeat_clear_gold=repeat_clear_gold,
        first_clear_material=first_clear_material,
        repeat_clear_material=repeat_clear_material,
        account_exp=account_exp,
    )

    assert result == (repeat_clear_gold, repeat_clear_material, account_exp)



@pytest.mark.parametrize(
    "first_clear_gold, repeat_clear_gold, first_clear_material, repeat_clear_material, account_exp",
    [
        (-1, 10, 5, 3, 100),
        (10, -1, 5, 3, 100),
        (10, 10, -1, 3, 100),
        (10, 10, 5, -1, 100),
        (10, 10, 5, 3, -1),
    ],
)
def test_determine_stage_clear_rewards_raises_when_reward_value_is_negative(
    first_clear_gold,
    repeat_clear_gold,
    first_clear_material,
    repeat_clear_material,
    account_exp
):
    has_cleared_stage = True

    with pytest.raises(ValueError):
        determine_stage_clear_rewards(
            has_cleared_stage=has_cleared_stage,
            first_clear_gold=first_clear_gold,
            repeat_clear_gold=repeat_clear_gold,
            first_clear_material=first_clear_material,
            repeat_clear_material=repeat_clear_material,
            account_exp=account_exp,
        )



def test_apply_stage_clear_resource_rewards_adds_rewards():
    current_gold = 100
    current_growth_material = 20
    reward_gold = 50
    reward_growth_material = 5

    result = apply_stage_clear_resource_rewards(
        current_gold=current_gold,
        current_growth_material=current_growth_material,
        reward_gold=reward_gold,
        reward_growth_material=reward_growth_material,
    )

    assert result == (150, 25)


def test_apply_stage_clear_resource_rewards_returns_unchanged_resources_for_zero_rewards():
    current_gold = 100
    current_growth_material = 20
    reward_gold = 0
    reward_growth_material = 0

    result = apply_stage_clear_resource_rewards(
        current_gold=current_gold,
        current_growth_material=current_growth_material,
        reward_gold=reward_gold,
        reward_growth_material=reward_growth_material,
    )

    assert result == (100, 20)


@pytest.mark.parametrize(
    "current_gold, current_growth_material, reward_gold, reward_growth_material",
    [
        (-1, 20, 50, 5),
        (100, -1, 50, 5),
        (100, 20, -1, 5),
        (100, 20, 50, -1),
    ],
)
def test_apply_stage_clear_resource_rewards_raises_when_resource_value_is_negative(
    current_gold,
    current_growth_material,
    reward_gold,
    reward_growth_material
):
    with pytest.raises(ValueError):
        apply_stage_clear_resource_rewards(
            current_gold=current_gold,
            current_growth_material=current_growth_material,
            reward_gold=reward_gold,
            reward_growth_material=reward_growth_material
        )


@pytest.mark.parametrize(
    "exp, exp_result",
    [
        (0, 1), (650, 3), (400, 3)
    ],
)
def test_determine_account_level_returns_expected_level(
    exp,
    exp_result
):
    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    result = determine_account_level(
        account_exp_total=exp,
        required_exp_by_level=required_exp_by_level,
    )

    assert result == exp_result

def test_determine_account_level_does_not_depend_on_dict_order():
    required_exp_by_level = {
        3: 400,
        1: 0,
        2: 100
    }

    result = determine_account_level(
        account_exp_total=650,
        required_exp_by_level=required_exp_by_level,
    )

    assert result == 3



@pytest.mark.parametrize(
    "exp, required_exp_by_level",
    [
        (-1, {1: 0, 2: 100, 3: 400}), (100, {})
    ],
)
def test_determine_account_level_raises_for_invalid_input(
    exp,
    required_exp_by_level
):

    with pytest.raises(ValueError):
        determine_account_level(
            account_exp_total=exp,
            required_exp_by_level=required_exp_by_level,
        )


def test_determine_account_level_raises_when_no_level_matches():
    with pytest.raises(ValueError):
        determine_account_level(
            account_exp_total=0,
            required_exp_by_level={
                1: 100,
                2: 200,
                3: 400,
            }
        )

def test_determine_account_level_returns_max_level_for_excess_exp():
    result = determine_account_level(
        account_exp_total=1000,
        required_exp_by_level={
            1: 0,
            2: 100,
            3: 400,
        }
    )

    assert result == 3


def test_apply_account_exp_reward_updates_exp_without_level_up():

    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    result = apply_account_exp_reward(
        current_account_exp_total=100,
        reward_account_exp=50,
        required_exp_by_level=required_exp_by_level,
    )

    assert result == (150, 2)

def test_apply_account_exp_reward_levels_up_at_threshold():
    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    result = apply_account_exp_reward(
        current_account_exp_total=350,
        reward_account_exp=50,
        required_exp_by_level=required_exp_by_level,
    )

    assert result == (400, 3)

def test_apply_account_exp_reward_can_level_up_multiple_levels():
    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    result = apply_account_exp_reward(
        current_account_exp_total=50,
        reward_account_exp=900,
        required_exp_by_level=required_exp_by_level,
    )

    assert result == (950, 3)


def test_apply_account_exp_reward_handles_zero_reward():
    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    result = apply_account_exp_reward(
        current_account_exp_total=150,
        reward_account_exp=0,
        required_exp_by_level=required_exp_by_level,
    )

    assert result == (150, 2)

@pytest.mark.parametrize(
    "current_account_exp_total, reward_account_exp",
    [
        (-1, 50), (100, -1)
    ],
)
def test_apply_account_exp_reward_raises_for_negative(
    current_account_exp_total,
    reward_account_exp
):

    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    with pytest.raises(ValueError):
        apply_account_exp_reward(
            current_account_exp_total=current_account_exp_total,
            reward_account_exp=reward_account_exp,
            required_exp_by_level=required_exp_by_level,
        )


def test_copy_player_simulation_state_creates_independent_copy():
    original_state = PlayerSimulationState(
        current_stage_id=5,
        cleared_stage_ids=[1, 2, 3, 4],
        attempt_counts_by_stage_id={1: 1, 2: 2, 3: 1, 4: 5},
        current_stamina= 100,
        user_power= 1000,
        current_gold=500,
        current_growth_material=10,
        account_exp_total=500,
        account_level=4
    )

    copy_state = copy_player_simulation_state(original_state)

    assert original_state == copy_state
    assert copy_state is not original_state

    original_state.cleared_stage_ids.append(5)
    original_state.attempt_counts_by_stage_id[1] = 999

    assert copy_state.cleared_stage_ids == [1, 2, 3, 4]
    assert copy_state.attempt_counts_by_stage_id == {1: 1, 2: 2, 3: 1, 4: 5}


@pytest.fixture
def historical_stage_configs():
    return {
        300: _stage_config(300, 3, 1200, 20),
        100: _stage_config(100, 1, 800, 20),
        500: _stage_config(500, 5, 1600, 20),
        200: _stage_config(200, 2, 1000, 20),
        400: _stage_config(400, 4, 1400, 20),
    }


def test_determine_initial_cleared_stage_ids_uses_stage_order(historical_stage_configs):
    assert determine_initial_cleared_stage_ids(
        current_stage_id=400,
        stage_configs_by_id=historical_stage_configs,
        is_current_stage_cleared=False
    ) == [100, 200, 300]


def test_determine_initial_cleared_stage_ids_returns_empty_for_first_stage(
    historical_stage_configs,
):
    assert determine_initial_cleared_stage_ids(
        current_stage_id=100,
        stage_configs_by_id=historical_stage_configs,
        is_current_stage_cleared=False
    ) == []


def test_determine_initial_cleared_stage_ids_raises_for_unknown_current_stage(
    historical_stage_configs,
):
    with pytest.raises(ValueError, match="current_stage_id must exist in stage_configs_by_id"):
        determine_initial_cleared_stage_ids(
            current_stage_id=999,
            stage_configs_by_id=historical_stage_configs,
            is_current_stage_cleared=False
        )


def test_determine_initial_cleared_stage_ids_excludes_current_stage_when_not_cleared(
    historical_stage_configs,
):
    result = determine_initial_cleared_stage_ids(
        current_stage_id=500,
        stage_configs_by_id=historical_stage_configs,
        is_current_stage_cleared=False
    )

    assert result == [100, 200, 300, 400]

def test_determine_initial_cleared_stage_ids_includes_current_stage_when_cleared(
    historical_stage_configs,
):
    result = determine_initial_cleared_stage_ids(
        current_stage_id=500,
        stage_configs_by_id=historical_stage_configs,
        is_current_stage_cleared=True
    )

    assert result == [100, 200, 300, 400, 500]


@pytest.mark.parametrize(
    ("player_type", "minimum", "maximum"),
    [("light", 1, 3), ("normal", 1, 4), ("hardcore", 1, 5), ("churn_risk", 1, 3)],
)
def test_determine_initial_stage_attempt_count_uses_player_type_range(
    player_type, minimum, maximum,
):
    count = determine_initial_stage_attempt_count(player_type, random.Random(42))
    assert minimum <= count <= maximum


def test_determine_initial_stage_attempt_count_is_reproducible():
    assert determine_initial_stage_attempt_count(
        "hardcore", random.Random(42),
    ) == determine_initial_stage_attempt_count("hardcore", random.Random(42))


def test_determine_initial_stage_attempt_results_end_with_win():
    results = determine_initial_stage_attempt_results(5, random.Random(42))
    assert len(results) == 5
    assert results[-1] == "win"
    assert set(results[:-1]) <= {"loss", "interrupted"}


def test_generate_initial_stage_clear_times_are_unique_and_chronological():
    signup_at = datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE)
    analysis_start = signup_at + timedelta(days=1)
    times = generate_initial_stage_clear_times(
        signup_at, analysis_start, 4, random.Random(42),
    )
    assert len(times) == 4
    assert all(signup_at < time < analysis_start for time in times)
    assert len(set(times)) == len(times)
    assert times == sorted(times)


def test_generate_initial_stage_attempt_end_times_finish_at_clear_time():
    period_start = datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE)
    clear_time = period_start + timedelta(hours=2)
    times = generate_initial_stage_attempt_end_times(
        period_start, clear_time, 5, random.Random(42),
    )
    assert times[-1] == clear_time
    assert len(times) == 5
    assert len(set(times)) == len(times)
    assert times == sorted(times)
    assert all(period_start < time <= clear_time for time in times)


def test_generate_initial_stage_attempt_start_times_do_not_overlap():
    period_start = datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE)
    end_times = generate_initial_stage_attempt_end_times(
        period_start, period_start + timedelta(hours=2), 5, random.Random(42),
    )
    start_times = generate_initial_stage_attempt_start_times(
        period_start, end_times, 1000, 1000, random.Random(42),
    )
    assert len(start_times) == len(end_times)
    assert start_times[0] >= period_start
    assert all(start < end for start, end in zip(start_times, end_times))
    assert all(start_times[i] >= end_times[i - 1] for i in range(1, len(end_times)))


def test_determine_initial_stage_user_power_uses_recommended_power_range(
    historical_stage_configs,
):
    power = determine_initial_stage_user_power(
        2000, historical_stage_configs[200], random.Random(42),
    )
    assert 900 <= power <= 1150
    assert power <= 2000


def test_determine_initial_stage_user_power_handles_low_current_power(
    historical_stage_configs,
):
    assert determine_initial_stage_user_power(
        700, historical_stage_configs[200], random.Random(42),
    ) == 700


def test_generate_initial_stage_attempt_history_builds_sequential_clear_history(
    historical_stage_configs,
):
    period_start = datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE)
    clear_time = period_start + timedelta(hours=2)
    stage_config = historical_stage_configs[200]
    history = generate_initial_stage_attempt_history(
        stage_id=200,
        period_start=period_start,
        clear_time=clear_time,
        player_type="normal",
        user_power=1000,
        stage_config=stage_config,
        rng=random.Random(42),
    )
    assert [r["attempt_number"] for r in history] == list(range(1, len(history) + 1))
    assert [r["is_first_attempt"] for r in history] == [True] + [False] * (len(history) - 1)
    assert history[-1]["result"] == "win"
    assert history[-1]["ended_at"] == clear_time
    assert all(r["stage_id"] == 200 for r in history)
    assert all(r["attempted_at"] < r["ended_at"] for r in history)
    assert all(r["user_power_snapshot"] == 1000 for r in history)
    assert all(
        r["recommended_power_snapshot"] == stage_config.base_recommended_power
        for r in history
    )
    assert all(r["stamina_spent"] == 0 for r in history)
    assert history[0]["attempted_at"] >= period_start
    assert all(
        history[i]["attempted_at"] >= history[i - 1]["ended_at"]
        for i in range(1, len(history))
    )


def test_generate_initial_stage_attempt_histories_keep_stage_order_and_periods(
    historical_stage_configs,
):
    signup_at = datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE)
    analysis_start = signup_at + timedelta(days=1)
    histories = generate_initial_stage_attempt_histories(
        current_stage_id=400,
        signup_at=signup_at,
        analysis_start=analysis_start,
        player_type="hardcore",
        user_power=1800,
        stage_configs_by_id=historical_stage_configs,
        is_current_stage_cleared=False,
        rng=random.Random(42),
    )
    stage_ids = list(dict.fromkeys(r["stage_id"] for r in histories))
    assert stage_ids == [100, 200, 300]
    assert all(
        signup_at < r["attempted_at"] < r["ended_at"] < analysis_start
        for r in histories
    )
    by_stage = {
        stage_id: [r for r in histories if r["stage_id"] == stage_id]
        for stage_id in stage_ids
    }
    for previous, following in zip(stage_ids, stage_ids[1:]):
        assert by_stage[following][0]["attempted_at"] > by_stage[previous][-1]["ended_at"]


def test_generate_initial_stage_attempt_histories_return_empty_for_first_stage(
    historical_stage_configs,
):
    assert generate_initial_stage_attempt_histories(
        current_stage_id=100,
        signup_at=datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE),
        analysis_start=datetime(2026, 8, 2, tzinfo=GAME_TIMEZONE),
        player_type="normal",
        user_power=1000,
        stage_configs_by_id=historical_stage_configs,
        is_current_stage_cleared=False,
        rng=random.Random(42),
    ) == []


def test_generate_initial_stage_attempt_histories_are_reproducible(
    historical_stage_configs,
):
    arguments = {
        "current_stage_id": 400,
        "signup_at": datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE),
        "analysis_start": datetime(2026, 8, 2, tzinfo=GAME_TIMEZONE),
        "player_type": "normal",
        "user_power": 1800,
        "stage_configs_by_id": historical_stage_configs,
        "is_current_stage_cleared":False,
    }
    assert generate_initial_stage_attempt_histories(
        **arguments, rng=random.Random(42),
    ) == generate_initial_stage_attempt_histories(**arguments, rng=random.Random(42))


def test_generate_initial_stage_attempt_histories_includes_current_stage_when_current_stage_is_cleared(
    historical_stage_configs,
):
    signup_at = datetime(2026, 8, 1, tzinfo=GAME_TIMEZONE)
    analysis_start = signup_at + timedelta(days=1)

    histories = generate_initial_stage_attempt_histories(
        current_stage_id=500,
        signup_at=signup_at,
        analysis_start=analysis_start,
        player_type="normal",
        user_power=1000,
        stage_configs_by_id=historical_stage_configs,
        is_current_stage_cleared=True,
        rng=random.Random(42),
    )
    stage_ids = list(dict.fromkeys(history["stage_id"] for history in histories))
    current_stage_history = [
        history for history in histories if history["stage_id"] == 500
    ]

    assert stage_ids == [100, 200, 300, 400, 500]
    assert current_stage_history[-1]["result"] == "win"
    assert current_stage_history[-1]["ended_at"] < analysis_start



def test_select_stage_party_character_ids_returns_three_unique_eligible_characters():
    owned_character_ids = [1, 2, 3, 4, 5, 6]
    attempted_at = datetime(2026, 9, 15)
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
        4: datetime(2026, 3, 1),
        5: datetime(2026, 10, 1),
        6: datetime(2026, 10, 1),
    }
    rng = random.Random(42)

    result = select_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=attempted_at,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng,
    )

    assert len(set(result)) == 3
    assert set(result).issubset({1, 2, 3, 4})


def test_determine_eligible_stage_party_character_ids_excludes_future_acquisitions():
    selected_at = datetime(2026, 9, 15)

    result = determine_eligible_stage_party_character_ids(
        owned_character_ids=[1, 2, 2, 3, 4],
        selected_at=selected_at,
        acquired_at_by_character_id={
            1: selected_at - timedelta(days=1),
            2: selected_at,
            3: selected_at - timedelta(seconds=1),
            4: selected_at + timedelta(seconds=1),
        },
    )

    assert result == [1, 2, 3]


def test_determine_eligible_stage_party_character_ids_rejects_missing_acquired_at():
    selected_at = datetime(2026, 9, 15)

    with pytest.raises(
        ValueError,
        match="acquired_at is missing for owned characters",
    ):
        determine_eligible_stage_party_character_ids(
            owned_character_ids=[1, 2, 3, 999],
            selected_at=selected_at,
            acquired_at_by_character_id={
                1: selected_at,
                2: selected_at,
                3: selected_at,
            },
        )


def test_determine_eligible_stage_party_character_ids_rejects_too_few_candidates():
    selected_at = datetime(2026, 9, 15)

    with pytest.raises(
        ValueError,
        match="at least 3 eligible characters are required for a stage party",
    ):
        determine_eligible_stage_party_character_ids(
            owned_character_ids=[1, 1, 2, 3],
            selected_at=selected_at,
            acquired_at_by_character_id={
                1: selected_at,
                2: selected_at,
                3: selected_at + timedelta(seconds=1),
            },
        )


def test_select_stage_party_character_ids_deduplicates_owned_character_ids():
    selected_at = datetime(2026, 9, 15)

    result = select_stage_party_character_ids(
        owned_character_ids=[1, 1, 2, 2, 3, 4],
        selected_at=selected_at,
        acquired_at_by_id={
            1: selected_at,
            2: selected_at,
            3: selected_at,
            4: selected_at + timedelta(days=1),
        },
        rng=random.Random(42),
    )

    assert len(result) == 3
    assert len(set(result)) == 3
    assert set(result) == {1, 2, 3}


def test_select_stage_party_character_ids_excludes_characters_acquired_after_attempt():
    owned_character_ids = [1, 2, 3, 4, 5, 6]
    attempted_at = datetime(2026, 9, 15)
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
        4: datetime(2026, 3, 1),
        5: datetime(2026, 10, 1),
        6: datetime(2026, 10, 1),
    }
    rng = random.Random(42)

    result = select_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=attempted_at,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng,
    )

    assert {5, 6}.isdisjoint(result)


def test_select_stage_party_character_ids_allows_character_acquired_exactly_at_attempt_time():
    owned_character_ids = [1, 2, 3, 4, 5, 6]
    attempted_at = datetime(2026, 9, 15)
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
        4: datetime(2026, 9, 15),
        5: datetime(2026, 10, 1),
        6: datetime(2026, 10, 1),
    }
    rng = random.Random(42)

    result = select_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=attempted_at,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng,
    )

    assert 4 in result


@pytest.mark.parametrize(
    "acquired_at_by_id",
    [
        {
            1: datetime(2026, 10, 1),
            2: datetime(2026, 10, 1),
            3: datetime(2026, 10, 1),
            4: datetime(2026, 10, 1),
            5: datetime(2026, 10, 1),
        },
        {
            1: datetime(2026, 3, 1),
            2: datetime(2026, 10, 1),
            3: datetime(2026, 10, 1),
            4: datetime(2026, 10, 1),
            5: datetime(2026, 10, 1),
        },
        {
            1: datetime(2026, 3, 1),
            2: datetime(2026, 3, 1),
            3: datetime(2026, 10, 1),
            4: datetime(2026, 10, 1),
            5: datetime(2026, 10, 1),
        },
    ],
)
def test_select_stage_party_character_ids_raises_when_fewer_than_three_characters_are_eligible(
    acquired_at_by_id,
):
    owned_character_ids = [1, 2, 3, 4, 5]
    attempted_at = datetime(2026, 9, 15)
    rng = random.Random(42)
    with pytest.raises(
        ValueError,
        match="at least 3 eligible characters are required for a stage party"
    ):
        select_stage_party_character_ids(
            owned_character_ids=owned_character_ids,
            selected_at=attempted_at,
            acquired_at_by_id=acquired_at_by_id,
            rng=rng,
        )


def test_select_stage_party_character_ids_raises_when_acquired_at_is_missing():
    owned_character_ids = [1, 2, 3, 4, 5, 999]
    attempted_at = datetime(2026, 9, 15)
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
        4: datetime(2026, 9, 15),
        5: datetime(2026, 10, 1),
        6: datetime(2026, 10, 1),
    }
    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="acquired_at is missing for owned characters"
    ):
        select_stage_party_character_ids(
            owned_character_ids=owned_character_ids,
            selected_at=attempted_at,
            acquired_at_by_id=acquired_at_by_id,
            rng=rng,
        )


def test_select_stage_party_character_ids_does_not_modify_inputs():
    owned_character_ids = [1, 2, 3, 4, 5, 6]
    owned_character_ids_copy = owned_character_ids.copy()

    attempted_at = datetime(2026, 9, 15)
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
        4: datetime(2026, 9, 15),
        5: datetime(2026, 10, 1),
        6: datetime(2026, 10, 1),
    }
    acquired_at_by_id_copy = acquired_at_by_id.copy()

    rng = random.Random(42)

    select_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=attempted_at,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng,
    )

    assert owned_character_ids == owned_character_ids_copy
    assert acquired_at_by_id == acquired_at_by_id_copy


def test_select_stage_party_character_ids_is_reproducible():
    owned_character_ids = [1, 2, 3, 4, 5, 6]
    attempted_at = datetime(2026, 9, 15)
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
        4: datetime(2026, 9, 15),
        5: datetime(2026, 10, 1),
        6: datetime(2026, 10, 1),
    }

    rng1 = random.Random(42)
    rng2 = random.Random(42)

    result1 = select_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=attempted_at,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng1,
    )

    result2 = select_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=attempted_at,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng2,
    )

    assert result1 == result2


@pytest.mark.parametrize(
    ("user_power_snapshot", "expected"),
    [
        (999, {1: 333, 2: 333, 3: 333}),
        (1000, {1: 334, 2: 333, 3: 333}),
        (1001, {1: 334, 2: 334, 3: 333}),
    ],
)
def test_determine_initial_stage_party_power_snapshots_distributes_power_correctly(
    user_power_snapshot,
    expected,
):
    party_character_ids = [1, 2, 3]

    result = determine_initial_stage_party_power_snapshots(
        party_character_ids=party_character_ids,
        user_power_snapshot=user_power_snapshot,
    )

    assert result[1] + result[2] + result[3] == user_power_snapshot
    assert result == expected


def test_determine_initial_stage_party_power_snapshots_preserves_party_order_and_does_not_modify_input():
    party_character_ids = [1, 3, 2]
    party_character_ids_copy = party_character_ids.copy()
    user_power_snapshot = 1000

    result = determine_initial_stage_party_power_snapshots(
        party_character_ids=party_character_ids,
        user_power_snapshot=user_power_snapshot,
    )

    assert list(result.keys()) == party_character_ids
    assert party_character_ids_copy == party_character_ids


@pytest.mark.parametrize(
    "party_character_ids",
    [
        [1],
        [1, 2, 3, 4],
        [1, 1, 1],
    ],
)
def test_determine_initial_stage_party_power_snapshots_raises_when_party_is_not_exactly_three_unique_characters(
    party_character_ids,
):
    with pytest.raises(
        ValueError,
        match="party_character_ids must contain exactly 3 unique characters"
    ):
        determine_initial_stage_party_power_snapshots(
            party_character_ids=party_character_ids,
            user_power_snapshot=1000,
        )


@pytest.mark.parametrize(
    "user_power_snapshot",
    [
        0,
        -1,
    ],
)
def test_determine_initial_stage_party_power_snapshots_raises_when_user_power_snapshot_is_not_positive(
    user_power_snapshot,
):
    party_character_ids = [1, 2, 3]

    with pytest.raises(
        ValueError,
        match="user_power_snapshot must be greater than 0"
    ):
        determine_initial_stage_party_power_snapshots(
            party_character_ids=party_character_ids,
            user_power_snapshot=user_power_snapshot,
        )


def test_build_stage_party_member_records_builds_records_in_party_order():
    stage_attempt_id = 1
    party_character_ids = [1, 3, 2]
    user_character_id_by_character_id = {1 : 101, 2: 102, 3: 103,}
    power_snapshot_by_character_id = {1: 334, 2: 333, 3: 333}

    result = build_stage_party_member_records(
        stage_attempt_id=stage_attempt_id,
        party_character_ids=party_character_ids,
        user_character_id_by_character_id=user_character_id_by_character_id,
        power_snapshot_by_character_id=power_snapshot_by_character_id,
    )

    assert len(result) == 3

    for i, record in enumerate(result):
        character_id = party_character_ids[i]

        assert record["slot_number"] == i + 1
        assert record["user_character_id"] == user_character_id_by_character_id[character_id]
        assert record["character_power_snapshot"] == power_snapshot_by_character_id[character_id]
        assert record["stage_attempt_id"] == stage_attempt_id

@pytest.mark.parametrize(
    "party_character_ids",
    [
        [1,],
        [1, 1, 3],
        [1, 2, 3, 4],
    ]
)
def test_build_stage_party_member_records_raises_when_party_is_not_exactly_three_unique_characters(
    party_character_ids
):
    user_character_id_by_character_id = {1 : 101, 2: 102, 3: 103,}
    power_snapshot_by_character_id = {1: 334, 2: 333, 3: 333}

    with pytest.raises(
        ValueError,
        match="party_character_ids must contain exactly 3 unique characters"
    ):
        build_stage_party_member_records(
            stage_attempt_id = 1,
            party_character_ids=party_character_ids,
            user_character_id_by_character_id=user_character_id_by_character_id,
            power_snapshot_by_character_id=power_snapshot_by_character_id
        )

def test_build_stage_party_member_records_raises_when_user_character_id_is_missing():
    stage_attempt_id = 1
    party_character_ids = [1, 2, 999]
    user_character_id_by_character_id = {1 : 101, 2: 102, 3: 103,}
    power_snapshot_by_character_id = {1: 334, 2: 333, 999: 333}

    with pytest.raises(
        ValueError,
        match="user_character_id is missing for party characters",
    ):
        build_stage_party_member_records(
            stage_attempt_id=stage_attempt_id,
            party_character_ids=party_character_ids,
            user_character_id_by_character_id=user_character_id_by_character_id,
            power_snapshot_by_character_id=power_snapshot_by_character_id,
        )

def test_build_stage_party_member_records_raises_when_power_snapshot_is_missing():
    stage_attempt_id = 1
    party_character_ids = [1, 2, 999]
    user_character_id_by_character_id = {1 : 101, 2: 102, 999: 103,}
    power_snapshot_by_character_id = {1: 334, 2: 333, 3: 333}

    with pytest.raises(
        ValueError,
        match="power snapshot is missing for party characters",
    ):
        build_stage_party_member_records(
            stage_attempt_id=stage_attempt_id,
            party_character_ids=party_character_ids,
            user_character_id_by_character_id=user_character_id_by_character_id,
            power_snapshot_by_character_id=power_snapshot_by_character_id,
        )

def test_build_stage_party_member_records_allows_extra_lookup_keys():
    stage_attempt_id = 1
    party_character_ids = [1, 3, 2]
    user_character_id_by_character_id = {
        1 : 101, 2: 102, 3: 103, 4: 104, 5: 105
    }
    power_snapshot_by_character_id = {
        1: 334, 2: 333, 3: 333, 4: 333, 5: 333
    }

    result = build_stage_party_member_records(
        stage_attempt_id=stage_attempt_id,
        party_character_ids=party_character_ids,
        user_character_id_by_character_id=user_character_id_by_character_id,
        power_snapshot_by_character_id=power_snapshot_by_character_id,
    )

    assert len(result) == 3
    assert [101, 103, 102] == [value["user_character_id"] for value in result]

def test_build_stage_party_member_records_does_not_modify_inputs():
    stage_attempt_id = 1
    party_character_ids = [1, 3, 2]
    party_character_ids_copy = party_character_ids.copy()

    user_character_id_by_character_id = {
        1 : 101, 2: 102, 3: 103,
    }
    user_character_id_by_character_id_copy = user_character_id_by_character_id.copy()

    power_snapshot_by_character_id = {
        1: 334, 2: 333, 3: 333,
    }
    power_snapshot_by_character_id_copy = power_snapshot_by_character_id.copy()

    build_stage_party_member_records(
        stage_attempt_id=stage_attempt_id,
        party_character_ids=party_character_ids,
        user_character_id_by_character_id=user_character_id_by_character_id,
        power_snapshot_by_character_id=power_snapshot_by_character_id,
    )

    assert party_character_ids == party_character_ids_copy
    assert user_character_id_by_character_id == user_character_id_by_character_id_copy
    assert power_snapshot_by_character_id == power_snapshot_by_character_id_copy

def test_select_initial_party_character_ids_returns_all_when_exactly_three_unique():
    owned_character_ids = [1, 2, 3]
    rng = random.Random(42)

    result = select_initial_party_character_ids(
        owned_character_ids=owned_character_ids,
        rng=rng,
    )

    assert result == owned_character_ids

def test_select_initial_party_character_ids_selects_three_unique_characters():
    owned_character_ids = [1, 2, 3, 4]
    rng = random.Random(42)

    result = select_initial_party_character_ids(
        owned_character_ids=owned_character_ids,
        rng=rng,
    )

    assert len(result) == 3
    assert len(set(result)) == 3
    assert set(result).issubset(set(owned_character_ids))


@pytest.mark.parametrize(
    "owned_character_ids",
    [
        [],
        [1],
        [1, 2],
        [1, 1, 2]
    ]
)
def test_select_initial_party_character_ids_raises_when_fewer_than_three_unique_characters(
    owned_character_ids
):

    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="owned_character_ids must contain at least 3 unique characters"
    ):
        select_initial_party_character_ids(
            owned_character_ids=owned_character_ids,
            rng=rng,
        )


def test_select_initial_party_character_ids_is_reproducible_with_same_seed():
    owned_character_ids = [1, 2, 3, 4]
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    result1 = select_initial_party_character_ids(
        owned_character_ids=owned_character_ids,
        rng=rng1,
    )

    result2 = select_initial_party_character_ids(
        owned_character_ids=owned_character_ids,
        rng=rng2,
    )

    assert result1 == result2


def test_generate_initial_stage_party_member_records_generates_three_records_per_attempt():
    stage_attempt_ids = [1001, 1002]

    stage_attempt_histories = [
        {
            "stage_id": 1,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 10, 12, 0),
            "ended_at": datetime(2026, 3, 10, 12, 2),
            "user_power_snapshot": 999,
            "recommended_power_snapshot": 950,
            "stamina_spent": 0,
        },
        {
            "stage_id": 2,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 20, 12, 0),
            "ended_at": datetime(2026, 3, 20, 12, 2),
            "user_power_snapshot": 1001,
            "recommended_power_snapshot": 1000,
            "stamina_spent": 0,
        },
    ]

    owned_character_ids = [1, 2, 3, 4, 5]

    acquired_at_by_id = {
        1: datetime(2026, 1, 1),
        2: datetime(2026, 1, 10),
        3: datetime(2026, 2, 1),
        4: datetime(2026, 3, 15),
        5: datetime(2026, 4, 1),
    }

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
        3: 103,
        4: 104,
        5: 105,
    }

    rng = random.Random(42)


    result = generate_initial_stage_party_member_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_attempt_histories=stage_attempt_histories,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        user_character_id_by_character_id=user_character_id_by_character_id,
        rng=rng,
    )

    assert len(result) == len(stage_attempt_histories) * 3

def test_generate_initial_stage_party_member_records_matches_stage_attempt_ids_to_histories_by_position():
    stage_attempt_ids = [1001, 1002]

    stage_attempt_histories = [
        {
            "stage_id": 1,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 10, 12, 0),
            "ended_at": datetime(2026, 3, 10, 12, 2),
            "user_power_snapshot": 999,
            "recommended_power_snapshot": 950,
            "stamina_spent": 0,
        },
        {
            "stage_id": 2,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 20, 12, 0),
            "ended_at": datetime(2026, 3, 20, 12, 2),
            "user_power_snapshot": 1001,
            "recommended_power_snapshot": 1000,
            "stamina_spent": 0,
        },
    ]

    owned_character_ids = [1, 2, 3, 4, 5]

    acquired_at_by_id = {
        1: datetime(2026, 1, 1),
        2: datetime(2026, 1, 10),
        3: datetime(2026, 2, 1),
        4: datetime(2026, 3, 15),
        5: datetime(2026, 4, 1),
    }

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
        3: 103,
        4: 104,
        5: 105,
    }

    rng = random.Random(42)

    result = generate_initial_stage_party_member_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_attempt_histories=stage_attempt_histories,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        user_character_id_by_character_id=user_character_id_by_character_id,
        rng=rng,
    )

    first_attempt_power = sum(
        record["character_power_snapshot"]
        for record in result
        if record["stage_attempt_id"] == 1001
    )

    second_attempt_power = sum(
        record["character_power_snapshot"]
        for record in result
        if record["stage_attempt_id"] == 1002
    )

    assert first_attempt_power == 999
    assert second_attempt_power == 1001

def test_generate_initial_stage_party_member_records_uses_only_characters_owned_at_attempt_time():
    stage_attempt_ids = [1001, 1002]

    stage_attempt_histories = [
        {
            "stage_id": 1,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 10, 12, 0),
            "ended_at": datetime(2026, 3, 10, 12, 2),
            "user_power_snapshot": 999,
            "recommended_power_snapshot": 950,
            "stamina_spent": 0,
        },
        {
            "stage_id": 2,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 20, 12, 0),
            "ended_at": datetime(2026, 3, 20, 12, 2),
            "user_power_snapshot": 1001,
            "recommended_power_snapshot": 1000,
            "stamina_spent": 0,
        },
    ]

    owned_character_ids = [1, 2, 3, 4, 5]

    acquired_at_by_id = {
        1: datetime(2026, 1, 1),
        2: datetime(2026, 1, 10),
        3: datetime(2026, 2, 1),
        4: datetime(2026, 3, 15),
        5: datetime(2026, 4, 1),
    }

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
        3: 103,
        4: 104,
        5: 105,
    }

    rng = random.Random(42)

    result = generate_initial_stage_party_member_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_attempt_histories=stage_attempt_histories,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        user_character_id_by_character_id=user_character_id_by_character_id,
        rng=rng,
    )

    first_attempt_user_character_ids = [
        record["user_character_id"]
        for record in result
        if record["stage_attempt_id"] == 1001
    ]

    second_attempt_user_character_ids = [
        record["user_character_id"]
        for record in result
        if record["stage_attempt_id"] == 1002
    ]

    assert set(first_attempt_user_character_ids).issubset([101, 102, 103])
    assert set(second_attempt_user_character_ids).issubset([101, 102, 103, 104])


def test_generate_initial_stage_party_member_records_returns_empty_list_for_empty_inputs():
    stage_attempt_ids = []

    stage_attempt_histories = []

    owned_character_ids = [1, 2, 3, 4, 5]

    acquired_at_by_id = {
        1: datetime(2026, 1, 1),
        2: datetime(2026, 1, 10),
        3: datetime(2026, 2, 1),
        4: datetime(2026, 3, 15),
        5: datetime(2026, 4, 1),
    }

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
        3: 103,
        4: 104,
        5: 105,
    }

    rng = random.Random(42)

    result = generate_initial_stage_party_member_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_attempt_histories=stage_attempt_histories,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        user_character_id_by_character_id=user_character_id_by_character_id,
        rng=rng,
    )

    assert result == []


@pytest.mark.parametrize(
    ("stage_attempt_ids", "stage_attempt_histories"),
    [
        (
            [1001, 1002, 1003],
            [
                {
                    "stage_id": 1,
                    "attempt_number": 1,
                    "is_first_attempt": True,
                    "result": "win",
                    "attempted_at": datetime(2026, 3, 10, 12, 0),
                    "ended_at": datetime(2026, 3, 10, 12, 2),
                    "user_power_snapshot": 999,
                    "recommended_power_snapshot": 950,
                    "stamina_spent": 0,
                },
                {
                    "stage_id": 2,
                    "attempt_number": 1,
                    "is_first_attempt": True,
                    "result": "win",
                    "attempted_at": datetime(2026, 3, 20, 12, 0),
                    "ended_at": datetime(2026, 3, 20, 12, 2),
                    "user_power_snapshot": 1001,
                    "recommended_power_snapshot": 1000,
                    "stamina_spent": 0,
                },
            ]
        ),
        (
            [1001, 1002],
            [
                {
                    "stage_id": 1,
                    "attempt_number": 1,
                    "is_first_attempt": True,
                    "result": "win",
                    "attempted_at": datetime(2026, 3, 10, 12, 0),
                    "ended_at": datetime(2026, 3, 10, 12, 2),
                    "user_power_snapshot": 999,
                    "recommended_power_snapshot": 950,
                    "stamina_spent": 0,
                },
                {
                    "stage_id": 2,
                    "attempt_number": 1,
                    "is_first_attempt": True,
                    "result": "win",
                    "attempted_at": datetime(2026, 3, 20, 12, 0),
                    "ended_at": datetime(2026, 3, 20, 12, 2),
                    "user_power_snapshot": 1001,
                    "recommended_power_snapshot": 1000,
                    "stamina_spent": 0,
                },
                {
                    "stage_id": 3,
                    "attempt_number": 1,
                    "is_first_attempt": True,
                    "result": "win",
                    "attempted_at": datetime(2026, 3, 30, 12, 0),
                    "ended_at": datetime(2026, 3, 30, 12, 2),
                    "user_power_snapshot": 1003,
                    "recommended_power_snapshot": 1000,
                    "stamina_spent": 0,
                },
            ]
        ),
    ]
)
def test_generate_initial_stage_party_member_records_raises_when_attempt_ids_and_histories_lengths_differ(
    stage_attempt_ids,
    stage_attempt_histories
):
    owned_character_ids = [1, 2, 3, 4, 5]

    acquired_at_by_id = {
        1: datetime(2026, 1, 1),
        2: datetime(2026, 1, 10),
        3: datetime(2026, 2, 1),
        4: datetime(2026, 3, 15),
        5: datetime(2026, 4, 1),
    }

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
        3: 103,
        4: 104,
        5: 105,
    }

    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="stage_attempt_ids and stage_attempt_histories must have the same length"
    ):
        generate_initial_stage_party_member_records(
            stage_attempt_ids=stage_attempt_ids,
            stage_attempt_histories=stage_attempt_histories,
            owned_character_ids=owned_character_ids,
            acquired_at_by_id=acquired_at_by_id,
            user_character_id_by_character_id=user_character_id_by_character_id,
            rng=rng,
        )

def test_generate_initial_stage_party_member_records_does_not_modify_inputs():
    stage_attempt_ids = [1001, 1002]
    original_stage_attempt_ids = stage_attempt_ids.copy()

    stage_attempt_histories = [
        {
            "stage_id": 1,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 10, 12, 0),
            "ended_at": datetime(2026, 3, 10, 12, 2),
            "user_power_snapshot": 999,
            "recommended_power_snapshot": 950,
            "stamina_spent": 0,
        },
        {
            "stage_id": 2,
            "attempt_number": 1,
            "is_first_attempt": True,
            "result": "win",
            "attempted_at": datetime(2026, 3, 20, 12, 0),
            "ended_at": datetime(2026, 3, 20, 12, 2),
            "user_power_snapshot": 1001,
            "recommended_power_snapshot": 1000,
            "stamina_spent": 0,
        },
    ]
    original_stage_attempt_histories = copy.deepcopy(stage_attempt_histories)

    owned_character_ids = [1, 2, 3, 4, 5]
    original_owned_character_ids = owned_character_ids.copy()

    acquired_at_by_id = {
        1: datetime(2026, 1, 1),
        2: datetime(2026, 1, 10),
        3: datetime(2026, 2, 1),
        4: datetime(2026, 3, 15),
        5: datetime(2026, 4, 1),
    }
    original_acquired_at_by_id = acquired_at_by_id.copy()

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
        3: 103,
        4: 104,
        5: 105,
    }
    original_user_character_id_by_character_id = (
        user_character_id_by_character_id.copy()
    )

    rng = random.Random(42)

    generate_initial_stage_party_member_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_attempt_histories=stage_attempt_histories,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        user_character_id_by_character_id=user_character_id_by_character_id,
        rng=rng,
    )

    assert stage_attempt_ids == original_stage_attempt_ids
    assert stage_attempt_histories == original_stage_attempt_histories
    assert owned_character_ids == original_owned_character_ids
    assert acquired_at_by_id == original_acquired_at_by_id
    assert (
        user_character_id_by_character_id
        == original_user_character_id_by_character_id
    )


def test_generate_stage_session_party_uses_normal_party_when_adena_is_not_eligible():
    session_started_at = datetime(2026, 9, 28, 12, 0)
    power_contribution_by_character_id = {
        1: 310,
        2: 420,
        3: 530,
        4: 640,
    }
    rng = MagicMock()
    rng.sample.return_value = [1, 2, 3]

    party_character_ids, power_snapshot, has_adena_bonus = (
        generate_stage_session_party(
            player_type="normal",
            owned_character_ids=[1, 2, 3, 4],
            session_started_at=session_started_at,
            acquired_at_by_character_id={
                1: session_started_at - timedelta(days=3),
                2: session_started_at - timedelta(days=2),
                3: session_started_at,
                4: session_started_at + timedelta(seconds=1),
            },
            power_contribution_by_character_id=power_contribution_by_character_id,
            adena_character_id=4,
            rng=rng,
        )
    )

    assert party_character_ids == [1, 2, 3]
    assert power_snapshot == {1: 310, 2: 420, 3: 530}
    assert has_adena_bonus is False
    assert len(party_character_ids) == len(set(party_character_ids)) == 3
    rng.random.assert_not_called()
    rng.sample.assert_called_once_with([1, 2, 3], k=3)
    rng.shuffle.assert_called_once_with(party_character_ids)
    assert power_contribution_by_character_id == {
        1: 310,
        2: 420,
        3: 530,
        4: 640,
    }


def test_generate_stage_session_party_forces_adena_with_two_normal_candidates():
    session_started_at = datetime(2026, 9, 28, 12, 0)
    rng = MagicMock()

    def reverse_party(party_character_ids):
        party_character_ids.reverse()

    rng.shuffle.side_effect = reverse_party

    party_character_ids, power_snapshot, has_adena_bonus = (
        generate_stage_session_party(
            player_type="light",
            owned_character_ids=[10, 20, 30],
            session_started_at=session_started_at,
            acquired_at_by_character_id={
                10: session_started_at,
                20: session_started_at,
                30: session_started_at,
            },
            power_contribution_by_character_id={10: 100, 20: 200, 30: 300},
            adena_character_id=10,
            rng=rng,
        )
    )

    assert party_character_ids == [30, 20, 10]
    assert power_snapshot == {10: 100, 20: 200, 30: 300}
    assert has_adena_bonus is True
    assert len(party_character_ids) == len(set(party_character_ids)) == 3
    rng.random.assert_not_called()
    rng.sample.assert_not_called()


@pytest.mark.parametrize(
    ("player_type", "selection_probability"),
    [
        ("light", 0.70),
        ("normal", 0.85),
        ("hardcore", 0.95),
        ("churn_risk", 0.65),
    ],
)
def test_generate_stage_session_party_includes_adena_when_probability_succeeds(
    player_type,
    selection_probability,
):
    session_started_at = datetime(2026, 9, 28, 12, 0)
    rng = MagicMock()
    rng.random.return_value = selection_probability - 0.01
    rng.sample.return_value = [2, 3]

    party_character_ids, power_snapshot, has_adena_bonus = (
        generate_stage_session_party(
            player_type=player_type,
            owned_character_ids=[1, 2, 3, 4],
            session_started_at=session_started_at,
            acquired_at_by_character_id={
                1: session_started_at,
                2: session_started_at,
                3: session_started_at,
                4: session_started_at,
            },
            power_contribution_by_character_id={
                1: 110,
                2: 220,
                3: 330,
                4: 440,
            },
            adena_character_id=1,
            rng=rng,
        )
    )

    assert ADENA_PARTY_SELECTION_PROBABILITIES[player_type] == selection_probability
    assert set(party_character_ids) == {1, 2, 3}
    assert power_snapshot == {1: 110, 2: 220, 3: 330}
    assert has_adena_bonus is True
    assert len(party_character_ids) == len(set(party_character_ids)) == 3
    rng.sample.assert_called_once_with([2, 3, 4], k=2)
    rng.shuffle.assert_called_once_with(party_character_ids)


@pytest.mark.parametrize(
    ("player_type", "selection_probability"),
    [
        ("light", 0.70),
        ("normal", 0.85),
        ("hardcore", 0.95),
        ("churn_risk", 0.65),
    ],
)
def test_generate_stage_session_party_excludes_adena_when_probability_fails(
    player_type,
    selection_probability,
):
    session_started_at = datetime(2026, 9, 28, 12, 0)
    rng = MagicMock()
    rng.random.return_value = selection_probability
    rng.sample.return_value = [2, 3, 4]

    party_character_ids, power_snapshot, has_adena_bonus = (
        generate_stage_session_party(
            player_type=player_type,
            owned_character_ids=[1, 2, 3, 4],
            session_started_at=session_started_at,
            acquired_at_by_character_id={
                1: session_started_at,
                2: session_started_at,
                3: session_started_at,
                4: session_started_at,
            },
            power_contribution_by_character_id={
                1: 110,
                2: 220,
                3: 330,
                4: 440,
            },
            adena_character_id=1,
            rng=rng,
        )
    )

    assert ADENA_PARTY_SELECTION_PROBABILITIES[player_type] == selection_probability
    assert set(party_character_ids) == {2, 3, 4}
    assert power_snapshot == {2: 220, 3: 330, 4: 440}
    assert has_adena_bonus is False
    assert len(party_character_ids) == len(set(party_character_ids)) == 3
    rng.sample.assert_called_once_with([2, 3, 4], k=3)
    rng.shuffle.assert_called_once_with(party_character_ids)


def test_generate_stage_session_party_rejects_unsupported_player_type():
    session_started_at = datetime(2026, 9, 28, 12, 0)

    with pytest.raises(ValueError, match="unsupported player_type: unknown"):
        generate_stage_session_party(
            player_type="unknown",
            owned_character_ids=[1, 2, 3],
            session_started_at=session_started_at,
            acquired_at_by_character_id={
                1: session_started_at,
                2: session_started_at,
                3: session_started_at,
            },
            power_contribution_by_character_id={1: 100, 2: 200, 3: 300},
            adena_character_id=1,
            rng=random.Random(42),
        )


@pytest.mark.parametrize(
    "party_character_ids",
    [
        [1, 2],
        [1, 2, 3, 4],
        [1, 1, 2],
    ],
)
def test_select_growth_retry_character_id_rejects_invalid_party(
    party_character_ids,
):
    with pytest.raises(
        ValueError,
        match="party_character_ids must contain exactly 3 unique characters",
    ):
        select_growth_retry_character_id(
            party_character_ids=party_character_ids,
            rng=random.Random(42),
        )


def test_select_growth_retry_character_id_returns_party_member():
    party_character_ids = [10, 20, 30]

    result = select_growth_retry_character_id(
        party_character_ids=party_character_ids,
        rng=random.Random(42),
    )

    assert result in party_character_ids


def test_select_growth_retry_character_id_uses_only_eligible_party_members():
    rng = MagicMock()
    rng.choice.return_value = 20

    result = select_growth_retry_character_id(
        party_character_ids=[10, 20, 30],
        eligible_character_ids=[20],
        rng=rng,
    )

    assert result == 20
    rng.choice.assert_called_once_with([20])


def test_apply_growth_retry_to_character_power_returns_updated_copy():
    original_power = {1: 100, 2: 200, 3: 300}

    first_update = apply_growth_retry_to_character_power(
        power_contribution_by_character_id=original_power,
        character_id=2,
        growth_power_gain=25,
    )
    second_update = apply_growth_retry_to_character_power(
        power_contribution_by_character_id=first_update,
        character_id=2,
        growth_power_gain=15,
    )

    assert original_power == {1: 100, 2: 200, 3: 300}
    assert first_update == {1: 100, 2: 225, 3: 300}
    assert second_update == {1: 100, 2: 240, 3: 300}


@pytest.mark.parametrize(
    ("character_id", "growth_power_gain", "expected_message"),
    [
        (999, 10, "character_id is missing"),
        (1, 0, "growth_power_gain must be greater than 0"),
        (1, -1, "growth_power_gain must be greater than 0"),
    ],
)
def test_apply_growth_retry_to_character_power_rejects_invalid_input(
    character_id,
    growth_power_gain,
    expected_message,
):
    with pytest.raises(ValueError, match=expected_message):
        apply_growth_retry_to_character_power(
            power_contribution_by_character_id={1: 100},
            character_id=character_id,
            growth_power_gain=growth_power_gain,
        )


def test_stage_session_generation_result_exposes_all_fields():
    player_state = PlayerSimulationState(
        current_stage_id=1,
        cleared_stage_ids=[],
        attempt_counts_by_stage_id={},
        current_stamina=10,
        user_power=600,
        current_gold=0,
        current_growth_material=0,
        account_exp_total=0,
        account_level=1,
    )
    result = StageSessionGenerationResult(
        stage_attempt_records=[{"stage_id": 1}],
        updated_player_state=player_state,
        party_power_snapshots=[{1: 100, 2: 200, 3: 300}],
        growth_retry_records=[
            {
                "character_id": 1,
                "growth_type": "character_level",
                "gold_cost": 1000,
                "growth_material_cost": 30,
                "power_delta": 10,
                "occurred_at": datetime(2026, 9, 28, 12, 1),
            }
        ],
        updated_power_contribution_by_character_id={1: 110, 2: 200, 3: 300},
        updated_breakthrough_level_by_character_id={1: 0, 2: 0, 3: 0},
        stage_reward_records=[
            {
                "attempt_index": 0,
                "reward_gold": 10,
                "reward_growth_material": 2,
                "occurred_at": datetime(2026, 9, 28, 12, 1),
            }
        ],
    )

    assert result.stage_attempt_records == [{"stage_id": 1}]
    assert result.updated_player_state is player_state
    assert result.party_power_snapshots == [{1: 100, 2: 200, 3: 300}]
    assert result.growth_retry_records[0]["growth_type"] == "character_level"
    assert result.growth_retry_records[0]["power_delta"] == 10
    assert result.updated_power_contribution_by_character_id[1] == 110
    assert result.updated_breakthrough_level_by_character_id[1] == 0
    assert result.stage_reward_records[0]["attempt_index"] == 0


def test_generate_stage_attempts_for_session_accumulates_character_growth(
    monkeypatch,
):
    stage_id = 10
    session_started_at = datetime(2026, 9, 28, 12, 0)
    attempt_end_times = [
        session_started_at + timedelta(minutes=1),
        session_started_at + timedelta(minutes=2),
        session_started_at + timedelta(minutes=3),
    ]
    attempt_records = [
        {
            "stage_id": stage_id,
            "result": result,
            "ended_at": ended_at,
            "stamina_spent": 0,
        }
        for result, ended_at in zip(
            ["loss", "loss", "win"],
            attempt_end_times,
        )
    ]
    player_state = PlayerSimulationState(
        current_stage_id=stage_id,
        cleared_stage_ids=[],
        attempt_counts_by_stage_id={},
        current_stamina=0,
        user_power=600,
        current_gold=2200,
        current_growth_material=80,
        account_exp_total=0,
        account_level=1,
    )
    initial_power = {101: 100, 102: 200, 103: 300}
    initial_breakthrough_levels = {101: 0, 102: 2, 103: 6}

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=3),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        MagicMock(side_effect=[(record, False) for record in attempt_records]),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_post_loss_action",
        MagicMock(side_effect=["growth_retry", "growth_retry"]),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_growth_type",
        MagicMock(side_effect=["character_level", "skill_upgrade"]),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_growth_power_gain",
        MagicMock(side_effect=[10, 20]),
    )
    select_growth_target = MagicMock(side_effect=[101, 102])
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_growth_retry_character_id",
        select_growth_target,
    )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_started_at + timedelta(hours=1),
        player_state=player_state,
        stage_configs_by_id={
            stage_id: _stage_config(
                stage_id=stage_id,
                stage_order=1,
                base_recommended_power=600,
                retry_stamina_cost=20,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=[101, 102, 103],
        power_contribution_by_character_id=initial_power,
        breakthrough_level_by_character_id=initial_breakthrough_levels,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=random.Random(42),
    )

    assert isinstance(result, StageSessionGenerationResult)
    assert len(result.stage_attempt_records) == len(result.party_power_snapshots) == 3
    assert result.party_power_snapshots == [
        {101: 100, 102: 200, 103: 300},
        {101: 110, 102: 200, 103: 300},
        {101: 110, 102: 220, 103: 300},
    ]
    assert result.growth_retry_records == [
        {
            "character_id": 101,
            "growth_type": "character_level",
            "gold_cost": 1000,
            "growth_material_cost": 30,
            "power_delta": 10,
            "occurred_at": attempt_end_times[0],
        },
        {
            "character_id": 102,
            "growth_type": "skill_upgrade",
            "gold_cost": 1200,
            "growth_material_cost": 50,
            "power_delta": 20,
            "occurred_at": attempt_end_times[1],
        },
    ]
    assert result.updated_power_contribution_by_character_id == {
        101: 110,
        102: 220,
        103: 300,
    }
    assert result.updated_player_state.user_power == 630
    assert result.updated_breakthrough_level_by_character_id == {
        101: 0,
        102: 2,
        103: 6,
    }
    assert initial_power == {101: 100, 102: 200, 103: 300}
    assert initial_breakthrough_levels == {101: 0, 102: 2, 103: 6}
    assert player_state.user_power == 600
    assert player_state.attempt_counts_by_stage_id == {}
    assert all(
        call.kwargs["party_character_ids"] == [101, 102, 103]
        for call in select_growth_target.call_args_list
    )


def _run_growth_retry_scenario(
    monkeypatch,
    breakthrough_levels,
    growth_count,
    rng,
    growth_types=None,
    growth_power_gains=None,
    growth_character_ids=None,
    current_gold=10000,
    current_growth_material=1000,
    force_growth_retry=True,
):
    stage_id = 10
    session_started_at = datetime(2026, 9, 28, 12, 0)
    attempt_end_times = [
        session_started_at + timedelta(minutes=attempt_number)
        for attempt_number in range(1, growth_count + 2)
    ]
    attempt_records = [
        {
            "stage_id": stage_id,
            "result": "loss" if index < growth_count else "win",
            "ended_at": ended_at,
            "stamina_spent": 0,
        }
        for index, ended_at in enumerate(attempt_end_times)
    ]
    initial_power = {101: 100, 102: 200, 103: 300}

    monkeypatch.setattr(
        stage_attempt_generator,
        "determine_stage_attempt_count",
        MagicMock(return_value=growth_count + 1),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "should_attempt_new_stage",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "select_stage_id_for_attempt",
        MagicMock(return_value=stage_id),
    )
    monkeypatch.setattr(
        stage_attempt_generator,
        "generate_stage_attempt_record",
        MagicMock(side_effect=[(record, False) for record in attempt_records]),
    )
    if force_growth_retry:
        monkeypatch.setattr(
            stage_attempt_generator,
            "determine_post_loss_action",
            MagicMock(side_effect=["growth_retry"] * growth_count),
        )

    if growth_types is not None:
        monkeypatch.setattr(
            stage_attempt_generator,
            "select_growth_type",
            MagicMock(side_effect=growth_types),
        )

    if growth_power_gains is not None:
        monkeypatch.setattr(
            stage_attempt_generator,
            "determine_growth_power_gain",
            MagicMock(side_effect=growth_power_gains),
        )

    if growth_character_ids is not None:
        monkeypatch.setattr(
            stage_attempt_generator,
            "select_growth_retry_character_id",
            MagicMock(side_effect=growth_character_ids),
        )

    result = generate_stage_attempts_for_session(
        session_id=1,
        player_type="normal",
        session_started_at=session_started_at,
        session_ended_at=session_started_at + timedelta(hours=1),
        player_state=PlayerSimulationState(
            current_stage_id=stage_id,
            cleared_stage_ids=[],
            attempt_counts_by_stage_id={},
            current_stamina=0,
            user_power=600,
            current_gold=current_gold,
            current_growth_material=current_growth_material,
            account_exp_total=0,
            account_level=1,
        ),
        stage_configs_by_id={
            stage_id: _stage_config(
                stage_id=stage_id,
                stage_order=1,
                base_recommended_power=600,
                retry_stamina_cost=20,
            )
        },
        required_exp_by_level=DEFAULT_REQUIRED_EXP_BY_LEVEL,
        party_character_ids=[101, 102, 103],
        power_contribution_by_character_id=initial_power,
        breakthrough_level_by_character_id=breakthrough_levels,
        has_adena_bonus=False,
        interrupted_attempt_number=None,
        rng=rng,
    )

    return result, initial_power, attempt_end_times


@pytest.mark.parametrize("growth_type, random_value", [
    ("character_level", 0.0),
    ("equipment_upgrade", 0.999999),
    ("skill_upgrade", 0.999999),
    ("rarity_upgrade", 0.999999),
])
def test_growth_retry_regular_types_preserve_breakthrough_level(monkeypatch, growth_type, random_value):
    rng = MagicMock()
    rng.random.return_value = random_value
    power_gain = GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type][0]
    rng.randint.return_value = power_gain
    # Max breakthrough never prevents regular growth of this character.
    rng.choice.return_value = 103
    levels = {101: 0, 102: 2, 103: MAX_BREAKTHROUGH_LEVEL}
    costs = GROWTH_RESOURCE_COSTS[growth_type]
    # Exact budgets filter the candidates; the target is the last affordable type.
    result, initial_power, end_times = _run_growth_retry_scenario(
        monkeypatch=monkeypatch, breakthrough_levels=levels,
        growth_count=1, rng=rng,
        current_gold=costs["gold"], current_growth_material=costs["growth_material"],
    )
    assert result.growth_retry_records == [{
        "character_id": 103, "growth_type": growth_type,
        "gold_cost": costs["gold"], "growth_material_cost": costs["growth_material"],
        "power_delta": power_gain, "occurred_at": end_times[0],
    }]
    assert result.updated_breakthrough_level_by_character_id == levels
    assert levels == {101: 0, 102: 2, 103: MAX_BREAKTHROUGH_LEVEL}
    assert initial_power == {101: 100, 102: 200, 103: 300}
    assert result.updated_power_contribution_by_character_id == {
        101: 100, 102: 200, 103: 300 + power_gain,
    }
    assert result.party_power_snapshots[1] == result.updated_power_contribution_by_character_id
    assert result.updated_player_state.user_power == 600 + power_gain
    assert result.updated_player_state.current_gold == 0
    assert result.updated_player_state.current_growth_material == 0
    rng.choice.assert_called_once_with([101, 102, 103])
    rng.randint.assert_called_once_with(*GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type])


def test_consecutive_regular_growth_retries_preserve_breakthrough_level(monkeypatch):
    levels = {101: 4, 102: MAX_BREAKTHROUGH_LEVEL, 103: MAX_BREAKTHROUGH_LEVEL}
    result, _, end_times = _run_growth_retry_scenario(
        monkeypatch=monkeypatch, breakthrough_levels=levels,
        growth_count=2, rng=random.Random(42),
        growth_types=["character_level", "equipment_upgrade"],
        growth_power_gains=[20, 40], growth_character_ids=[101, 101],
        current_gold=2500, current_growth_material=70,
    )
    assert result.growth_retry_records == [
        {"character_id": 101, "growth_type": "character_level", "power_delta": 20,
         "gold_cost": 1000, "growth_material_cost": 30, "occurred_at": end_times[0]},
        {"character_id": 101, "growth_type": "equipment_upgrade", "power_delta": 40,
         "gold_cost": 1500, "growth_material_cost": 40, "occurred_at": end_times[1]},
    ]
    assert result.updated_breakthrough_level_by_character_id == levels
    assert levels[101] == 4
    assert result.updated_power_contribution_by_character_id == {101: 160, 102: 200, 103: 300}
    assert result.updated_player_state.user_power == 660
    assert result.updated_player_state.current_gold == 0
    assert result.updated_player_state.current_growth_material == 0


def test_growth_retry_allows_regular_growth_when_all_party_members_are_max_breakthrough(
    monkeypatch,
):
    rng = MagicMock()
    rng.random.return_value = 0.999999
    rng.choice.return_value = 101
    initial_breakthrough_levels = {
        character_id: MAX_BREAKTHROUGH_LEVEL
        for character_id in DEFAULT_PARTY_CHARACTER_IDS
    }

    result, _, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch,
        breakthrough_levels=initial_breakthrough_levels,
        growth_count=1,
        rng=rng,
        growth_power_gains=[200],
    )

    assert result.growth_retry_records[0]["growth_type"] == "rarity_upgrade"
    assert "breakthrough_level_before" not in result.growth_retry_records[0]
    assert result.updated_breakthrough_level_by_character_id == (
        initial_breakthrough_levels
    )
    rng.random.assert_called_once_with()
    rng.choice.assert_called_once_with(DEFAULT_PARTY_CHARACTER_IDS)


def test_growth_retry_state_is_deterministic_with_same_seed(
    monkeypatch,
):
    initial_breakthrough_levels = {101: 0, 102: 1, 103: 2}

    result1, _, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch,
        breakthrough_levels=initial_breakthrough_levels,
        growth_count=1,
        rng=random.Random(2),
    )
    result2, _, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch,
        breakthrough_levels=initial_breakthrough_levels,
        growth_count=1,
        rng=random.Random(2),
    )

    assert result1.growth_retry_records == result2.growth_retry_records
    assert result1.growth_retry_records[0]["growth_type"] == "rarity_upgrade"
    assert result1.updated_breakthrough_level_by_character_id == initial_breakthrough_levels
    assert (
        result1.updated_breakthrough_level_by_character_id
        == result2.updated_breakthrough_level_by_character_id
    )
    assert (
        result1.updated_power_contribution_by_character_id
        == result2.updated_power_contribution_by_character_id
    )
    assert result1.updated_player_state.user_power == (
        result2.updated_player_state.user_power
    )


@pytest.mark.parametrize("growth_type", list(GROWTH_RESOURCE_COSTS))
def test_growth_retry_charges_configured_cost_and_records_metadata(monkeypatch, growth_type):
    costs = GROWTH_RESOURCE_COSTS[growth_type]
    result, initial_power, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch,
        breakthrough_levels={101: 0, 102: 0, 103: 0},
        growth_count=1,
        rng=random.Random(42),
        growth_types=[growth_type],
        growth_power_gains=[50],
        growth_character_ids=[101],
        current_gold=costs["gold"],
        current_growth_material=costs["growth_material"],
    )

    record = result.growth_retry_records[0]
    assert record["gold_cost"] == costs["gold"]
    assert record["growth_material_cost"] == costs["growth_material"]
    assert result.updated_player_state.current_gold == 0
    assert result.updated_player_state.current_growth_material == 0
    assert result.updated_player_state.user_power == 650
    assert result.updated_power_contribution_by_character_id[101] == 150
    assert initial_power[101] == 100


@pytest.mark.parametrize("gold, material", [(0, 0), (999, 1000), (10000, 29)])
@pytest.mark.parametrize("breakthrough_level", [0, MAX_BREAKTHROUGH_LEVEL])
def test_growth_retry_unavailable_with_insufficient_resources(
    monkeypatch, gold, material, breakthrough_level,
):
    select_action = MagicMock(wraps=stage_attempt_generator.determine_post_loss_action)
    select_growth = MagicMock(wraps=stage_attempt_generator.select_growth_type)
    monkeypatch.setattr(stage_attempt_generator, "determine_post_loss_action", select_action)
    monkeypatch.setattr(stage_attempt_generator, "select_growth_type", select_growth)
    rng = MagicMock()
    rng.random.return_value = 0.5

    result, _, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch,
        breakthrough_levels={character_id: breakthrough_level for character_id in [101, 102, 103]},
        growth_count=1,
        rng=rng,
        current_gold=gold,
        current_growth_material=material,
        force_growth_retry=False,
    )

    probabilities = select_action.call_args.kwargs["action_probabilities"]
    assert probabilities["growth_retry"] == 0
    assert sum(probabilities.values()) == pytest.approx(1)
    select_growth.assert_not_called()
    assert result.growth_retry_records == []
    assert result.updated_player_state.current_gold == gold
    assert result.updated_player_state.current_growth_material == material
    assert result.updated_player_state.user_power == 600


@pytest.mark.parametrize("random_value", [0.0, 0.4, 0.999999])
def test_growth_retry_selects_only_affordable_general_growth(monkeypatch, random_value):
    rng = MagicMock()
    rng.random.return_value = random_value
    rng.choice.return_value = 101
    rng.randint.return_value = 20
    result, _, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch,
        breakthrough_levels={101: MAX_BREAKTHROUGH_LEVEL,
                             102: MAX_BREAKTHROUGH_LEVEL,
                             103: MAX_BREAKTHROUGH_LEVEL},
        growth_count=1,
        rng=rng,
        current_gold=1000,
        current_growth_material=30,
    )

    assert result.growth_retry_records[0]["growth_type"] == "character_level"
    assert result.updated_player_state.current_gold == 0
    assert result.updated_player_state.current_growth_material == 0


def test_growth_retry_rechecks_balances_after_each_cost(monkeypatch):
    select_action = MagicMock(wraps=stage_attempt_generator.determine_post_loss_action)
    monkeypatch.setattr(stage_attempt_generator, "determine_post_loss_action", select_action)
    rng = MagicMock()
    rng.random.side_effect = [0.5, 0.0, 0.5]
    rng.choice.return_value = 101
    rng.randint.return_value = 20
    result, _, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch,
        breakthrough_levels={101: MAX_BREAKTHROUGH_LEVEL,
                             102: MAX_BREAKTHROUGH_LEVEL,
                             103: MAX_BREAKTHROUGH_LEVEL},
        growth_count=2,
        rng=rng,
        current_gold=1000,
        current_growth_material=30,
        force_growth_retry=False,
    )

    assert len(result.growth_retry_records) == 1
    assert result.growth_retry_records[0]["growth_type"] == "character_level"
    assert select_action.call_args_list[0].kwargs["action_probabilities"]["growth_retry"] > 0
    assert select_action.call_args_list[1].kwargs["action_probabilities"]["growth_retry"] == 0
    assert result.updated_player_state.current_gold == 0
    assert result.updated_player_state.current_growth_material == 0


@pytest.mark.parametrize("gold, material", [(0, 0), (500, 12)])
def test_growth_retry_unavailable_without_budget_regardless_of_breakthrough_levels(monkeypatch, gold, material):
    select_action = MagicMock(wraps=stage_attempt_generator.determine_post_loss_action)
    select_growth = MagicMock(wraps=stage_attempt_generator.select_growth_type)
    monkeypatch.setattr(stage_attempt_generator, "determine_post_loss_action", select_action)
    monkeypatch.setattr(stage_attempt_generator, "select_growth_type", select_growth)
    rng = MagicMock()
    rng.random.return_value = 0.5
    levels = {101: 0, 102: MAX_BREAKTHROUGH_LEVEL, 103: MAX_BREAKTHROUGH_LEVEL}
    result, _, _ = _run_growth_retry_scenario(
        monkeypatch=monkeypatch, breakthrough_levels=levels,
        growth_count=1, rng=rng, current_gold=gold, current_growth_material=material,
        force_growth_retry=False,
    )
    probabilities = select_action.call_args.kwargs["action_probabilities"]
    assert probabilities["growth_retry"] == 0
    assert sum(probabilities.values()) == pytest.approx(1)
    select_growth.assert_not_called()
    assert result.growth_retry_records == []
    assert result.updated_breakthrough_level_by_character_id == levels
    assert result.updated_player_state.current_gold == gold
    assert result.updated_player_state.current_growth_material == material
    assert result.updated_player_state.user_power == 600


def test_select_growth_type_preserves_relative_probabilities_of_affordable_types():
    rng = MagicMock()
    # character_level : skill_upgrade = 0.45 : 0.15
    rng.random.side_effect = [0.749999, 0.75]
    kwargs = {"rng": rng,
              "available_growth_types": {"character_level", "skill_upgrade"}}
    assert select_growth_type(**kwargs) == "character_level"
    assert select_growth_type(**kwargs) == "skill_upgrade"


def test_select_growth_type_rejects_empty_candidates_before_using_rng():
    rng = MagicMock()
    with pytest.raises(ValueError, match="at least one growth type must be available"):
        select_growth_type(rng=rng, available_growth_types=set())
    rng.random.assert_not_called()


@pytest.mark.parametrize("platform, version, stage_id, sampled, expected_crash", [
    ("ios", 2, 3, .17, True), ("ios", 2, 3, .18, False),
    ("android", 2, 3, .009, True), ("ios", 4, 3, .009, True),
    ("ios", 2, 1, .009, True), ("ios", 2, 1, .01, False),
])
def test_stage_attempt_samples_incident_or_baseline_before_battle_result(
    monkeypatch, platform, version, stage_id, sampled, expected_crash,
):
    start = datetime(2026, 9, 30, 12, tzinfo=GAME_TIMEZONE)
    rule = dict(starts_at=start - timedelta(days=1), ends_at=start + timedelta(days=1),
                target_platform="ios", target_version_id=2, target_stage_id=3,
                parameter_config={"baseline_crash_probability": .01,
                                  "incident_crash_probability": .18})
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_attempt_duration", MagicMock(return_value=60))
    monkeypatch.setattr(stage_attempt_generator, "generate_stage_attempt_timing",
                        MagicMock(return_value=(start, start + timedelta(seconds=60))))
    battle = MagicMock(return_value="win")
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_battle_result", battle)
    rng = MagicMock(spec=random.Random)
    rng.random.return_value = sampled
    result, crash = generate_stage_attempt_record(
        session_id=1, stage_id=stage_id, earliest_attempted_at=start,
        session_ended_at=start + timedelta(hours=1), user_power=1000,
        recommended_power=1000, previous_attempt_count=1, has_cleared_stage=True,
        retry_stamina_cost=20, has_adena_bonus=False, current_stamina=100,
        is_interrupted=False, rng=rng, platform=platform, game_version_id=version,
        incident_rule=rule,
    )
    assert crash is expected_crash
    assert result["result"] == ("interrupted" if expected_crash else "win")
    assert result["stamina_spent"] == (0 if expected_crash else 20)
    assert result["ended_at"] == start + timedelta(seconds=60)
    rng.random.assert_called_once_with()
    if expected_crash:
        battle.assert_not_called()
    else:
        battle.assert_called_once_with(win_probability=.7, rng=rng)


def test_manual_interrupted_attempt_is_not_a_crash_and_does_not_sample_crash(monkeypatch):
    start = datetime(2026, 9, 30, 12, tzinfo=GAME_TIMEZONE)
    crash_draw = MagicMock(return_value=True)
    monkeypatch.setattr(stage_attempt_generator, "should_generate_crash", crash_draw)
    result, crash = generate_stage_attempt_record(
        session_id=1, stage_id=3, earliest_attempted_at=start,
        session_ended_at=start + timedelta(hours=1), user_power=1000,
        recommended_power=1000, previous_attempt_count=1, has_cleared_stage=True,
        retry_stamina_cost=20, has_adena_bonus=False, current_stamina=100,
        is_interrupted=True, rng=random.Random(42), platform="ios", game_version_id=2,
        incident_rule={},
    )
    assert result["result"] == "interrupted"
    assert result["stamina_spent"] == 0
    assert crash is False
    crash_draw.assert_not_called()


@pytest.mark.parametrize("crash_index", [0, 1, 2])
def test_stage_session_stops_at_crash_and_retains_prior_rewards(monkeypatch, crash_index):
    start = datetime(2026, 9, 30, 12, tzinfo=GAME_TIMEZONE)
    attempts = [dict(stage_id=3, result="interrupted" if index == crash_index else "win",
                     attempted_at=start + timedelta(minutes=index),
                     ended_at=start + timedelta(minutes=index + 1), stamina_spent=0)
                for index in range(crash_index + 1)]
    generate = MagicMock(side_effect=[(row, index == crash_index) for index, row in enumerate(attempts)])
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_attempt_count", MagicMock(return_value=5))
    monkeypatch.setattr(stage_attempt_generator, "select_stage_id_for_attempt", MagicMock(return_value=3))
    monkeypatch.setattr(stage_attempt_generator, "should_attempt_new_stage", MagicMock(return_value=True))
    monkeypatch.setattr(stage_attempt_generator, "generate_stage_attempt_record", generate)
    state = PlayerSimulationState(current_stage_id=3, cleared_stage_ids=[],
        attempt_counts_by_stage_id={}, current_stamina=100, user_power=900,
        current_gold=1000, current_growth_material=100, account_exp_total=0, account_level=1)
    result = generate_stage_attempts_for_session(
        session_id=1, player_type="normal", session_started_at=start,
        session_ended_at=start + timedelta(hours=1), player_state=state,
        stage_configs_by_id={3: _stage_config(stage_id=3, stage_order=1)},
        required_exp_by_level={1: 0, 2: 10000}, party_character_ids=[1, 2, 3],
        power_contribution_by_character_id={1: 300, 2: 300, 3: 300},
        breakthrough_level_by_character_id={1: 0, 2: 0, 3: 0},
        has_adena_bonus=False, interrupted_attempt_number=None, rng=random.Random(42),
        platform="ios", game_version_id=2, incident_rule={},
    )
    assert result.crash_attempt_index == crash_index
    assert result.stage_attempt_records == attempts
    assert len(result.party_power_snapshots) == crash_index + 1
    assert generate.call_count == crash_index + 1
    assert [row["attempt_index"] for row in result.stage_reward_records] == list(range(crash_index))
    assert result.growth_retry_records == []


@pytest.mark.parametrize(
    ("base_win_probability", "enemy_attack_multiplier", "expected"),
    [
        (0.7, 1.25, 0.65116279),
        (0.7, 1.0, 0.7),
        (0.0, 1.25, 0.0),
        (1.0, 1.25, 1.0),
    ]
)
def test_apply_enemy_attack_win_probability_modifier_returns_expected_probability(
    base_win_probability,
    enemy_attack_multiplier,
    expected
):
    result = apply_enemy_attack_win_probability_modifier(
        base_win_probability=base_win_probability,
        enemy_attack_multiplier=enemy_attack_multiplier,
    )

    assert result == pytest.approx(expected)
    


@pytest.mark.parametrize(
    ("base_win_probability", "enemy_attack_multiplier", "error"),
    [
        (-0.1, 1.0, "base_win_probability must be between 0 and 1"),
        (1.1, 1.0, "base_win_probability must be between 0 and 1"),
        (0.8, 0.0, "enemy_attack_multiplier must be greater than 0"),
        (0.8, -1.0, "enemy_attack_multiplier must be greater than 0"),
    ]
)
def test_apply_enemy_attack_win_probability_modifier_rejects_invalid_input(
    base_win_probability,
    enemy_attack_multiplier,
    error,
):
    with pytest.raises(
        ValueError,
        match=error
    ):
        apply_enemy_attack_win_probability_modifier(
            base_win_probability=base_win_probability,
            enemy_attack_multiplier=enemy_attack_multiplier,
        )
