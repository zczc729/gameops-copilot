from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.database import engine
from src.repositories.gacha_repository import insert_gacha_pull


def test_insert_gacha_pull_inserts_row_and_returns_id(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            session_row = connection.execute(
                text(
                    """
                    SELECT session_id, user_id
                    FROM ops.sessions
                    ORDER BY session_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            character_id = connection.execute(
                text(
                    """
                    SELECT character_id
                    FROM ops.characters
                    ORDER BY character_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            pulled_at = datetime(2026, 9, 21, 12, 0)

            gacha_pull_id = insert_gacha_pull(
                connection=connection,
                user_id=session_row["user_id"],
                session_id=session_row["session_id"],
                pulled_at=pulled_at,
                banner_code="standard",
                cost_resource_type="free",
                cost_amount=0,
                result_character_id=character_id,
                is_duplicate=False,
                breakthrough_level_after=0,
            )

            saved_row = connection.execute(
                text(
                    """
                    SELECT
                        gacha_pull_id,
                        user_id,
                        session_id,
                        pulled_at,
                        banner_code,
                        cost_resource_type,
                        cost_amount,
                        result_character_id,
                        is_duplicate,
                        breakthrough_level_after
                    FROM ops.gacha_pulls
                    WHERE gacha_pull_id = :gacha_pull_id
                    """
                ),
                {
                    "gacha_pull_id": gacha_pull_id,
                },
            ).mappings().one()

            assert saved_row["gacha_pull_id"] == gacha_pull_id
            assert saved_row["user_id"] == session_row["user_id"]
            assert saved_row["session_id"] == session_row["session_id"]
            assert saved_row["pulled_at"].replace(tzinfo=None) == pulled_at
            assert saved_row["banner_code"] == "standard"
            assert saved_row["cost_resource_type"] == "free"
            assert saved_row["cost_amount"] == 0
            assert saved_row["result_character_id"] == character_id
            assert saved_row["is_duplicate"] is False
            assert saved_row["breakthrough_level_after"] == 0

        finally:
            transaction.rollback()


def test_insert_gacha_pull_accepts_null_session_id(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            user_id = connection.execute(
                text(
                    """
                    SELECT user_id
                    FROM ops.users
                    ORDER BY user_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            character_id = connection.execute(
                text(
                    """
                    SELECT character_id
                    FROM ops.characters
                    ORDER BY character_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            gacha_pull_id = insert_gacha_pull(
                connection=connection,
                user_id=user_id,
                session_id=None,
                pulled_at=datetime(2026, 9, 21, 12, 0),
                banner_code="standard",
                cost_resource_type="free",
                cost_amount=0,
                result_character_id=character_id,
                is_duplicate=False,
                breakthrough_level_after=0,
            )

            saved_session_id = connection.execute(
                text(
                    """
                    SELECT session_id
                    FROM ops.gacha_pulls
                    WHERE gacha_pull_id = :gacha_pull_id
                    """
                ),
                {
                    "gacha_pull_id": gacha_pull_id,
                },
            ).scalar_one_or_none()

            assert saved_session_id is None

        finally:
            transaction.rollback()


@pytest.mark.parametrize(
    (
        "cost_resource_type",
        "cost_amount",
        "is_duplicate",
        "breakthrough_level_after",
    ),
    [
        ("free", 1, False, 0),
        ("diamond", 0, False, 0),
        ("gacha_ticket", 0, False, 0),
        ("free", 0, False, 1),
        ("free", 0, True, 0),
        ("free", 0, True, 7),
    ],
)
def test_insert_gacha_pull_rejects_invalid_gacha_pull_constraints(
    cost_resource_type,
    cost_amount,
    is_duplicate,
    breakthrough_level_after,
    postgres_sample,
):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            user_id = connection.execute(
                text(
                    """
                    SELECT user_id
                    FROM ops.users
                    ORDER BY user_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            character_id = connection.execute(
                text(
                    """
                    SELECT character_id
                    FROM ops.characters
                    ORDER BY character_id
                    LIMIT 1
                    """
                )
            ).scalar_one()

            with pytest.raises(IntegrityError):
                insert_gacha_pull(
                    connection=connection,
                    user_id=user_id,
                    session_id=None,
                    pulled_at=datetime(2026, 9, 21, 12, 0),
                    banner_code="standard",
                    cost_resource_type=cost_resource_type,
                    cost_amount=cost_amount,
                    result_character_id=character_id,
                    is_duplicate=is_duplicate,
                    breakthrough_level_after=breakthrough_level_after,
                )

        finally:
            transaction.rollback()
