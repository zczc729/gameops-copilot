import random
from datetime import datetime, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from src.generators.crash_generator import (
    determine_crash_probability,
    should_generate_crash,
    select_post_crash_behavior,
    generate_reconnection_started_at,
    determine_post_crash_next_day_login_probability,
    should_generate_crash_cs_ticket,
)

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")


@pytest.mark.parametrize(
    ("platform, game_version_id, stage_id, occurred_at, expected_probability"),
    [
        ("ios", 1, 101, datetime(2026, 9, 26, 9, 59, 59, 999999, tzinfo=GAME_TIMEZONE), 0.01),
        ("ios", 1, 101, datetime(2026, 9, 26, 10, 0, tzinfo=GAME_TIMEZONE), 0.18),
        ("ios", 1, 101, datetime(2026, 9, 28, 17, 59, 59, 999999, tzinfo=GAME_TIMEZONE), 0.18),
        ("ios", 1, 101, datetime(2026, 9, 28, 18, 0, tzinfo=GAME_TIMEZONE), 0.01),
        ("android", 1, 101, datetime(2026, 9, 27, 10, 0, tzinfo=GAME_TIMEZONE), 0.01),
        ("ios", 2, 101, datetime(2026, 9, 27, 10, 0, tzinfo=GAME_TIMEZONE), 0.01),
        ("ios", 1, 102, datetime(2026, 9, 27, 10, 0, tzinfo=GAME_TIMEZONE), 0.01),
        ("ios", 1, 101, datetime(2026, 9, 27, 10, 0, tzinfo=GAME_TIMEZONE), 0.18),
    ],
)
def test_determine_crash_probability_respects_incident_scope(
    platform,
    game_version_id,
    stage_id,
    occurred_at,
    expected_probability,
):
    incident_rule = {
        "starts_at": datetime(2026, 9, 26, 10, 0, tzinfo=GAME_TIMEZONE),
        "ends_at": datetime(2026, 9, 28, 18, 0, tzinfo=GAME_TIMEZONE),
        "target_platform": "ios",
        "target_stage_id": 101,
        "target_version_id": 1,
        "parameter_config": {
            "baseline_crash_probability": 0.01,
            "incident_crash_probability": 0.18,
        },
    }

    result = determine_crash_probability(
        platform=platform,
        game_version_id=game_version_id,
        stage_id=stage_id,
        occurred_at=occurred_at,
        incident_rule=incident_rule,
    )

    assert result == expected_probability


@pytest.mark.parametrize(
    ("crash_probability", "expect"),
    [
        (0.1, False),
        (0.5, False),
        (0.7, True),
    ],
)
def test_should_generate_crash_uses_probability_threshold(
    crash_probability,
    expect,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.5

    result = should_generate_crash(
        crash_probability=crash_probability,
        rng=rng,
    )

    assert result == expect


@pytest.mark.parametrize("crash_probability", [-1, 1.1])
def test_should_generate_crash_rejects_invalid_probability(
    crash_probability,
):
    rng = Mock(spec=random.Random)

    with pytest.raises(ValueError, match="crash_probability must be between 0 and 1"):
        should_generate_crash(crash_probability=crash_probability, rng=rng)

    rng.random.assert_not_called()


def test_select_post_crash_behavior_uses_configured_probabilities():
    behavior_probabilities = {
        "reconnect_within_10_minutes": 0.55,
        "stop_playing_same_day": 0.30,
        "skip_next_day": 0.15,
    }

    rng = Mock(random.Random)
    rng.choices.return_value = ["skip_next_day"]

    result = select_post_crash_behavior(
        behavior_probabilities=behavior_probabilities,
        rng=rng,
    )

    assert result == "skip_next_day"
    rng.choices.assert_called_once_with(
        population=list(behavior_probabilities.keys()),
        weights=list(behavior_probabilities.values()),
        k=1,
    )


@pytest.mark.parametrize(
    ("behavior_probabilities", "error"),
    [
        ({}, "behavior_probabilities must not be empty"),
        (
            {
                "reconnect_within_10_minutes": -0.55,
                "stop_playing_same_day": -0.30,
                "skip_next_day": -0.15,
            },
            "behavior probabilities must be non-negative",
        ),
        (
            {
                "reconnect_within_10_minutes": 0.55,
                "stop_playing_same_day": 0.30,
                "skip_next_day": 0.14,
            },
            "behavior probabilities must sum to 1",
        ),
    ],
)
def test_select_post_crash_behavior_rejects_invalid_probabilities(
    behavior_probabilities,
    error,
):
    with pytest.raises(ValueError, match=error):
        rng = Mock(random.Random)

        select_post_crash_behavior(
            behavior_probabilities=behavior_probabilities,
            rng=rng,
        )

    rng.choices.assert_not_called()


@pytest.mark.parametrize("random_seconds", [1, 300, 600])
def test_generate_reconnection_started_at_uses_selected_delay(
    random_seconds,
):
    crashed_at = datetime(2026, 9, 27, 10, 0, 0, tzinfo=GAME_TIMEZONE)
    rng = Mock(random.Random)
    rng.randint.return_value = random_seconds

    result = generate_reconnection_started_at(
        crashed_at=crashed_at,
        rng=rng,
    )

    assert result == crashed_at + timedelta(seconds=random_seconds)
    rng.randint.assert_called_once_with(1, 600)


@pytest.mark.parametrize(
    ("post_crash_behavior", "expected_probability"),
    [
        ("skip_next_day", 0.0),
        ("reconnect_within_10_minutes", 0.65),
        ("stop_playing_same_day", 0.58),
    ],
)
def test_determine_post_crash_next_day_login_probability(
    post_crash_behavior,
    expected_probability,
):
    base_login_probability = 0.7

    next_day_login_penalty_pp = {
        "reconnected": 5,
        "stopped_same_day": 12,
    }

    result = determine_post_crash_next_day_login_probability(
        base_login_probability=base_login_probability,
        post_crash_behavior=post_crash_behavior,
        next_day_login_penalty_pp=next_day_login_penalty_pp,
    )

    assert 0.0 <= result <= 1.0
    assert result == pytest.approx(expected_probability)


@pytest.mark.parametrize(
    ("base_login_probability", "post_crash_behavior", "error"),
    [
        (-1, "skip_next_day", "base_login_probability must be between 0 and 1"),
        (0.5, "unknown", "unsupported post_crash_behavior: unknown"),
    ],
)
def test_determine_post_crash_next_day_login_probability_rejects_invalid_input(
    base_login_probability,
    post_crash_behavior,
    error,
):
    next_day_login_penalty_pp = {
        "reconnected": 5,
        "stopped_same_day": 12,
    }

    with pytest.raises(
        ValueError,
        match=error,
    ):
        determine_post_crash_next_day_login_probability(
            base_login_probability=base_login_probability,
            post_crash_behavior=post_crash_behavior,
            next_day_login_penalty_pp=next_day_login_penalty_pp,
        )


@pytest.mark.parametrize(
    ("cs_ticket_probability", "expect"),
    [
        (0.0, False),
        (1.0, True),
        (0.25, False),
    ]
)
def test_should_generate_crash_cs_ticket_returns_expected_result(
    cs_ticket_probability,
    expect
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.25

    result = should_generate_crash_cs_ticket(
        cs_ticket_probability=cs_ticket_probability,
        rng=rng,
    )

    assert result == expect

def test_should_generate_crash_cs_ticket_rejects_invalid_probability():
    with pytest.raises(
        ValueError,
        match="cs_ticket_probability must be between 0.0 and 1.0: -1"
    ):
        should_generate_crash_cs_ticket(
            cs_ticket_probability=-1,
            rng=random.Random(42),
        )
