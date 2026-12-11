import random
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from src.models.character_models import CharacterConfig
from src.generation_config import (
    RARITY_GACHA_WEIGHTS,
    SPECIAL_CHARACTER_GACHA_WEIGHTS,
)
from src.generators.initial_user_generator import (
    build_initial_user_character_id_by_character_id,
    build_initial_user_character_records,
    calculate_account_age_days,
    determine_initial_account_exp_total,
    determine_initial_character_acquired_at,
    determine_initial_character_acquisition_source,
    determine_initial_character_power_contributions,
    determine_initial_current_stage_cleared,
    determine_initial_owned_character_ids,
    determine_initial_starter_character_id,
    determine_initial_user_character_count,
    generate_initial_character_acquired_at_by_id,
    generate_initial_user_character_data,
    select_initial_additional_character_id,
)

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")


@pytest.mark.parametrize(
    "account_level, required_exp_by_level",
    [
        (2, {1: 0, 2: 100, 3: 400}),
        (2, {3: 400, 1: 0, 2: 100}),
    ],
)
def test_determine_initial_account_exp_total_returns_exp_within_level_range(
    account_level,
    required_exp_by_level,
):
    rng = random.Random(42)

    result = determine_initial_account_exp_total(
        account_level=account_level,
        required_exp_by_level=required_exp_by_level,
        rng=rng,
    )

    assert 100 <= result < 400

def test_determine_initial_account_exp_total_returns_min_exp_for_max_level():
    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    result = determine_initial_account_exp_total(
        account_level=3,
        required_exp_by_level=required_exp_by_level,
        rng=random.Random(42),
    )

    assert result == 400

def test_determine_initial_account_exp_total_is_deterministic_with_same_seed():
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    required_exp_by_level = {
        1: 0,
        2: 100,
        3: 400,
    }

    result1 = determine_initial_account_exp_total(
        account_level=2,
        required_exp_by_level=required_exp_by_level,
        rng=rng1,
    )

    result2 = determine_initial_account_exp_total(
        account_level=2,
        required_exp_by_level=required_exp_by_level,
        rng=rng2,
    )

    assert result1 == result2

@pytest.mark.parametrize(
    "account_level, required_exp_by_level",
    [
        (2, {}),
        (4, {1: 0, 2: 100, 3: 400}),
    ],
)
def test_determine_initial_account_exp_total_raises_for_invalid_input(
    account_level,
    required_exp_by_level,
):
    with pytest.raises(ValueError):
        determine_initial_account_exp_total(
            account_level=account_level,
            required_exp_by_level=required_exp_by_level,
            rng=random.Random(42),
        )


@pytest.mark.parametrize(
    ("account_age_days", "expected_min", "expected_max"),
    [
        (0, 1, 3),
        (7, 1, 3),
        (8, 2, 5),
        (30, 2, 5),
        (31, 3, 7),
        (90, 3, 7),
        (91, 5, 8),
        (180, 5, 8),
        (181, 6, 8),
        (500, 6, 8),
    ],
)
def test_determine_initial_user_character_count_returns_count_in_age_range(
    account_age_days,
    expected_min,
    expected_max,
):
    rng = random.Random(42)

    result = determine_initial_user_character_count(
        account_age_days=account_age_days,
        has_historical_stage_attempts=False,
        rng=rng,
    )

    assert expected_min <= result <= expected_max


@pytest.mark.parametrize(
    "account_age_days",
    [
        0,
        7,
        8,
    ],
)
def test_determine_initial_user_character_count_ensures_three_for_historical_attempts(
    account_age_days,
):
    result = determine_initial_user_character_count(
        account_age_days=account_age_days,
        has_historical_stage_attempts=True,
        rng=random.Random(42),
    )

    assert 3 <= result <= 5


def test_determine_initial_user_character_count_is_reproducible():
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    result1 = determine_initial_user_character_count(
        account_age_days=7,
        has_historical_stage_attempts=False,
        rng=rng1,
    )

    result2 = determine_initial_user_character_count(
        account_age_days=7,
        has_historical_stage_attempts=False,
        rng=rng2,
    )

    assert result1 == result2
def test_determine_initial_user_character_count_raises_for_negative_account_age():
    with pytest.raises(
        ValueError,
        match="account_age_days cannot be negative",
    ):
        determine_initial_user_character_count(
            account_age_days=-1,
            has_historical_stage_attempts=False,
            rng=random.Random(42),
        )


def test_determine_initial_starter_character_id_returns_aron_character_id():
    characters_by_id = {
        10: CharacterConfig(
            character_id=10,
            character_code="ARON",
            name="아론",
            rarity=3,
            role="attack",
            released_at=datetime(2026, 1, 10, tzinfo=GAME_TIMEZONE),
            is_pickup=False,
            is_active=True,
        ),
        20: CharacterConfig(
            character_id=20,
            character_code="BRAM",
            name="브람",
            rarity=4,
            role="defense",
            released_at=datetime(2026, 1, 10, tzinfo=GAME_TIMEZONE),
            is_pickup=False,
            is_active=True,
        ),
    }
    result = determine_initial_starter_character_id(
        characters_by_id=characters_by_id,
    )

    assert result == 10

def test_determine_initial_starter_character_id_raises_when_aron_not_found():
    characters_by_id = {
        20: CharacterConfig(
            character_id=20,
            character_code="BRAM",
            name="브람",
            rarity=4,
            role="defense",
            released_at=datetime(2026, 1, 10, tzinfo=GAME_TIMEZONE),
            is_pickup=False,
            is_active=True,
        ),
    }

    with pytest.raises(
        ValueError,
        match="ARON starter character not found",
    ):
        determine_initial_starter_character_id(
            characters_by_id=characters_by_id,
        )


def _character(
    character_id: int,
    character_code: str,
    rarity: int,
    released_at: datetime,
    is_active: bool = True,
) -> CharacterConfig:
    return CharacterConfig(
        character_id=character_id,
        character_code=character_code,
        name=character_code,
        rarity=rarity,
        role="attack",
        released_at=released_at,
        is_pickup=False,
        is_active=is_active,
    )


def test_select_initial_additional_character_id_excludes_owned_characters():
    reference_time = datetime(2026, 9, 1)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
    }

    result = select_initial_additional_character_id(
        owned_character_ids=[1],
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=random.Random(42),
    )

    assert result == 2


def test_select_initial_additional_character_id_excludes_unreleased_characters():
    reference_time = datetime(2026, 9, 1)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="FUTURE",
            rarity=5,
            released_at=datetime(2026, 10, 1),
        ),
    }

    result = select_initial_additional_character_id(
        owned_character_ids=[],
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=random.Random(42),
    )

    assert result == 1


def test_select_initial_additional_character_id_excludes_inactive_characters():
    reference_time = datetime(2026, 9, 1)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="INACTIVE",
            rarity=5,
            released_at=datetime(2026, 1, 10),
            is_active=False,
        ),
    }

    result = select_initial_additional_character_id(
        owned_character_ids=[],
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=random.Random(42),
    )

    assert result == 1


def test_select_initial_additional_character_id_distributes_weight_within_rarity():
    reference_time = datetime(2026, 9, 1)

    characters_by_id = {
        10: _character(
            character_id=10,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        20: _character(
            character_id=20,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        30: _character(
            character_id=30,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    rng = MagicMock()
    rng.choices.return_value = [10]

    select_initial_additional_character_id(
        owned_character_ids=[],
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    candidate_ids = rng.choices.call_args.args[0]
    candidate_weights = rng.choices.call_args.kwargs["weights"]

    weight_by_id = dict(zip(candidate_ids, candidate_weights))

    assert weight_by_id[10] == RARITY_GACHA_WEIGHTS[4] / 2
    assert weight_by_id[20] == RARITY_GACHA_WEIGHTS[4] / 2
    assert weight_by_id[30] == RARITY_GACHA_WEIGHTS[5]


def test_select_initial_additional_character_id_uses_special_weight_for_adena():
    reference_time = datetime(2026, 9, 27)

    characters_by_id = {
        10: _character(
            character_id=10,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
        20: _character(
            character_id=20,
            character_code="ADENA",
            rarity=5,
            released_at=datetime(2026, 9, 26, 10, 0),
        ),
    }

    rng = MagicMock()
    rng.choices.return_value = [20]

    select_initial_additional_character_id(
        owned_character_ids=[],
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    candidate_ids = rng.choices.call_args.args[0]
    candidate_weights = rng.choices.call_args.kwargs["weights"]

    weight_by_id = dict(zip(candidate_ids, candidate_weights))

    assert weight_by_id[10] == RARITY_GACHA_WEIGHTS[5]
    assert (
        weight_by_id[20]
        == SPECIAL_CHARACTER_GACHA_WEIGHTS["ADENA"]
    )


def test_select_initial_additional_character_id_raises_when_no_eligible_characters():
    reference_time = datetime(2026, 9, 1)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
    }

    with pytest.raises(
        ValueError,
        match="no eligible additional characters",
    ):
        select_initial_additional_character_id(
            owned_character_ids=[1],
            reference_time=reference_time,
            characters_by_id=characters_by_id,
            rng=random.Random(42),
        )


def test_select_initial_additional_character_id_is_reproducible():
    reference_time = datetime(2026, 9, 1)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        3: _character(
            character_id=3,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        4: _character(
            character_id=4,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    result1 = select_initial_additional_character_id(
        owned_character_ids=[1],
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=random.Random(42),
    )

    result2 = select_initial_additional_character_id(
        owned_character_ids=[1],
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=random.Random(42),
    )

    assert result1 == result2


def test_determine_initial_owned_character_ids_returns_only_starter_when_target_is_one():
    rng = random.Random(42)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        3: _character(
            character_id=3,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        4: _character(
            character_id=4,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    result = determine_initial_owned_character_ids(
        target_character_count=1,
        reference_time=datetime(2026, 9, 27),
        characters_by_id=characters_by_id,
        rng=rng,
    )

    assert result[0] == 1


def test_determine_initial_owned_character_ids_returns_target_number_of_unique_characters():
    rng = random.Random(42)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        3: _character(
            character_id=3,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        4: _character(
            character_id=4,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    result = determine_initial_owned_character_ids(
        target_character_count=4,
        reference_time=datetime(2026, 9, 27),
        characters_by_id=characters_by_id,
        rng=rng,
    )

    assert len(set(result)) == 4


def test_determine_initial_owned_character_ids_caps_count_to_eligible_characters():
    rng = random.Random(42)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        3: _character(
            character_id=3,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        4: _character(
            character_id=4,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    result = determine_initial_owned_character_ids(
        target_character_count=10,
        reference_time=datetime(2026, 9, 27),
        characters_by_id=characters_by_id,
        rng=rng,
    )

    assert len(result) == 4


@pytest.mark.parametrize(
    ("reference_time", "characters_by_id"),
    [
        (
            datetime(2026, 3, 19),
            {
                1: _character(
                    character_id=1,
                    character_code="ARON",
                    rarity=3,
                    released_at=datetime(2026, 1, 10),
                ),
                2: _character(
                    character_id=2,
                    character_code="BRAM",
                    rarity=4,
                    released_at=datetime(2026, 1, 10),
                ),
                3: _character(
                    character_id=3,
                    character_code="SERIN",
                    rarity=4,
                    released_at=datetime(2026, 3, 20),
                ),
            },
        ),
        (
            datetime(2026, 9, 29),
            {
                1: _character(
                    character_id=1,
                    character_code="ARON",
                    rarity=3,
                    released_at=datetime(2026, 1, 10),
                ),
                2: _character(
                    character_id=2,
                    character_code="BRAM",
                    rarity=4,
                    released_at=datetime(2026, 1, 10),
                ),
                3: _character(
                    character_id=3,
                    character_code="SERIN",
                    rarity=4,
                    released_at=datetime(2026, 3, 20),
                    is_active=False,
                ),
            },
        ),
    ],
)
def test_determine_initial_owned_character_ids_excludes_ineligible_characters(
    reference_time,
    characters_by_id,
):
    rng = random.Random(42)

    result = determine_initial_owned_character_ids(
        target_character_count=4,
        reference_time=reference_time,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    assert len(result) == 2


def test_determine_initial_owned_character_ids_always_includes_starter():
    rng = random.Random(42)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        3: _character(
            character_id=3,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        4: _character(
            character_id=4,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    result = determine_initial_owned_character_ids(
        target_character_count=1,
        reference_time=datetime(2026, 9, 27),
        characters_by_id=characters_by_id,
        rng=rng,
    )

    assert result[0] == 1
    assert len(result) == 1


def test_determine_initial_owned_character_ids_is_reproducible():
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        3: _character(
            character_id=3,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        4: _character(
            character_id=4,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    result1 = determine_initial_owned_character_ids(
        target_character_count=10,
        reference_time=datetime(2026, 9, 27),
        characters_by_id=characters_by_id,
        rng=rng1,
    )

    result2 = determine_initial_owned_character_ids(
        target_character_count=10,
        reference_time=datetime(2026, 9, 27),
        characters_by_id=characters_by_id,
        rng=rng2,
    )

    assert result1 == result2


@pytest.mark.parametrize(
    "target_character_count",
    [0, -1],
)
def test_determine_initial_owned_character_ids_raises_when_target_count_is_not_positive(
    target_character_count,
):
    rng = random.Random(42)

    characters_by_id = {
        1: _character(
            character_id=1,
            character_code="ARON",
            rarity=3,
            released_at=datetime(2026, 1, 10),
        ),
        2: _character(
            character_id=2,
            character_code="BRAM",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        3: _character(
            character_id=3,
            character_code="SERIN",
            rarity=4,
            released_at=datetime(2026, 1, 10),
        ),
        4: _character(
            character_id=4,
            character_code="ELIA",
            rarity=5,
            released_at=datetime(2026, 3, 20),
        ),
    }

    with pytest.raises(
        ValueError,
        match="target_character_count must be greater than 0",
    ):
        determine_initial_owned_character_ids(
            target_character_count=target_character_count,
            reference_time=datetime(2026, 9, 27),
            characters_by_id=characters_by_id,
            rng=rng,
        )


@pytest.mark.parametrize(
    (
        "must_exist_before",
        "reference_time",
        "upper_bound",
        "upper_bound_inclusive",
    ),
    [
        (
            None,
            datetime(2026, 3, 20),
            datetime(2026, 3, 20),
            True,
        ),
        (
            datetime(2026, 3, 10),
            datetime(2026, 3, 20),
            datetime(2026, 3, 10),
            False,
        ),
        (
            datetime(2026, 3, 20),
            datetime(2026, 3, 20),
            datetime(2026, 3, 20),
            False,
        ),
        (
            datetime(2026, 3, 30),
            datetime(2026, 3, 20),
            datetime(2026, 3, 20),
            True,
        ),
    ],
)
def test_determine_initial_character_acquired_at_returns_date_within_valid_range(
    must_exist_before,
    reference_time,
    upper_bound,
    upper_bound_inclusive,
):
    signup_at = datetime(2026, 1, 1)

    result = determine_initial_character_acquired_at(
        signup_at=signup_at,
        reference_time=reference_time,
        must_exist_before=must_exist_before,
        rng=random.Random(42),
    )

    assert result >= signup_at

    if upper_bound_inclusive:
        assert result <= upper_bound
    else:
        assert result < upper_bound


def test_determine_initial_character_acquired_at_excludes_must_exist_before():
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    must_exist_before = datetime(2026, 3, 10)

    maximum_offset = (
        int((must_exist_before - signup_at).total_seconds()) - 1
    )

    rng = MagicMock()
    rng.randint.return_value = maximum_offset

    result = determine_initial_character_acquired_at(
        signup_at=signup_at,
        reference_time=reference_time,
        must_exist_before=must_exist_before,
        rng=rng,
    )

    assert result == must_exist_before - timedelta(seconds=1)
    assert result < must_exist_before
    rng.randint.assert_called_once_with(0, maximum_offset)


@pytest.mark.parametrize(
    "must_exist_before",
    [
        None,
        datetime(2026, 3, 30),
    ],
)
def test_determine_initial_character_acquired_at_allows_reference_time_as_upper_bound(
    must_exist_before,
):
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)

    maximum_offset = int(
        (reference_time - signup_at).total_seconds()
    )

    rng = MagicMock()
    rng.randint.return_value = maximum_offset

    result = determine_initial_character_acquired_at(
        signup_at=signup_at,
        reference_time=reference_time,
        must_exist_before=must_exist_before,
        rng=rng,
    )

    assert result == reference_time
    rng.randint.assert_called_once_with(0, maximum_offset)


def test_determine_initial_character_acquired_at_returns_signup_at_for_single_valid_time():
    signup_at = datetime(2026, 1, 1)

    result = determine_initial_character_acquired_at(
        signup_at=signup_at,
        reference_time=signup_at,
        must_exist_before=None,
        rng=random.Random(42),
    )

    assert result == signup_at


def test_determine_initial_character_acquired_at_raises_when_reference_time_is_before_signup_at():
    with pytest.raises(
        ValueError,
        match="reference_time cannot be earlier than signup_at",
    ):
        determine_initial_character_acquired_at(
            signup_at=datetime(2026, 3, 20),
            reference_time=datetime(2026, 3, 19),
            must_exist_before=None,
            rng=random.Random(42),
        )


@pytest.mark.parametrize(
    ("signup_at", "must_exist_before"),
    [
        (
            datetime(2026, 1, 1),
            datetime(2026, 1, 1),
        ),
        (
            datetime(2026, 3, 1),
            datetime(2026, 1, 1),
        ),
    ],
)
def test_determine_initial_character_acquired_at_raises_for_invalid_must_exist_before(
    signup_at,
    must_exist_before,
):
    with pytest.raises(
        ValueError,
        match="must_exist_before must be later than signup_at",
    ):
        determine_initial_character_acquired_at(
            signup_at=signup_at,
            reference_time=datetime(2026, 3, 20),
            must_exist_before=must_exist_before,
            rng=random.Random(42),
        )


def test_determine_initial_character_acquired_at_is_reproducible():
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    must_exist_before = datetime(2026, 3, 10)

    result1 = determine_initial_character_acquired_at(
        signup_at=signup_at,
        reference_time=reference_time,
        must_exist_before=must_exist_before,
        rng=random.Random(42),
    )

    result2 = determine_initial_character_acquired_at(
        signup_at=signup_at,
        reference_time=reference_time,
        must_exist_before=must_exist_before,
        rng=random.Random(42),
    )

    assert result1 == result2


def test_generate_initial_character_acquired_at_by_id_assigns_signup_at_to_starter():
    owned_character_ids = [1, 2, 3]
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    rng = random.Random(42)
    result = generate_initial_character_acquired_at_by_id(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=reference_time,
        first_historical_attempt_at=None,
        rng=rng,
    )

    assert result[1] == signup_at


def test_generate_initial_character_acquired_at_by_id_generates_all_characters_without_historical_attempts():
    owned_character_ids = [1, 2, 3]
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    rng = random.Random(42)
    result = generate_initial_character_acquired_at_by_id(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=reference_time,
        first_historical_attempt_at=None,
        rng=rng,
    )

    assert len(result) == len(owned_character_ids)
    for i in range(1, len(owned_character_ids)):
        assert signup_at <= result[owned_character_ids[i]] <= reference_time


def test_generate_initial_character_acquired_at_by_id_assigns_first_three_before_historical_attempt():
    owned_character_ids = [1, 2, 3, 4, 5]
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    first_historical_attempt_at = datetime(2026, 3, 10)
    rng = random.Random(42)
    result = generate_initial_character_acquired_at_by_id(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=reference_time,
        first_historical_attempt_at=first_historical_attempt_at,
        rng=rng,
    )

    for i in range(1, 3):
        assert signup_at <= result[owned_character_ids[i]] < first_historical_attempt_at

    for i in range(3, 5):
        assert signup_at <= result[owned_character_ids[i]] <= reference_time


@pytest.mark.parametrize(
    "owned_character_ids",
    [
        [1],
        [1, 2],
    ],
)
def test_generate_initial_character_acquired_at_by_id_raises_when_historical_attempt_has_fewer_than_three_characters(
    owned_character_ids,
):
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    first_historical_attempt_at = datetime(2026, 3, 10)
    rng = random.Random(42)
    with pytest.raises(
        ValueError,
        match="at least 3 owned characters are required for historical attempts",
    ):
        generate_initial_character_acquired_at_by_id(
            owned_character_ids=owned_character_ids,
            signup_at=signup_at,
            reference_time=reference_time,
            first_historical_attempt_at=first_historical_attempt_at,
            rng=rng,
        )


def test_generate_initial_character_acquired_at_by_id_raises_when_owned_character_ids_is_empty():
    owned_character_ids = []
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    rng = random.Random(42)

    with pytest.raises(
        ValueError,
        match="owned_character_ids cannot be empty",
    ):
        generate_initial_character_acquired_at_by_id(
            owned_character_ids=owned_character_ids,
            signup_at=signup_at,
            reference_time=reference_time,
            first_historical_attempt_at=None,
            rng=rng,
        )


def test_generate_initial_character_acquired_at_by_id_preserves_owned_character_order():
    owned_character_ids = [1, 2, 3, 4, 5]
    original_owned_character_ids = owned_character_ids.copy()
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    rng = random.Random(42)

    result = generate_initial_character_acquired_at_by_id(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=reference_time,
        first_historical_attempt_at=None,
        rng=rng,
    )

    assert owned_character_ids == list(result)
    assert owned_character_ids == original_owned_character_ids


def test_generate_initial_character_acquired_at_by_id_is_reproducible():
    owned_character_ids = [1, 2, 3, 4, 5]
    signup_at = datetime(2026, 1, 1)
    reference_time = datetime(2026, 3, 20)
    rng1 = random.Random(42)
    rng2 = random.Random(42)
    result1 = generate_initial_character_acquired_at_by_id(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=reference_time,
        first_historical_attempt_at=None,
        rng=rng1,
    )
    result2 = generate_initial_character_acquired_at_by_id(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=reference_time,
        first_historical_attempt_at=None,
        rng=rng2,
    )

    assert result1 == result2


def test_generate_initial_character_acquired_at_by_id_raises_when_reference_time_is_before_signup_at():
    owned_character_ids = [1, 2, 3, 4, 5]
    signup_at = datetime(2026, 3, 1)
    reference_time = datetime(2026, 1, 1)
    rng = random.Random(42)
    with pytest.raises(
        ValueError,
        match="reference_time cannot be earlier than signup_at",
    ):
        generate_initial_character_acquired_at_by_id(
            owned_character_ids=owned_character_ids,
            signup_at=signup_at,
            reference_time=reference_time,
            first_historical_attempt_at=None,
            rng=rng,
        )


def test_determine_initial_character_acquisition_source_returns_tutorial_for_starter():
    result = determine_initial_character_acquisition_source(
        character_id=1,
        starter_character_id=1,
    )

    assert result == "tutorial"


def test_determine_initial_character_acquisition_source_returns_historical_for_non_starter():
    result = determine_initial_character_acquisition_source(
        character_id=4,
        starter_character_id=1,
    )

    assert result == "historical"


@pytest.mark.parametrize(
    ("owned_character_ids", "expected"),
    [
        ([1], {1: 1000}),
        ([1, 2], {1: 500, 2: 500}),
        ([1, 2, 3], {1: 334, 2: 333, 3: 333}),
        ([1, 2, 3, 4], {1: 334, 2: 333, 3: 333, 4: 333}),
    ],
)
def test_determine_initial_character_power_contributions_distributes_power_across_active_party(
    owned_character_ids,
    expected,
):
    result = determine_initial_character_power_contributions(
        owned_character_ids=owned_character_ids,
        current_user_power=1000,
    )

    assert result == expected


def test_determine_initial_character_power_contributions_first_three_sum_to_current_user_power():
    owned_character_ids = [1, 2, 3, 4]
    current_user_power = 1000

    result = determine_initial_character_power_contributions(
        owned_character_ids=owned_character_ids,
        current_user_power=current_user_power,
    )

    assert result[1] + result[2] + result[3] == current_user_power


def test_determine_initial_character_power_contributions_assigns_base_power_to_characters_after_first_three():
    owned_character_ids = [1, 2, 3, 4]
    current_user_power = 1000

    result = determine_initial_character_power_contributions(
        owned_character_ids=owned_character_ids,
        current_user_power=current_user_power,
    )

    assert result[4] == current_user_power // 3


def test_determine_initial_character_power_contributions_preserves_owned_character_order():
    owned_character_ids = [1, 2, 3, 4]
    current_user_power = 1000

    original_owned_character_ids = owned_character_ids.copy()

    result = determine_initial_character_power_contributions(
        owned_character_ids=owned_character_ids,
        current_user_power=current_user_power,
    )

    assert owned_character_ids == original_owned_character_ids
    assert owned_character_ids == list(result.keys())


def test_determine_initial_character_power_contributions_raises_when_owned_character_ids_is_empty():
    with pytest.raises(
        ValueError,
        match="owned_character_ids cannot be empty"
    ):
        determine_initial_character_power_contributions(
            owned_character_ids=[],
            current_user_power=1000,
        )

@pytest.mark.parametrize("current_power", [0, -1])
def test_determine_initial_character_power_contributions_raises_when_current_user_power_is_not_positive(
    current_power,
):
    with pytest.raises(
        ValueError,
        match="current_user_power must be greater than 0",
    ):
        determine_initial_character_power_contributions(
            owned_character_ids=[1, 2, 3],
            current_user_power=current_power,
        )


def test_build_initial_user_character_records_builds_records_in_owned_character_order():
    user_id = 1
    owned_character_ids = [1, 2, 3]
    starter_character_id = 1
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
    }
    power_contribution_by_id = {
        1: 334,
        2: 333,
        3: 333,
    }
    expected = [
        {
            "user_id": 1,
            "character_id": 1,
            "acquired_at": datetime(2026, 3, 1),
            "acquisition_source": "tutorial",
            "breakthrough_level": 0,
            "power_contribution": 334,
        },
        {
            "user_id": 1,
            "character_id": 2,
            "acquired_at": datetime(2026, 3, 1),
            "acquisition_source": "historical",
            "breakthrough_level": 0,
            "power_contribution": 333,
        },
        {
            "user_id": 1,
            "character_id": 3,
            "acquired_at": datetime(2026, 3, 1),
            "acquisition_source": "historical",
            "breakthrough_level": 0,
            "power_contribution": 333,
        },
    ]

    result = build_initial_user_character_records(
        user_id=user_id,
        owned_character_ids=owned_character_ids,
        starter_character_id=starter_character_id,
        acquired_at_by_id=acquired_at_by_id,
        power_contribution_by_id=power_contribution_by_id,
    )

    user_ids = [row["user_id"] for row in result]
    character_ids = [row["character_id"] for row in result]
    acquired_ids = [row["acquired_at"] for row in result]
    break_levels = [row["breakthrough_level"] for row in result]
    power_ids = [row["power_contribution"] for row in result]
    assert result == expected
    assert set(user_ids) == {user_id}
    assert character_ids == owned_character_ids
    assert acquired_ids == list(acquired_at_by_id.values())
    assert set(break_levels) == {0}
    assert power_ids == list(power_contribution_by_id.values())

    for i in range(len(result)):
        if i == 0:
            assert result[0]["acquisition_source"] == "tutorial"
        else:
            assert result[i]["acquisition_source"] == "historical"


def test_build_initial_user_character_records_creates_independent_record_objects():
    user_id = 1
    owned_character_ids = [1, 2, 3]
    starter_character_id = 1
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
    }
    power_contribution_by_id = {
        1: 334,
        2: 333,
        3: 333,
    }

    result = build_initial_user_character_records(
        user_id=user_id,
        owned_character_ids=owned_character_ids,
        starter_character_id=starter_character_id,
        acquired_at_by_id=acquired_at_by_id,
        power_contribution_by_id=power_contribution_by_id,
    )

    original_second_character_id = result[1]["character_id"]

    assert result[0] is not result[1]

    result[0]["character_id"] = 20
    assert result[1]["character_id"] == original_second_character_id


def test_build_initial_user_character_records_allows_extra_keys_in_lookup_dicts():
    user_id = 1
    owned_character_ids = [1, 2]
    starter_character_id = 1
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        999: datetime(2026, 3, 1),
    }
    power_contribution_by_id = {
        1: 334,
        2: 333,
        999: 333,
    }

    result = build_initial_user_character_records(
        user_id=user_id,
        owned_character_ids=owned_character_ids,
        starter_character_id=starter_character_id,
        acquired_at_by_id=acquired_at_by_id,
        power_contribution_by_id=power_contribution_by_id,
    )

    assert [record["character_id"] for record in result] == [1, 2]
    assert all(record["character_id"] != 999 for record in result)


def test_build_initial_user_character_records_raises_when_owned_character_ids_is_empty():
    user_id = 1
    owned_character_ids = []
    starter_character_id = 1
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
    }
    power_contribution_by_id = {
        1: 334,
        2: 333,
        3: 333,
    }

    with pytest.raises(
        ValueError,
        match="owned_character_ids cannot be empty"
    ):
        build_initial_user_character_records(
            user_id=user_id,
            owned_character_ids=owned_character_ids,
            starter_character_id=starter_character_id,
            acquired_at_by_id=acquired_at_by_id,
            power_contribution_by_id=power_contribution_by_id,
        )


@pytest.mark.parametrize(
    ("acquired_at_by_id", "power_contribution_by_id", "message"),
    [
        (
            {},
            {
                1: 334,
                2: 333,
                3: 333,
            },
            "acquired_at is missing for owned characters"
        ),
        (
            {
                1: datetime(2026, 3, 1),
                2: datetime(2026, 3, 1),
                3: datetime(2026, 3, 1),
            },
            {},
            "power_contribution is missing for owned characters"
        )
    ]
)
def test_build_initial_user_character_records_raises_when_required_character_data_is_missing(
    acquired_at_by_id,
    power_contribution_by_id,
    message
):
    user_id = 1
    owned_character_ids = [1]
    starter_character_id = 1


    with pytest.raises(
        ValueError,
        match=message
    ):
        build_initial_user_character_records(
            user_id=user_id,
            owned_character_ids=owned_character_ids,
            starter_character_id=starter_character_id,
            acquired_at_by_id=acquired_at_by_id,
            power_contribution_by_id=power_contribution_by_id
        )

def test_build_initial_user_character_records_raises_when_starter_is_not_owned():
    user_id = 1
    owned_character_ids = [1, 2, 3]
    starter_character_id = 4
    acquired_at_by_id = {
        1: datetime(2026, 3, 1),
        2: datetime(2026, 3, 1),
        3: datetime(2026, 3, 1),
    }
    power_contribution_by_id = {
        1: 334,
        2: 333,
        3: 333,
    }

    with pytest.raises(
        ValueError,
        match="starter_character_id must be owned"
    ):
        build_initial_user_character_records(
            user_id=user_id,
            owned_character_ids=owned_character_ids,
            starter_character_id=starter_character_id,
            acquired_at_by_id=acquired_at_by_id,
            power_contribution_by_id=power_contribution_by_id
        )


def test_build_initial_user_character_id_by_character_id_maps_ids_by_position():
    owned_character_ids = [10, 20, 30]
    user_character_ids = [101, 102, 103]

    expected = {
        10: 101,
        20: 102,
        30: 103,
    }

    result = build_initial_user_character_id_by_character_id(
        owned_character_ids=owned_character_ids,
        user_character_ids=user_character_ids,
    )

    assert result == expected

def test_build_initial_user_character_id_by_character_id_returns_empty_dict_for_empty_lists():
    owned_character_ids = []
    user_character_ids = []

    result = build_initial_user_character_id_by_character_id(
        owned_character_ids=owned_character_ids,
        user_character_ids=user_character_ids,
    )

    assert result == {}


@pytest.mark.parametrize(
    ("owned_character_ids", "user_character_ids"),
    [
        ([10, 20, 30, 40], [101, 102, 103]),
        ([10, 20, 30], [101, 102, 103, 104]),
    ],
)
def test_build_initial_user_character_id_by_character_id_raises_when_lengths_differ(
    owned_character_ids,
    user_character_ids,
):

    with pytest.raises(
        ValueError,
        match="owned_character_ids and user_character_ids must have the same length",
    ):
        build_initial_user_character_id_by_character_id(
            owned_character_ids=owned_character_ids,
            user_character_ids=user_character_ids,
        )

def test_build_initial_user_character_id_by_character_id_does_not_modify_inputs():
    owned_character_ids = [10, 20, 30]
    owned_character_ids_copy = owned_character_ids.copy()

    user_character_ids = [101, 102, 103]
    user_character_ids_copy = user_character_ids.copy()

    build_initial_user_character_id_by_character_id(
        owned_character_ids=owned_character_ids,
        user_character_ids=user_character_ids,
    )

    assert owned_character_ids_copy == owned_character_ids
    assert user_character_ids_copy == user_character_ids


@pytest.mark.parametrize(
    ("account_age_days", "expected_result"),
    [
        (0, False),
        (180, False),
        (181, True),
        (240, True),
    ],
)
def test_determine_initial_current_stage_cleared_returns_expected_value(
    account_age_days,
    expected_result,
):
    result = determine_initial_current_stage_cleared(
        account_age_days=account_age_days,
    )

    assert result == expected_result

def test_determine_initial_current_stage_cleared_raises_for_negative_account_age():
    with pytest.raises(
        ValueError,
        match="account_age_days must be greater than or equal to 0",
    ):
        determine_initial_current_stage_cleared(account_age_days=-1)

@pytest.mark.parametrize(
    ("signup_at", "analysis_start", "expected_days"),
    [
        (
            datetime(2026, 9, 15, 0, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 15, 23, 59, tzinfo=GAME_TIMEZONE),
            0,
        ),
        (
            datetime(2026, 9, 14, 23, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 15, 0, 0, tzinfo=GAME_TIMEZONE),
            1,
        ),
        (
            datetime(2026, 1, 28, 0, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 25, 0, 0, tzinfo=GAME_TIMEZONE),
            240,
        ),
    ],
)
def test_calculate_account_age_days_returns_expected_kst_date_difference(
    signup_at,
    analysis_start,
    expected_days,
):
    result = calculate_account_age_days(
        signup_at=signup_at,
        analysis_start=analysis_start,
    )

    assert result == expected_days


def test_calculate_account_age_days_converts_other_timezones_to_kst_before_comparing_dates():
    signup_at = datetime(2026, 9, 15, 0, 0, tzinfo=ZoneInfo("UTC"))
    analysis_start = datetime(2026, 9, 15, 23, 59, tzinfo=GAME_TIMEZONE)

    result = calculate_account_age_days(
        signup_at=signup_at,
        analysis_start=analysis_start,
    )

    assert result == 0


def test_calculate_account_age_days_raises_when_signup_kst_date_is_after_analysis_start():
    signup_at = datetime(2026, 9, 16, 0, 0, tzinfo=GAME_TIMEZONE)
    analysis_start = datetime(2026, 9, 15, 23, 59, tzinfo=GAME_TIMEZONE)

    with pytest.raises(
        ValueError,
        match="signup_at cannot be later than analysis_start",
    ):
        calculate_account_age_days(
            signup_at=signup_at,
            analysis_start=analysis_start,
        )




@patch(
    "src.generators.initial_user_generator.build_initial_user_character_records"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_character_power_contributions"
)
@patch(
    "src.generators.initial_user_generator.generate_initial_character_acquired_at_by_id"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_owned_character_ids"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_user_character_count"
)
def test_generate_initial_user_character_data_returns_expected_generated_data(
    mock_determine_character_count,
    mock_determine_owned,
    mock_generate_acquired,
    mock_determine_power,
    mock_build_records,
):
    signup_at = datetime(
        2026, 3, 28, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )
    analysis_start = datetime(
        2026, 9, 25, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )

    first_attempt_at = datetime(
        2026, 4, 1, 12, 0,
        tzinfo=GAME_TIMEZONE,
    )

    stage_attempt_histories = [
        {
            "attempted_at": first_attempt_at,
        }
    ]

    characters_by_id = {
        cid: _character(cid, "ARON" if cid == 1 else f"CHAR_{cid}", 4, signup_at - timedelta(days=1))
        for cid in (1, 2, 3)
    }
    rng = random.Random(42)

    owned_character_ids = [1, 2, 3]

    acquired_at_by_id = {
        1: signup_at,
        2: datetime(2026, 3, 29, tzinfo=GAME_TIMEZONE),
        3: datetime(2026, 3, 30, tzinfo=GAME_TIMEZONE),
    }

    power_contribution_by_id = {
        1: 600,
        2: 600,
        3: 600,
    }

    user_character_records = [
        {"character_id": 1},
        {"character_id": 2},
        {"character_id": 3},
    ]

    mock_determine_character_count.return_value = 3
    mock_determine_owned.return_value = owned_character_ids
    mock_generate_acquired.return_value = acquired_at_by_id
    mock_determine_power.return_value = power_contribution_by_id
    mock_build_records.return_value = user_character_records

    result = generate_initial_user_character_data(
        user_id=10,
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_user_power=1800,
        stage_attempt_histories=stage_attempt_histories,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    assert result[0] is user_character_records
    assert result[1] is owned_character_ids
    assert result[2] is acquired_at_by_id


@pytest.mark.parametrize(
    ("stage_attempt_histories", "expected_has_history"),
    [
        (
            [],
            False,
        ),
        (
            [
                {
                    "attempted_at": datetime(
                        2026,
                        4,
                        1,
                        12,
                        0,
                        tzinfo=GAME_TIMEZONE,
                    ),
                }
            ],
            True,
        ),
    ],
)
@patch(
    "src.generators.initial_user_generator.build_initial_user_character_records"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_character_power_contributions"
)
@patch(
    "src.generators.initial_user_generator.generate_initial_character_acquired_at_by_id"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_owned_character_ids"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_user_character_count"
)
def test_generate_initial_user_character_data_passes_account_age_and_history_presence_to_character_count(
    mock_determine_character_count,
    mock_determine_owned,
    mock_generate_acquired,
    mock_determine_power,
    mock_build_records,
    stage_attempt_histories,
    expected_has_history,
):
    signup_at = datetime(
        2026, 3, 28, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )
    analysis_start = datetime(
        2026, 9, 25, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    mock_determine_character_count.return_value = 3
    mock_determine_owned.return_value = [1, 2, 3]
    mock_generate_acquired.return_value = {
        1: signup_at,
        2: signup_at,
        3: signup_at,
    }
    mock_determine_power.return_value = {
        1: 600,
        2: 600,
        3: 600,
    }
    mock_build_records.return_value = []

    generate_initial_user_character_data(
        user_id=10,
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_user_power=1800,
        stage_attempt_histories=stage_attempt_histories,
        characters_by_id={
            cid: _character(cid, "ARON" if cid == 1 else f"CHAR_{cid}", 4, signup_at - timedelta(days=1))
            for cid in (1, 2, 3)
        },
        rng=rng,
    )

    mock_determine_character_count.assert_called_once_with(
        account_age_days=181,
        has_historical_stage_attempts=expected_has_history,
        rng=rng,
    )


@pytest.mark.parametrize(
    ("stage_attempt_histories", "expected_first_attempt_at"),
    [
        (
            [],
            None,
        ),
        (
            [
                {
                    "attempted_at": datetime(
                        2026,
                        4,
                        1,
                        12,
                        0,
                        tzinfo=GAME_TIMEZONE,
                    ),
                },
                {
                    "attempted_at": datetime(
                        2026,
                        4,
                        5,
                        12,
                        0,
                        tzinfo=GAME_TIMEZONE,
                    ),
                },
            ],
            datetime(
                2026,
                4,
                1,
                12,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
        ),
    ],
)
@patch(
    "src.generators.initial_user_generator.build_initial_user_character_records"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_character_power_contributions"
)
@patch(
    "src.generators.initial_user_generator.generate_initial_character_acquired_at_by_id"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_owned_character_ids"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_user_character_count"
)
def test_generate_initial_user_character_data_uses_first_historical_attempt_time_for_acquisition(
    mock_determine_character_count,
    mock_determine_owned,
    mock_generate_acquired,
    mock_determine_power,
    mock_build_records,
    stage_attempt_histories,
    expected_first_attempt_at,
):
    signup_at = datetime(
        2026, 3, 28, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )
    analysis_start = datetime(
        2026, 9, 25, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )

    rng = random.Random(42)

    owned_character_ids = [1, 2, 3]

    mock_determine_character_count.return_value = 3
    mock_determine_owned.return_value = owned_character_ids
    mock_generate_acquired.return_value = {
        1: signup_at,
        2: signup_at,
        3: signup_at,
    }
    mock_determine_power.return_value = {
        1: 600,
        2: 600,
        3: 600,
    }
    mock_build_records.return_value = []

    generate_initial_user_character_data(
        user_id=10,
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_user_power=1800,
        stage_attempt_histories=stage_attempt_histories,
        characters_by_id={
            cid: _character(cid, "ARON" if cid == 1 else f"CHAR_{cid}", 4, signup_at - timedelta(days=1))
            for cid in (1, 2, 3)
        },
        rng=rng,
    )

    mock_generate_acquired.assert_called_once_with(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=analysis_start,
        first_historical_attempt_at=expected_first_attempt_at,
        rng=rng,
        released_at_by_id={cid: signup_at - timedelta(days=1) for cid in owned_character_ids},
    )


@patch(
    "src.generators.initial_user_generator.build_initial_user_character_records"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_character_power_contributions"
)
@patch(
    "src.generators.initial_user_generator.generate_initial_character_acquired_at_by_id"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_owned_character_ids"
)
@patch(
    "src.generators.initial_user_generator.determine_initial_user_character_count"
)
def test_generate_initial_user_character_data_passes_generated_values_between_helpers(
    mock_determine_character_count,
    mock_determine_owned,
    mock_generate_acquired,
    mock_determine_power,
    mock_build_records,
):
    signup_at = datetime(
        2026, 3, 28, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )
    analysis_start = datetime(
        2026, 9, 25, 0, 0,
        tzinfo=GAME_TIMEZONE,
    )

    first_attempt_at = datetime(
        2026, 4, 1, 12, 0,
        tzinfo=GAME_TIMEZONE,
    )

    stage_attempt_histories = [
        {
            "attempted_at": first_attempt_at,
        }
    ]

    characters_by_id = {
        cid: _character(cid, "ARON" if cid == 1 else f"CHAR_{cid}", 4, signup_at - timedelta(days=1))
        for cid in (1, 3, 5, 7)
    }
    rng = random.Random(42)

    owned_character_ids = [1, 3, 5, 7]

    acquired_at_by_id = {
        1: signup_at,
        3: datetime(2026, 3, 29, tzinfo=GAME_TIMEZONE),
        5: datetime(2026, 3, 30, tzinfo=GAME_TIMEZONE),
        7: datetime(2026, 3, 31, tzinfo=GAME_TIMEZONE),
    }

    power_contribution_by_id = {
        1: 600,
        3: 600,
        5: 600,
        7: 600,
    }

    user_character_records = [
        {"character_id": 1},
        {"character_id": 3},
        {"character_id": 5},
        {"character_id": 7},
    ]

    mock_determine_character_count.return_value = 4
    mock_determine_owned.return_value = owned_character_ids
    mock_generate_acquired.return_value = acquired_at_by_id
    mock_determine_power.return_value = power_contribution_by_id
    mock_build_records.return_value = user_character_records

    generate_initial_user_character_data(
        user_id=10,
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_user_power=1800,
        stage_attempt_histories=stage_attempt_histories,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    mock_determine_owned.assert_called_once_with(
        target_character_count=4,
        reference_time=analysis_start,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    mock_generate_acquired.assert_called_once_with(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=analysis_start,
        first_historical_attempt_at=first_attempt_at,
        rng=rng,
        released_at_by_id={cid: character.released_at for cid, character in characters_by_id.items()},
    )

    mock_determine_power.assert_called_once_with(
        owned_character_ids=owned_character_ids,
        current_user_power=1800,
    )

    mock_build_records.assert_called_once_with(
        user_id=10,
        owned_character_ids=owned_character_ids,
        starter_character_id=1,
        acquired_at_by_id=acquired_at_by_id,
        power_contribution_by_id=power_contribution_by_id,
    )

    assert (
        mock_determine_character_count.call_args.kwargs["rng"]
        is rng
    )
    assert (
        mock_determine_owned.call_args.kwargs["rng"]
        is rng
    )
    assert (
        mock_generate_acquired.call_args.kwargs["rng"]
        is rng
    )
