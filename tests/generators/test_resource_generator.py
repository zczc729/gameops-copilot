import random
from datetime import date, datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

import src.generators.resource_generator as resource_generator
from src.generation_config import (
    INITIAL_STAMINA_BALANCE_RANGES,
    MAX_STAMINA,
)
from src.generators.resource_generator import (
    determine_daily_mission_gacha_ticket_reward,
    generate_daily_mission_completed_at,
    generate_initial_resource_balances,
    should_complete_daily_mission,
    determine_daily_stamina_recovery_amount,
)
from src.models.stage_models import StageConfig

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")


def make_stage_config(
    stage_id: int = 1,
    repeat_clear_gold: int = 1000,
    repeat_clear_material: int = 30,
) -> StageConfig:
    return StageConfig(
        stage_id=stage_id,
        stage_order=stage_id,
        base_recommended_power=1000,
        first_clear_gold=3000,
        repeat_clear_gold=repeat_clear_gold,
        first_clear_material=120,
        repeat_clear_material=repeat_clear_material,
        account_exp=100,
        retry_stamina_cost=20,
    )


@pytest.mark.parametrize(
    "player_type",
    [
        "light",
        "normal",
        "hardcore",
        "churn_risk",
    ],
)
def test_generate_initial_resource_balances_returns_valid_stamina_for_player_type(
    player_type,
):
    current_stage_id = 1
    stage_configs_by_id = {
        1: make_stage_config(stage_id=1),
        2: make_stage_config(stage_id=2),
        3: make_stage_config(stage_id=3),
    }
    rng = random.Random(42)

    result = generate_initial_resource_balances(
        current_stage_id=current_stage_id,
        player_type=player_type,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    min_stamina, max_stamina = INITIAL_STAMINA_BALANCE_RANGES[player_type]

    assert min_stamina <= result["stamina"] <= max_stamina
    assert result["stamina"] % 20 == 0


def test_generate_initial_resource_balances_returns_required_resources():
    current_stage_id = 1
    player_type = "normal"
    stage_configs_by_id = {
        1: make_stage_config(stage_id=1),
        2: make_stage_config(stage_id=2),
        3: make_stage_config(stage_id=3),
    }
    rng = random.Random(42)

    result = generate_initial_resource_balances(
        current_stage_id=current_stage_id,
        player_type=player_type,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    expected_resource_types = {
        "gold",
        "growth_material",
        "stamina",
        "gacha_ticket",
    }

    assert set(result.keys()) == expected_resource_types
    assert all(value >= 0 for value in result.values())
    assert result["gacha_ticket"] == 1


def test_generate_initial_resource_balances_uses_growth_cost_and_repeat_reward():
    rng = Mock(spec=random.Random)

    rng.choice.return_value = 180

    rng.randint.side_effect = [
        3,  # growth_reserve_count
        2,  # repeat_reward_buffer_count
    ]

    rng.choices.return_value = [
        "character_level",
        "equipment_upgrade",
        "rarity_upgrade",
    ]

    current_stage_id = 1
    player_type = "normal"
    stage_configs_by_id = {
        1: make_stage_config(stage_id=1),
        2: make_stage_config(stage_id=2),
        3: make_stage_config(stage_id=3),
    }

    result = generate_initial_resource_balances(
        current_stage_id=current_stage_id,
        player_type=player_type,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    assert result["stamina"] == 180
    assert result["gold"] == 9500
    assert result["growth_material"] == 310
    assert result["gacha_ticket"] == 1
    assert [mock_call[0] for mock_call in rng.mock_calls] == [
        "choice",
        "randint",
        "choices",
        "randint",
    ]


def test_generate_initial_resource_balances_is_reproducible_with_same_seed():
    current_stage_id = 1
    player_type = "normal"
    stage_configs_by_id = {
        1: make_stage_config(stage_id=1),
        2: make_stage_config(stage_id=2),
        3: make_stage_config(stage_id=3),
    }
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    result1 = generate_initial_resource_balances(
        current_stage_id=current_stage_id,
        player_type=player_type,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng1,
    )
    result2 = generate_initial_resource_balances(
        current_stage_id=current_stage_id,
        player_type=player_type,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng2,
    )

    assert result1 == result2


@pytest.mark.parametrize(
    ("player_type", "expect"),
    [
        ("light", False),
        ("normal", True),
        ("hardcore", True),
        ("churn_risk", False),
    ]
)
def test_should_complete_daily_mission_returns_expected_result_by_player_type(
    player_type,
    expect,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.7

    result = should_complete_daily_mission(
        player_type=player_type,
        rng=rng,
    )

    assert result == expect

def test_should_complete_daily_mission_returns_false_when_random_equals_probability():
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.88

    result = should_complete_daily_mission(
        player_type="normal",
        rng=rng
    )

    assert result == False

def test_should_complete_daily_mission_raises_for_unsupported_player_type():
    with pytest.raises(
        ValueError,
        match="unsupported player type for daily mission completion: unknown"
    ):
        should_complete_daily_mission(
            player_type="unknown",
            rng=random.Random(42)
        )


def test_determine_daily_mission_gacha_ticket_reward_returns_one_when_mission_completed(
    monkeypatch,
):
    player_type = "normal"
    rng = Mock(spec=random.Random)

    mock_should_complete_daily_mission = Mock(
        return_value = True
    )

    monkeypatch.setattr(
        resource_generator,
        "should_complete_daily_mission",
        mock_should_complete_daily_mission,
    )

    result = determine_daily_mission_gacha_ticket_reward(
        player_type=player_type,
        rng=rng,
    )

    assert result == 1
    mock_should_complete_daily_mission.assert_called_once_with(
        player_type=player_type,
        rng=rng,
    )

def test_determine_daily_mission_gacha_ticket_reward_returns_zero_when_mission_not_completed(
    monkeypatch,
):
    player_type = "normal"
    rng = Mock(spec=random.Random)

    mock_should_complete_daily_mission = Mock(
        return_value = False
    )

    monkeypatch.setattr(
        resource_generator,
        "should_complete_daily_mission",
        mock_should_complete_daily_mission,
    )

    result = determine_daily_mission_gacha_ticket_reward(
        player_type=player_type,
        rng=rng,
    )

    assert result == 0
    mock_should_complete_daily_mission.assert_called_once_with(
        player_type=player_type,
        rng=rng,
    )


def test_generate_daily_mission_completed_at_returns_time_inside_selected_session():
    mission_date = date(2026, 9, 23)
    session_time_ranges = [
        (datetime(2026, 9, 23, 15, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 15, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 23, 16, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 16, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 23, 17, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 17, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 24, 15, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 24, 15, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 24, 18, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 24, 18, 3, 0, tzinfo=GAME_TIMEZONE)),
    ]

    rng = Mock(spec=random.Random)
    rng.choice.return_value = session_time_ranges[1]
    rng.randint.return_value = 30

    result = generate_daily_mission_completed_at(
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        rng=rng,
    )

    assert result == datetime(2026, 9, 23, 16, 0, 30, tzinfo=GAME_TIMEZONE)
    rng.randint.assert_called_once_with(0, 179)

def test_generate_daily_mission_completed_at_clips_session_crossing_midnight():
    mission_date = date(2026, 9, 23)
    session_time_ranges = [
        (datetime(2026, 9, 23, 23, 59, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 24, 0, 3, 0, tzinfo=GAME_TIMEZONE)),
    ]
    rng = Mock(spec=random.Random)
    expected_range = (
        datetime(2026, 9, 23, 23, 59, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 24, 0, 0, 0, tzinfo=GAME_TIMEZONE),
    )
    rng.choice.return_value = expected_range
    rng.randint.return_value = 30

    result = generate_daily_mission_completed_at(
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        rng=rng,
    )

    rng.choice.assert_called_once_with([expected_range])
    rng.randint.assert_called_once_with(0, 59)

    assert datetime(2026, 9, 23, 0, 0, 0, tzinfo=GAME_TIMEZONE) <= result < datetime(2026, 9, 24, 0, 0, 0, tzinfo=GAME_TIMEZONE)

def test_generate_daily_mission_completed_at_ignores_sessions_outside_mission_date():
    mission_date = date(2026, 9, 23)
    session_time_ranges = [
        (datetime(2026, 9, 23, 15, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 15, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 23, 16, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 16, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 23, 17, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 17, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 24, 15, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 24, 15, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 24, 18, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 24, 18, 3, 0, tzinfo=GAME_TIMEZONE)),
    ]

    rng = Mock(spec=random.Random)
    rng.choice.return_value = session_time_ranges[1]
    rng.randint.return_value = 30

    result = generate_daily_mission_completed_at(
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        rng=rng,
    )

    rng.choice.assert_called_once_with(
        [
            (datetime(2026, 9, 23, 15, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 15, 3, 0, tzinfo=GAME_TIMEZONE)),
            (datetime(2026, 9, 23, 16, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 16, 3, 0, tzinfo=GAME_TIMEZONE)),
            (datetime(2026, 9, 23, 17, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 17, 3, 0, tzinfo=GAME_TIMEZONE)),
        ]
    )

def test_generate_daily_mission_completed_at_raises_when_session_time_ranges_empty():
    mission_date = date(2026, 9, 23)
    session_time_ranges = []
    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="session_time_ranges must not be empty"
    ):
        generate_daily_mission_completed_at(
            mission_date=mission_date,
            session_time_ranges=session_time_ranges,
            rng=rng,
        )

def test_generate_daily_mission_completed_at_raises_when_no_session_overlaps_mission_date():
    mission_date = date(2026, 9, 30)
    session_time_ranges = [
        (datetime(2026, 9, 23, 15, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 15, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 23, 16, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 16, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 23, 17, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 23, 17, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 24, 15, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 24, 15, 3, 0, tzinfo=GAME_TIMEZONE)),
        (datetime(2026, 9, 24, 18, 0, 0, tzinfo=GAME_TIMEZONE), datetime(2026, 9, 24, 18, 3, 0, tzinfo=GAME_TIMEZONE)),
    ]
    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="no session time range overlaps mission_date"
    ):
        generate_daily_mission_completed_at(
            mission_date=mission_date,
            session_time_ranges=session_time_ranges,
            rng=rng,
        )

@pytest.mark.parametrize(
    ("current_stamina", "expect"),
    [
        (0, 20),
        (220, 20),
        (230, 10),
        (239, 1),
        (240, 0),
    ]
)
def test_determine_daily_stamina_recovery_amount_returns_expected_amount(
    current_stamina,
    expect
):
    result = determine_daily_stamina_recovery_amount(
        current_stamina=current_stamina,
    )

    assert result == expect

@pytest.mark.parametrize(
    "current_stamina", [-1, 250]
)
def test_determine_daily_stamina_recovery_amount_raises_for_invalid_stamina(
    current_stamina
):
    with pytest.raises(
        ValueError,
        match=f"current_stamina must be between 0 and {MAX_STAMINA}"
    ):
        determine_daily_stamina_recovery_amount(
            current_stamina=current_stamina,
        )
