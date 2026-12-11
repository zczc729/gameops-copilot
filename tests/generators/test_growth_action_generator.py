import random
from datetime import datetime
from unittest.mock import Mock, call, patch

import pytest

from src.generators import growth_action_generator
from src.generation_config import (
    DAILY_GROWTH_ACTION_PROBABILITIES,
    GROWTH_ACTION_LOSS_BONUS_PROBABILITIES,
    GROWTH_ACTION_TYPE_PROBABILITIES,
    GROWTH_ACTION_POWER_INCREASE_RANGES,
    GROWTH_RESOURCE_COSTS,
)

from src.generators.growth_action_generator import (
    should_generate_daily_growth_action,
    determine_growth_action_type,
    determine_growth_action_power_increase,
    select_growth_action_user_character_id,
    determine_growth_action_resource_cost,
    can_afford_growth_action,
    generate_daily_growth_action,
    generate_daily_growth_session_and_occurred_at,
)


@pytest.mark.parametrize(
    ("has_current_stage_loss", "random_value", "expect_value"),
    [
        (False, 0.34, True),
        (False, 0.35, False),
        (True, 0.44, True),
        (True, 0.45, False),
    ]
)
def test_should_generate_daily_growth_action_uses_expected_probability(
    has_current_stage_loss,
    random_value,
    expect_value,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = random_value

    result = should_generate_daily_growth_action(
        player_type="light",
        has_current_stage_loss=has_current_stage_loss,
        rng=rng,
    )

    assert result == expect_value
    rng.random.assert_called_once_with()

def test_should_generate_daily_growth_action_caps_probability_at_one():
    rng = Mock(spec=random.Random)
    rng.random.return_value = 1.0

    result = should_generate_daily_growth_action(
        player_type="hardcore",
        has_current_stage_loss=True,
        rng=rng,
    )

    assert result is False

def test_should_generate_daily_growth_action_rejects_unsupported_player_type():
    with pytest.raises(
        ValueError,
        match="unsupported player_type: unknown",
    ):
        should_generate_daily_growth_action(
            player_type="unknown",
            has_current_stage_loss=True,
            rng=random.Random(42),
        )

def test_determine_growth_action_type_uses_configured_probabilities():
    rng = Mock(spec=random.Random)
    rng.choices.return_value = ["skill_upgrade"]

    result = determine_growth_action_type(
        rng=rng,
    )

    rng.choices.assert_called_once_with(
        population=list(GROWTH_ACTION_TYPE_PROBABILITIES.keys()),
        weights=list(GROWTH_ACTION_TYPE_PROBABILITIES.values()),
        k=1,
    )

    assert result == "skill_upgrade"


@pytest.mark.parametrize(
    ("growth_type", "random_value"),
    [
        ("character_level", 30),
        ("equipment_upgrade", 60),
        ("skill_upgrade", 50),
        ("rarity_upgrade", 200),
    ]
)
def test_determine_growth_action_power_increase_uses_expected_range(
    growth_type,
    random_value,
):
    rng = Mock(spec=random.Random)
    rng.randint.return_value = random_value
    min_power, max_power = GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type]

    result = determine_growth_action_power_increase(
        growth_type=growth_type,
        rng=rng,
    )
    rng.randint.assert_called_once_with(min_power, max_power)

    assert result == random_value

@pytest.mark.parametrize("growth_type", ["unknown", "breakthrough"])
def test_determine_growth_action_power_increase_rejects_unsupported_growth_type(
    growth_type,
):
    rng = Mock(spec=random.Random)
    with pytest.raises(
        ValueError,
        match=f"unsupported growth_type: {growth_type}"
    ):
        determine_growth_action_power_increase(
            growth_type=growth_type,
            rng=rng,
        )
    rng.randint.assert_not_called()

def test_select_growth_action_user_character_id_returns_selected_character():
    user_character_ids = [1, 2, 3, 4, 5]

    rng = Mock(spec=random.Random)
    rng.choice.return_value = 1

    result = select_growth_action_user_character_id(
        user_character_ids=user_character_ids,
        rng=rng,
    )

    assert result == 1
    rng.choice.assert_called_once_with(user_character_ids)

def test_select_growth_action_user_character_id_rejects_empty_character_ids():
    with pytest.raises(
        ValueError,
        match="user_character_ids must not be empty"
    ):
        select_growth_action_user_character_id(
            user_character_ids=[],
            rng=random.Random(42)
        )

@pytest.mark.parametrize(
    ("growth_type"),
    [
        "character_level", "equipment_upgrade", "skill_upgrade", "rarity_upgrade"
    ]
)
def test_determine_growth_action_resource_cost_returns_configured_cost(
    growth_type
):
    result = determine_growth_action_resource_cost(
        growth_type=growth_type,
    )

    assert result[0] == GROWTH_RESOURCE_COSTS[growth_type]["gold"]
    assert result[1] == GROWTH_RESOURCE_COSTS[growth_type]["growth_material"]

@pytest.mark.parametrize("growth_type", ["unknown", "breakthrough"])
def test_determine_growth_action_resource_cost_rejects_unsupported_growth_type(
    growth_type,
):
    with pytest.raises(
        ValueError,
        match=f"unsupported growth_type: {growth_type}"
    ):
        determine_growth_action_resource_cost(
            growth_type=growth_type,
        )

@pytest.mark.parametrize(
    ("current_gold", "current_growth_material", "expect"),
    [
        (1000, 100, True),
        (100, 100, False),
        (1000, 10, False),
        (100, 10, False),
        (1000, 30, True),
    ]
)
def test_can_afford_growth_action_returns_expected_result(
    current_gold,
    current_growth_material,
    expect,
):
    result = can_afford_growth_action(
        growth_type="character_level",
        current_gold=current_gold,
        current_growth_material=current_growth_material,
    )

    assert result == expect

def test_can_afford_growth_action_rejects_unsupported_growth_type():
    with pytest.raises(
        ValueError,
        match="unsupported growth_type: unknown"
    ):
        can_afford_growth_action(
            growth_type="unknown",
            current_gold=1000,
            current_growth_material=1000,
        )

@patch(
    "src.generators.growth_action_generator.determine_growth_action_power_increase"
)
@patch(
    "src.generators.growth_action_generator.select_growth_action_user_character_id"
)
@patch(
    "src.generators.growth_action_generator.can_afford_growth_action"
)
@patch(
    "src.generators.growth_action_generator.determine_growth_action_resource_cost"
)
@patch(
    "src.generators.growth_action_generator.determine_growth_action_type"
)
@patch(
    "src.generators.growth_action_generator.should_generate_daily_growth_action"
)
def test_generate_daily_growth_action_returns_none_when_action_not_generated(
    mock_should_generate_daily_growth_action,
    mock_determine_growth_action_type,
    mock_determine_growth_action_resource_cost,
    mock_can_afford_growth_action,
    mock_select_growth_action_user_character_id,
    mock_determine_growth_action_power_increase,
):
    rng = Mock(spec=random.Random)

    mock_should_generate_daily_growth_action.return_value = False

    result = generate_daily_growth_action(
        player_type="normal",
        has_current_stage_loss=False,
        current_gold=10000,
        current_growth_material=1000,
        user_character_ids=[1, 2, 3],
        occurred_at=datetime(2026, 9, 25, 12, 0),
        rng=rng,
    )

    assert result is None

    mock_should_generate_daily_growth_action.assert_called_once_with(
        player_type="normal",
        has_current_stage_loss=False,
        rng=rng,
    )
    mock_determine_growth_action_type.assert_not_called()
    mock_determine_growth_action_resource_cost.assert_not_called()
    mock_can_afford_growth_action.assert_not_called()
    mock_select_growth_action_user_character_id.assert_not_called()
    mock_determine_growth_action_power_increase.assert_not_called()


@patch(
    "src.generators.growth_action_generator.determine_growth_action_power_increase"
)
@patch(
    "src.generators.growth_action_generator.select_growth_action_user_character_id"
)
@patch(
    "src.generators.growth_action_generator.can_afford_growth_action"
)
@patch(
    "src.generators.growth_action_generator.determine_growth_action_resource_cost"
)
@patch(
    "src.generators.growth_action_generator.determine_growth_action_type"
)
@patch(
    "src.generators.growth_action_generator.should_generate_daily_growth_action"
)
def test_generate_daily_growth_action_returns_none_when_resources_are_insufficient(
    mock_should_generate_daily_growth_action,
    mock_determine_growth_action_type,
    mock_determine_growth_action_resource_cost,
    mock_can_afford_growth_action,
    mock_select_growth_action_user_character_id,
    mock_determine_growth_action_power_increase,
):
    rng = Mock(spec=random.Random)

    mock_should_generate_daily_growth_action.return_value = True
    mock_determine_growth_action_type.return_value = "rarity_upgrade"
    mock_determine_growth_action_resource_cost.return_value = (5000, 180)
    mock_can_afford_growth_action.return_value = False

    result = generate_daily_growth_action(
        player_type="normal",
        has_current_stage_loss=True,
        current_gold=1000,
        current_growth_material=50,
        user_character_ids=[1, 2, 3],
        occurred_at=datetime(2026, 9, 25, 12, 0),
        rng=rng,
    )

    assert result is None

    mock_determine_growth_action_type.assert_called_once_with(
        rng=rng,
    )
    mock_determine_growth_action_resource_cost.assert_called_once_with(
        growth_type="rarity_upgrade",
    )
    mock_can_afford_growth_action.assert_called_once_with(
        growth_type="rarity_upgrade",
        current_gold=1000,
        current_growth_material=50,
    )

    mock_select_growth_action_user_character_id.assert_not_called()
    mock_determine_growth_action_power_increase.assert_not_called()


@patch(
    "src.generators.growth_action_generator.determine_growth_action_power_increase"
)
@patch(
    "src.generators.growth_action_generator.select_growth_action_user_character_id"
)
@patch(
    "src.generators.growth_action_generator.can_afford_growth_action"
)
@patch(
    "src.generators.growth_action_generator.determine_growth_action_resource_cost"
)
@patch(
    "src.generators.growth_action_generator.determine_growth_action_type"
)
@patch(
    "src.generators.growth_action_generator.should_generate_daily_growth_action"
)
def test_generate_daily_growth_action_returns_generated_metadata(
    mock_should_generate_daily_growth_action,
    mock_determine_growth_action_type,
    mock_determine_growth_action_resource_cost,
    mock_can_afford_growth_action,
    mock_select_growth_action_user_character_id,
    mock_determine_growth_action_power_increase,
):
    rng = Mock(spec=random.Random)
    occurred_at = datetime(2026, 9, 25, 12, 0)

    mock_should_generate_daily_growth_action.return_value = True
    mock_determine_growth_action_type.return_value = "skill_upgrade"
    mock_determine_growth_action_resource_cost.return_value = (1200, 50)
    mock_can_afford_growth_action.return_value = True
    mock_select_growth_action_user_character_id.return_value = 2
    mock_determine_growth_action_power_increase.return_value = 55

    result = generate_daily_growth_action(
        player_type="normal",
        has_current_stage_loss=True,
        current_gold=10000,
        current_growth_material=1000,
        user_character_ids=[1, 2, 3],
        occurred_at=occurred_at,
        rng=rng,
    )

    assert result == {
        "user_character_id": 2,
        "growth_type": "skill_upgrade",
        "power_delta": 55,
        "gold_cost": 1200,
        "growth_material_cost": 50,
        "occurred_at": occurred_at,
    }

    mock_should_generate_daily_growth_action.assert_called_once_with(
        player_type="normal",
        has_current_stage_loss=True,
        rng=rng,
    )
    mock_determine_growth_action_type.assert_called_once_with(
        rng=rng,
    )
    mock_determine_growth_action_resource_cost.assert_called_once_with(
        growth_type="skill_upgrade",
    )
    mock_can_afford_growth_action.assert_called_once_with(
        growth_type="skill_upgrade",
        current_gold=10000,
        current_growth_material=1000,
    )
    mock_select_growth_action_user_character_id.assert_called_once_with(
        user_character_ids=[1, 2, 3],
        rng=rng,
    )
    mock_determine_growth_action_power_increase.assert_called_once_with(
        growth_type="skill_upgrade",
        rng=rng,
    )


@pytest.mark.parametrize("player_type", list(DAILY_GROWTH_ACTION_PROBABILITIES))
@pytest.mark.parametrize("has_current_stage_loss", [False, True])
def test_daily_growth_probability_uses_config_and_strict_boundary(
    player_type, has_current_stage_loss, monkeypatch,
):
    # Distinct values ensure the function reads config rather than fixed literals.
    monkeypatch.setitem(DAILY_GROWTH_ACTION_PROBABILITIES, player_type, 0.41)
    monkeypatch.setitem(GROWTH_ACTION_LOSS_BONUS_PROBABILITIES, player_type, 0.23)
    threshold = 0.64 if has_current_stage_loss else 0.41
    rng = Mock(spec=random.Random)
    rng.random.side_effect = [threshold - 0.001, threshold]

    assert should_generate_daily_growth_action(
        player_type, has_current_stage_loss, rng,
    ) is True
    assert should_generate_daily_growth_action(
        player_type, has_current_stage_loss, rng,
    ) is False
    assert rng.random.call_args_list == [call(), call()]


@pytest.mark.parametrize("growth_type", list(GROWTH_ACTION_TYPE_PROBABILITIES))
@pytest.mark.parametrize("short_resource", [None, "gold", "growth_material"])
def test_daily_growth_real_helpers_respect_costs_rng_and_input(
    growth_type, short_resource,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.0
    rng.choices.return_value = [growth_type]
    rng.choice.return_value = 22
    min_power, max_power = GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type]
    rng.randint.return_value = max_power
    costs = GROWTH_RESOURCE_COSTS[growth_type].copy()
    balances = costs.copy()
    if short_resource:
        balances[short_resource] -= 1
    character_ids = [33, 22, 11]
    occurred_at = datetime(2026, 9, 25, 12, 0)

    result = generate_daily_growth_action(
        player_type="normal", has_current_stage_loss=True,
        current_gold=balances["gold"],
        current_growth_material=balances["growth_material"],
        user_character_ids=character_ids, occurred_at=occurred_at, rng=rng,
    )

    expected_rng_calls = [
        call.random(),
        call.choices(
            population=list(GROWTH_ACTION_TYPE_PROBABILITIES),
            weights=list(GROWTH_ACTION_TYPE_PROBABILITIES.values()), k=1,
        ),
    ]
    if short_resource:
        assert result is None
    else:
        assert result == {
            "user_character_id": 22, "growth_type": growth_type,
            "power_delta": max_power, "gold_cost": costs["gold"],
            "growth_material_cost": costs["growth_material"],
            "occurred_at": occurred_at,
        }
        assert result["occurred_at"] is occurred_at
        expected_rng_calls.extend([call.choice(character_ids), call.randint(min_power, max_power)])
    assert rng.mock_calls == expected_rng_calls
    assert character_ids == [33, 22, 11]
    assert GROWTH_RESOURCE_COSTS[growth_type] == costs


def test_daily_growth_rejects_empty_characters_before_power_rng():
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.0
    rng.choices.return_value = ["character_level"]

    with pytest.raises(ValueError, match="user_character_ids must not be empty"):
        generate_daily_growth_action(
            player_type="normal", has_current_stage_loss=False,
            current_gold=10000, current_growth_material=1000,
            user_character_ids=[], occurred_at=datetime(2026, 9, 25), rng=rng,
        )

    rng.choice.assert_not_called()
    rng.randint.assert_not_called()


def test_daily_growth_config_matches_regular_growth_rules():
    assert DAILY_GROWTH_ACTION_PROBABILITIES == {
        "light": 0.35, "normal": 0.65, "hardcore": 0.88, "churn_risk": 0.28,
    }
    assert GROWTH_ACTION_LOSS_BONUS_PROBABILITIES == {
        "light": 0.10, "normal": 0.20, "hardcore": 0.25, "churn_risk": 0.05,
    }
    assert GROWTH_ACTION_TYPE_PROBABILITIES == {
        "character_level": 0.45, "equipment_upgrade": 0.30,
        "skill_upgrade": 0.15, "rarity_upgrade": 0.10,
    }
    assert GROWTH_ACTION_POWER_INCREASE_RANGES == {
        "character_level": (20, 50), "equipment_upgrade": (40, 100),
        "skill_upgrade": (30, 70), "rarity_upgrade": (150, 250),
    }


def test_daily_growth_cost_helpers_read_existing_config(monkeypatch):
    monkeypatch.setitem(
        growth_action_generator.GROWTH_RESOURCE_COSTS,
        "character_level", {"gold": 17, "growth_material": 3},
    )

    assert determine_growth_action_resource_cost("character_level") == (17, 3)
    assert can_afford_growth_action("character_level", 17, 3) is True
    assert can_afford_growth_action("character_level", 16, 3) is False
    assert can_afford_growth_action("character_level", 17, 2) is False


def test_generate_daily_growth_session_and_occurred_at_returns_selected_session():
    session_records = [
        (
            101,
            {
                "started_at": datetime(2026, 9, 25, 10, 0),
                "ended_at": datetime(2026, 9, 25, 10, 30),
            },
        ),
        (
            102,
            {
                "started_at": datetime(2026, 9, 25, 14, 0),
                "ended_at": datetime(2026, 9, 25, 15, 0),
            },
        ),
    ]

    rng = Mock(spec=random.Random)
    rng.choice.return_value = session_records[1]

    result = generate_daily_growth_session_and_occurred_at(
        session_records=session_records,
        rng=rng,
    )

    assert result[0] == 102
    assert result[1] == datetime(2026, 9, 25, 15, 0)
    rng.choice.assert_called_once_with(session_records)


def test_generate_daily_growth_session_and_occurred_at_rejects_empty_session_records():
    with pytest.raises(
        ValueError,
        match="session_records must not be empty",
    ):
        generate_daily_growth_session_and_occurred_at(
            session_records=[],
            rng=random.Random(42),
        )
