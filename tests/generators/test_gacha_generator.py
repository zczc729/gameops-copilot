import random
from datetime import datetime
from unittest.mock import Mock

import pytest

from src.generators import gacha_generator
from src.models.character_models import CharacterConfig
from src.generators.gacha_generator import (
    apply_gacha_acquisition_result,
    apply_gacha_pull_result_to_user_character_state,
    determine_breakthrough_power_increase,
    determine_gacha_acquisition_result,
    determine_gacha_candidate_character_ids,
    determine_gacha_pull_count,
    determine_gacha_ticket_use_count,
    determine_new_gacha_character_power_contribution,
    generate_and_apply_gacha_pull_result,
    generate_gacha_pull_result,
    generate_gacha_pull_results,
    select_gacha_character_id,
    should_use_gacha_ticket,
    generate_gacha_session_and_pulled_at,
)
from src.generation_config import (
    BREAKTHROUGH_POWER_INCREASE_RANGE,
    GACHA_GROUP_WEIGHTS,
    GACHA_TICKET_USE_COUNT_RANGES,
    NEW_GACHA_CHARACTER_POWER_MULTIPLIERS,
)


def make_character_config(
    character_id: int = 1,
    rarity: int = 4,
    released_at: datetime = datetime(2026, 1, 10, 10, 0),
    is_active: bool = True,
    is_pickup: bool = False,
) -> CharacterConfig:
    return CharacterConfig(
        character_id=character_id,
        character_code=f"CHAR_{character_id}",
        name=f"캐릭터{character_id}",
        rarity=rarity,
        role="attack",
        released_at=released_at,
        is_pickup=is_pickup,
        is_active=is_active,
    )


def test_determine_gacha_candidate_character_ids_filters_by_release_and_breakthrough_level(
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        4: make_character_config(
            character_id=4,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        5: make_character_config(
            character_id=5,
            released_at=datetime(2026, 4, 10, 10, 0),
        ),
        6: make_character_config(
            character_id=6,
            released_at=datetime(2026, 4, 10, 10, 0),
        ),
    }

    breakthrough_level_by_character_id = {
        2: 0,
        3: 5,
        4: 6,
        6: 3,
    }

    pulled_at = datetime(2026, 3, 10, 10, 0)

    result = determine_gacha_candidate_character_ids(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        pulled_at=pulled_at,
    )

    assert set(result) == {1, 2, 3}


def test_determine_gacha_candidate_character_ids_includes_character_released_exactly_at_pull_time(
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        4: make_character_config(
            character_id=4,
            released_at=datetime(2026, 3, 10, 10, 0),
        ),
        5: make_character_config(
            character_id=5,
            released_at=datetime(2026, 4, 10, 10, 0),
        ),
        6: make_character_config(
            character_id=6,
            released_at=datetime(2026, 4, 10, 10, 0),
        ),
    }

    breakthrough_level_by_character_id = {
        2: 0,
        3: 5,
        4: 5,
    }

    pulled_at = datetime(2026, 3, 10, 10, 0)

    result = determine_gacha_candidate_character_ids(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        pulled_at=pulled_at,
    )

    assert set(result) == {1, 2, 3, 4}


def test_determine_gacha_candidate_character_ids_excludes_inactive_character():
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
        ),
        4: make_character_config(
            character_id=4,
            released_at=datetime(2026, 1, 10, 10, 0),
            is_active=False,
        ),
        5: make_character_config(
            character_id=5,
            released_at=datetime(2026, 4, 10, 10, 0),
        ),
        6: make_character_config(
            character_id=6,
            released_at=datetime(2026, 4, 10, 10, 0),
        ),
    }

    breakthrough_level_by_character_id = {
        2: 0,
        3: 5,
        4: 5,
        6: 3,
    }

    pulled_at = datetime(2026, 3, 10, 10, 0)

    result = determine_gacha_candidate_character_ids(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        pulled_at=pulled_at,
    )

    assert set(result) == {1, 2, 3}


def test_select_gacha_character_id_selects_character_from_weighted_group():
    candidate_character_ids = [1, 2, 3, 4, 5]

    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        4: make_character_config(
            character_id=4,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
        5: make_character_config(
            character_id=5,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
            is_pickup=True,
        ),
    }

    rng = Mock(spec=random.Random)
    rng.choices.return_value = ["rarity_4"]
    rng.choice.return_value = 3

    result = select_gacha_character_id(
        candidate_character_ids=candidate_character_ids,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    rng.choices.assert_called_once_with(
        population=["rarity_3", "rarity_4", "rarity_5", "pickup_5"],
        weights=[
            GACHA_GROUP_WEIGHTS["rarity_3"],
            GACHA_GROUP_WEIGHTS["rarity_4"],
            GACHA_GROUP_WEIGHTS["rarity_5"],
            GACHA_GROUP_WEIGHTS["pickup_5"],
        ],
        k=1,
    )

    rng.choice.assert_called_once_with([3])

    assert result == 3


def test_select_gacha_character_id_uses_only_groups_with_candidates():
    candidate_character_ids = [1, 4]

    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        4: make_character_config(
            character_id=4,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
        5: make_character_config(
            character_id=5,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
            is_pickup=True,
        ),
    }

    rng = Mock(spec=random.Random)
    rng.choices.return_value = ["rarity_5"]
    rng.choice.return_value = 4

    result = select_gacha_character_id(
        candidate_character_ids=candidate_character_ids,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    rng.choices.assert_called_once_with(
        population=["rarity_3", "rarity_5"],
        weights=[
            GACHA_GROUP_WEIGHTS["rarity_3"],
            GACHA_GROUP_WEIGHTS["rarity_5"],
        ],
        k=1,
    )

    rng.choice.assert_called_once_with([4])

    assert result == 4


def test_select_gacha_character_id_raises_when_no_candidates():
    candidate_character_ids = []

    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
    }

    rng = Mock(spec=random.Random)

    with pytest.raises(
        ValueError,
        match="candidate_character_ids must not be empty",
    ):
        select_gacha_character_id(
            candidate_character_ids=candidate_character_ids,
            characters_by_id=characters_by_id,
            rng=rng,
        )

    rng.choices.assert_not_called()
    rng.choice.assert_not_called()


def test_determine_gacha_acquisition_result_returns_new_character_with_zero_breakthrough():
    character_id = 1
    breakthrough_level_by_character_id = {
        2: 0,
        3: 1,
        4: 1,
        5: 6,
        6: 1,
    }

    result = determine_gacha_acquisition_result(
        character_id=character_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    assert result == (True, 0)

@pytest.mark.parametrize(
    ("character_id", "breakthrough_level_by_character_id"),
    [
        (1, {1: 0}),
        (2, {2: 1}),
        (3, {3: 5}),

    ],
)
def test_determine_gacha_acquisition_result_increments_duplicate_breakthrough(
    character_id,
    breakthrough_level_by_character_id,
):
    result = determine_gacha_acquisition_result(
        character_id=character_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    assert result == (False, breakthrough_level_by_character_id[character_id] + 1)


def test_determine_gacha_acquisition_result_raises_when_character_already_max_breakthrough():
    with pytest.raises(
        ValueError,
        match="cannot increase breakthrough level beyond 6",
    ):
        determine_gacha_acquisition_result(
            character_id=1,
            breakthrough_level_by_character_id={1: 6, 2: 1, 3: 2},
        )

def test_determine_breakthrough_power_increase_returns_zero_for_new_character():
    rng = Mock(spec=random.Random)

    result = determine_breakthrough_power_increase(
        is_new_character=True,
        rng=rng,
    )

    assert result == 0
    rng.randint.assert_not_called()

def test_determine_breakthrough_power_increase_returns_value_within_configured_range():

    rng = random.Random(42)

    result = determine_breakthrough_power_increase(
        is_new_character=False,
        rng=rng,
    )

    assert (
        BREAKTHROUGH_POWER_INCREASE_RANGE[0]
        <= result
        <= BREAKTHROUGH_POWER_INCREASE_RANGE[1]
    )

def test_determine_breakthrough_power_increase_uses_configured_range_for_rng():
    rng = Mock(spec=random.Random)

    determine_breakthrough_power_increase(
        is_new_character=False,
        rng=rng,
    )

    rng.randint.assert_called_once_with(
        BREAKTHROUGH_POWER_INCREASE_RANGE[0],
        BREAKTHROUGH_POWER_INCREASE_RANGE[1],
    )

def test_generate_gacha_pull_result_connects_full_pull_flow(
    monkeypatch,
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
    }

    breakthrough_level_by_character_id = {
        1: 1,
        2: 2,
        3: 3,
    }

    pulled_at = datetime(2026, 3, 10, 12, 0)
    current_user_power = 1000
    rng = random.Random(42)

    mock_determine_candidates = Mock(
        return_value=[1, 2, 3]
    )
    mock_select_character = Mock(
        return_value=3
    )
    mock_determine_acquisition = Mock(
        return_value=(False, 4)
    )
    mock_determine_power = Mock(
        return_value=250
    )

    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_candidate_character_ids",
        mock_determine_candidates,
    )
    monkeypatch.setattr(
        gacha_generator,
        "select_gacha_character_id",
        mock_select_character,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_acquisition_result",
        mock_determine_acquisition,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_breakthrough_power_increase",
        mock_determine_power,
    )

    result = generate_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    mock_determine_candidates.assert_called_once_with(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        pulled_at=pulled_at,
    )

    mock_select_character.assert_called_once_with(
        candidate_character_ids=[1, 2, 3],
        characters_by_id=characters_by_id,
        rng=rng,
    )

    mock_determine_acquisition.assert_called_once_with(
        character_id=3,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    mock_determine_power.assert_called_once_with(
        is_new_character=False,
        rng=rng,
    )

    assert result == {
        "character_id": 3,
        "is_new_character": False,
        "breakthrough_level_after": 4,
        "breakthrough_power_increase": 250,
        "new_character_power_contribution": 0,
    }


def test_generate_gacha_pull_result_passes_same_rng_to_selection_and_power_generation():
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
    }

    breakthrough_level_by_character_id = {
        1: 1,
        2: 2,
        3: 3,
    }

    pulled_at = datetime(2026, 3, 10, 12, 0)
    current_user_power = 1000
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    result1 = generate_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng1,
    )
    result2 = generate_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng2,
    )

    assert result1 == result2

def test_generate_gacha_pull_result_generates_power_for_new_character(
    monkeypatch,
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
    }

    breakthrough_level_by_character_id = {
        2: 2,
        3: 3,
    }

    pulled_at = datetime(2026, 3, 10, 12, 0)
    current_user_power = 1000
    rng = random.Random(42)

    mock_determine_candidates = Mock(
        return_value=[1, 2, 3]
    )
    mock_select_character = Mock(
        return_value=1
    )
    mock_determine_acquisition = Mock(
        return_value=(True, 0)
    )
    mock_determine_power_contribution = Mock(
        return_value=300,
    )

    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_candidate_character_ids",
        mock_determine_candidates,
    )
    monkeypatch.setattr(
        gacha_generator,
        "select_gacha_character_id",
        mock_select_character,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_acquisition_result",
        mock_determine_acquisition,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_new_gacha_character_power_contribution",
        mock_determine_power_contribution,
    )

    result = generate_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    mock_determine_candidates.assert_called_once_with(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        pulled_at=pulled_at,
    )

    mock_select_character.assert_called_once_with(
        candidate_character_ids=[1, 2, 3],
        characters_by_id=characters_by_id,
        rng=rng,
    )

    mock_determine_acquisition.assert_called_once_with(
        character_id=1,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    mock_determine_power_contribution.assert_called_once_with(
        rarity=characters_by_id[1].rarity,
        current_user_power=current_user_power,
        rng=rng,
    )

    assert result["new_character_power_contribution"] == 300

def test_generate_gacha_pull_result_sets_new_character_power_to_zero_for_duplicate(
    monkeypatch,
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
    }

    breakthrough_level_by_character_id = {
        1: 1,
        2: 2,
        3: 3,
    }

    pulled_at = datetime(2026, 3, 10, 12, 0)
    current_user_power = 1000
    rng = random.Random(42)

    mock_determine_candidates = Mock(
        return_value=[1, 2, 3]
    )
    mock_select_character = Mock(
        return_value=1
    )
    mock_determine_acquisition = Mock(
        return_value=(False, 2)
    )
    mock_determine_power = Mock(
        return_value=300
    )
    mock_determine_power_contribution = Mock(
        return_value=0
    )

    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_candidate_character_ids",
        mock_determine_candidates,
    )
    monkeypatch.setattr(
        gacha_generator,
        "select_gacha_character_id",
        mock_select_character,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_acquisition_result",
        mock_determine_acquisition,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_breakthrough_power_increase",
        mock_determine_power,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_new_gacha_character_power_contribution",
        mock_determine_power_contribution,
    )

    result = generate_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    mock_determine_candidates.assert_called_once_with(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        pulled_at=pulled_at,
    )

    mock_select_character.assert_called_once_with(
        candidate_character_ids=[1, 2, 3],
        characters_by_id=characters_by_id,
        rng=rng,
    )

    mock_determine_acquisition.assert_called_once_with(
        character_id=1,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    mock_determine_power.assert_called_once_with(
        is_new_character=False,
        rng=rng,
    )
    mock_determine_power_contribution.assert_not_called()

    assert result["new_character_power_contribution"] == 0




def test_apply_gacha_acquisition_result_adds_new_character_at_zero_breakthrough():
    character_id = 1
    breakthrough_level_after = 0
    breakthrough_level_by_character_id = {
        2: 1,
        3: 2,
    }

    apply_gacha_acquisition_result(
        character_id=character_id,
        breakthrough_level_after=breakthrough_level_after,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    assert breakthrough_level_by_character_id == {
        1: 0,
        2: 1,
        3: 2,
    }

@pytest.mark.parametrize(
    (
        "character_id",
        "breakthrough_level_after",
        "breakthrough_level_by_character_id",
        "expected_breakthrough_levels",
    ),
    [
        (1, 1, {1: 0}, {1: 1}),
        (1, 2, {1: 1}, {1: 2}),
        (1, 3, {1: 2}, {1: 3}),
        (1, 4, {1: 3}, {1: 4}),
        (1, 5, {1: 4}, {1: 5}),
        (1, 6, {1: 5}, {1: 6}),
    ],
)
def test_apply_gacha_acquisition_result_updates_valid_duplicate_breakthrough_transition(
    character_id,
    breakthrough_level_after,
    breakthrough_level_by_character_id,
    expected_breakthrough_levels,
):
    apply_gacha_acquisition_result(
        character_id=character_id,
        breakthrough_level_after=breakthrough_level_after,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    assert breakthrough_level_by_character_id == expected_breakthrough_levels

@pytest.mark.parametrize(
    "breakthrough_level_after",
    [-1, 7],
)
def test_apply_gacha_acquisition_result_raises_for_out_of_range_breakthrough_level(
    breakthrough_level_after,
):
    character_id = 1
    breakthrough_level_by_character_id = {1: 3}

    with pytest.raises(
        ValueError,
        match="breakthrough_level_after must be between 0 and 6",
    ):
        apply_gacha_acquisition_result(
            character_id=character_id,
            breakthrough_level_after=breakthrough_level_after,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        )


def test_apply_gacha_acquisition_result_raises_when_new_character_does_not_start_at_zero():
    character_id = 1
    breakthrough_level_after = 1
    breakthrough_level_by_character_id = {2: 3}

    with pytest.raises(
        ValueError,
        match="new character must start at breakthrough level 0",
    ):
        apply_gacha_acquisition_result(
            character_id=character_id,
            breakthrough_level_after=breakthrough_level_after,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        )

def test_apply_gacha_acquisition_result_raises_when_character_already_max_breakthrough():
    character_id = 1
    breakthrough_level_after = 6
    breakthrough_level_by_character_id = {1: 6}

    with pytest.raises(
        ValueError,
        match="character already reached maximum breakthrough level",
    ):
        apply_gacha_acquisition_result(
            character_id=character_id,
            breakthrough_level_after=breakthrough_level_after,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        )

def test_apply_gacha_acquisition_result_raises_for_invalid_breakthrough_transition():
    character_id = 1
    breakthrough_level_after = 4
    breakthrough_level_by_character_id = {1: 2}

    with pytest.raises(
        ValueError,
        match="invalid breakthrough level transition",
    ):
        apply_gacha_acquisition_result(
            character_id=character_id,
            breakthrough_level_after=breakthrough_level_after,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        )

def test_apply_gacha_pull_result_to_user_character_state_adds_new_character():
    character_id = 1
    is_new_character = True
    breakthrough_level_after = 0
    breakthrough_power_increase = 300
    breakthrough_level_by_character_id = {}
    power_contribution_by_character_id = {}
    new_character_power_contribution = 200

    apply_gacha_pull_result_to_user_character_state(
        character_id=character_id,
        is_new_character=is_new_character,
        breakthrough_level_after=breakthrough_level_after,
        breakthrough_power_increase=breakthrough_power_increase,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        new_character_power_contribution=new_character_power_contribution,
    )

    assert breakthrough_level_by_character_id == {1: 0}
    assert power_contribution_by_character_id == {1: 200}

@pytest.mark.parametrize(
    (
        "breakthrough_level_after",
        "breakthrough_level_by_character_id",
        "power_contribution_by_character_id",
        "expected_breakthrough_levels",
        "expected_power_contributions",
    ),
    [
        (
            1,
            {1: 0},
            {1: 300},
            {1: 1},
            {1: 600},
        ),
        (
            2,
            {1: 1},
            {1: 600},
            {1: 2},
            {1: 900},
        ),
        (
            3,
            {1: 2},
            {1: 900},
            {1: 3},
            {1: 1200},
        ),
        (
            4,
            {1: 3},
            {1: 1200},
            {1: 4},
            {1: 1500},
        ),
        (
            5,
            {1: 4},
            {1: 1500},
            {1: 5},
            {1: 1800},
        ),
        (
            6,
            {1: 5},
            {1: 1800},
            {1: 6},
            {1: 2100},
        ),
    ],
)
def test_apply_gacha_pull_result_to_user_character_state_updates_duplicate_character(
    breakthrough_level_after,
    breakthrough_level_by_character_id,
    power_contribution_by_character_id,
    expected_breakthrough_levels,
    expected_power_contributions,
):
    character_id = 1
    is_new_character = False
    breakthrough_power_increase = 300
    new_character_power_contribution = 200

    apply_gacha_pull_result_to_user_character_state(
        character_id=character_id,
        is_new_character=is_new_character,
        breakthrough_level_after=breakthrough_level_after,
        breakthrough_power_increase=breakthrough_power_increase,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        new_character_power_contribution=new_character_power_contribution,
    )

    assert breakthrough_level_by_character_id == expected_breakthrough_levels
    assert power_contribution_by_character_id == expected_power_contributions

@pytest.mark.parametrize(
    ("breakthrough_level_by_character_id", "power_contribution_by_character_id"),
    [
        ({1: 0}, {}),
        ({}, {1: 0}),
    ],
)
def test_apply_gacha_pull_result_to_user_character_state_raises_when_new_character_already_exists(
    breakthrough_level_by_character_id,
    power_contribution_by_character_id,
):
    character_id = 1
    is_new_character = True
    breakthrough_level_after = 0
    breakthrough_power_increase = 300
    new_character_power_contribution = 200

    with pytest.raises(
        ValueError,
        match="new character must not already exist in user character state",
    ):
        apply_gacha_pull_result_to_user_character_state(
            character_id=character_id,
            is_new_character=is_new_character,
            breakthrough_level_after=breakthrough_level_after,
            breakthrough_power_increase=breakthrough_power_increase,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
            power_contribution_by_character_id=power_contribution_by_character_id,
            new_character_power_contribution=new_character_power_contribution,
        )

@pytest.mark.parametrize(
    ("breakthrough_level_by_character_id", "power_contribution_by_character_id"),
    [
        ({1: 0}, {}),
        ({}, {1: 0}),
    ],
)
def test_apply_gacha_pull_result_to_user_character_state_raises_when_duplicate_state_is_missing(
    breakthrough_level_by_character_id,
    power_contribution_by_character_id,
):
    character_id = 1
    is_new_character = False
    breakthrough_level_after = 0
    breakthrough_power_increase = 300
    new_character_power_contribution = 200

    with pytest.raises(
        ValueError,
        match="duplicate character must exist in all user character state mappings",
    ):
        apply_gacha_pull_result_to_user_character_state(
            character_id=character_id,
            is_new_character=is_new_character,
            breakthrough_level_after=breakthrough_level_after,
            breakthrough_power_increase=breakthrough_power_increase,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
            power_contribution_by_character_id=power_contribution_by_character_id,
            new_character_power_contribution=new_character_power_contribution,
        )

@pytest.mark.parametrize(
    ("rarity", "multiplier"),
    [
        (3, 0.9),
        (4, 1.0),
        (5, 1.15),
    ],
)
def test_determine_new_gacha_character_power_contribution_uses_rarity_multiplier_range(
    rarity,
    multiplier,
):
    rng = Mock(spec=random.Random)
    rng.uniform.return_value = multiplier

    result = determine_new_gacha_character_power_contribution(
        rarity=rarity,
        current_user_power=3000,
        rng=rng,
    )

    rng.uniform.assert_called_once_with(
        NEW_GACHA_CHARACTER_POWER_MULTIPLIERS[rarity][0],
        NEW_GACHA_CHARACTER_POWER_MULTIPLIERS[rarity][1],
    )
    min_multiplier, max_multiplier = NEW_GACHA_CHARACTER_POWER_MULTIPLIERS[rarity]

    assert int(3000 / 3 * min_multiplier) <= result <= int(
        3000 / 3 * max_multiplier
    )


def test_determine_new_gacha_character_power_contribution_raises_for_unsupported_rarity():
    with pytest.raises(
        ValueError,
        match="unsupported character rarity: 1",
    ):
        determine_new_gacha_character_power_contribution(
            rarity=1,
            current_user_power=3000,
            rng=random.Random(42),
        )


@pytest.mark.parametrize(
    "current_user_power",
    [0, -1],
)
def test_determine_new_gacha_character_power_contribution_raises_for_non_positive_user_power(
    current_user_power,
):
    with pytest.raises(
        ValueError,
        match="current_user_power must be greater than 0",
    ):
        determine_new_gacha_character_power_contribution(
            rarity=3,
            current_user_power=current_user_power,
            rng=random.Random(42),
        )


def test_generate_and_apply_gacha_pull_result_applies_new_character_state_without_increasing_user_power(
    monkeypatch,
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
    }

    breakthrough_level_by_character_id = {
        2: 2,
        3: 3,
    }

    power_contribution_by_character_id = {
        2: 900,
        3: 1200,
    }

    current_user_power = 1000
    pulled_at = datetime(2026, 3, 10, 12, 0,)
    rng = random.Random(42)


    mock_gacha_pull_result = Mock(
        return_value={
            "character_id": 1,
            "is_new_character": True,
            "breakthrough_level_after": 0,
            "breakthrough_power_increase": 0,
            "new_character_power_contribution": 300,
        }
    )

    monkeypatch.setattr(
        gacha_generator,
        "generate_gacha_pull_result",
        mock_gacha_pull_result,
    )

    _, updated_user_power = generate_and_apply_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    assert updated_user_power == 1000
    assert breakthrough_level_by_character_id[1] == 0
    assert power_contribution_by_character_id[1] == 300

def test_generate_and_apply_gacha_pull_result_applies_duplicate_state_and_increases_user_power(
    monkeypatch,
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
        2: make_character_config(
            character_id=2,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=4,
        ),
        3: make_character_config(
            character_id=3,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=5,
        ),
    }

    breakthrough_level_by_character_id = {
        1: 1,
        2: 2,
        3: 3,
    }

    power_contribution_by_character_id = {
        1: 600,
        2: 900,
        3: 1200,
    }

    current_user_power = 1000
    pulled_at = datetime(2026, 3, 10, 12, 0,)
    rng = random.Random(42)

    mock_generate_gacha_pull_result = Mock(
        return_value={
            "character_id": 1,
            "is_new_character": False,
            "breakthrough_level_after": 2,
            "breakthrough_power_increase": 300,
            "new_character_power_contribution": 0,
        }
    )

    monkeypatch.setattr(
        gacha_generator,
        "generate_gacha_pull_result",
        mock_generate_gacha_pull_result,
    )

    _, updated_user_power = generate_and_apply_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    assert breakthrough_level_by_character_id[1] == 2
    assert power_contribution_by_character_id[1] == 900
    assert updated_user_power == 1300

def test_generate_and_apply_gacha_pull_result_uses_updated_state_across_consecutive_pulls(
    monkeypatch,
):
    characters_by_id = {
        1: make_character_config(
            character_id=1,
            released_at=datetime(2026, 1, 10, 10, 0),
            rarity=3,
        ),
    }

    breakthrough_level_by_character_id = {
        1: 0,
    }

    power_contribution_by_character_id = {
        1: 600,
    }

    current_user_power = 1000
    pulled_at = datetime(2026, 3, 10, 12, 0)
    rng = random.Random(42)

    received_states = []

    pull_results = [
        {
            "character_id": 1,
            "is_new_character": False,
            "breakthrough_level_after": 1,
            "breakthrough_power_increase": 300,
            "new_character_power_contribution": 0,
        },
        {
            "character_id": 1,
            "is_new_character": False,
            "breakthrough_level_after": 2,
            "breakthrough_power_increase": 250,
            "new_character_power_contribution": 0,
        },
    ]

    call_index = 0

    def mock_generate_gacha_pull_result(
        characters_by_id,
        breakthrough_level_by_character_id,
        current_user_power,
        pulled_at,
        rng,
    ):
        nonlocal call_index

        received_states.append(
            {
                "breakthrough_levels": breakthrough_level_by_character_id.copy(),
                "power_contributions": power_contribution_by_character_id.copy(),
                "current_user_power": current_user_power,
            }
        )

        result = pull_results[call_index]
        call_index += 1

        return result

    monkeypatch.setattr(
        gacha_generator,
        "generate_gacha_pull_result",
        mock_generate_gacha_pull_result,
    )

    _, current_user_power = generate_and_apply_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    _, current_user_power = generate_and_apply_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    assert received_states[0] == {
        "breakthrough_levels": {1: 0},
        "power_contributions": {1: 600},
        "current_user_power": 1000,
    }

    assert received_states[1] == {
        "breakthrough_levels": {1: 1},
        "power_contributions": {1: 900},
        "current_user_power": 1300,
    }

    assert breakthrough_level_by_character_id == {
        1: 2,
    }

    assert power_contribution_by_character_id == {
        1: 1150,
    }

    assert current_user_power == 1550


def test_generate_gacha_pull_results_generates_requested_number_of_pulls(
    monkeypatch,
):
    characters_by_id = {1: make_character_config(character_id=1)}
    breakthrough_level_by_character_id = {1: 0}
    power_contribution_by_character_id = {1: 300}
    current_user_power = 1000
    pulled_at = datetime(2026, 3, 10, 12, 0,)
    pull_count = 3
    rng = random.Random(42)

    mock_generate_and_apply = Mock(
        side_effect=[
            ({"pull": 1}, 1300),
            ({"pull": 2}, 1600),
            ({"pull": 3}, 1900),
        ]
    )

    monkeypatch.setattr(
        gacha_generator,
        "generate_and_apply_gacha_pull_result",
        mock_generate_and_apply,
    )

    pull_results, updated_current_user_power = generate_gacha_pull_results(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        pull_count=pull_count,
        rng=rng,
    )

    assert len(pull_results) == pull_count
    assert updated_current_user_power == 1900
    assert mock_generate_and_apply.call_count == pull_count
    assert pull_results == [
        {"pull": 1},
        {"pull": 2},
        {"pull": 3},
    ]

def test_generate_gacha_pull_results_passes_updated_user_power_to_next_pull(
    monkeypatch,
):
    characters_by_id = {
        1: make_character_config(character_id=1),
    }
    breakthrough_level_by_character_id = {
        1: 0,
    }
    power_contribution_by_character_id = {
        1: 300,
    }

    current_user_power = 1000
    pulled_at = datetime(2026, 3, 10, 12, 0)
    pull_count = 3
    rng = random.Random(42)

    mock_generate_and_apply = Mock(
        side_effect=[
            ({"pull": 1}, 1300),
            ({"pull": 2}, 1600),
            ({"pull": 3}, 1900),
        ]
    )

    monkeypatch.setattr(
        gacha_generator,
        "generate_and_apply_gacha_pull_result",
        mock_generate_and_apply,
    )

    _, updated_user_power = generate_gacha_pull_results(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        pull_count=pull_count,
        rng=rng,
    )

    assert (
        mock_generate_and_apply.call_args_list[0].kwargs["current_user_power"]
        == 1000
    )
    assert (
        mock_generate_and_apply.call_args_list[1].kwargs["current_user_power"]
        == 1300
    )
    assert (
        mock_generate_and_apply.call_args_list[2].kwargs["current_user_power"]
        == 1600
    )

    assert updated_user_power == 1900



@pytest.mark.parametrize(
    "pull_count",
    [
        0, -1
    ]
)
def test_generate_gacha_pull_results_raises_for_non_positive_pull_count(
    pull_count,
):
    characters_by_id = {1: make_character_config(character_id=1)}
    breakthrough_level_by_character_id = {1: 0}
    power_contribution_by_character_id = {1: 300}
    current_user_power = 1000
    pulled_at = datetime(2026, 3, 10, 12, 0,)
    rng = random.Random(42)


    with pytest.raises(
        ValueError,
        match="pull_count must be greater than 0"
    ):
        generate_gacha_pull_results(
            characters_by_id=characters_by_id,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
            power_contribution_by_character_id=power_contribution_by_character_id,
            current_user_power=current_user_power,
            pulled_at=pulled_at,
            pull_count=pull_count,
            rng=rng,
        )


@pytest.mark.parametrize(
    ("player_type", "expect"),
    [
        ("light", False),
        ("normal", True),
        ("hardcore", True),
        ("churn_risk", False)
    ]
)
def test_should_use_gacha_ticket_uses_player_type_probability(
    player_type,
    expect,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.7

    result = should_use_gacha_ticket(
                player_type=player_type,
                rng=rng
            )

    assert result == expect
    rng.random.assert_called_once_with()

def test_should_use_gacha_ticket_raises_for_unsupported_player_type():

    with pytest.raises(
        ValueError,
        match="unsupported player type for gacha ticket use: unknown"
    ):
        should_use_gacha_ticket(
            player_type="unknown",
            rng=random.Random(42)
        )

@pytest.mark.parametrize(
    ("player_type", "use_count"),
    [
        ("light", 1), ("normal", 2), ("hardcore", 3), ("churn_risk", 1)
    ]
)
def test_determine_gacha_ticket_use_count_uses_player_type_range(
    player_type,
    use_count,
):
    rng = Mock(spec=random.Random)
    rng.randint.return_value = use_count

    result = determine_gacha_ticket_use_count(
        gacha_ticket_balance=5,
        player_type=player_type,
        rng=rng,
    )

    rng.randint.assert_called_once_with(
        GACHA_TICKET_USE_COUNT_RANGES[player_type][0],
        GACHA_TICKET_USE_COUNT_RANGES[player_type][1],
    )

    assert result == use_count


def test_determine_gacha_ticket_use_count_limits_use_count_to_ticket_balance():
    rng = Mock(spec=random.Random)
    rng.randint.return_value = 4


    result = determine_gacha_ticket_use_count(
        gacha_ticket_balance=2,
        player_type="normal",
        rng=rng,
    )

    assert result == 2

def test_determine_gacha_ticket_use_count_returns_zero_without_rng_when_balance_is_zero():
    rng = Mock(spec=random.Random)


    result = determine_gacha_ticket_use_count(
        gacha_ticket_balance=0,
        player_type="normal",
        rng=rng,
    )

    assert result == 0
    rng.randint.assert_not_called()


@pytest.mark.parametrize(
    ("player_type", "gacha_ticket_balance", "expect"),
    [
        ("unknown", 5, "unsupported player type for gacha ticket use count: unknown"),
        ("normal", -1, "gacha_ticket_balance must not be negative"),
    ]
)
def test_determine_gacha_ticket_use_count_raises_for_invalid_input(
    player_type,
    gacha_ticket_balance,
    expect,
):
    with pytest.raises(
        ValueError,
        match=expect
    ):
        determine_gacha_ticket_use_count(
            gacha_ticket_balance=gacha_ticket_balance,
            player_type=player_type,
            rng=random.Random(42)
        )


def test_determine_gacha_pull_count_returns_zero_without_rng_when_balance_is_zero(
    monkeypatch,
):
    gacha_ticket_balance = 0
    player_type = "normal"
    rng = Mock(spec=random.Random)

    mock_should_use_gacha_ticket = Mock()
    mock_determine_gacha_ticket_use_count = Mock()

    monkeypatch.setattr(
        gacha_generator,
        "should_use_gacha_ticket",
        mock_should_use_gacha_ticket,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_ticket_use_count",
        mock_determine_gacha_ticket_use_count,
    )

    result = determine_gacha_pull_count(
        gacha_ticket_balance=gacha_ticket_balance,
        player_type=player_type,
        rng=rng,
    )

    assert result == 0
    mock_should_use_gacha_ticket.assert_not_called()
    mock_determine_gacha_ticket_use_count.assert_not_called()



def test_determine_gacha_pull_count_returns_zero_when_ticket_use_is_false(
    monkeypatch,
):
    gacha_ticket_balance = 2
    player_type = "normal"
    rng = Mock(spec=random.Random)

    mock_should_use_gacha_ticket = Mock(
        return_value= False
    )
    mock_determine_gacha_ticket_use_count = Mock()

    monkeypatch.setattr(
        gacha_generator,
        "should_use_gacha_ticket",
        mock_should_use_gacha_ticket,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_ticket_use_count",
        mock_determine_gacha_ticket_use_count,
    )


    result = determine_gacha_pull_count(
        gacha_ticket_balance=gacha_ticket_balance,
        player_type=player_type,
        rng=rng,
    )

    assert result == 0
    mock_should_use_gacha_ticket.assert_called_once_with(
        player_type=player_type,
        rng=rng,
    )
    mock_determine_gacha_ticket_use_count.assert_not_called()

def test_determine_gacha_pull_count_returns_ticket_use_count_when_ticket_use_is_true(
    monkeypatch,
):
    gacha_ticket_balance = 5
    player_type = "normal"
    rng = Mock(spec=random.Random)

    mock_should_use_gacha_ticket = Mock(
        return_value=True
    )

    mock_determine_gacha_ticket_use_count = Mock(
        return_value=2
    )

    monkeypatch.setattr(
        gacha_generator,
        "should_use_gacha_ticket",
        mock_should_use_gacha_ticket,
    )
    monkeypatch.setattr(
        gacha_generator,
        "determine_gacha_ticket_use_count",
        mock_determine_gacha_ticket_use_count,
    )

    result = determine_gacha_pull_count(
        gacha_ticket_balance=gacha_ticket_balance,
        player_type=player_type,
        rng=rng,
    )

    assert result == 2
    mock_should_use_gacha_ticket.assert_called_once_with(
        player_type=player_type,
        rng=rng,
    )

    mock_determine_gacha_ticket_use_count.assert_called_once_with(
        gacha_ticket_balance=gacha_ticket_balance,
        player_type=player_type,
        rng=rng,
    )


def test_determine_gacha_pull_count_raises_for_negative_ticket_balance():
    gacha_ticket_balance = -1
    player_type = "normal"
    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="gacha_ticket_balance must not be negative"
    ):
        determine_gacha_pull_count(
            gacha_ticket_balance=gacha_ticket_balance,
            player_type=player_type,
            rng=rng,
        )


@pytest.mark.parametrize(
    ("candidate_count", "selected_index", "crosses_midnight"),
    [(1, 0, False), (3, 0, False), (3, 1, False), (3, 2, False), (3, 2, True)],
    ids=["single-candidate", "first-candidate", "middle-candidate", "last-candidate", "cross-midnight"],
)
def test_generate_gacha_session_and_pulled_at_returns_selected_session_end_time(
    candidate_count, selected_index, crosses_midnight,
):
    session_records = [
        (
            1,
            {
                "started_at": datetime(2026, 9, 15, 12, 0, 0),
                "ended_at": datetime(2026, 9, 15, 12, 3, 0),
            },
        ),
        (
            2,
            {
                "started_at": datetime(2026, 9, 15, 13, 0, 0),
                "ended_at": datetime(2026, 9, 15, 13, 6, 0),
            },
        ),
        (
            3,
            {
                "started_at": datetime(2026, 9, 15, 14, 0, 0),
                "ended_at": datetime(2026, 9, 15, 14, 3, 0),
            },
        ),
    ]

    rng = Mock(spec=random.Random)

    session_records = session_records[:candidate_count]
    if crosses_midnight:
        session_records[-1][1].update(
            started_at=datetime(2026, 9, 15, 23, 45),
            ended_at=datetime(2026, 9, 16, 0, 15),
        )
    rng.choice.return_value = session_records[selected_index]

    session_id, pulled_at = generate_gacha_session_and_pulled_at(
        session_records=session_records,
        rng=rng,
    )

    assert pulled_at is session_records[selected_index][1]["ended_at"]
    assert session_id == session_records[selected_index][0]
    rng.choice.assert_called_once_with(session_records)
    assert len(rng.mock_calls) == 1


def test_generate_gacha_session_and_pulled_at_rejects_empty_candidates():
    rng = random.Random(42)
    before = rng.getstate()
    with pytest.raises(IndexError):
        generate_gacha_session_and_pulled_at(session_records=[], rng=rng)
    assert rng.getstate() == before
