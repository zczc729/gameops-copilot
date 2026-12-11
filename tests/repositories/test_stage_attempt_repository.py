from unittest.mock import MagicMock, Mock

import pytest

from sqlalchemy.engine import Connection

from src.repositories.stage_attempt_repository import (
    fetch_player_simulation_state,
    insert_stage_attempt_records,
    insert_stage_party_member_records,
    update_player_progress_state,
)


def test_fetch_player_simulation_state_uses_injected_connection():
    user_result = MagicMock()
    user_result.mappings.return_value.one_or_none.return_value = {
        "current_stage_id": 30,
        "current_power": 1200,
        "account_exp_total": 150,
        "account_level": 2,
    }
    resource_result = MagicMock()
    resource_result.mappings.return_value.all.return_value = [
        {"resource_type": "stamina", "balance": 40},
        {"resource_type": "gold", "balance": 500},
        {"resource_type": "growth_material", "balance": 12},
    ]
    stage_result = MagicMock()
    stage_result.mappings.return_value.all.return_value = [
        {"stage_id": 10},
        {"stage_id": 20},
    ]
    attempt_result = MagicMock()
    attempt_result.mappings.return_value.all.return_value = [
        {"stage_id": 10, "attempt_count": 2},
        {"stage_id": 20, "attempt_count": 1},
    ]

    connection = MagicMock()
    connection.execute.side_effect = [
        user_result,
        resource_result,
        stage_result,
        attempt_result,
    ]

    state = fetch_player_simulation_state(
        connection=connection,
        user_id=7,
    )

    assert state.current_stage_id == 30
    assert state.cleared_stage_ids == [10, 20]
    assert state.attempt_counts_by_stage_id == {10: 2, 20: 1}
    assert state.current_stamina == 40
    assert state.user_power == 1200
    assert state.current_gold == 500
    assert state.current_growth_material == 12
    assert state.account_exp_total == 150
    assert state.account_level == 2
    assert connection.execute.call_count == 4


def test_fetch_player_simulation_state_rejects_non_positive_user_id():
    connection = MagicMock()

    with pytest.raises(ValueError, match="user_id must be positive"):
        fetch_player_simulation_state(
            connection=connection,
            user_id=0,
        )

    connection.execute.assert_not_called()


def test_insert_stage_attempt_records_returns_ids_in_order():
    histories = [
        {
            "stage_id": 10,
            "attempted_at": "2026-08-01 18:00:00",
            "ended_at": "2026-08-01 18:01:30",
            "result": "loss",
            "user_power_snapshot": 900,
            "recommended_power_snapshot": 1000,
            "is_first_attempt": True,
            "attempt_number": 1,
            "stamina_spent": 0,
        },
        {
            "stage_id": 10,
            "attempted_at": "2026-08-02 18:00:00",
            "ended_at": "2026-08-02 18:01:30",
            "result": "win",
            "user_power_snapshot": 950,
            "recommended_power_snapshot": 1000,
            "is_first_attempt": False,
            "attempt_number": 2,
            "stamina_spent": 0,
        },
    ]
    session_ids = [101, 102]

    first_result = MagicMock()
    first_result.scalar_one.return_value = 201

    second_result = MagicMock()
    second_result.scalar_one.return_value = 202

    connection = MagicMock()
    connection.execute.side_effect = [
        first_result,
        second_result,
    ]

    result = insert_stage_attempt_records(
        connection=connection,
        stage_attempt_records=histories,
        session_ids=session_ids,
    )

    assert result == [201, 202]
    assert connection.execute.call_count == 2


def test_insert_stage_attempt_records_attaches_session_ids_in_order():
    histories = [
        {
            "stage_id": 10,
            "attempted_at": "2026-08-01 18:00:00",
            "ended_at": "2026-08-01 18:01:30",
            "result": "loss",
            "user_power_snapshot": 900,
            "recommended_power_snapshot": 1000,
            "is_first_attempt": True,
            "attempt_number": 1,
            "stamina_spent": 0,
        },
        {
            "stage_id": 20,
            "attempted_at": "2026-08-02 18:00:00",
            "ended_at": "2026-08-02 18:01:30",
            "result": "win",
            "user_power_snapshot": 1400,
            "recommended_power_snapshot": 1500,
            "is_first_attempt": True,
            "attempt_number": 1,
            "stamina_spent": 0,
        },
    ]
    session_ids = [101, 102]

    execute_result = MagicMock()
    execute_result.scalar_one.side_effect = [201, 202]

    connection = MagicMock()
    connection.execute.return_value = execute_result

    original_histories = [
        history.copy()
        for history in histories
    ]

    insert_stage_attempt_records(
        connection=connection,
        stage_attempt_records=histories,
        session_ids=session_ids,
    )

    first_params = connection.execute.call_args_list[0].args[1]
    second_params = connection.execute.call_args_list[1].args[1]

    assert first_params["session_id"] == 101
    assert second_params["session_id"] == 102

    assert first_params["stage_id"] == 10
    assert second_params["stage_id"] == 20

    assert histories == original_histories


def test_insert_stage_attempt_records_returns_empty_for_empty_input():
    connection = MagicMock()

    result = insert_stage_attempt_records(
        connection=connection,
        stage_attempt_records=[],
        session_ids=[],
    )

    assert result == []
    connection.execute.assert_not_called()


@pytest.mark.parametrize(
    ("histories", "session_ids"),
    [
        ([{"stage_id": 10}], []),
        ([], [101]),
        ([{"stage_id": 10}, {"stage_id": 20}], [101]),
    ],
)
def test_insert_stage_attempt_records_raises_for_length_mismatch(
    histories,
    session_ids,
):

    connection = MagicMock()

    with pytest.raises(
        ValueError,
        match="stage_attempt_records and session_ids must have the same length",
    ):
        insert_stage_attempt_records(
            connection=connection,
            stage_attempt_records=histories,
            session_ids=session_ids,
        )
    connection.execute.assert_not_called()


def test_insert_stage_party_member_records_passes_all_records_in_single_execute():
    connection = MagicMock()

    records = [
        {
            "stage_attempt_id": 1001,
            "slot_number": 1,
            "user_character_id": 101,
            "character_power_snapshot": 334,
        },
        {
            "stage_attempt_id": 1001,
            "slot_number": 2,
            "user_character_id": 103,
            "character_power_snapshot": 333,
        },
        {
            "stage_attempt_id": 1001,
            "slot_number": 3,
            "user_character_id": 102,
            "character_power_snapshot": 333,
        },
    ]

    insert_stage_party_member_records(
        connection=connection,
        party_member_records=records,
    )

    connection.execute.assert_called_once()

    passed_records = connection.execute.call_args.args[1]

    assert passed_records == records


def test_insert_stage_party_member_records_does_not_modify_input_records():
    connection = MagicMock()

    records = [
        {
            "stage_attempt_id": 1001,
            "slot_number": 1,
            "user_character_id": 101,
            "character_power_snapshot": 334,
        },
        {
            "stage_attempt_id": 1001,
            "slot_number": 2,
            "user_character_id": 103,
            "character_power_snapshot": 333,
        },
        {
            "stage_attempt_id": 1001,
            "slot_number": 3,
            "user_character_id": 102,
            "character_power_snapshot": 333,
        },
    ]

    original_records = [record.copy() for record in records]

    insert_stage_party_member_records(
        connection=connection,
        party_member_records=records,
    )

    assert records == original_records


def test_insert_stage_party_member_records_does_not_execute_for_empty_input():
    connection = MagicMock()

    result = insert_stage_party_member_records(
        connection=connection,
        party_member_records=[],
    )

    assert result is None
    connection.execute.assert_not_called()


def test_insert_stage_party_member_records_uses_expected_insert_sql():
    connection = MagicMock()

    records = [
        {
            "stage_attempt_id": 1001,
            "slot_number": 1,
            "user_character_id": 101,
            "character_power_snapshot": 334,
        },
        {
            "stage_attempt_id": 1001,
            "slot_number": 2,
            "user_character_id": 103,
            "character_power_snapshot": 333,
        },
        {
            "stage_attempt_id": 1001,
            "slot_number": 3,
            "user_character_id": 102,
            "character_power_snapshot": 333,
        },
    ]

    insert_stage_party_member_records(
        connection=connection,
        party_member_records=records,
    )

    query = connection.execute.call_args.args[0]
    sql = " ".join(str(query).split())

    assert "INSERT INTO ops.stage_party_members" in sql

    assert "stage_attempt_id" in sql
    assert "slot_number" in sql
    assert "user_character_id" in sql
    assert "character_power_snapshot" in sql

    assert ":stage_attempt_id" in sql
    assert ":slot_number" in sql
    assert ":user_character_id" in sql
    assert ":character_power_snapshot" in sql

def test_update_player_progress_state_updates_user_progress():
    connection = Mock(spec=Connection)
    result = Mock()

    result.scalar_one_or_none.return_value = 10
    connection.execute.return_value = result

    update_player_progress_state(
        connection=connection,
        user_id=10,
        current_stage_id=5,
        account_exp_total=1500,
        account_level=3,
    )

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]
    compiled_query = query.compile()

    assert compiled_query.params["current_stage_id"] == 5
    assert compiled_query.params["account_exp_total"] == 1500
    assert compiled_query.params["account_level"] == 3

    result.scalar_one_or_none.assert_called_once_with()


def test_update_player_progress_state_raises_when_user_does_not_exist():
    connection = Mock(spec=Connection)
    result = Mock()

    result.scalar_one_or_none.return_value = None
    connection.execute.return_value = result

    with pytest.raises(
        ValueError,
        match="user not found: user_id=10",
    ):
        update_player_progress_state(
            connection=connection,
            user_id=10,
            current_stage_id=5,
            account_exp_total=1500,
            account_level=3,
        )

    connection.execute.assert_called_once()
    result.scalar_one_or_none.assert_called_once_with()
