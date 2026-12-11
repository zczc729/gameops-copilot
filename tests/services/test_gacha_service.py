import random
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

import src.services.gacha_service as gacha_service
from src.database import engine
from src.services.gacha_service import (
    save_duplicate_gacha_pull_result,
    save_gacha_pull_result,
    save_new_gacha_pull_result,
)


def test_save_duplicate_gacha_pull_result_persists_duplicate_growth_flow(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            target = connection.execute(
                text(
                    """
                    SELECT
                        uc.user_character_id,
                        uc.user_id,
                        uc.character_id,
                        uc.breakthrough_level,
                        uc.power_contribution,
                        u.current_power
                    FROM ops.user_characters AS uc
                    JOIN ops.users AS u
                      ON u.user_id = uc.user_id
                    WHERE uc.breakthrough_level < 6
                    ORDER BY uc.user_character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            user_character_id = target["user_character_id"]
            user_id = target["user_id"]
            character_id = target["character_id"]

            breakthrough_level_before = target["breakthrough_level"]
            breakthrough_level_after = breakthrough_level_before + 1

            character_power_before = target["power_contribution"]
            user_power_before = target["current_power"]

            power_increase = 300

            pulled_at = datetime(
                2026,
                9,
                21,
                15,
                30,
                tzinfo=timezone(timedelta(hours=9)),
            )

            gacha_pull_id = save_duplicate_gacha_pull_result(
                connection=connection,
                user_id=user_id,
                user_character_id=user_character_id,
                session_id=None,
                pulled_at=pulled_at,
                banner_code="standard",
                cost_resource_type="free",
                cost_amount=0,
                character_id=character_id,
                breakthrough_level_after=breakthrough_level_after,
                breakthrough_power_increase=power_increase,
            )

            saved_pull = connection.execute(
                text(
                    """
                    SELECT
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

            updated_character = connection.execute(
                text(
                    """
                    SELECT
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

            growth_event = connection.execute(
                text(
                    """
                    SELECT
                        growth_type,
                        power_before,
                        power_after,
                        power_delta
                    FROM ops.growth_events
                    WHERE user_character_id = :user_character_id
                      AND occurred_at = :occurred_at
                    ORDER BY growth_event_id DESC
                    LIMIT 1
                    """
                ),
                {
                    "user_character_id": user_character_id,
                    "occurred_at": pulled_at,
                },
            ).mappings().one()

            assert saved_pull["result_character_id"] == character_id
            assert saved_pull["is_duplicate"] is True
            assert (
                saved_pull["breakthrough_level_after"]
                == breakthrough_level_after
            )

            assert (
                updated_character["breakthrough_level"]
                == breakthrough_level_after
            )
            assert (
                updated_character["power_contribution"]
                == character_power_before + power_increase
            )

            assert updated_user_power == user_power_before + power_increase

            assert growth_event["growth_type"] == "breakthrough"
            assert growth_event["power_before"] == user_power_before
            assert (
                growth_event["power_after"]
                == user_power_before + power_increase
            )
            assert growth_event["power_delta"] == power_increase

        finally:
            transaction.rollback()


def test_save_new_gacha_pull_result_persists_new_character_without_increasing_user_power(postgres_sample):
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            target = connection.execute(
                text(
                    """
                    SELECT
                        u.user_id,
                        u.current_power,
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

            user_id = target["user_id"]
            character_id = target["character_id"]
            user_power_before = target["current_power"]

            pulled_at = datetime(
                2026,
                9,
                21,
                16,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            )

            new_character_power = 350

            gacha_pull_id, user_character_id = save_new_gacha_pull_result(
                connection=connection,
                user_id=user_id,
                session_id=None,
                pulled_at=pulled_at,
                banner_code="standard",
                cost_resource_type="free",
                cost_amount=0,
                character_id=character_id,
                new_character_power_contribution=new_character_power,
                acquisition_source="free_gacha",
            )

            saved_pull = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        session_id,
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

            saved_character = connection.execute(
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

            user_power_after = connection.execute(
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

            growth_event_count = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM ops.growth_events
                    WHERE user_id = :user_id
                      AND user_character_id = :user_character_id
                      AND occurred_at = :occurred_at
                    """
                ),
                {
                    "user_id": user_id,
                    "user_character_id": user_character_id,
                    "occurred_at": pulled_at,
                },
            ).scalar_one()

            assert saved_pull["user_id"] == user_id
            assert saved_pull["session_id"] is None
            assert saved_pull["result_character_id"] == character_id
            assert saved_pull["is_duplicate"] is False
            assert saved_pull["breakthrough_level_after"] == 0

            assert saved_character["user_character_id"] == user_character_id
            assert saved_character["user_id"] == user_id
            assert saved_character["character_id"] == character_id
            assert saved_character["acquired_at"] == pulled_at
            assert saved_character["acquisition_source"] == "free_gacha"
            assert saved_character["breakthrough_level"] == 0
            assert saved_character["power_contribution"] == new_character_power

            assert user_power_after == user_power_before
            assert growth_event_count == 0

        finally:
            transaction.rollback()


def test_save_gacha_pull_result_saves_new_character_and_updates_mapping(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    pull_result = {
        "character_id": 7,
        "is_new_character": True,
        "breakthrough_level_after": 0,
        "breakthrough_power_increase": 0,
        "new_character_power_contribution": 420,
    }

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
    }

    mock_save_new = Mock(
        return_value=(501, 701)
    )
    mock_save_duplicate = Mock()

    monkeypatch.setattr(
        gacha_service,
        "save_new_gacha_pull_result",
        mock_save_new,
    )
    monkeypatch.setattr(
        gacha_service,
        "save_duplicate_gacha_pull_result",
        mock_save_duplicate,
    )

    gacha_pull_id = save_gacha_pull_result(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 21, 16, 0),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_result=pull_result,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    mock_save_new.assert_called_once_with(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 21, 16, 0),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        character_id=7,
        new_character_power_contribution=420,
        acquisition_source="free_gacha",
    )

    mock_save_duplicate.assert_not_called()

    assert gacha_pull_id == 501
    assert user_character_id_by_character_id[7] == 701


def test_save_gacha_pull_result_saves_duplicate_using_existing_user_character_id(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    pull_result = {
        "character_id": 7,
        "is_new_character": False,
        "breakthrough_level_after": 3,
        "breakthrough_power_increase": 280,
        "new_character_power_contribution": 0,
    }

    user_character_id_by_character_id = {
        7: 701,
    }

    mock_save_new = Mock()
    mock_save_duplicate = Mock(
        return_value=502
    )

    monkeypatch.setattr(
        gacha_service,
        "save_new_gacha_pull_result",
        mock_save_new,
    )
    monkeypatch.setattr(
        gacha_service,
        "save_duplicate_gacha_pull_result",
        mock_save_duplicate,
    )

    gacha_pull_id = save_gacha_pull_result(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 21, 16, 0),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_result=pull_result,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    mock_save_new.assert_not_called()

    mock_save_duplicate.assert_called_once_with(
        connection=connection,
        user_id=10,
        user_character_id=701,
        session_id=None,
        pulled_at=datetime(2026, 9, 21, 16, 0),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        character_id=7,
        breakthrough_level_after=3,
        breakthrough_power_increase=280,
    )

    assert gacha_pull_id == 502


def test_save_gacha_pull_result_reuses_new_character_mapping_for_later_duplicate(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    user_character_id_by_character_id = {}

    new_pull_result = {
        "character_id": 7,
        "is_new_character": True,
        "breakthrough_level_after": 0,
        "breakthrough_power_increase": 0,
        "new_character_power_contribution": 420,
    }

    duplicate_pull_result = {
        "character_id": 7,
        "is_new_character": False,
        "breakthrough_level_after": 1,
        "breakthrough_power_increase": 250,
        "new_character_power_contribution": 0,
    }

    mock_save_new = Mock(
        return_value=(501, 701)
    )
    mock_save_duplicate = Mock(
        return_value=502
    )

    monkeypatch.setattr(
        gacha_service,
        "save_new_gacha_pull_result",
        mock_save_new,
    )
    monkeypatch.setattr(
        gacha_service,
        "save_duplicate_gacha_pull_result",
        mock_save_duplicate,
    )

    save_gacha_pull_result(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 21, 16, 0),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_result=new_pull_result,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    save_gacha_pull_result(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 21, 16, 1),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_result=duplicate_pull_result,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    assert user_character_id_by_character_id[7] == 701
    assert (
        mock_save_duplicate.call_args.kwargs["user_character_id"]
        == 701
    )


def test_save_gacha_pull_result_does_not_consume_resource_for_free_pull(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    pull_result = {
        "character_id": 7,
        "is_new_character": True,
        "breakthrough_level_after": 0,
        "breakthrough_power_increase": 0,
        "new_character_power_contribution": 420,
    }

    user_character_id_by_character_id = {}

    mock_save_new = Mock(
        return_value=(501, 701)
    )
    mock_insert_gacha_cost = Mock()

    monkeypatch.setattr(
        gacha_service,
        "save_new_gacha_pull_result",
        mock_save_new,
    )
    monkeypatch.setattr(
        gacha_service,
        "insert_gacha_cost_resource_transaction",
        mock_insert_gacha_cost,
    )

    gacha_pull_id = save_gacha_pull_result(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 21, 16, 0),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_result=pull_result,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    assert gacha_pull_id == 501
    mock_insert_gacha_cost.assert_not_called()


def test_save_gacha_pull_result_consumes_ticket_for_ticket_pull(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    pulled_at = datetime(2026, 9, 21, 16, 0)

    pull_result = {
        "character_id": 7,
        "is_new_character": False,
        "breakthrough_level_after": 3,
        "breakthrough_power_increase": 280,
        "new_character_power_contribution": 0,
    }

    user_character_id_by_character_id = {
        7: 701,
    }

    mock_save_duplicate = Mock(
        return_value=502
    )
    mock_insert_gacha_cost = Mock(
        return_value=801
    )

    monkeypatch.setattr(
        gacha_service,
        "save_duplicate_gacha_pull_result",
        mock_save_duplicate,
    )
    monkeypatch.setattr(
        gacha_service,
        "insert_gacha_cost_resource_transaction",
        mock_insert_gacha_cost,
    )

    gacha_pull_id = save_gacha_pull_result(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=pulled_at,
        banner_code="standard",
        cost_resource_type="gacha_ticket",
        cost_amount=1,
        acquisition_source="ticket_gacha",
        pull_result=pull_result,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    assert gacha_pull_id == 502

    mock_insert_gacha_cost.assert_called_once_with(
        connection=connection,
        user_id=10,
        session_id=None,
        gacha_pull_id=502,
        occurred_at=pulled_at,
    )


@pytest.mark.parametrize(
    (
        "cost_resource_type",
        "cost_amount",
        "expected_message",
    ),
    [
        (
            "free",
            1,
            "free gacha must have cost_amount 0",
        ),
        (
            "gacha_ticket",
            0,
            "gacha ticket pull must have cost_amount 1",
        ),
        (
            "gacha_ticket",
            2,
            "gacha ticket pull must have cost_amount 1",
        ),
        (
            "diamond",
            99,
            "diamond gacha must have cost_amount 100",
        ),
    ],
)
def test_save_gacha_pull_result_rejects_invalid_cost_before_persistence(
    monkeypatch,
    cost_resource_type,
    cost_amount,
    expected_message,
):
    connection = Mock(spec=Connection)

    pull_result = {
        "character_id": 7,
        "is_new_character": True,
        "breakthrough_level_after": 0,
        "breakthrough_power_increase": 0,
        "new_character_power_contribution": 420,
    }

    user_character_id_by_character_id = {}

    mock_save_new = Mock()
    mock_save_duplicate = Mock()
    mock_insert_gacha_cost = Mock()

    monkeypatch.setattr(
        gacha_service,
        "save_new_gacha_pull_result",
        mock_save_new,
    )
    monkeypatch.setattr(
        gacha_service,
        "save_duplicate_gacha_pull_result",
        mock_save_duplicate,
    )
    monkeypatch.setattr(
        gacha_service,
        "insert_gacha_cost_resource_transaction",
        mock_insert_gacha_cost,
    )

    with pytest.raises(
        ValueError,
        match=expected_message,
    ):
        save_gacha_pull_result(
            connection=connection,
            user_id=10,
            session_id=None,
            pulled_at=datetime(2026, 9, 21, 16, 0),
            banner_code="standard",
            cost_resource_type=cost_resource_type,
            cost_amount=cost_amount,
            acquisition_source="free_gacha",
            pull_result=pull_result,
            user_character_id_by_character_id=user_character_id_by_character_id,
        )

    mock_save_new.assert_not_called()
    mock_save_duplicate.assert_not_called()
    mock_insert_gacha_cost.assert_not_called()

    assert user_character_id_by_character_id == {}

def test_save_gacha_pull_results_saves_all_pull_results_in_order(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    pulled_at = datetime(2026, 9, 22, 14, 0)

    pull_results = [
        {
            "character_id": 1,
            "is_new_character": True,
            "breakthrough_level_after": 0,
            "breakthrough_power_increase": 0,
            "new_character_power_contribution": 300,
        },
        {
            "character_id": 2,
            "is_new_character": False,
            "breakthrough_level_after": 2,
            "breakthrough_power_increase": 250,
            "new_character_power_contribution": 0,
        },
        {
            "character_id": 3,
            "is_new_character": False,
            "breakthrough_level_after": 4,
            "breakthrough_power_increase": 280,
            "new_character_power_contribution": 0,
        },
    ]

    user_character_id_by_character_id = {
        2: 102,
        3: 103,
    }

    mock_save_gacha_pull_result = Mock(
        side_effect=[501, 502, 503]
    )

    monkeypatch.setattr(
        gacha_service,
        "save_gacha_pull_result",
        mock_save_gacha_pull_result,
    )

    gacha_pull_ids = gacha_service.save_gacha_pull_results(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=pulled_at,
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_results=pull_results,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    assert mock_save_gacha_pull_result.call_count == 3

    assert (
        mock_save_gacha_pull_result.call_args_list[0].kwargs["pull_result"]
        == pull_results[0]
    )
    assert (
        mock_save_gacha_pull_result.call_args_list[1].kwargs["pull_result"]
        == pull_results[1]
    )
    assert (
        mock_save_gacha_pull_result.call_args_list[2].kwargs["pull_result"]
        == pull_results[2]
    )

    assert gacha_pull_ids == [501, 502, 503]


def test_save_gacha_pull_results_reuses_same_character_mapping_across_pulls(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    pulled_at = datetime(2026, 9, 22, 14, 0)

    pull_results = [
        {
            "character_id": 7,
            "is_new_character": True,
            "breakthrough_level_after": 0,
            "breakthrough_power_increase": 0,
            "new_character_power_contribution": 420,
        },
        {
            "character_id": 7,
            "is_new_character": False,
            "breakthrough_level_after": 1,
            "breakthrough_power_increase": 250,
            "new_character_power_contribution": 0,
        },
    ]

    user_character_id_by_character_id = {}

    mock_save_gacha_pull_result = Mock(
        side_effect=[501, 502]
    )

    monkeypatch.setattr(
        gacha_service,
        "save_gacha_pull_result",
        mock_save_gacha_pull_result,
    )

    gacha_service.save_gacha_pull_results(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=pulled_at,
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_results=pull_results,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    first_mapping = (
        mock_save_gacha_pull_result
        .call_args_list[0]
        .kwargs["user_character_id_by_character_id"]
    )

    second_mapping = (
        mock_save_gacha_pull_result
        .call_args_list[1]
        .kwargs["user_character_id_by_character_id"]
    )

    assert first_mapping is user_character_id_by_character_id
    assert second_mapping is user_character_id_by_character_id
    assert first_mapping is second_mapping


def test_save_gacha_pull_results_returns_empty_list_for_no_pull_results(
    monkeypatch,
):
    connection = Mock(spec=Connection)

    mock_save_gacha_pull_result = Mock()

    monkeypatch.setattr(
        gacha_service,
        "save_gacha_pull_result",
        mock_save_gacha_pull_result,
    )

    gacha_pull_ids = gacha_service.save_gacha_pull_results(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 22, 14, 0),
        banner_code="standard",
        cost_resource_type="free",
        cost_amount=0,
        acquisition_source="free_gacha",
        pull_results=[],
        user_character_id_by_character_id={},
    )

    assert gacha_pull_ids == []
    mock_save_gacha_pull_result.assert_not_called()


@pytest.mark.parametrize("gacha_ticket_balance", [0, 7])
def test_generate_and_save_gacha_pull_results_with_connection_returns_empty_when_pull_count_is_zero(
    monkeypatch,
    gacha_ticket_balance,
):
    connection = Mock(spec=Connection)
    mock_engine = MagicMock()

    rng = random.Random(42)
    current_user_power = 1800

    mock_fetch_user_current_power = Mock(
        return_value=current_user_power,
    )
    mock_fetch_user_gacha_ticket_balance = Mock(
        return_value=gacha_ticket_balance,
    )
    mock_determine_gacha_pull_count = Mock(
        return_value=0,
    )
    mock_fetch_user_character_state = Mock()
    mock_generate_gacha_pull_results = Mock()
    mock_save_gacha_pull_results = Mock()

    monkeypatch.setattr(gacha_service, "engine", mock_engine)
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_current_power",
        mock_fetch_user_current_power,
    )
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_gacha_ticket_balance",
        mock_fetch_user_gacha_ticket_balance,
    )
    monkeypatch.setattr(
        gacha_service,
        "determine_gacha_pull_count",
        mock_determine_gacha_pull_count,
    )
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_character_state",
        mock_fetch_user_character_state,
    )
    monkeypatch.setattr(
        gacha_service,
        "generate_gacha_pull_results",
        mock_generate_gacha_pull_results,
    )
    monkeypatch.setattr(
        gacha_service,
        "save_gacha_pull_results",
        mock_save_gacha_pull_results,
    )

    result = gacha_service.generate_and_save_gacha_pull_results_with_connection(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=datetime(2026, 9, 22, 14, 0),
        banner_code="standard",
        player_type="normal",
        characters_by_id={},
        rng=rng,
    )

    assert result == ([], [], current_user_power)
    mock_engine.begin.assert_not_called()
    mock_engine.connect.assert_not_called()
    assert connection.mock_calls == []
    mock_fetch_user_current_power.assert_called_once_with(
        connection=connection,
        user_id=10,
    )
    mock_fetch_user_gacha_ticket_balance.assert_called_once_with(
        connection=connection,
        user_id=10,
    )
    mock_determine_gacha_pull_count.assert_called_once_with(
        gacha_ticket_balance=gacha_ticket_balance,
        player_type="normal",
        rng=rng,
    )
    mock_fetch_user_character_state.assert_not_called()
    mock_generate_gacha_pull_results.assert_not_called()
    mock_save_gacha_pull_results.assert_not_called()


def test_generate_and_save_gacha_pull_results_with_connection_saves_generated_results(
    monkeypatch,
):
    connection = Mock(spec=Connection)
    mock_engine = MagicMock()

    rng = random.Random(42)
    pulled_at = datetime(2026, 9, 22, 14, 0)
    characters_by_id = {1: Mock()}
    breakthrough_level_by_character_id = {1: 2}
    power_contribution_by_character_id = {1: 600}
    user_character_id_by_character_id = {1: 101}
    pull_results = [{"character_id": 1}, {"character_id": 2}, {"character_id": 1}]
    gacha_pull_ids = [501, 502, 503]

    mock_fetch_user_current_power = Mock(return_value=1800)
    mock_fetch_user_gacha_ticket_balance = Mock(return_value=7)
    mock_determine_gacha_pull_count = Mock(return_value=3)
    mock_fetch_user_character_state = Mock(
        return_value=(
            breakthrough_level_by_character_id,
            power_contribution_by_character_id,
            user_character_id_by_character_id,
            {1: datetime(2026, 1, 1)},
        )
    )
    mock_generate_gacha_pull_results = Mock(
        return_value=(pull_results, 2100),
    )
    mock_save_gacha_pull_results = Mock(return_value=gacha_pull_ids)

    monkeypatch.setattr(gacha_service, "engine", mock_engine)
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_current_power",
        mock_fetch_user_current_power,
    )
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_gacha_ticket_balance",
        mock_fetch_user_gacha_ticket_balance,
    )
    monkeypatch.setattr(
        gacha_service,
        "determine_gacha_pull_count",
        mock_determine_gacha_pull_count,
    )
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_character_state",
        mock_fetch_user_character_state,
    )
    monkeypatch.setattr(
        gacha_service,
        "generate_gacha_pull_results",
        mock_generate_gacha_pull_results,
    )
    monkeypatch.setattr(
        gacha_service,
        "save_gacha_pull_results",
        mock_save_gacha_pull_results,
    )

    result = gacha_service.generate_and_save_gacha_pull_results_with_connection(
        connection=connection,
        user_id=10,
        session_id=123,
        pulled_at=pulled_at,
        banner_code="event",
        player_type="whale",
        characters_by_id=characters_by_id,
        rng=rng,
    )

    assert result == (pull_results, gacha_pull_ids, 2100)
    assert result[0] is pull_results
    assert result[1] is gacha_pull_ids
    mock_engine.begin.assert_not_called()
    mock_engine.connect.assert_not_called()
    assert connection.mock_calls == []
    mock_fetch_user_current_power.assert_called_once_with(
        connection=connection,
        user_id=10,
    )
    mock_fetch_user_gacha_ticket_balance.assert_called_once_with(
        connection=connection,
        user_id=10,
    )
    mock_fetch_user_character_state.assert_called_once_with(
        connection=connection,
        user_id=10,
    )
    mock_determine_gacha_pull_count.assert_called_once_with(
        gacha_ticket_balance=7,
        player_type="whale",
        rng=rng,
    )
    mock_generate_gacha_pull_results.assert_called_once_with(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=1800,
        pulled_at=pulled_at,
        pull_count=3,
        rng=rng,
    )
    generate_kwargs = mock_generate_gacha_pull_results.call_args.kwargs
    assert generate_kwargs["characters_by_id"] is characters_by_id
    assert (
        generate_kwargs["breakthrough_level_by_character_id"]
        is breakthrough_level_by_character_id
    )
    assert (
        generate_kwargs["power_contribution_by_character_id"]
        is power_contribution_by_character_id
    )
    mock_save_gacha_pull_results.assert_called_once_with(
        connection=connection,
        user_id=10,
        session_id=123,
        pulled_at=pulled_at,
        banner_code="event",
        cost_resource_type="gacha_ticket",
        cost_amount=1,
        acquisition_source="ticket_gacha",
        pull_results=pull_results,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )
    save_kwargs = mock_save_gacha_pull_results.call_args.kwargs
    assert save_kwargs["pull_results"] is pull_results
    assert (
        save_kwargs["user_character_id_by_character_id"]
        is user_character_id_by_character_id
    )


def test_generate_and_save_gacha_pull_results_with_connection_always_saves_with_ticket_cost(
    monkeypatch,
):
    connection = Mock(spec=Connection)
    mock_engine = MagicMock()

    rng = random.Random(42)
    pulled_at = datetime(2026, 9, 22, 14, 0)
    pull_results = [{"character_id": 1}]
    user_character_id_by_character_id = {1: 101}

    monkeypatch.setattr(gacha_service, "engine", mock_engine)
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_current_power",
        Mock(return_value=1800),
    )
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_gacha_ticket_balance",
        Mock(return_value=5),
    )
    monkeypatch.setattr(
        gacha_service,
        "determine_gacha_pull_count",
        Mock(return_value=1),
    )
    monkeypatch.setattr(
        gacha_service,
        "fetch_user_character_state",
        Mock(
            return_value=(
                {},
                {},
                user_character_id_by_character_id,
                {},
            )
        ),
    )
    monkeypatch.setattr(
        gacha_service,
        "generate_gacha_pull_results",
        Mock(return_value=(pull_results, 1800)),
    )

    mock_save_gacha_pull_results = Mock(return_value=[501])
    monkeypatch.setattr(
        gacha_service,
        "save_gacha_pull_results",
        mock_save_gacha_pull_results,
    )

    gacha_service.generate_and_save_gacha_pull_results_with_connection(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=pulled_at,
        banner_code="standard",
        player_type="normal",
        characters_by_id={},
        rng=rng,
    )

    mock_save_gacha_pull_results.assert_called_once_with(
        connection=connection,
        user_id=10,
        session_id=None,
        pulled_at=pulled_at,
        banner_code="standard",
        cost_resource_type="gacha_ticket",
        cost_amount=1,
        acquisition_source="ticket_gacha",
        pull_results=pull_results,
        user_character_id_by_character_id=(
            user_character_id_by_character_id
        ),
    )
    mock_engine.begin.assert_not_called()
    mock_engine.connect.assert_not_called()
    assert connection.mock_calls == []


@pytest.mark.parametrize("session_id", [None, 123])
@pytest.mark.parametrize(
    "participant_result",
    [([], [], 1800), ([{"character_id": 1}], [501], 2100)],
)
def test_generate_and_save_gacha_pull_results_opens_transaction_and_delegates(
    monkeypatch,
    session_id,
    participant_result,
):
    connection = Mock(spec=Connection)
    mock_engine = MagicMock()
    transaction_context = mock_engine.begin.return_value
    transaction_context.__enter__.return_value = connection
    mock_participant = Mock(return_value=participant_result)

    monkeypatch.setattr(gacha_service, "engine", mock_engine)
    monkeypatch.setattr(
        gacha_service,
        "generate_and_save_gacha_pull_results_with_connection",
        mock_participant,
    )

    pulled_at = datetime(2026, 9, 22, 14, 0)
    characters_by_id = {1: Mock()}
    rng = random.Random(42)

    result = gacha_service.generate_and_save_gacha_pull_results(
        user_id=10,
        session_id=session_id,
        pulled_at=pulled_at,
        banner_code="event",
        player_type="whale",
        characters_by_id=characters_by_id,
        rng=rng,
    )

    mock_engine.begin.assert_called_once_with()
    mock_engine.connect.assert_not_called()
    transaction_context.__enter__.assert_called_once_with()
    transaction_context.__exit__.assert_called_once_with(None, None, None)
    mock_participant.assert_called_once_with(
        connection=connection,
        user_id=10,
        session_id=session_id,
        pulled_at=pulled_at,
        banner_code="event",
        player_type="whale",
        characters_by_id=characters_by_id,
        rng=rng,
    )
    assert mock_participant.call_args.kwargs["characters_by_id"] is characters_by_id
    assert result is participant_result


def test_generate_and_save_gacha_pull_results_persists_full_gacha_flow(
    monkeypatch,
    postgres_sample,
):
    target = None
    gacha_pull_id = None
    growth_event_id = None
    setup_resource_transaction_id = None
    gacha_cost_resource_transaction_id = None

    with engine.connect() as connection:
        target = connection.execute(
            text(
                """
                SELECT
                    uc.user_character_id,
                    uc.user_id,
                    uc.character_id,
                    uc.breakthrough_level,
                    uc.power_contribution,
                    u.current_power,
                    ur.balance AS ticket_balance,
                    ur.updated_at AS ticket_updated_at
                FROM ops.user_characters AS uc
                JOIN ops.users AS u
                  ON u.user_id = uc.user_id
                LEFT JOIN ops.user_resources AS ur
                  ON ur.user_id = u.user_id
                 AND ur.resource_type = 'gacha_ticket'
                WHERE uc.breakthrough_level < 6
                ORDER BY uc.user_character_id
                LIMIT 1
                """
            )
        ).mappings().one()

    user_character_id = target["user_character_id"]
    user_id = target["user_id"]
    character_id = target["character_id"]

    breakthrough_level_before = target["breakthrough_level"]
    breakthrough_level_after = breakthrough_level_before + 1

    character_power_before = target["power_contribution"]
    user_power_before = target["current_power"]
    ticket_balance_original = target["ticket_balance"]
    ticket_updated_at_original = target["ticket_updated_at"]

    power_increase = 300

    pulled_at = datetime(
        2026,
        9,
        22,
        15,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    with engine.begin() as connection:
        setup_resource_transaction = connection.execute(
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
                RETURNING resource_transaction_id, balance_after
                """
            ),
            {
                "user_id": user_id,
                "occurred_at": pulled_at - timedelta(seconds=1),
            },
        ).mappings().one()

        setup_resource_transaction_id = setup_resource_transaction[
            "resource_transaction_id"
        ]
        ticket_balance_before = setup_resource_transaction["balance_after"]

    pull_result = {
        "character_id": character_id,
        "is_new_character": False,
        "breakthrough_level_after": breakthrough_level_after,
        "breakthrough_power_increase": power_increase,
        "new_character_power_contribution": 0,
    }

    mock_generate_pull_results = Mock(
        return_value=(
            [pull_result],
            user_power_before + power_increase,
        )
    )
    mock_determine_gacha_pull_count = Mock(return_value=1)

    monkeypatch.setattr(
        gacha_service,
        "generate_gacha_pull_results",
        mock_generate_pull_results,
    )
    monkeypatch.setattr(
        gacha_service,
        "determine_gacha_pull_count",
        mock_determine_gacha_pull_count,
    )

    try:
        rng = random.Random(42)

        (
            pull_results,
            gacha_pull_ids,
            updated_current_user_power,
        ) = gacha_service.generate_and_save_gacha_pull_results(
            user_id=user_id,
            session_id=None,
            pulled_at=pulled_at,
            banner_code="standard",
            player_type="normal",
            characters_by_id={},
            rng=rng,
        )

        assert pull_results == [pull_result]
        assert len(gacha_pull_ids) == 1
        assert updated_current_user_power == user_power_before + power_increase

        gacha_pull_id = gacha_pull_ids[0]

        mock_determine_gacha_pull_count.assert_called_once_with(
            gacha_ticket_balance=ticket_balance_before,
            player_type="normal",
            rng=rng,
        )

        generate_call = mock_generate_pull_results.call_args.kwargs

        assert generate_call["current_user_power"] == user_power_before
        assert (
            generate_call["breakthrough_level_by_character_id"][character_id]
            == breakthrough_level_before
        )
        assert (
            generate_call["power_contribution_by_character_id"][character_id]
            == character_power_before
        )

        with engine.connect() as connection:
            saved_pull = connection.execute(
                text(
                    """
                    SELECT
                        result_character_id,
                        is_duplicate,
                        breakthrough_level_after,
                        cost_resource_type,
                        cost_amount
                    FROM ops.gacha_pulls
                    WHERE gacha_pull_id = :gacha_pull_id
                    """
                ),
                {
                    "gacha_pull_id": gacha_pull_id,
                },
            ).mappings().one()

            saved_character = connection.execute(
                text(
                    """
                    SELECT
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

            saved_user_power = connection.execute(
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

            growth_event = connection.execute(
                text(
                    """
                    SELECT
                        growth_event_id,
                        power_before,
                        power_after,
                        power_delta
                    FROM ops.growth_events
                    WHERE user_character_id = :user_character_id
                      AND occurred_at = :occurred_at
                    ORDER BY growth_event_id DESC
                    LIMIT 1
                    """
                ),
                {
                    "user_character_id": user_character_id,
                    "occurred_at": pulled_at,
                },
            ).mappings().one()

            growth_event_id = growth_event["growth_event_id"]

            saved_resource_transaction = connection.execute(
                text(
                    """
                    SELECT
                        resource_transaction_id,
                        resource_type,
                        transaction_type,
                        amount_delta,
                        balance_after,
                        reference_type,
                        reference_id
                    FROM ops.resource_transactions
                    WHERE reference_type = 'gacha_pull'
                      AND reference_id = :gacha_pull_id
                    """
                ),
                {
                    "gacha_pull_id": gacha_pull_id,
                },
            ).mappings().one()

            gacha_cost_resource_transaction_id = (
                saved_resource_transaction["resource_transaction_id"]
            )

            ticket_balance_after = connection.execute(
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

        assert saved_pull["result_character_id"] == character_id
        assert saved_pull["is_duplicate"] is True
        assert saved_pull["cost_resource_type"] == "gacha_ticket"
        assert saved_pull["cost_amount"] == 1
        assert (
            saved_pull["breakthrough_level_after"]
            == breakthrough_level_after
        )

        assert (
            saved_character["breakthrough_level"]
            == breakthrough_level_after
        )
        assert (
            saved_character["power_contribution"]
            == character_power_before + power_increase
        )

        assert saved_user_power == user_power_before + power_increase

        assert growth_event["power_before"] == user_power_before
        assert growth_event["power_after"] == user_power_before + power_increase
        assert growth_event["power_delta"] == power_increase

        assert saved_resource_transaction["resource_type"] == "gacha_ticket"
        assert saved_resource_transaction["transaction_type"] == "gacha_cost"
        assert saved_resource_transaction["amount_delta"] == -1
        assert (
            saved_resource_transaction["balance_after"]
            == ticket_balance_before - 1
        )
        assert saved_resource_transaction["reference_type"] == "gacha_pull"
        assert saved_resource_transaction["reference_id"] == gacha_pull_id
        assert ticket_balance_after == ticket_balance_before - 1

    finally:
        if target is not None:
            with engine.begin() as connection:
                if growth_event_id is not None:
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.growth_events
                            WHERE growth_event_id = :growth_event_id
                            """
                        ),
                        {
                            "growth_event_id": growth_event_id,
                        },
                    )

                if gacha_cost_resource_transaction_id is not None:
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.resource_transactions
                            WHERE resource_transaction_id = (
                                :resource_transaction_id
                            )
                            """
                        ),
                        {
                            "resource_transaction_id": (
                                gacha_cost_resource_transaction_id
                            ),
                        },
                    )

                if gacha_pull_id is not None:
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.gacha_pulls
                            WHERE gacha_pull_id = :gacha_pull_id
                            """
                        ),
                        {
                            "gacha_pull_id": gacha_pull_id,
                        },
                    )

                connection.execute(
                    text(
                        """
                        UPDATE ops.user_characters
                        SET
                            breakthrough_level = :breakthrough_level,
                            power_contribution = :power_contribution
                        WHERE user_character_id = :user_character_id
                        """
                    ),
                    {
                        "breakthrough_level": breakthrough_level_before,
                        "power_contribution": character_power_before,
                        "user_character_id": user_character_id,
                    },
                )

                connection.execute(
                    text(
                        """
                        UPDATE ops.users
                        SET current_power = :current_power
                        WHERE user_id = :user_id
                        """
                    ),
                    {
                        "current_power": user_power_before,
                        "user_id": user_id,
                    },
                )

                if setup_resource_transaction_id is not None:
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.resource_transactions
                            WHERE resource_transaction_id = (
                                :resource_transaction_id
                            )
                            """
                        ),
                        {
                            "resource_transaction_id": (
                                setup_resource_transaction_id
                            ),
                        },
                    )

                if ticket_balance_original is None:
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
                            SET
                                balance = :balance,
                                updated_at = :updated_at
                            WHERE user_id = :user_id
                              AND resource_type = 'gacha_ticket'
                            """
                        ),
                        {
                            "balance": ticket_balance_original,
                            "updated_at": ticket_updated_at_original,
                            "user_id": user_id,
                        },
                    )


def test_generate_and_save_gacha_pull_results_rolls_back_all_changes_when_save_fails(
    monkeypatch,
    postgres_sample,
):
    with engine.connect() as connection:
        target = connection.execute(
            text(
                """
                SELECT
                    u.user_id,
                    u.current_power,
                    existing_uc.user_character_id,
                    existing_uc.character_id AS existing_character_id,
                    existing_uc.breakthrough_level,
                    existing_uc.power_contribution,
                    new_character.character_id AS new_character_id,
                    ur.balance AS ticket_balance,
                    ur.updated_at AS ticket_updated_at
                FROM ops.users AS u
                JOIN ops.user_characters AS existing_uc
                  ON existing_uc.user_id = u.user_id
                CROSS JOIN ops.characters AS new_character
                LEFT JOIN ops.user_resources AS ur
                  ON ur.user_id = u.user_id
                 AND ur.resource_type = 'gacha_ticket'
                WHERE existing_uc.breakthrough_level < 6
                  AND NOT EXISTS (
                    SELECT 1
                    FROM ops.user_characters AS uc
                    WHERE uc.user_id = u.user_id
                      AND uc.character_id = new_character.character_id
                )
                ORDER BY
                    u.user_id,
                    existing_uc.user_character_id,
                    new_character.character_id
                LIMIT 1
                """
            )
        ).mappings().one()

    user_id = target["user_id"]
    user_character_id = target["user_character_id"]
    existing_character_id = target["existing_character_id"]
    new_character_id = target["new_character_id"]
    breakthrough_level_before = target["breakthrough_level"]
    power_contribution_before = target["power_contribution"]
    user_power_before = target["current_power"]
    ticket_balance_original = target["ticket_balance"]
    ticket_updated_at_original = target["ticket_updated_at"]

    pulled_at = datetime(
        2026,
        9,
        22,
        15,
        30,
        tzinfo=timezone(timedelta(hours=9)),
    )

    with engine.begin() as connection:
        setup_resource_transaction = connection.execute(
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
                RETURNING resource_transaction_id, balance_after
                """
            ),
            {
                "user_id": user_id,
                "occurred_at": pulled_at - timedelta(seconds=1),
            },
        ).mappings().one()

        setup_resource_transaction_id = setup_resource_transaction[
            "resource_transaction_id"
        ]
        ticket_balance_before = setup_resource_transaction["balance_after"]

    with engine.connect() as connection:
        gacha_pull_count_before = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.gacha_pulls
                WHERE user_id = :user_id
                """
            ),
            {
                "user_id": user_id,
            },
        ).scalar_one()

        growth_event_count_before = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.growth_events
                WHERE user_id = :user_id
                """
            ),
            {
                "user_id": user_id,
            },
        ).scalar_one()

        ticket_transaction_count_before = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.resource_transactions
                WHERE user_id = :user_id
                  AND resource_type = 'gacha_ticket'
                """
            ),
            {
                "user_id": user_id,
            },
        ).scalar_one()

        gacha_cost_count_before = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.resource_transactions
                WHERE user_id = :user_id
                  AND resource_type = 'gacha_ticket'
                  AND transaction_type = 'gacha_cost'
                """
            ),
            {
                "user_id": user_id,
            },
        ).scalar_one()

    new_pull_result = {
        "character_id": new_character_id,
        "is_new_character": True,
        "breakthrough_level_after": 0,
        "breakthrough_power_increase": 0,
        "new_character_power_contribution": 420,
    }

    duplicate_pull_result = {
        "character_id": existing_character_id,
        "is_new_character": False,
        "breakthrough_level_after": breakthrough_level_before + 1,
        "breakthrough_power_increase": 250,
        "new_character_power_contribution": 0,
    }

    mock_generate_pull_results = Mock(
        return_value=(
            [
                new_pull_result,
                duplicate_pull_result,
            ],
            user_power_before + 250,
        )
    )
    mock_determine_gacha_pull_count = Mock(return_value=2)

    monkeypatch.setattr(
        gacha_service,
        "generate_gacha_pull_results",
        mock_generate_pull_results,
    )
    monkeypatch.setattr(
        gacha_service,
        "determine_gacha_pull_count",
        mock_determine_gacha_pull_count,
    )

    def save_then_fail(
        connection,
        user_id,
        session_id,
        pulled_at,
        banner_code,
        cost_resource_type,
        cost_amount,
        acquisition_source,
        pull_results,
        user_character_id_by_character_id,
    ):
        for pull_result in pull_results:
            gacha_service.save_gacha_pull_result(
                connection=connection,
                user_id=user_id,
                session_id=session_id,
                pulled_at=pulled_at,
                banner_code=banner_code,
                cost_resource_type=cost_resource_type,
                cost_amount=cost_amount,
                acquisition_source=acquisition_source,
                pull_result=pull_result,
                user_character_id_by_character_id=(
                    user_character_id_by_character_id
                ),
            )

        raise RuntimeError("forced gacha persistence failure")

    monkeypatch.setattr(
        gacha_service,
        "save_gacha_pull_results",
        save_then_fail,
    )

    try:
        rng = random.Random(42)

        with pytest.raises(
            RuntimeError,
            match="forced gacha persistence failure",
        ):
            gacha_service.generate_and_save_gacha_pull_results(
                user_id=user_id,
                session_id=None,
                pulled_at=pulled_at,
                banner_code="standard",
                player_type="normal",
                characters_by_id={},
                rng=rng,
            )

        mock_determine_gacha_pull_count.assert_called_once_with(
            gacha_ticket_balance=ticket_balance_before,
            player_type="normal",
            rng=rng,
        )

        with engine.connect() as connection:
            gacha_pull_count_after = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM ops.gacha_pulls
                    WHERE user_id = :user_id
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).scalar_one()

            growth_event_count_after = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM ops.growth_events
                    WHERE user_id = :user_id
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).scalar_one()

            new_user_character_count = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM ops.user_characters
                    WHERE user_id = :user_id
                      AND character_id = :character_id
                    """
                ),
                {
                    "user_id": user_id,
                    "character_id": new_character_id,
                },
            ).scalar_one()

            existing_character_after = connection.execute(
                text(
                    """
                    SELECT breakthrough_level, power_contribution
                    FROM ops.user_characters
                    WHERE user_character_id = :user_character_id
                    """
                ),
                {
                    "user_character_id": user_character_id,
                },
            ).mappings().one()

            ticket_transaction_count_after = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM ops.resource_transactions
                    WHERE user_id = :user_id
                      AND resource_type = 'gacha_ticket'
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).scalar_one()

            gacha_cost_count_after = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM ops.resource_transactions
                    WHERE user_id = :user_id
                      AND resource_type = 'gacha_ticket'
                      AND transaction_type = 'gacha_cost'
                    """
                ),
                {
                    "user_id": user_id,
                },
            ).scalar_one()

            ticket_balance_after = connection.execute(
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

            user_power_after = connection.execute(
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

        assert gacha_pull_count_after == gacha_pull_count_before
        assert growth_event_count_after == growth_event_count_before
        assert new_user_character_count == 0
        assert (
            existing_character_after["breakthrough_level"]
            == breakthrough_level_before
        )
        assert (
            existing_character_after["power_contribution"]
            == power_contribution_before
        )
        assert (
            ticket_transaction_count_after
            == ticket_transaction_count_before
        )
        assert gacha_cost_count_after == gacha_cost_count_before
        assert ticket_balance_after == ticket_balance_before
        assert user_power_after == user_power_before

    finally:
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    DELETE FROM ops.resource_transactions
                    WHERE resource_transaction_id = :resource_transaction_id
                    """
                ),
                {
                    "resource_transaction_id": setup_resource_transaction_id,
                },
            )

            if ticket_balance_original is None:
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
                        SET
                            balance = :balance,
                            updated_at = :updated_at
                        WHERE user_id = :user_id
                          AND resource_type = 'gacha_ticket'
                        """
                    ),
                    {
                        "balance": ticket_balance_original,
                        "updated_at": ticket_updated_at_original,
                        "user_id": user_id,
                    },
                )
