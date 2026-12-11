from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.database import engine
from src.repositories.growth_event_repository import (
    insert_gacha_breakthrough_growth_event,
    insert_growth_event,
)


def test_insert_gacha_breakthrough_growth_event_applies_power_increase(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            user_character = connection.execute(
                text(
                    """
                    SELECT
                        uc.user_character_id,
                        uc.user_id,
                        uc.power_contribution,
                        u.current_power
                    FROM ops.user_characters AS uc
                    JOIN ops.users AS u
                      ON u.user_id = uc.user_id
                    ORDER BY uc.user_character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            user_character_id = user_character["user_character_id"]
            user_id = user_character["user_id"]

            power_before = user_character["current_power"]
            character_power_before = user_character["power_contribution"]

            power_delta = 300

            occurred_at = datetime(
                2026,
                9,
                21,
                15,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            )

            growth_event_id = insert_gacha_breakthrough_growth_event(
                connection=connection,
                user_id=user_id,
                user_character_id=user_character_id,
                session_id=None,
                power_delta=power_delta,
                occurred_at=occurred_at,
            )

            saved_event = connection.execute(
                text(
                    """
                    SELECT
                        growth_event_id,
                        user_id,
                        user_character_id,
                        session_id,
                        growth_type,
                        power_before,
                        power_after,
                        power_delta,
                        occurred_at
                    FROM ops.growth_events
                    WHERE growth_event_id = :growth_event_id
                    """
                ),
                {
                    "growth_event_id": growth_event_id,
                },
            ).mappings().one()

            updated_user_power = connection.execute(
                text(
                    """
                    SELECT current_power
                    FROM ops.users
                    WHERE user_id = :user_id
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).scalar_one()

            updated_character_power = connection.execute(
                text(
                    """
                    SELECT power_contribution
                    FROM ops.user_characters
                    WHERE user_character_id = :user_character_id
                    """
                ),
                {
                    "user_character_id": user_character_id,
                },
            ).scalar_one()

            assert saved_event["growth_event_id"] == growth_event_id
            assert saved_event["user_id"] == user_id
            assert saved_event["user_character_id"] == user_character_id
            assert saved_event["session_id"] is None
            assert saved_event["growth_type"] == "breakthrough"
            assert saved_event["power_delta"] == power_delta

            assert saved_event["power_before"] == power_before
            assert saved_event["power_after"] == power_before + power_delta

            assert updated_user_power == power_before + power_delta
            assert (
                updated_character_power
                == character_power_before + power_delta
            )

        finally:
            transaction.rollback()

@pytest.mark.parametrize(
    "growth_type",
    [
        "character_level",
        "equipment_upgrade",
        "skill_upgrade",
        "rarity_upgrade",
        "breakthrough",
    ],
)
def test_insert_growth_event_inserts_event_and_returns_id(
    growth_type,
):
    connection = Mock(spec=Connection)

    result = Mock()
    result.scalar_one.return_value = 123
    connection.execute.return_value = result

    occurred_at = datetime(
        2026,
        9,
        30,
        19,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    growth_event_id = insert_growth_event(
        connection=connection,
        user_id=10,
        user_character_id=20,
        session_id=30,
        growth_type=growth_type,
        power_delta=50,
        occurred_at=occurred_at,
    )

    assert growth_event_id == 123

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]
    params = query.compile().params

    assert params["user_id"] == 10
    assert params["user_character_id"] == 20
    assert params["session_id"] == 30
    assert params["growth_type"] == growth_type
    assert params["power_delta"] == 50
    assert params["occurred_at"] == occurred_at

    assert "power_before" not in params
    assert "power_after" not in params

    result.scalar_one.assert_called_once_with()

@pytest.mark.parametrize(
    "power_delta",
    [
        0,
        -1,
    ],
)
def test_insert_growth_event_rejects_non_positive_power_delta(
    power_delta,
):
    connection = Mock(spec=Connection)

    with pytest.raises(
        ValueError,
        match="power_delta must be greater than 0",
    ):
        insert_growth_event(
            connection=connection,
            user_id=10,
            user_character_id=20,
            session_id=30,
            growth_type="character_level",
            power_delta=power_delta,
            occurred_at=datetime(
                2026,
                9,
                30,
                19,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            ),
        )

    connection.execute.assert_not_called()

def test_insert_growth_event_rejects_unsupported_growth_type():
    connection = Mock(spec=Connection)

    with pytest.raises(
        ValueError,
        match="unsupported growth_type",
    ):
        insert_growth_event(
            connection=connection,
            user_id=10,
            user_character_id=20,
            session_id=30,
            growth_type="invalid_growth",
            power_delta=50,
            occurred_at=datetime(
                2026,
                9,
                30,
                19,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            ),
        )

    connection.execute.assert_not_called()
