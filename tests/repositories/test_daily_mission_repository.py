from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.database import engine
from src.repositories.daily_mission_repository import insert_completed_daily_mission_event


def test_insert_completed_daily_mission_event_inserts_completed_event(postgres_sample):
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

            mission_date = date(2026, 9, 22)
            completed_at = datetime(
                2026,
                9,
                22,
                19,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            )

            daily_mission_event_id = insert_completed_daily_mission_event(
                connection=connection,
                user_id=user_id,
                mission_date=mission_date,
                completed_at=completed_at,
                reward_ticket=1,
            )

            row = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        mission_date,
                        status,
                        completed_at,
                        reward_gold,
                        reward_material,
                        reward_ticket,
                        account_exp
                    FROM ops.daily_mission_events
                    WHERE daily_mission_event_id = :daily_mission_event_id
                    """
                ),
                {
                    "daily_mission_event_id": daily_mission_event_id,
                },
            ).mappings().one()

            assert row["user_id"] == user_id
            assert row["mission_date"] == mission_date
            assert row["status"] == "completed"
            assert row["completed_at"] == completed_at
            assert row["reward_gold"] == 0
            assert row["reward_material"] == 0
            assert row["reward_ticket"] == 1
            assert row["account_exp"] == 0

        finally:
            transaction.rollback()


def test_insert_completed_daily_mission_event_rejects_duplicate_user_and_mission_date(postgres_sample):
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

            mission_date = date(2026, 9, 22)
            completed_at = datetime(
                2026,
                9,
                22,
                19,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            )

            insert_completed_daily_mission_event(
                connection=connection,
                user_id=user_id,
                mission_date=mission_date,
                completed_at=completed_at,
                reward_ticket=1,
            )

            with pytest.raises(IntegrityError):
                insert_completed_daily_mission_event(
                    connection=connection,
                    user_id=user_id,
                    mission_date=mission_date,
                    completed_at=completed_at,
                    reward_ticket=1,
                )

        finally:
            transaction.rollback()

