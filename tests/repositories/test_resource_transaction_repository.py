from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.repositories.daily_mission_repository import insert_completed_daily_mission_event
from src.repositories.gacha_repository import insert_gacha_pull
from src.repositories.resource_transaction_repository import (
    fetch_user_gacha_ticket_balance,
    insert_daily_mission_gacha_ticket_reward_transaction,
    insert_gacha_cost_resource_transaction,
)


def test_insert_gacha_cost_resource_transaction_consumes_one_ticket(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            target = connection.execute(
                text(
                    """
                    SELECT
                        u.user_id,
                        c.character_id
                    FROM ops.users AS u
                    CROSS JOIN ops.characters AS c
                    ORDER BY u.user_id, c.character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            user_id = target["user_id"]
            character_id = target["character_id"]

            occurred_at = datetime(
                2026,
                9,
                21,
                16,
                30,
                tzinfo=timezone(timedelta(hours=9)),
            )

            # 테스트 시작 잔액을 항상 동일하게 만들기 위해
            # 현재 gacha_ticket balance를 제거한다.
            connection.execute(
                text(
                    """
                    DELETE FROM ops.user_resources
                    WHERE user_id = :user_id
                      AND resource_type = 'gacha_ticket'
                    """
                ),
                {
                    "user_id": user_id,
                },
            )

            # 테스트용 소환권 2장을 지급한다.
            connection.execute(
                text(
                    """
                    INSERT INTO ops.resource_transactions(
                        user_id,
                        session_id,
                        resource_type,
                        amount_delta,
                        transaction_type,
                        reference_type,
                        reference_id,
                        occurred_at
                    )
                    VALUES(
                        :user_id,
                        NULL,
                        'gacha_ticket',
                        2,
                        'admin_adjustment',
                        NULL,
                        NULL,
                        :occurred_at
                    )
                    """
                ),
                {
                    "user_id": user_id,
                    "occurred_at": occurred_at,
                },
            )

            balance_before = connection.execute(
                text(
                    """
                    SELECT balance
                    FROM ops.user_resources
                    WHERE user_id = :user_id
                      AND resource_type = 'gacha_ticket'
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).scalar_one()

            assert balance_before == 2

            gacha_pull_id = insert_gacha_pull(
                connection=connection,
                user_id=user_id,
                session_id=None,
                pulled_at=occurred_at,
                banner_code="standard",
                cost_resource_type="gacha_ticket",
                cost_amount=1,
                result_character_id=character_id,
                is_duplicate=False,
                breakthrough_level_after=0,
            )

            resource_transaction_id = insert_gacha_cost_resource_transaction(
                connection=connection,
                user_id=user_id,
                session_id=None,
                gacha_pull_id=gacha_pull_id,
                occurred_at=occurred_at,
            )

            saved_transaction = connection.execute(
                text(
                    """
                    SELECT
                        resource_transaction_id,
                        user_id,
                        session_id,
                        resource_type,
                        amount_delta,
                        balance_after,
                        transaction_type,
                        reference_type,
                        reference_id,
                        occurred_at
                    FROM ops.resource_transactions
                    WHERE resource_transaction_id = :resource_transaction_id
                    """
                ),
                {
                    "resource_transaction_id": resource_transaction_id,
                },
            ).mappings().one()

            balance_after = connection.execute(
                text(
                    """
                    SELECT balance
                    FROM ops.user_resources
                    WHERE user_id = :user_id
                      AND resource_type = 'gacha_ticket'
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).scalar_one()

            assert saved_transaction["user_id"] == user_id
            assert saved_transaction["session_id"] is None
            assert saved_transaction["resource_type"] == "gacha_ticket"
            assert saved_transaction["transaction_type"] == "gacha_cost"
            assert saved_transaction["amount_delta"] == -1
            assert saved_transaction["balance_after"] == 1
            assert saved_transaction["reference_type"] == "gacha_pull"
            assert saved_transaction["reference_id"] == gacha_pull_id

            assert balance_after == 1

        finally:
            transaction.rollback()


def test_insert_gacha_cost_resource_transaction_rejects_insufficient_ticket_balance(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            target = connection.execute(
                text(
                    """
                    SELECT
                        u.user_id,
                        c.character_id
                    FROM ops.users AS u
                    CROSS JOIN ops.characters AS c
                    ORDER BY u.user_id, c.character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            user_id = target["user_id"]
            character_id = target["character_id"]

            occurred_at = datetime(
                2026,
                9,
                21,
                16,
                30,
                tzinfo=timezone(timedelta(hours=9)),
            )

            # 소환권 잔액 행을 제거해 잔액이 없는 상태에서 차감을 시도한다.
            connection.execute(
                text(
                    """
                    DELETE FROM ops.user_resources
                    WHERE user_id = :user_id
                      AND resource_type = 'gacha_ticket'
                    """
                ),
                {
                    "user_id": user_id,
                },
            )

            gacha_pull_id = insert_gacha_pull(
                connection=connection,
                user_id=user_id,
                session_id=None,
                pulled_at=occurred_at,
                banner_code="standard",
                cost_resource_type="gacha_ticket",
                cost_amount=1,
                result_character_id=character_id,
                is_duplicate=False,
                breakthrough_level_after=0,
            )

            with pytest.raises(
                DBAPIError,
                match="Insufficient resource balance",
            ):
                insert_gacha_cost_resource_transaction(
                    connection=connection,
                    user_id=user_id,
                    session_id=None,
                    gacha_pull_id=gacha_pull_id,
                    occurred_at=occurred_at,
                )

        finally:
            transaction.rollback()

def test_fetch_user_gacha_ticket_balance_returns_current_balance(postgres_sample):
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

            balance_before = fetch_user_gacha_ticket_balance(
                connection=connection,
                user_id=user_id,
            )

            occurred_at = datetime(
                2026,
                9,
                22,
                16,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            )

            connection.execute(
                text(
                    """
                    INSERT INTO ops.resource_transactions(
                        user_id,
                        session_id,
                        resource_type,
                        amount_delta,
                        transaction_type,
                        reference_type,
                        reference_id,
                        occurred_at
                    )
                    VALUES(
                        :user_id,
                        NULL,
                        'gacha_ticket',
                        3,
                        'admin_adjustment',
                        NULL,
                        NULL,
                        :occurred_at
                    )
                    """
                ),
                {
                    "user_id": user_id,
                    "occurred_at": occurred_at,
                },
            )

            result = fetch_user_gacha_ticket_balance(
                connection=connection,
                user_id=user_id,
            )

            assert result == balance_before + 3

        finally:
            transaction.rollback()


def test_fetch_user_gacha_ticket_balance_returns_zero_when_balance_row_does_not_exist(postgres_sample):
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

            connection.execute(
                text(
                    """
                    DELETE FROM ops.user_resources
                    WHERE user_id = :user_id
                      AND resource_type = 'gacha_ticket'
                    """
                ),
                {
                    "user_id": user_id,
                },
            )

            result = fetch_user_gacha_ticket_balance(
                connection=connection,
                user_id=user_id,
            )

            assert result == 0

        finally:
            transaction.rollback()

def test_insert_daily_mission_gacha_ticket_reward_transaction_increases_ticket_balance(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            mission_date = date(2026, 9, 23)
            completed_at = datetime(
                2026,
                9,
                23,
                19,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            )

            user_id = connection.execute(
                text(
                    """
                    SELECT u.user_id
                    FROM ops.users AS u
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM ops.daily_mission_events AS d
                        WHERE d.user_id = u.user_id
                          AND d.mission_date = :mission_date
                    )
                    ORDER BY u.user_id
                    LIMIT 1
                    """
                ),
                {
                    "mission_date": mission_date,
                },
            ).scalar_one()

            balance_before = fetch_user_gacha_ticket_balance(
                connection=connection,
                user_id=user_id,
            )

            daily_mission_event_id = insert_completed_daily_mission_event(
                connection=connection,
                user_id=user_id,
                mission_date=mission_date,
                completed_at=completed_at,
                reward_ticket=1,
            )

            resource_transaction_id = (
                insert_daily_mission_gacha_ticket_reward_transaction(
                    connection=connection,
                    user_id=user_id,
                    daily_mission_event_id=daily_mission_event_id,
                    occurred_at=completed_at,
                    reward_ticket=1,
                )
            )

            row = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        resource_type,
                        transaction_type,
                        amount_delta,
                        reference_type,
                        reference_id,
                        occurred_at,
                        balance_after
                    FROM ops.resource_transactions
                    WHERE resource_transaction_id = :resource_transaction_id
                    """
                ),
                {
                    "resource_transaction_id": resource_transaction_id,
                },
            ).mappings().one()

            balance_after = fetch_user_gacha_ticket_balance(
                connection=connection,
                user_id=user_id,
            )

            assert row["user_id"] == user_id
            assert row["resource_type"] == "gacha_ticket"
            assert row["transaction_type"] == "daily_mission_reward"
            assert row["amount_delta"] == 1
            assert row["reference_type"] == "daily_mission_event"
            assert row["reference_id"] == daily_mission_event_id
            assert row["occurred_at"] == completed_at
            assert row["balance_after"] == balance_before + 1

            assert balance_after == balance_before + 1

        finally:
            transaction.rollback()
