from datetime import datetime, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from src.database import engine


def _load_two_owners(connection):
    return connection.execute(
        text(
            """
            SELECT DISTINCT ON (u.user_id)
                u.user_id,
                s.session_id,
                uc.user_character_id
            FROM ops.users AS u
            JOIN ops.sessions AS s
              ON s.user_id = u.user_id
            JOIN ops.user_characters AS uc
              ON uc.user_id = u.user_id
            ORDER BY
                u.user_id,
                s.session_id,
                uc.user_character_id
            LIMIT 2
            """
        )
    ).mappings().all()


def _constraint_name(error_info):
    return error_info.value.orig.diag.constraint_name


def _insert_gacha_pull(connection, *, user_id, session_id, character_id):
    return connection.execute(
        text(
            """
            INSERT INTO ops.gacha_pulls (
                user_id,
                session_id,
                pulled_at,
                banner_code,
                cost_resource_type,
                cost_amount,
                result_character_id,
                is_duplicate,
                breakthrough_level_after
            )
            VALUES (
                :user_id,
                :session_id,
                :occurred_at,
                'ownership_test',
                'free',
                0,
                :character_id,
                FALSE,
                0
            )
            RETURNING gacha_pull_id
            """
        ),
        {
            "user_id": user_id,
            "session_id": session_id,
            "occurred_at": datetime(2026, 9, 28, tzinfo=timezone.utc),
            "character_id": character_id,
        },
    ).scalar_one()


def _insert_growth_event(
    connection,
    *,
    user_id,
    user_character_id,
    session_id,
):
    return connection.execute(
        text(
            """
            INSERT INTO ops.growth_events (
                user_id,
                user_character_id,
                session_id,
                growth_type,
                power_before,
                power_after,
                power_delta,
                occurred_at
            )
            VALUES (
                :user_id,
                :user_character_id,
                :session_id,
                'skill_upgrade',
                0,
                1,
                1,
                :occurred_at
            )
            RETURNING growth_event_id
            """
        ),
        {
            "user_id": user_id,
            "user_character_id": user_character_id,
            "session_id": session_id,
            "occurred_at": datetime(2026, 9, 28, tzinfo=timezone.utc),
        },
    ).scalar_one()


def _insert_resource_transaction(connection, *, user_id, session_id):
    return connection.execute(
        text(
            """
            INSERT INTO ops.resource_transactions (
                user_id,
                session_id,
                resource_type,
                amount_delta,
                balance_after,
                transaction_type,
                reference_type,
                reference_id,
                occurred_at
            )
            VALUES (
                :user_id,
                :session_id,
                'gold',
                1,
                0,
                'admin_adjustment',
                NULL,
                NULL,
                :occurred_at
            )
            RETURNING resource_transaction_id
            """
        ),
        {
            "user_id": user_id,
            "session_id": session_id,
            "occurred_at": datetime(2026, 9, 28, tzinfo=timezone.utc),
        },
    ).scalar_one()


def test_gacha_pulls_enforce_session_ownership_and_allow_null_session(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            owner, another_owner = _load_two_owners(connection)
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

            own_session_pull_id = _insert_gacha_pull(
                connection,
                user_id=owner["user_id"],
                session_id=owner["session_id"],
                character_id=character_id,
            )
            null_session_pull_id = _insert_gacha_pull(
                connection,
                user_id=owner["user_id"],
                session_id=None,
                character_id=character_id,
            )

            with pytest.raises(IntegrityError) as error_info:
                with connection.begin_nested():
                    _insert_gacha_pull(
                        connection,
                        user_id=owner["user_id"],
                        session_id=another_owner["session_id"],
                        character_id=character_id,
                    )

            assert _constraint_name(error_info) == "fk_gacha_pulls_session_user"
            assert own_session_pull_id != null_session_pull_id

        finally:
            transaction.rollback()


def test_growth_events_enforce_session_and_character_ownership(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            owner, another_owner = _load_two_owners(connection)

            own_event_id = _insert_growth_event(
                connection,
                user_id=owner["user_id"],
                user_character_id=owner["user_character_id"],
                session_id=owner["session_id"],
            )
            null_session_event_id = _insert_growth_event(
                connection,
                user_id=owner["user_id"],
                user_character_id=owner["user_character_id"],
                session_id=None,
            )

            with pytest.raises(IntegrityError) as session_error:
                with connection.begin_nested():
                    _insert_growth_event(
                        connection,
                        user_id=owner["user_id"],
                        user_character_id=owner["user_character_id"],
                        session_id=another_owner["session_id"],
                    )

            assert (
                _constraint_name(session_error)
                == "fk_growth_events_session_user"
            )

            with pytest.raises(DBAPIError):
                with connection.begin_nested():
                    _insert_growth_event(
                        connection,
                        user_id=owner["user_id"],
                        user_character_id=another_owner["user_character_id"],
                        session_id=owner["session_id"],
                    )

            with pytest.raises(IntegrityError) as character_error:
                with connection.begin_nested():
                    connection.execute(
                        text(
                            """
                            UPDATE ops.growth_events
                            SET user_character_id = :user_character_id
                            WHERE growth_event_id = :growth_event_id
                            """
                        ),
                        {
                            "user_character_id": another_owner[
                                "user_character_id"
                            ],
                            "growth_event_id": own_event_id,
                        },
                    )

            assert (
                _constraint_name(character_error)
                == "fk_growth_events_character_user"
            )
            assert own_event_id != null_session_event_id

        finally:
            transaction.rollback()


def test_resource_transactions_enforce_session_ownership_and_allow_null_session(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            owner, another_owner = _load_two_owners(connection)

            own_session_transaction_id = _insert_resource_transaction(
                connection,
                user_id=owner["user_id"],
                session_id=owner["session_id"],
            )
            null_session_transaction_id = _insert_resource_transaction(
                connection,
                user_id=owner["user_id"],
                session_id=None,
            )

            with pytest.raises(IntegrityError) as error_info:
                with connection.begin_nested():
                    _insert_resource_transaction(
                        connection,
                        user_id=owner["user_id"],
                        session_id=another_owner["session_id"],
                    )

            assert (
                _constraint_name(error_info)
                == "fk_resource_transactions_session_user"
            )
            assert own_session_transaction_id != null_session_transaction_id

        finally:
            transaction.rollback()
