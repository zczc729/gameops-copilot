from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from src.database import engine
from src.repositories.crash_repository import (
    insert_crash_event,
    update_crash_event_reconnection,
)

KST = timezone(timedelta(hours=9))


@pytest.fixture
def crash_db_context():
    with engine.connect() as connection:
        transaction = connection.begin()

        crashed_at = datetime(2026, 9, 30, 12, 5, tzinfo=KST)
        session_started_at = crashed_at - timedelta(minutes=5)

        try:
            user_id = connection.execute(
                text("""
                    INSERT INTO ops.users (
                        signup_at,
                        platform,
                        account_level,
                        account_exp_total,
                        current_power,
                        current_stage_id,
                        last_login_at,
                        created_at,
                        updated_at
                    )
                    VALUES (
                        :signup_at,
                        'ios',
                        1,
                        0,
                        900,
                        3,
                        :last_login_at,
                        :created_at,
                        :updated_at
                    )
                    RETURNING user_id
                """),
                {
                    "signup_at": session_started_at,
                    "last_login_at": session_started_at,
                    "created_at": session_started_at,
                    "updated_at": session_started_at,
                },
            ).scalar_one()

            user_character_ids = []

            for character_id in (1, 2, 3):
                user_character_id = connection.execute(
                    text("""
                        INSERT INTO ops.user_characters (
                            user_id,
                            character_id,
                            acquired_at,
                            acquisition_source,
                            breakthrough_level,
                            power_contribution,
                            updated_at
                        )
                        VALUES (
                            :user_id,
                            :character_id,
                            :acquired_at,
                            'historical',
                            0,
                            300,
                            :updated_at
                        )
                        RETURNING user_character_id
                    """),
                    {
                        "user_id": user_id,
                        "character_id": character_id,
                        "acquired_at": session_started_at,
                        "updated_at": session_started_at,
                    },
                ).scalar_one()

                user_character_ids.append(user_character_id)

            session_id = connection.execute(
                text("""
                    INSERT INTO ops.sessions (
                        user_id,
                        game_version_id,
                        platform,
                        started_at,
                        ended_at,
                        end_reason
                    )
                    VALUES (
                        :user_id,
                        2,
                        'ios',
                        :started_at,
                        :ended_at,
                        'crash'
                    )
                    RETURNING session_id
                """),
                {
                    "user_id": user_id,
                    "started_at": session_started_at,
                    "ended_at": crashed_at,
                },
            ).scalar_one()

            stage_attempt_id = connection.execute(
                text("""
                    INSERT INTO ops.stage_attempts (
                        session_id,
                        stage_id,
                        attempted_at,
                        ended_at,
                        result,
                        user_power_snapshot,
                        recommended_power_snapshot,
                        is_first_attempt,
                        attempt_number,
                        stamina_spent
                    )
                    VALUES (
                        :session_id,
                        3,
                        :attempted_at,
                        :ended_at,
                        'interrupted',
                        900,
                        1000,
                        TRUE,
                        1,
                        0
                    )
                    RETURNING stage_attempt_id
                """),
                {
                    "session_id": session_id,
                    "attempted_at": crashed_at - timedelta(minutes=1),
                    "ended_at": crashed_at,
                },
            ).scalar_one()

            for slot_number, user_character_id in enumerate(
                user_character_ids,
                start=1,
            ):
                connection.execute(
                    text("""
                        INSERT INTO ops.stage_party_members (
                            stage_attempt_id,
                            slot_number,
                            user_character_id,
                            character_power_snapshot
                        )
                        VALUES (
                            :stage_attempt_id,
                            :slot_number,
                            :user_character_id,
                            300
                        )
                    """),
                    {
                        "stage_attempt_id": stage_attempt_id,
                        "slot_number": slot_number,
                        "user_character_id": user_character_id,
                    },
                )

            yield connection, transaction, {
                "user_id": user_id,
                "session_id": session_id,
                "stage_attempt_id": stage_attempt_id,
                "game_version_id": 2,
                "occurred_at": crashed_at,
                "crash_code": "IOS_STAGE_1_3_EFFECT_PIPELINE",
            }

        finally:
            if transaction.is_active:
                transaction.rollback()


def test_insert_crash_event_persists_event_and_returns_id(
    crash_db_context,
):
    connection, _, crash_data = crash_db_context

    crash_event_id = insert_crash_event(
        connection=connection,
        **crash_data,
    )

    saved_record = (
        connection.execute(
            text("""
            SELECT
                crash_event_id,
                user_id,
                session_id,
                stage_attempt_id,
                game_version_id,
                occurred_at,
                crash_code,
                reconnected_session_id,
                reconnected_at
            FROM ops.crash_events
            WHERE crash_event_id = :crash_event_id
        """),
            {"crash_event_id": crash_event_id},
        )
        .mappings()
        .one()
    )

    assert saved_record["crash_event_id"] == crash_event_id
    assert saved_record["user_id"] == crash_data["user_id"]
    assert saved_record["session_id"] == crash_data["session_id"]
    assert saved_record["stage_attempt_id"] == crash_data["stage_attempt_id"]
    assert saved_record["game_version_id"] == crash_data["game_version_id"]
    assert saved_record["occurred_at"] == crash_data["occurred_at"]
    assert saved_record["crash_code"] == crash_data["crash_code"]

    assert saved_record["reconnected_session_id"] is None
    assert saved_record["reconnected_at"] is None

    # 지연된 Crash Event 정합성 검증 트리거를 실행한다.
    connection.execute(text("SET CONSTRAINTS ops.trg_crash_events_validate IMMEDIATE"))


def test_insert_crash_event_uses_external_transaction(
    crash_db_context,
):
    connection, transaction, crash_data = crash_db_context

    crash_event_id = insert_crash_event(
        connection=connection,
        **crash_data,
    )

    saved_id = connection.execute(
        text("""
            SELECT crash_event_id
            FROM ops.crash_events
            WHERE crash_event_id = :crash_event_id
        """),
        {"crash_event_id": crash_event_id},
    ).scalar_one()

    assert saved_id == crash_event_id

    # Repository가 아닌 외부 호출자가 rollback한다.
    transaction.rollback()

    with engine.connect() as verification_connection:
        remaining_count = verification_connection.execute(
            text("""
                SELECT COUNT(*)
                FROM ops.crash_events
                WHERE crash_event_id = :crash_event_id
            """),
            {"crash_event_id": crash_event_id},
        ).scalar_one()

    assert remaining_count == 0


def test_update_crash_event_reconnection_persists_session_and_time(
    crash_db_context,
):
    connection, _, crash_data = crash_db_context

    crash_event_id = insert_crash_event(
        connection=connection,
        **crash_data,
    )

    reconnected_at = crash_data["occurred_at"] + timedelta(minutes=5)

    reconnected_session_id = connection.execute(
        text("""
            INSERT INTO ops.sessions (
                user_id,
                game_version_id,
                platform,
                started_at,
                ended_at,
                end_reason
            )
            VALUES (
                :user_id,
                :game_version_id,
                'ios',
                :started_at,
                :ended_at,
                'logout'
            )
            RETURNING session_id
        """),
        {
            "user_id": crash_data["user_id"],
            "game_version_id": crash_data["game_version_id"],
            "started_at": reconnected_at,
            "ended_at": reconnected_at + timedelta(minutes=10),
        },
    ).scalar_one()

    update_crash_event_reconnection(
        connection=connection,
        crash_event_id=crash_event_id,
        reconnected_session_id=reconnected_session_id,
        reconnected_at=reconnected_at,
    )

    saved_record = connection.execute(
        text("""
            SELECT
                reconnected_session_id,
                reconnected_at
            FROM ops.crash_events
            WHERE crash_event_id = :crash_event_id
        """),
        {"crash_event_id": crash_event_id},
    ).mappings().one()

    assert saved_record["reconnected_session_id"] == reconnected_session_id
    assert saved_record["reconnected_at"] == reconnected_at

    # 지연된 정합성 검증 트리거 실행
    connection.execute(
        text("SET CONSTRAINTS ops.trg_crash_events_validate IMMEDIATE")
    )

def test_update_crash_event_reconnection_rejects_missing_event(
    crash_db_context,
):
    connection, _, crash_data = crash_db_context

    with pytest.raises(
        ValueError,
        match="crash_event_id -1 not found",
    ):
        update_crash_event_reconnection(
            connection=connection,
            crash_event_id=-1,
            reconnected_session_id=-1,
            reconnected_at=crash_data["occurred_at"],
        )
