import random
from datetime import date, datetime, timedelta, timezone
from unittest.mock import ANY, MagicMock, Mock

import pytest
from sqlalchemy import text

import src.services.daily_mission_service as daily_mission_service
from src.database import engine
from src.services.daily_mission_service import (
    generate_and_save_daily_mission,
    generate_and_save_daily_mission_with_connection,
    save_completed_daily_mission,
)
from src.repositories.resource_transaction_repository import (
    fetch_user_gacha_ticket_balance,
)


def test_save_completed_daily_mission_saves_event_and_ticket_reward(postgres_sample):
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

            (
                daily_mission_event_id,
                resource_transaction_id,
            ) = save_completed_daily_mission(
                connection=connection,
                user_id=user_id,
                mission_date=mission_date,
                completed_at=completed_at,
                reward_ticket=1,
            )

            mission_row = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        mission_date,
                        status,
                        completed_at,
                        reward_ticket
                    FROM ops.daily_mission_events
                    WHERE daily_mission_event_id = :daily_mission_event_id
                    """
                ),
                {
                    "daily_mission_event_id": daily_mission_event_id,
                },
            ).mappings().one()

            resource_row = connection.execute(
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

            assert mission_row["user_id"] == user_id
            assert mission_row["mission_date"] == mission_date
            assert mission_row["status"] == "completed"
            assert mission_row["completed_at"] == completed_at
            assert mission_row["reward_ticket"] == 1

            assert resource_row["user_id"] == user_id
            assert resource_row["resource_type"] == "gacha_ticket"
            assert resource_row["transaction_type"] == "daily_mission_reward"
            assert resource_row["amount_delta"] == 1
            assert resource_row["reference_type"] == "daily_mission_event"
            assert resource_row["reference_id"] == daily_mission_event_id
            assert resource_row["occurred_at"] == completed_at
            assert resource_row["balance_after"] == balance_before + 1

            assert balance_after == balance_before + 1

        finally:
            transaction.rollback()

def test_save_completed_daily_mission_can_rollback_event_when_reward_save_fails(
    monkeypatch,
    postgres_sample,
):
    mission_date = date(2026, 9, 24)
    completed_at = datetime(
        2026,
        9,
        24,
        19,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    with engine.connect() as connection:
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

    mock_reward_transaction = Mock(
        side_effect=RuntimeError("forced reward transaction failure")
    )

    monkeypatch.setattr(
        daily_mission_service,
        "insert_daily_mission_gacha_ticket_reward_transaction",
        mock_reward_transaction,
    )

    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            with pytest.raises(
                RuntimeError,
                match="forced reward transaction failure",
            ):
                save_completed_daily_mission(
                    connection=connection,
                    user_id=user_id,
                    mission_date=mission_date,
                    completed_at=completed_at,
                    reward_ticket=1,
                )

            # 첫 번째 daily_mission INSERT는 실제로 실행됐는지 확인
            event_count_before_rollback = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM ops.daily_mission_events
                    WHERE user_id = :user_id
                      AND mission_date = :mission_date
                    """
                ),
                {
                    "user_id": user_id,
                    "mission_date": mission_date,
                },
            ).scalar_one()

            assert event_count_before_rollback == 1

        finally:
            transaction.rollback()

    # 외부 transaction rollback 후에는 첫 INSERT도 없어야 함
    with engine.connect() as connection:
        event_count_after_rollback = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.daily_mission_events
                WHERE user_id = :user_id
                  AND mission_date = :mission_date
                """
            ),
            {
                "user_id": user_id,
                "mission_date": mission_date,
            },
        ).scalar_one()

        assert event_count_after_rollback == 0

def test_generate_and_save_daily_mission_returns_none_when_not_completed(
    monkeypatch,
):
    user_id = 1
    mission_date = date(2026, 9, 23)
    timezone_kst = timezone(timedelta(hours=9))
    session_time_ranges = [
        (
            datetime(2026, 9, 23, 18, 0, tzinfo=timezone_kst),
            datetime(2026, 9, 23, 20, 0, tzinfo=timezone_kst),
        )
    ]
    player_type = "normal"
    rng = Mock(spec=random.Random)

    mock_determine_reward = Mock(return_value=0)
    mock_generate_completed_at = Mock()
    mock_participant = Mock()
    mock_save_completed_daily_mission = Mock()
    mock_engine = Mock()

    monkeypatch.setattr(
        daily_mission_service,
        "determine_daily_mission_gacha_ticket_reward",
        mock_determine_reward,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "generate_daily_mission_completed_at",
        mock_generate_completed_at,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "generate_and_save_daily_mission_with_connection",
        mock_participant,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "save_completed_daily_mission",
        mock_save_completed_daily_mission,
    )
    monkeypatch.setattr(daily_mission_service, "engine", mock_engine)

    result = generate_and_save_daily_mission(
        user_id=user_id,
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        player_type=player_type,
        rng=rng,
    )

    assert result is None

    mock_determine_reward.assert_called_once_with(
        player_type=player_type,
        rng=rng,
    )
    mock_generate_completed_at.assert_not_called()
    mock_participant.assert_not_called()
    mock_engine.begin.assert_not_called()
    mock_save_completed_daily_mission.assert_not_called()


def test_generate_and_save_daily_mission_delegates_to_participant(monkeypatch):
    user_id = 1
    mission_date = date(2026, 9, 23)
    timezone_kst = timezone(timedelta(hours=9))
    session_time_ranges = [
        (
            datetime(2026, 9, 23, 18, 0, tzinfo=timezone_kst),
            datetime(2026, 9, 23, 20, 0, tzinfo=timezone_kst),
        )
    ]
    rng = Mock(spec=random.Random)
    connection = Mock()
    saved_ids = (101, 202)
    mock_determine_reward = Mock(return_value=2)
    mock_participant = Mock(return_value=saved_ids)
    mock_engine = MagicMock()
    mock_engine.begin.return_value.__enter__.return_value = connection

    monkeypatch.setattr(
        daily_mission_service,
        "determine_daily_mission_gacha_ticket_reward",
        mock_determine_reward,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "generate_and_save_daily_mission_with_connection",
        mock_participant,
    )
    monkeypatch.setattr(daily_mission_service, "engine", mock_engine)

    result = generate_and_save_daily_mission(
        user_id=user_id,
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        player_type="normal",
        rng=rng,
    )

    assert result is saved_ids
    mock_determine_reward.assert_called_once_with(player_type="normal", rng=rng)
    mock_engine.begin.assert_called_once_with()
    mock_engine.begin.return_value.__enter__.assert_called_once_with()
    mock_participant.assert_called_once_with(
        connection=connection,
        user_id=user_id,
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        reward_ticket=2,
        rng=rng,
    )
    mock_engine.begin.return_value.__exit__.assert_called_once_with(None, None, None)


def test_generate_and_save_daily_mission_with_connection_returns_none_when_not_completed(
    monkeypatch,
):
    connection = Mock()
    rng = Mock(spec=random.Random)
    mock_determine_reward = Mock()
    mock_generate_completed_at = Mock()
    mock_save_completed_daily_mission = Mock()
    mock_engine = Mock()

    monkeypatch.setattr(
        daily_mission_service,
        "determine_daily_mission_gacha_ticket_reward",
        mock_determine_reward,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "generate_daily_mission_completed_at",
        mock_generate_completed_at,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "save_completed_daily_mission",
        mock_save_completed_daily_mission,
    )
    monkeypatch.setattr(daily_mission_service, "engine", mock_engine)

    result = generate_and_save_daily_mission_with_connection(
        connection=connection,
        user_id=1,
        mission_date=date(2026, 9, 23),
        session_time_ranges=[],
        reward_ticket=0,
        rng=rng,
    )

    assert result is None
    mock_determine_reward.assert_not_called()
    mock_generate_completed_at.assert_not_called()
    mock_save_completed_daily_mission.assert_not_called()
    mock_engine.begin.assert_not_called()
    assert connection.mock_calls == []
    assert rng.mock_calls == []


@pytest.mark.parametrize("save_fails", [False, True], ids=["saved", "save-error"])
def test_generate_and_save_daily_mission_with_connection_saves_or_propagates_error(
    monkeypatch, save_fails,
):
    connection = Mock()
    user_id = 1
    mission_date = date(2026, 9, 23)
    timezone_kst = timezone(timedelta(hours=9))
    session_time_ranges = [
        (
            datetime(2026, 9, 23, 18, 0, tzinfo=timezone_kst),
            datetime(2026, 9, 23, 20, 0, tzinfo=timezone_kst),
        )
    ]
    completed_at = datetime(2026, 9, 23, 19, 0, tzinfo=timezone_kst)
    rng = Mock(spec=random.Random)
    saved_ids = (101, 202)
    save_error = RuntimeError("forced daily mission save failure")
    mock_determine_reward = Mock()
    mock_generate_completed_at = Mock(return_value=completed_at)
    mock_save_completed_daily_mission = Mock(
        return_value=saved_ids,
        side_effect=save_error if save_fails else None,
    )
    mock_engine = Mock()

    monkeypatch.setattr(
        daily_mission_service,
        "determine_daily_mission_gacha_ticket_reward",
        mock_determine_reward,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "generate_daily_mission_completed_at",
        mock_generate_completed_at,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "save_completed_daily_mission",
        mock_save_completed_daily_mission,
    )
    monkeypatch.setattr(daily_mission_service, "engine", mock_engine)

    if save_fails:
        with pytest.raises(RuntimeError) as exc_info:
            generate_and_save_daily_mission_with_connection(
                connection=connection,
                user_id=user_id,
                mission_date=mission_date,
                session_time_ranges=session_time_ranges,
                reward_ticket=2,
                rng=rng,
            )
        assert exc_info.value is save_error
    else:
        result = generate_and_save_daily_mission_with_connection(
            connection=connection,
            user_id=user_id,
            mission_date=mission_date,
            session_time_ranges=session_time_ranges,
            reward_ticket=2,
            rng=rng,
        )
        assert result == saved_ids

    mock_determine_reward.assert_not_called()
    mock_generate_completed_at.assert_called_once_with(
        mission_date=mission_date,
        session_time_ranges=session_time_ranges,
        rng=rng,
    )
    mock_save_completed_daily_mission.assert_called_once_with(
        connection=connection,
        user_id=user_id,
        mission_date=mission_date,
        completed_at=completed_at,
        reward_ticket=2,
    )
    mock_engine.begin.assert_not_called()
    assert connection.mock_calls == []


def test_generate_and_save_daily_mission_saves_completed_mission_and_reward(
    monkeypatch,
    postgres_sample,
):
    mission_date = date(2026, 9, 23)
    timezone_kst = timezone(timedelta(hours=9))
    session_time_ranges = [
        (
            datetime(2026, 9, 23, 18, 0, tzinfo=timezone_kst),
            datetime(2026, 9, 23, 20, 0, tzinfo=timezone_kst),
        )
    ]
    completed_at = datetime(
        2026,
        9,
        23,
        19,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    with daily_mission_service.engine.connect() as connection:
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

        resource_state_before = connection.execute(
            text(
                """
                SELECT balance, updated_at
                FROM ops.user_resources
                WHERE user_id = :user_id
                  AND resource_type = 'gacha_ticket'
                """
            ),
            {
                "user_id": user_id,
            },
        ).mappings().one_or_none()

        if resource_state_before is not None:
            resource_state_before = dict(resource_state_before)

    rng = Mock(spec=random.Random)

    mock_determine_reward = Mock(return_value=1)
    mock_generate_completed_at = Mock(return_value=completed_at)
    mock_save_completed_daily_mission = Mock(wraps=save_completed_daily_mission)

    monkeypatch.setattr(
        daily_mission_service,
        "determine_daily_mission_gacha_ticket_reward",
        mock_determine_reward,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "generate_daily_mission_completed_at",
        mock_generate_completed_at,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "save_completed_daily_mission",
        mock_save_completed_daily_mission,
    )

    daily_mission_event_id = None
    resource_transaction_id = None

    try:
        (
            daily_mission_event_id,
            resource_transaction_id,
        ) = generate_and_save_daily_mission(
            user_id=user_id,
            mission_date=mission_date,
            session_time_ranges=session_time_ranges,
            player_type="normal",
            rng=rng,
        )

        mock_determine_reward.assert_called_once_with(player_type="normal", rng=rng)
        mock_generate_completed_at.assert_called_once_with(
            mission_date=mission_date,
            session_time_ranges=session_time_ranges,
            rng=rng,
        )
        mock_save_completed_daily_mission.assert_called_once_with(
            connection=ANY,
            user_id=user_id,
            mission_date=mission_date,
            completed_at=completed_at,
            reward_ticket=1,
        )

        with daily_mission_service.engine.connect() as connection:
            mission_row = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        mission_date,
                        status,
                        completed_at,
                        reward_ticket
                    FROM ops.daily_mission_events
                    WHERE daily_mission_event_id = :daily_mission_event_id
                    """
                ),
                {
                    "daily_mission_event_id": daily_mission_event_id,
                },
            ).mappings().one()

            resource_row = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        resource_type,
                        transaction_type,
                        amount_delta,
                        reference_type,
                        reference_id,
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

            assert mission_row["user_id"] == user_id
            assert mission_row["mission_date"] == mission_date
            assert mission_row["status"] == "completed"
            assert mission_row["completed_at"] == completed_at
            assert mission_row["reward_ticket"] == 1

            assert resource_row["user_id"] == user_id
            assert resource_row["resource_type"] == "gacha_ticket"
            assert resource_row["transaction_type"] == "daily_mission_reward"
            assert resource_row["amount_delta"] == 1
            assert resource_row["reference_type"] == "daily_mission_event"
            assert resource_row["reference_id"] == daily_mission_event_id
            assert resource_row["balance_after"] == balance_before + 1

            assert balance_after == balance_before + 1

    finally:
        if daily_mission_event_id is not None:
            with daily_mission_service.engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        DELETE FROM ops.resource_transactions
                        WHERE resource_transaction_id = :resource_transaction_id
                        """
                    ),
                    {
                        "resource_transaction_id": resource_transaction_id,
                    },
                )

                connection.execute(
                    text(
                        """
                        DELETE FROM ops.daily_mission_events
                        WHERE daily_mission_event_id = :daily_mission_event_id
                        """
                    ),
                    {
                        "daily_mission_event_id": daily_mission_event_id,
                    },
                )

                if resource_state_before is None:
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
                else:
                    connection.execute(
                        text(
                            """
                            UPDATE ops.user_resources
                            SET balance = :balance,
                                updated_at = :updated_at
                            WHERE user_id = :user_id
                              AND resource_type = 'gacha_ticket'
                            """
                        ),
                        {
                            "user_id": user_id,
                            "balance": resource_state_before["balance"],
                            "updated_at": resource_state_before["updated_at"],
                        },
                    )

            with daily_mission_service.engine.connect() as connection:
                generated_row_count = connection.execute(
                    text(
                        """
                        SELECT
                            (SELECT COUNT(*)
                             FROM ops.resource_transactions
                             WHERE resource_transaction_id = :resource_transaction_id)
                            +
                            (SELECT COUNT(*)
                             FROM ops.daily_mission_events
                             WHERE daily_mission_event_id = :daily_mission_event_id)
                        """
                    ),
                    {
                        "resource_transaction_id": resource_transaction_id,
                        "daily_mission_event_id": daily_mission_event_id,
                    },
                ).scalar_one()

                resource_state_after = connection.execute(
                    text(
                        """
                        SELECT balance, updated_at
                        FROM ops.user_resources
                        WHERE user_id = :user_id
                          AND resource_type = 'gacha_ticket'
                        """
                    ),
                    {
                        "user_id": user_id,
                    },
                ).mappings().one_or_none()

                if resource_state_after is not None:
                    resource_state_after = dict(resource_state_after)

                assert generated_row_count == 0
                assert resource_state_after == resource_state_before

def test_generate_and_save_daily_mission_rolls_back_when_reward_save_fails(
    monkeypatch,
    postgres_sample,
):
    mission_date = date(2026, 9, 24)
    timezone_kst = timezone(timedelta(hours=9))
    session_time_ranges = [
        (
            datetime(2026, 9, 24, 18, 0, tzinfo=timezone_kst),
            datetime(2026, 9, 24, 20, 0, tzinfo=timezone_kst),
        )
    ]
    completed_at = datetime(
        2026,
        9,
        24,
        19,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    with daily_mission_service.engine.connect() as connection:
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

        event_count_before = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.daily_mission_events
                WHERE user_id = :user_id
                  AND mission_date = :mission_date
                """
            ),
            {
                "user_id": user_id,
                "mission_date": mission_date,
            },
        ).scalar_one()

    mock_determine_reward = Mock(return_value=1)

    monkeypatch.setattr(
        daily_mission_service,
        "determine_daily_mission_gacha_ticket_reward",
        mock_determine_reward,
    )
    monkeypatch.setattr(
        daily_mission_service,
        "generate_daily_mission_completed_at",
        Mock(return_value=completed_at),
    )

    mock_reward_transaction = Mock(
        side_effect=RuntimeError("forced reward transaction failure")
    )

    monkeypatch.setattr(
        daily_mission_service,
        "insert_daily_mission_gacha_ticket_reward_transaction",
        mock_reward_transaction,
    )

    with pytest.raises(
        RuntimeError,
        match="forced reward transaction failure",
    ):
        generate_and_save_daily_mission(
            user_id=user_id,
            mission_date=mission_date,
            session_time_ranges=session_time_ranges,
            player_type="normal",
            rng=Mock(spec=random.Random),
        )

    with daily_mission_service.engine.connect() as connection:
        event_count_after = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.daily_mission_events
                WHERE user_id = :user_id
                  AND mission_date = :mission_date
                """
            ),
            {
                "user_id": user_id,
                "mission_date": mission_date,
            },
        ).scalar_one()

    assert event_count_after == event_count_before
