import random
from datetime import datetime
from unittest.mock import Mock, MagicMock, patch

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.services import resource_service
from src.models.stage_models import StageConfig
from src.services.resource_service import (
    generate_and_save_daily_stamina_recovery_with_connection,
)


def test_generate_and_save_initial_resources_generates_and_saves_balances(
    monkeypatch,
):
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)
    occurred_at = datetime(2026, 9, 25)

    stage_configs_by_id = {
        1: Mock(spec=StageConfig),
    }

    resource_balances = {
        "stamina": 180,
        "gold": 9500,
        "growth_material": 310,
        "gacha_ticket": 1,
    }

    generate_initial_resource_balances = Mock(return_value=resource_balances)
    insert_initial_resource_transactions = Mock()

    monkeypatch.setattr(
        resource_service,
        "generate_initial_resource_balances",
        generate_initial_resource_balances,
    )
    monkeypatch.setattr(
        resource_service,
        "insert_initial_resource_transactions",
        insert_initial_resource_transactions,
    )

    resource_service.generate_and_save_initial_resources(
        connection=connection,
        user_id=1,
        current_stage_id=1,
        player_type="normal",
        stage_configs_by_id=stage_configs_by_id,
        occurred_at=occurred_at,
        rng=rng,
    )

    generate_initial_resource_balances.assert_called_once_with(
        current_stage_id=1,
        player_type="normal",
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    insert_initial_resource_transactions.assert_called_once_with(
        connection=connection,
        user_id=1,
        resource_balances=resource_balances,
        occurred_at=occurred_at,
    )



def test_generate_and_save_daily_stamina_recovery_with_connection_saves_recovery():
    connection = MagicMock(spec=Connection)
    occurred_at = datetime(2026, 9, 25, 10, 30)

    with (
        patch(
            "src.services.resource_service.fetch_user_stamina_balance",
            return_value=235,
        ) as fetch_stamina,
        patch(
            "src.services.resource_service.determine_daily_stamina_recovery_amount",
            return_value=5,
        ) as determine_recovery,
        patch(
            "src.services.resource_service.insert_daily_stamina_recovery_transaction",
            return_value=123,
        ) as insert_recovery,
    ):
        result = generate_and_save_daily_stamina_recovery_with_connection(
            connection=connection,
            user_id=1,
            session_id=10,
            occurred_at=occurred_at,
        )

    assert result == 123

    fetch_stamina.assert_called_once_with(
        connection=connection,
        user_id=1,
    )

    determine_recovery.assert_called_once_with(
        current_stamina=235,
    )

    insert_recovery.assert_called_once_with(
        connection=connection,
        user_id=1,
        session_id=10,
        occurred_at=occurred_at,
        recovery_amount=5,
    )
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_generate_and_save_daily_stamina_recovery_with_connection_skips_when_full():
    connection = MagicMock(spec=Connection)
    occurred_at = datetime(2026, 9, 25, 10, 30)

    with (
        patch(
            "src.services.resource_service.fetch_user_stamina_balance",
            return_value=240,
        ) as fetch_stamina,
        patch(
            "src.services.resource_service.determine_daily_stamina_recovery_amount",
            return_value=0,
        ) as determine_recovery,
        patch(
            "src.services.resource_service.insert_daily_stamina_recovery_transaction",
        ) as insert_recovery,
    ):
        result = generate_and_save_daily_stamina_recovery_with_connection(
            connection=connection,
            user_id=1,
            session_id=10,
            occurred_at=occurred_at,
        )

    assert result is None

    fetch_stamina.assert_called_once_with(
        connection=connection,
        user_id=1,
    )

    determine_recovery.assert_called_once_with(
        current_stamina=240,
    )

    insert_recovery.assert_not_called()
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("current_stamina", [-1, 241])
def test_daily_stamina_recovery_rejects_invalid_balance_before_insert(
    current_stamina, monkeypatch,
):
    connection = MagicMock(spec=Connection)
    fetch = Mock(return_value=current_stamina)
    insert = Mock()
    monkeypatch.setattr(resource_service, "fetch_user_stamina_balance", fetch)
    monkeypatch.setattr(resource_service, "insert_daily_stamina_recovery_transaction", insert)

    with pytest.raises(ValueError, match="current_stamina must be between 0 and 240"):
        generate_and_save_daily_stamina_recovery_with_connection(
            connection, 1, 10, datetime(2026, 9, 25),
        )

    fetch.assert_called_once_with(connection=connection, user_id=1)
    insert.assert_not_called()
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("failing_step", ["fetch", "insert"])
def test_daily_stamina_recovery_propagates_failure_to_transaction_owner(
    failing_step, monkeypatch,
):
    connection = MagicMock(spec=Connection)
    failure = SQLAlchemyError("forced daily recovery failure")
    fetch = Mock(return_value=235)
    insert = Mock(return_value=123)
    {"fetch": fetch, "insert": insert}[failing_step].side_effect = failure
    monkeypatch.setattr(resource_service, "fetch_user_stamina_balance", fetch)
    monkeypatch.setattr(resource_service, "insert_daily_stamina_recovery_transaction", insert)

    with pytest.raises(SQLAlchemyError) as raised:
        generate_and_save_daily_stamina_recovery_with_connection(
            connection, 1, 10, datetime(2026, 9, 25),
        )

    assert raised.value is failure
    if failing_step == "fetch":
        insert.assert_not_called()
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
