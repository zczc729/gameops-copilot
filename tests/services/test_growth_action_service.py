from datetime import datetime
from unittest.mock import Mock, patch
import random

from sqlalchemy import text

from src.database import engine

import pytest
from sqlalchemy.engine import Connection

from src.services.growth_action_service import (
    save_daily_growth_action,
    generate_and_save_daily_growth_action_with_connection,
)


@patch(
    "src.services.growth_action_service.insert_growth_cost_resource_transactions"
)
@patch(
    "src.services.growth_action_service.insert_growth_event"
)
def test_save_daily_growth_action_saves_growth_event_and_resource_costs(
    mock_insert_growth_event,
    mock_insert_growth_cost_resource_transactions,
):
    connection = Mock(spec=Connection)
    occurred_at = datetime(2026, 9, 25, 15, 0)

    growth_action = {
        "user_character_id": 101,
        "growth_type": "character_level",
        "power_delta": 30,
        "gold_cost": 1000,
        "growth_material_cost": 30,
        "occurred_at": occurred_at,
    }

    mock_insert_growth_event.return_value = 5001

    result = save_daily_growth_action(
        connection=connection,
        user_id=1,
        session_id=201,
        growth_action=growth_action,
    )

    mock_insert_growth_event.assert_called_once_with(
        connection=connection,
        user_id=1,
        user_character_id=101,
        session_id=201,
        growth_type="character_level",
        power_delta=30,
        occurred_at=occurred_at,
    )

    mock_insert_growth_cost_resource_transactions.assert_called_once_with(
        connection=connection,
        user_id=1,
        session_id=201,
        growth_event_id=5001,
        gold_cost=1000,
        growth_material_cost=30,
        occurred_at=occurred_at,
    )

    assert result == 5001


@patch(
    "src.services.growth_action_service.insert_growth_cost_resource_transactions"
)
@patch(
    "src.services.growth_action_service.insert_growth_event"
)
def test_save_daily_growth_action_does_not_save_costs_when_growth_event_insert_fails(
    mock_insert_growth_event,
    mock_insert_growth_cost_resource_transactions,
):
    connection = Mock(spec=Connection)

    growth_action = {
        "user_character_id": 101,
        "growth_type": "character_level",
        "power_delta": 30,
        "gold_cost": 1000,
        "growth_material_cost": 30,
        "occurred_at": datetime(2026, 9, 25, 15, 0),
    }

    mock_insert_growth_event.side_effect = RuntimeError(
        "growth event insert failed"
    )

    with pytest.raises(
        RuntimeError,
        match="growth event insert failed",
    ):
        save_daily_growth_action(
            connection=connection,
            user_id=1,
            session_id=201,
            growth_action=growth_action,
        )

    mock_insert_growth_cost_resource_transactions.assert_not_called()


@patch(
    "src.services.growth_action_service.insert_growth_cost_resource_transactions"
)
@patch(
    "src.services.growth_action_service.insert_growth_event"
)
def test_save_daily_growth_action_propagates_resource_cost_insert_failure(
    mock_insert_growth_event,
    mock_insert_growth_cost_resource_transactions,
):
    connection = Mock(spec=Connection)

    growth_action = {
        "user_character_id": 101,
        "growth_type": "character_level",
        "power_delta": 30,
        "gold_cost": 1000,
        "growth_material_cost": 30,
        "occurred_at": datetime(2026, 9, 25, 15, 0),
    }

    mock_insert_growth_event.return_value = 5001
    mock_insert_growth_cost_resource_transactions.side_effect = RuntimeError(
        "growth cost insert failed"
    )

    with pytest.raises(
        RuntimeError,
        match="growth cost insert failed",
    ):
        save_daily_growth_action(
            connection=connection,
            user_id=1,
            session_id=201,
            growth_action=growth_action,
        )

    mock_insert_growth_event.assert_called_once()
    mock_insert_growth_cost_resource_transactions.assert_called_once()

def test_save_daily_growth_action_persists_event_costs_and_trigger_updates(postgres_sample):
    """외부 transaction의 event·비용·trigger 반영과 명시적 rollback을 검증한다."""
    growth_event_id = None

    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            setup = connection.execute(
                text(
                    """
                    SELECT
                        u.user_id,
                        s.session_id,
                        uc.user_character_id,
                        u.current_power,
                        uc.power_contribution,
                        gold.balance AS gold_balance,
                        material.balance AS growth_material_balance,
                        s.ended_at AS occurred_at
                    FROM ops.users AS u
                    JOIN ops.sessions AS s
                        ON s.user_id = u.user_id
                    JOIN ops.user_characters AS uc
                        ON uc.user_id = u.user_id
                    JOIN ops.user_resources AS gold
                        ON gold.user_id = u.user_id
                        AND gold.resource_type = 'gold'
                    JOIN ops.user_resources AS material
                        ON material.user_id = u.user_id
                        AND material.resource_type = 'growth_material'
                    WHERE
                        gold.balance >= 1000
                        AND material.balance >= 30
                        AND s.ended_at IS NOT NULL
                    ORDER BY
                        u.user_id,
                        s.session_id,
                        uc.user_character_id
                    LIMIT 1
                    """
                )
            ).mappings().one()

            user_id = setup["user_id"]
            session_id = setup["session_id"]
            user_character_id = setup["user_character_id"]
            occurred_at = setup["occurred_at"]

            original_user_power = setup["current_power"]
            original_character_power = setup["power_contribution"]
            original_gold = setup["gold_balance"]
            original_growth_material = setup["growth_material_balance"]

            growth_action = {
                "user_character_id": user_character_id,
                "growth_type": "character_level",
                "power_delta": 30,
                "gold_cost": 1000,
                "growth_material_cost": 30,
                "occurred_at": occurred_at,
            }

            growth_event_id = save_daily_growth_action(
                connection=connection,
                user_id=user_id,
                session_id=session_id,
                growth_action=growth_action,
            )

            assert isinstance(growth_event_id, int)
            assert transaction.is_active

            growth_event = connection.execute(
                text(
                    """
                    SELECT
                        user_id,
                        session_id,
                        user_character_id,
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

            assert growth_event["user_id"] == user_id
            assert growth_event["session_id"] == session_id
            assert growth_event["user_character_id"] == user_character_id
            assert growth_event["growth_type"] == "character_level"
            assert growth_event["power_before"] == original_user_power
            assert growth_event["power_after"] == original_user_power + 30
            assert growth_event["power_delta"] == 30
            assert growth_event["occurred_at"] == occurred_at

            resource_transactions = connection.execute(
                text(
                    """
                    SELECT
                        session_id,
                        resource_type,
                        amount_delta,
                        transaction_type,
                        reference_type,
                        reference_id,
                        balance_after,
                        occurred_at
                    FROM ops.resource_transactions
                    WHERE
                        reference_type = 'growth_event'
                        AND reference_id = :growth_event_id
                    ORDER BY resource_transaction_id
                    """
                ),
                {
                    "growth_event_id": growth_event_id,
                },
            ).mappings().all()

            assert len(resource_transactions) == 2

            gold_transaction = resource_transactions[0]
            material_transaction = resource_transactions[1]

            assert gold_transaction["session_id"] == session_id
            assert gold_transaction["resource_type"] == "gold"
            assert gold_transaction["amount_delta"] == -1000
            assert gold_transaction["transaction_type"] == "growth_cost"
            assert gold_transaction["reference_type"] == "growth_event"
            assert gold_transaction["reference_id"] == growth_event_id
            assert gold_transaction["balance_after"] == original_gold - 1000
            assert gold_transaction["occurred_at"] == occurred_at

            assert material_transaction["session_id"] == session_id
            assert material_transaction["resource_type"] == "growth_material"
            assert material_transaction["amount_delta"] == -30
            assert material_transaction["transaction_type"] == "growth_cost"
            assert material_transaction["reference_type"] == "growth_event"
            assert material_transaction["reference_id"] == growth_event_id
            assert (
                material_transaction["balance_after"]
                == original_growth_material - 30
            )
            assert material_transaction["occurred_at"] == occurred_at

            updated_state = connection.execute(
                text(
                    """
                    SELECT
                        u.current_power,
                        uc.power_contribution,
                        gold.balance AS gold_balance,
                        material.balance AS growth_material_balance
                    FROM ops.users AS u
                    JOIN ops.user_characters AS uc
                        ON uc.user_id = u.user_id
                        AND uc.user_character_id = :user_character_id
                    JOIN ops.user_resources AS gold
                        ON gold.user_id = u.user_id
                        AND gold.resource_type = 'gold'
                    JOIN ops.user_resources AS material
                        ON material.user_id = u.user_id
                        AND material.resource_type = 'growth_material'
                    WHERE u.user_id = :user_id
                    """
                ),
                {
                    "user_id": user_id,
                    "user_character_id": user_character_id,
                },
            ).mappings().one()

            assert updated_state["current_power"] == original_user_power + 30
            assert (
                updated_state["power_contribution"]
                == original_character_power + 30
            )
            assert updated_state["gold_balance"] == original_gold - 1000
            assert (
                updated_state["growth_material_balance"]
                == original_growth_material - 30
            )

        finally:
            transaction.rollback()

    assert growth_event_id is not None

    with engine.connect() as connection:
        growth_event_count = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.growth_events
                WHERE growth_event_id = :growth_event_id
                """
            ),
            {
                "growth_event_id": growth_event_id,
            },
        ).scalar_one()

        resource_transaction_count = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.resource_transactions
                WHERE
                    reference_type = 'growth_event'
                    AND reference_id = :growth_event_id
                """
            ),
            {
                "growth_event_id": growth_event_id,
            },
        ).scalar_one()

        restored_state = connection.execute(
            text(
                """
                SELECT
                    u.current_power,
                    uc.power_contribution,
                    gold.balance AS gold_balance,
                    material.balance AS growth_material_balance
                FROM ops.users AS u
                JOIN ops.user_characters AS uc
                    ON uc.user_id = u.user_id
                    AND uc.user_character_id = :user_character_id
                JOIN ops.user_resources AS gold
                    ON gold.user_id = u.user_id
                    AND gold.resource_type = 'gold'
                JOIN ops.user_resources AS material
                    ON material.user_id = u.user_id
                    AND material.resource_type = 'growth_material'
                WHERE u.user_id = :user_id
                """
            ),
            {
                "user_id": user_id,
                "user_character_id": user_character_id,
            },
        ).mappings().one()

        assert growth_event_count == 0
        assert resource_transaction_count == 0

        assert restored_state["current_power"] == original_user_power
        assert restored_state["power_contribution"] == original_character_power
        assert restored_state["gold_balance"] == original_gold
        assert (
            restored_state["growth_material_balance"]
            == original_growth_material
        )


@patch(
    "src.services.growth_action_service.save_daily_growth_action"
)
@patch(
    "src.services.growth_action_service.generate_daily_growth_action"
)
@patch(
    "src.services.growth_action_service.fetch_user_character_state"
)
@patch(
    "src.services.growth_action_service.fetch_player_simulation_state"
)
def test_generate_and_save_daily_growth_action_with_connection_generates_and_saves_growth(
    mock_fetch_player_simulation_state,
    mock_fetch_user_character_state,
    mock_generate_daily_growth_action,
    mock_save_daily_growth_action,
):
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)
    occurred_at = datetime(2026, 9, 25, 15, 0)

    player_state = Mock()
    player_state.current_gold = 5000
    player_state.current_growth_material = 300
    mock_fetch_player_simulation_state.return_value = player_state

    mock_fetch_user_character_state.return_value = (
        {1: 0, 2: 1},
        {1: 200, 2: 250},
        {1: 102, 2: 101},
        {
            1: datetime(2026, 9, 1, 10, 0),
            2: datetime(2026, 9, 2, 10, 0),
        },
    )

    metadata = {
        "user_character_id": 101,
        "growth_type": "character_level",
        "power_delta": 30,
        "gold_cost": 1000,
        "growth_material_cost": 30,
        "occurred_at": occurred_at,
    }
    mock_generate_daily_growth_action.return_value = metadata
    mock_save_daily_growth_action.return_value = 5001

    result = generate_and_save_daily_growth_action_with_connection(
        connection=connection,
        user_id=1,
        session_id=201,
        player_type="normal",
        has_current_stage_loss=True,
        occurred_at=occurred_at,
        rng=rng,
    )

    mock_fetch_player_simulation_state.assert_called_once_with(
        connection=connection,
        user_id=1,
    )

    mock_fetch_user_character_state.assert_called_once_with(
        connection=connection,
        user_id=1,
    )

    mock_generate_daily_growth_action.assert_called_once_with(
        player_type="normal",
        has_current_stage_loss=True,
        current_gold=5000,
        current_growth_material=300,
        user_character_ids=[101, 102],
        occurred_at=occurred_at,
        rng=rng,
    )

    mock_save_daily_growth_action.assert_called_once_with(
        connection=connection,
        user_id=1,
        session_id=201,
        growth_action=metadata,
    )

    assert result == 5001


@patch(
    "src.services.growth_action_service.save_daily_growth_action"
)
@patch(
    "src.services.growth_action_service.generate_daily_growth_action"
)
@patch(
    "src.services.growth_action_service.fetch_user_character_state"
)
@patch(
    "src.services.growth_action_service.fetch_player_simulation_state"
)
def test_generate_and_save_daily_growth_action_with_connection_skips_save_when_no_growth(
    mock_fetch_player_simulation_state,
    mock_fetch_user_character_state,
    mock_generate_daily_growth_action,
    mock_save_daily_growth_action,
):
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)
    occurred_at = datetime(2026, 9, 25, 15, 0)

    player_state = Mock()
    player_state.current_gold = 5000
    player_state.current_growth_material = 300
    mock_fetch_player_simulation_state.return_value = player_state

    mock_fetch_user_character_state.return_value = (
        {1: 0},
        {1: 200},
        {1: 101},
        {1: datetime(2026, 9, 1, 10, 0)},
    )

    mock_generate_daily_growth_action.return_value = None

    result = generate_and_save_daily_growth_action_with_connection(
        connection=connection,
        user_id=1,
        session_id=201,
        player_type="normal",
        has_current_stage_loss=False,
        occurred_at=occurred_at,
        rng=rng,
    )

    mock_generate_daily_growth_action.assert_called_once_with(
        player_type="normal",
        has_current_stage_loss=False,
        current_gold=5000,
        current_growth_material=300,
        user_character_ids=[101],
        occurred_at=occurred_at,
        rng=rng,
    )

    mock_save_daily_growth_action.assert_not_called()

    assert result is None
