from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, NoResultFound

from src.database import engine
from src.repositories.user_character_repository import (
    fetch_user_character_state,
    insert_gacha_user_character,
    insert_initial_user_character_records,
    update_user_character_breakthrough_level,
)


def test_insert_initial_user_character_records_returns_ids_in_input_order():
    connection = MagicMock()

    first_result = MagicMock()
    first_result.scalar_one.return_value = 101

    second_result = MagicMock()
    second_result.scalar_one.return_value = 102

    connection.execute.side_effect = [
        first_result,
        second_result,
    ]

    records = [
        {
            "user_id": 1,
            "character_id": 10,
            "acquired_at": datetime(2026, 3, 1),
            "acquisition_source": "tutorial",
            "breakthrough_level": 0,
            "power_contribution": 334,
        },
        {
            "user_id": 1,
            "character_id": 20,
            "acquired_at": datetime(2026, 3, 2),
            "acquisition_source": "historical",
            "breakthrough_level": 0,
            "power_contribution": 333,
        },
    ]

    result = insert_initial_user_character_records(
        connection=connection,
        user_character_records=records,
    )

    assert result == [101, 102]
    assert connection.execute.call_count == 2


def test_insert_initial_user_character_records_passes_records_in_input_order():
    connection = MagicMock()

    first_result = MagicMock()
    first_result.scalar_one.return_value = 101

    second_result = MagicMock()
    second_result.scalar_one.return_value = 102

    connection.execute.side_effect = [
        first_result,
        second_result,
    ]

    records = [
        {
            "user_id": 1,
            "character_id": 10,
            "acquired_at": datetime(2026, 3, 1),
            "acquisition_source": "tutorial",
            "breakthrough_level": 0,
            "power_contribution": 334,
        },
        {
            "user_id": 1,
            "character_id": 20,
            "acquired_at": datetime(2026, 3, 2),
            "acquisition_source": "historical",
            "breakthrough_level": 0,
            "power_contribution": 333,
        },
    ]

    insert_initial_user_character_records(
        connection=connection,
        user_character_records=records,
    )

    assert connection.execute.call_args_list[0].args[1] == records[0]
    assert connection.execute.call_args_list[1].args[1] == records[1]


def test_insert_initial_user_character_records_does_not_modify_input_records():
    connection = MagicMock()

    execute_result = MagicMock()
    execute_result.scalar_one.return_value = 101
    connection.execute.return_value = execute_result

    records = [
        {
            "user_id": 1,
            "character_id": 10,
            "acquired_at": datetime(2026, 3, 1),
            "acquisition_source": "tutorial",
            "breakthrough_level": 0,
            "power_contribution": 334,
        },
    ]

    original_records = [record.copy() for record in records]

    insert_initial_user_character_records(
        connection=connection,
        user_character_records=records,
    )

    assert records == original_records


def test_insert_initial_user_character_records_returns_empty_list_for_empty_input():
    connection = MagicMock()

    result = insert_initial_user_character_records(
        connection=connection,
        user_character_records=[],
    )

    assert result == []
    connection.execute.assert_not_called()


def test_insert_initial_user_character_records_uses_expected_insert_sql():
    connection = MagicMock()

    execute_result = MagicMock()
    execute_result.scalar_one.return_value = 101
    connection.execute.return_value = execute_result

    records = [
        {
            "user_id": 1,
            "character_id": 10,
            "acquired_at": datetime(2026, 3, 1),
            "acquisition_source": "tutorial",
            "breakthrough_level": 0,
            "power_contribution": 334,
        },
    ]

    insert_initial_user_character_records(
        connection=connection,
        user_character_records=records,
    )

    query = connection.execute.call_args.args[0]
    sql = " ".join(str(query).split())
    expected_sql = (
        "INSERT INTO ops.user_characters( "
        "user_id, character_id, acquired_at, acquisition_source, "
        "breakthrough_level, power_contribution "
        ") VALUES( "
        ":user_id, :character_id, :acquired_at, :acquisition_source, "
        ":breakthrough_level, :power_contribution "
        ") RETURNING user_character_id"
    )

    assert sql == expected_sql
    assert "INSERT INTO ops.user_characters" in sql
    assert "user_id" in sql
    assert "character_id" in sql
    assert "acquired_at" in sql
    assert "acquisition_source" in sql
    assert "breakthrough_level" in sql
    assert "power_contribution" in sql

    assert ":user_id" in sql
    assert ":character_id" in sql
    assert ":acquired_at" in sql
    assert ":acquisition_source" in sql
    assert ":breakthrough_level" in sql
    assert ":power_contribution" in sql

    assert "RETURNING user_character_id" in sql




def test_insert_gacha_user_character_inserts_new_character_and_returns_id(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            candidate = connection.execute(
                text(
                    """
                    SELECT
                        u.user_id,
                        c.character_id
                    FROM ops.users AS u
                    CROSS JOIN ops.characters AS c
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM ops.user_characters AS uc
                        WHERE uc.user_id = u.user_id
                          AND uc.character_id = c.character_id
                    )
                    ORDER BY u.user_id, c.character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            acquired_at = datetime(
                2026,
                9,
                21,
                12,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            )

            user_character_id = insert_gacha_user_character(
                connection=connection,
                user_id=candidate["user_id"],
                character_id=candidate["character_id"],
                acquired_at=acquired_at,
                acquisition_source="free_gacha",
                power_contribution=350,
            )

            saved_row = connection.execute(
                text(
                    """
                    SELECT
                        user_character_id,
                        user_id,
                        character_id,
                        acquired_at,
                        acquisition_source,
                        breakthrough_level,
                        power_contribution
                    FROM ops.user_characters
                    WHERE user_character_id = :user_character_id
                    """
                ),
                {
                    "user_character_id": user_character_id,
                },
            ).mappings().one()

            assert saved_row["user_character_id"] == user_character_id
            assert saved_row["user_id"] == candidate["user_id"]
            assert saved_row["character_id"] == candidate["character_id"]
            assert saved_row["acquired_at"] == acquired_at
            assert saved_row["acquisition_source"] == "free_gacha"
            assert saved_row["breakthrough_level"] == 0
            assert saved_row["power_contribution"] == 350

        finally:
            transaction.rollback()


def test_insert_gacha_user_character_rejects_duplicate_character(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            existing = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        character_id
                    FROM ops.user_characters
                    ORDER BY user_character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            with pytest.raises(IntegrityError):
                insert_gacha_user_character(
                    connection=connection,
                    user_id=existing["user_id"],
                    character_id=existing["character_id"],
                    acquired_at=datetime(
                        2026,
                        9,
                        21,
                        12,
                        0,
                        tzinfo=timezone(timedelta(hours=9)),
                    ),
                    acquisition_source="free_gacha",
                    power_contribution=350,
                )

        finally:
            transaction.rollback()


@pytest.mark.parametrize(
    ("acquisition_source", "power_contribution"),
    [
        ("invalid_source", 350),
        ("free_gacha", -1),
    ],
)
def test_insert_gacha_user_character_rejects_invalid_constraints(
    acquisition_source,
    power_contribution,
    postgres_sample,
):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            candidate = connection.execute(
                text(
                    """
                    SELECT
                        u.user_id,
                        c.character_id
                    FROM ops.users AS u
                    CROSS JOIN ops.characters AS c
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM ops.user_characters AS uc
                        WHERE uc.user_id = u.user_id
                          AND uc.character_id = c.character_id
                    )
                    ORDER BY u.user_id, c.character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            with pytest.raises(IntegrityError):
                insert_gacha_user_character(
                    connection=connection,
                    user_id=candidate["user_id"],
                    character_id=candidate["character_id"],
                    acquired_at=datetime(
                        2026,
                        9,
                        21,
                        12,
                        0,
                        tzinfo=timezone(timedelta(hours=9)),
                    ),
                    acquisition_source=acquisition_source,
                    power_contribution=power_contribution,
                )

        finally:
            transaction.rollback()



def test_update_user_character_breakthrough_level_updates_expected_transition(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            user_character_id = connection.execute(
                text(
                    """
                    SELECT user_character_id
                    FROM ops.user_characters
                    ORDER BY user_character_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            connection.execute(
                text(
                    """
                    UPDATE ops.user_characters
                    SET breakthrough_level = 5
                    WHERE user_character_id = :user_character_id
                    """
                ),
                {
                    "user_character_id": user_character_id,
                },
            )

            update_user_character_breakthrough_level(
                connection=connection,
                user_character_id=user_character_id,
                breakthrough_level_before=5,
                breakthrough_level_after=6,
            )

            saved_level = connection.execute(
                text(
                    """
                    SELECT breakthrough_level
                    FROM ops.user_characters
                    WHERE user_character_id = :user_character_id
                    """
                ),
                {
                    "user_character_id": user_character_id,
                },
            ).scalar_one()

            assert saved_level == 6

        finally:
            transaction.rollback()


def test_update_user_character_breakthrough_level_rejects_stale_state(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            user_character_id = connection.execute(
                text(
                    """
                    SELECT user_character_id
                    FROM ops.user_characters
                    ORDER BY user_character_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            connection.execute(
                text(
                    """
                    UPDATE ops.user_characters
                    SET breakthrough_level = 2
                    WHERE user_character_id = :user_character_id
                    """
                ),
                {
                    "user_character_id": user_character_id,
                },
            )

            with pytest.raises(NoResultFound):
                update_user_character_breakthrough_level(
                    connection=connection,
                    user_character_id=user_character_id,
                    breakthrough_level_before=3,
                    breakthrough_level_after=4,
                )

            saved_level = connection.execute(
                text(
                    """
                    SELECT breakthrough_level
                    FROM ops.user_characters
                    WHERE user_character_id = :user_character_id
                    """
                ),
                {
                    "user_character_id": user_character_id,
                },
            ).scalar_one()

            assert saved_level == 2

        finally:
            transaction.rollback()

def test_fetch_user_character_state_returns_character_state_mappings(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            user_id = connection.execute(
                text(
                    """
                    SELECT user_id
                    FROM ops.user_characters
                    GROUP BY user_id
                    HAVING COUNT(*) >= 2
                    ORDER BY user_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            expected_rows = connection.execute(
                text(
                    """
                    SELECT
                        user_character_id,
                        character_id,
                        breakthrough_level,
                        power_contribution,
                        acquired_at
                    FROM ops.user_characters
                    WHERE user_id = :user_id
                    ORDER BY character_id
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).mappings().all()

            (
                breakthrough_level_by_character_id,
                power_contribution_by_character_id,
                user_character_id_by_character_id,
                acquired_at_by_character_id,
            ) = fetch_user_character_state(
                connection=connection,
                user_id=user_id,
            )

            expected_breakthrough_levels = {
                row["character_id"]: row["breakthrough_level"]
                for row in expected_rows
            }

            expected_power_contributions = {
                row["character_id"]: row["power_contribution"]
                for row in expected_rows
            }

            expected_user_character_ids = {
                row["character_id"]: row["user_character_id"]
                for row in expected_rows
            }

            expected_acquired_at = {
                row["character_id"]: row["acquired_at"]
                for row in expected_rows
            }

            assert (
                breakthrough_level_by_character_id
                == expected_breakthrough_levels
            )
            assert (
                power_contribution_by_character_id
                == expected_power_contributions
            )
            assert (
                user_character_id_by_character_id
                == expected_user_character_ids
            )
            assert acquired_at_by_character_id == expected_acquired_at

        finally:
            transaction.rollback()


def test_fetch_user_character_state_returns_empty_mappings_when_user_has_no_characters(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            user_id = connection.execute(
                text(
                    """
                    INSERT INTO ops.users(
                        signup_at,
                        platform,
                        account_level,
                        account_exp_total,
                        current_power,
                        current_stage_id,
                        last_login_at
                    )
                    SELECT
                        signup_at,
                        platform,
                        account_level,
                        account_exp_total,
                        current_power,
                        current_stage_id,
                        last_login_at
                    FROM ops.users
                    ORDER BY user_id
                    LIMIT 1
                    RETURNING user_id
                    """
                )
            ).scalar_one()

            (
                breakthrough_level_by_character_id,
                power_contribution_by_character_id,
                user_character_id_by_character_id,
                acquired_at_by_character_id,
            ) = fetch_user_character_state(
                connection=connection,
                user_id=user_id,
            )

            assert breakthrough_level_by_character_id == {}
            assert power_contribution_by_character_id == {}
            assert user_character_id_by_character_id == {}
            assert acquired_at_by_character_id == {}

        finally:
            transaction.rollback()
