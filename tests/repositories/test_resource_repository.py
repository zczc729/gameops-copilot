from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, MagicMock

import pytest
from sqlalchemy.engine import Connection

from src.repositories.resource_repository import (
    insert_initial_resource_transactions,
    insert_growth_cost_resource_transactions,
    insert_stage_stamina_cost_resource_transaction,
    insert_stage_reward_resource_transactions,
    insert_daily_stamina_recovery_transaction,
    fetch_user_stamina_balance,
)


def test_insert_initial_resource_transactions_inserts_each_resource():
    connection = Mock(spec=Connection)
    occurred_at = datetime(2026, 9, 25)

    resource_balances = {
        "stamina": 180,
        "gold": 9500,
        "growth_material": 310,
        "gacha_ticket": 1,
    }

    insert_initial_resource_transactions(
        connection=connection,
        user_id=1,
        resource_balances=resource_balances,
        occurred_at=occurred_at,
    )

    assert connection.execute.call_count == 4

    actual_params = [call.args[1] for call in connection.execute.call_args_list]

    assert actual_params == [
        {
            "user_id": 1,
            "session_id": None,
            "resource_type": "stamina",
            "amount_delta": 180,
            "transaction_type": "initial_balance",
            "reference_type": None,
            "reference_id": None,
            "occurred_at": occurred_at,
        },
        {
            "user_id": 1,
            "session_id": None,
            "resource_type": "gold",
            "amount_delta": 9500,
            "transaction_type": "initial_balance",
            "reference_type": None,
            "reference_id": None,
            "occurred_at": occurred_at,
        },
        {
            "user_id": 1,
            "session_id": None,
            "resource_type": "growth_material",
            "amount_delta": 310,
            "transaction_type": "initial_balance",
            "reference_type": None,
            "reference_id": None,
            "occurred_at": occurred_at,
        },
        {
            "user_id": 1,
            "session_id": None,
            "resource_type": "gacha_ticket",
            "amount_delta": 1,
            "transaction_type": "initial_balance",
            "reference_type": None,
            "reference_id": None,
            "occurred_at": occurred_at,
        },
    ]


@pytest.mark.parametrize("invalid_balance", [0, -1])
def test_insert_initial_resource_transactions_rejects_non_positive_balance(
    invalid_balance,
):
    connection = Mock(spec=Connection)

    resource_balances = {
        "stamina": 180,
        "gold": invalid_balance,
    }

    with pytest.raises(ValueError):
        insert_initial_resource_transactions(
            connection=connection,
            user_id=1,
            resource_balances=resource_balances,
            occurred_at=datetime(2026, 9, 25),
        )

    connection.execute.assert_not_called()


def test_insert_initial_resource_transactions_skips_empty_balances():
    connection = Mock(spec=Connection)

    assert insert_initial_resource_transactions(
        connection=connection,
        user_id=1,
        resource_balances={},
        occurred_at=datetime(2026, 9, 25),
    ) is None

    connection.execute.assert_not_called()

def test_insert_stage_stamina_cost_resource_transaction_inserts_stage_cost():
    connection = Mock(spec=Connection)
    result = Mock()

    result.scalar_one.return_value = 123
    connection.execute.return_value = result

    occurred_at = datetime(
        2026,
        9,
        29,
        12,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    resource_transaction_id = insert_stage_stamina_cost_resource_transaction(
        connection=connection,
        user_id=10,
        session_id=20,
        stage_attempt_id=30,
        stamina_spent=20,
        occurred_at=occurred_at,
    )

    assert resource_transaction_id == 123

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]
    compiled_query = query.compile()

    assert query.table.name == "resource_transactions"
    assert query.table.schema == "ops"

    assert compiled_query.params["user_id"] == 10
    assert compiled_query.params["session_id"] == 20
    assert compiled_query.params["resource_type"] == "stamina"
    assert compiled_query.params["amount_delta"] == -20
    assert compiled_query.params["transaction_type"] == "stage_cost"
    assert compiled_query.params["reference_type"] == "stage_attempt"
    assert compiled_query.params["reference_id"] == 30
    assert compiled_query.params["occurred_at"] == occurred_at

    result.scalar_one.assert_called_once_with()

@pytest.mark.parametrize(
    "stamina_spent",
    [0, -1],
)
def test_insert_stage_stamina_cost_resource_transaction_rejects_non_positive_stamina(
    stamina_spent,
):
    connection = Mock(spec=Connection)

    with pytest.raises(ValueError):
        insert_stage_stamina_cost_resource_transaction(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_id=30,
            stamina_spent=stamina_spent,
            occurred_at=datetime(
                2026,
                9,
                29,
                12,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            ),
        )

    connection.execute.assert_not_called()

def test_insert_stage_reward_resource_transactions_inserts_gold_and_material():
    connection = Mock(spec=Connection)
    execute_result = Mock()
    scalars_result = Mock()

    execute_result.scalars.return_value = scalars_result
    scalars_result.all.return_value = [101, 102]
    connection.execute.return_value = execute_result

    occurred_at = datetime(
        2026,
        9,
        30,
        14,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    result = insert_stage_reward_resource_transactions(
        connection=connection,
        user_id=10,
        session_id=20,
        stage_attempt_id=30,
        reward_gold=100,
        reward_growth_material=5,
        occurred_at=occurred_at,
    )

    assert result == [101, 102]

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]
    transaction_records = connection.execute.call_args.args[1]

    assert query.table.name == "resource_transactions"
    assert query.table.schema == "ops"

    assert transaction_records == [
        {
            "user_id": 10,
            "session_id": 20,
            "resource_type": "gold",
            "amount_delta": 100,
            "transaction_type": "stage_reward",
            "reference_type": "stage_attempt",
            "reference_id": 30,
            "occurred_at": occurred_at,
        },
        {
            "user_id": 10,
            "session_id": 20,
            "resource_type": "growth_material",
            "amount_delta": 5,
            "transaction_type": "stage_reward",
            "reference_type": "stage_attempt",
            "reference_id": 30,
            "occurred_at": occurred_at,
        },
    ]

    execute_result.scalars.assert_called_once_with()
    scalars_result.all.assert_called_once_with()

@pytest.mark.parametrize(
    (
        "reward_gold",
        "reward_growth_material",
        "expected_resource_type",
        "expected_amount_delta",
    ),
    [
        (100, 0, "gold", 100),
        (0, 5, "growth_material", 5),
    ],
)
def test_insert_stage_reward_resource_transactions_skips_zero_reward(
    reward_gold,
    reward_growth_material,
    expected_resource_type,
    expected_amount_delta,
):
    connection = Mock(spec=Connection)
    execute_result = Mock()
    scalars_result = Mock()

    execute_result.scalars.return_value = scalars_result
    scalars_result.all.return_value = [101]
    connection.execute.return_value = execute_result

    occurred_at = datetime(
        2026,
        9,
        30,
        14,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    result = insert_stage_reward_resource_transactions(
        connection=connection,
        user_id=10,
        session_id=20,
        stage_attempt_id=30,
        reward_gold=reward_gold,
        reward_growth_material=reward_growth_material,
        occurred_at=occurred_at,
    )

    assert result == [101]

    transaction_records = connection.execute.call_args.args[1]

    assert len(transaction_records) == 1
    assert transaction_records[0]["resource_type"] == expected_resource_type
    assert transaction_records[0]["amount_delta"] == expected_amount_delta

def test_insert_stage_reward_resource_transactions_returns_empty_when_rewards_are_zero():
    connection = Mock(spec=Connection)

    result = insert_stage_reward_resource_transactions(
        connection=connection,
        user_id=10,
        session_id=20,
        stage_attempt_id=30,
        reward_gold=0,
        reward_growth_material=0,
        occurred_at=datetime(
            2026,
            9,
            30,
            14,
            0,
            tzinfo=timezone(timedelta(hours=9)),
        ),
    )

    assert result == []
    connection.execute.assert_not_called()

@pytest.mark.parametrize(
    ("reward_gold", "reward_growth_material"),
    [
        (-1, 0),
        (0, -1),
        (-1, -1),
    ],
)
def test_insert_stage_reward_resource_transactions_rejects_negative_reward(
    reward_gold,
    reward_growth_material,
):
    connection = Mock(spec=Connection)

    with pytest.raises(ValueError):
        insert_stage_reward_resource_transactions(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_id=30,
            reward_gold=reward_gold,
            reward_growth_material=reward_growth_material,
            occurred_at=datetime(
                2026,
                9,
                30,
                14,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            ),
        )

    connection.execute.assert_not_called()


@pytest.mark.parametrize(
    "gold_cost, material_cost, expected_costs",
    [
        (1000, 30, [("gold", 1000), ("growth_material", 30)]),
        (1000, 0, [("gold", 1000)]),
        (0, 30, [("growth_material", 30)]),
    ],
)
def test_insert_growth_cost_transactions_links_negative_costs_to_growth_event(
    gold_cost, material_cost, expected_costs,
):
    connection = Mock(spec=Connection)
    expected_ids = list(range(101, 101 + len(expected_costs)))
    connection.execute.return_value.scalars.return_value.all.return_value = expected_ids
    occurred_at = datetime(2026, 9, 30, 19, 0, tzinfo=timezone(timedelta(hours=9)))

    result = insert_growth_cost_resource_transactions(
        connection=connection,
        user_id=10,
        session_id=20,
        growth_event_id=30,
        gold_cost=gold_cost,
        growth_material_cost=material_cost,
        occurred_at=occurred_at,
    )

    assert result == expected_ids
    connection.execute.assert_called_once()
    query, records = connection.execute.call_args.args
    assert query.table.name == "resource_transactions"
    assert query.table.schema == "ops"
    assert records == [
        {
            "user_id": 10,
            "session_id": 20,
            "resource_type": resource_type,
            "amount_delta": -cost,
            "transaction_type": "growth_cost",
            "reference_type": "growth_event",
            "reference_id": 30,
            "occurred_at": occurred_at,
        }
        for resource_type, cost in expected_costs
    ]
    assert all("balance_after" not in record for record in records)
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_insert_growth_cost_transactions_skips_zero_costs():
    connection = Mock(spec=Connection)
    assert insert_growth_cost_resource_transactions(
        connection=connection, user_id=10, session_id=20, growth_event_id=30,
        gold_cost=0, growth_material_cost=0, occurred_at=datetime(2026, 9, 30),
    ) == []
    connection.execute.assert_not_called()


@pytest.mark.parametrize("gold_cost, material_cost", [(-1, 30), (1000, -1), (-1, -1)])
def test_insert_growth_cost_transactions_rejects_negative_costs_before_insert(
    gold_cost, material_cost,
):
    connection = Mock(spec=Connection)
    with pytest.raises(ValueError, match="growth costs must be greater than or equal to 0"):
        insert_growth_cost_resource_transactions(
            connection=connection, user_id=10, session_id=20, growth_event_id=30,
            gold_cost=gold_cost, growth_material_cost=material_cost,
            occurred_at=datetime(2026, 9, 30),
        )
    connection.execute.assert_not_called()


def test_insert_daily_stamina_recovery_transaction_inserts_expected_record():
    connection = MagicMock(spec=Connection)

    execute_result = MagicMock()
    execute_result.scalar_one.return_value = 123
    connection.execute.return_value = execute_result

    occurred_at = datetime(2026, 9, 25, 10, 30)

    result = insert_daily_stamina_recovery_transaction(
        connection=connection,
        user_id=1,
        session_id=10,
        occurred_at=occurred_at,
        recovery_amount=20,
    )

    assert result == 123

    connection.execute.assert_called_once()

    _, transaction_record = connection.execute.call_args.args

    assert transaction_record == {
        "user_id": 1,
        "session_id": 10,
        "resource_type": "stamina",
        "amount_delta": 20,
        "transaction_type": "daily_recovery",
        "reference_type": None,
        "reference_id": None,
        "occurred_at": occurred_at,
    }

    execute_result.scalar_one.assert_called_once_with()
    query = connection.execute.call_args.args[0]
    assert query.table.name == "resource_transactions"
    assert query.table.schema == "ops"
    assert "balance_after" not in transaction_record
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize(
    "recovery_amount",
    [0, -1],
)
def test_insert_daily_stamina_recovery_transaction_raises_for_non_positive_amount(
    recovery_amount,
):
    connection = MagicMock(spec=Connection)

    with pytest.raises(
        ValueError,
        match="recovery_amount must be greater than 0",
    ):
        insert_daily_stamina_recovery_transaction(
            connection=connection,
            user_id=1,
            session_id=10,
            occurred_at=datetime(2026, 9, 25, 10, 30),
            recovery_amount=recovery_amount,
        )

    connection.execute.assert_not_called()


def test_fetch_user_stamina_balance_returns_balance():
    connection = MagicMock(spec=Connection)

    execute_result = MagicMock()
    execute_result.scalar_one.return_value = 180
    connection.execute.return_value = execute_result

    result = fetch_user_stamina_balance(
        connection=connection,
        user_id=1,
    )

    assert result == 180

    connection.execute.assert_called_once()
    execute_result.scalar_one.assert_called_once_with()
    query = connection.execute.call_args.args[0]
    assert list(query.selected_columns) == [query.columns_clause_froms[0].c.balance]
    assert query.compile().params == {"user_id_1": 1, "resource_type_1": "stamina"}
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
