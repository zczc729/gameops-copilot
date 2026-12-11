from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.sql.dml import Insert

from src.db_tables import sessions
from src.repositories.session_repository import (
    insert_initial_stage_session_records,
    insert_session_records,
)

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")


def test_insert_session_records_returns_empty_list_when_records_are_empty():
    connection = MagicMock()

    result = insert_session_records(
        connection=connection,
        session_records=[],
    )

    assert result == []


def test_insert_session_records_does_not_execute_when_records_are_empty():
    connection = MagicMock()

    insert_session_records(
        connection=connection,
        session_records=[],
    )

    connection.execute.assert_not_called()


def test_insert_session_records_executes_batch_and_returns_session_ids():
    connection = MagicMock()
    execute_result = MagicMock()
    scalar_result = MagicMock()
    session_ids = [101, 102]

    connection.execute.return_value = execute_result
    execute_result.scalars.return_value = scalar_result
    scalar_result.all.return_value = session_ids

    session_records = [
        {
            "user_id": 1,
            "game_version_id": 1,
            "platform": "ios",
            "started_at": datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
            "ended_at": datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
            "end_reason": "logout",
        },
        {
            "user_id": 2,
            "game_version_id": 1,
            "platform": "ios",
            "started_at": datetime(2026, 9, 26, 22, 0, tzinfo=GAME_TIMEZONE),
            "ended_at": datetime(2026, 9, 26, 23, 0, tzinfo=GAME_TIMEZONE),
            "end_reason": "logout",
        },
    ]

    result = insert_session_records(
        connection=connection,
        session_records=session_records,
    )

    assert result is session_ids
    connection.execute.assert_called_once()
    execute_result.scalars.assert_called_once_with()
    scalar_result.all.assert_called_once_with()

    query, passed_records = connection.execute.call_args.args

    assert isinstance(query, Insert)
    assert query.table is sessions
    assert query._returning == (sessions.c.session_id,)
    assert query._sort_by_parameter_order is True
    assert passed_records is session_records


def test_insert_session_records_raises_error_when_batch_insert_fails():
    connection = MagicMock()
    connection.execute.side_effect = RuntimeError("session storage failed")

    session_records = [
        {
            "user_id": 1,
            "game_version_id": 1,
            "platform": "ios",
            "started_at": datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
            "ended_at": datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
            "end_reason": "logout",
        },
    ]

    with pytest.raises(RuntimeError, match="session storage failed"):
        insert_session_records(
            connection=connection,
            session_records=session_records,
        )

    connection.execute.assert_called_once()


def test_insert_initial_stage_session_records_returns_ids_in_input_order():
    connection = MagicMock()

    first_result = MagicMock()
    first_result.scalar_one.return_value = 101

    second_result = MagicMock()
    second_result.scalar_one.return_value = 102

    connection.execute.side_effect = [
        first_result,
        second_result,
    ]

    records = [
        {
            "user_id": 1,
            "game_version_id": 10,
            "platform": "ios",
            "started_at": datetime(2026, 3, 1, 12, 0),
            "ended_at": datetime(2026, 3, 1, 12, 2),
            "end_reason": "completed",
        },
        {
            "user_id": 1,
            "game_version_id": 10,
            "platform": "ios",
            "started_at": datetime(2026, 3, 2, 12, 0),
            "ended_at": datetime(2026, 3, 2, 12, 2),
            "end_reason": "completed",
        },
    ]

    result = insert_initial_stage_session_records(
        connection=connection,
        session_records=records,
    )

    assert result == [101, 102]
    assert connection.execute.call_count == 2


def test_insert_initial_stage_session_records_passes_records_in_input_order():
    connection = MagicMock()

    first_result = MagicMock()
    first_result.scalar_one.return_value = 101

    second_result = MagicMock()
    second_result.scalar_one.return_value = 102

    connection.execute.side_effect = [
        first_result,
        second_result,
    ]

    records = [
        {
            "user_id": 1,
            "game_version_id": 10,
            "platform": "ios",
            "started_at": datetime(2026, 3, 1, 12, 0),
            "ended_at": datetime(2026, 3, 1, 12, 2),
            "end_reason": "completed",
        },
        {
            "user_id": 1,
            "game_version_id": 10,
            "platform": "ios",
            "started_at": datetime(2026, 3, 2, 12, 0),
            "ended_at": datetime(2026, 3, 2, 12, 2),
            "end_reason": "completed",
        },
    ]

    insert_initial_stage_session_records(
        connection=connection,
        session_records=records,
    )

    assert connection.execute.call_args_list[0].args[1] == records[0]
    assert connection.execute.call_args_list[1].args[1] == records[1]


def test_insert_initial_stage_session_records_does_not_modify_input_records():
    connection = MagicMock()

    execute_result = MagicMock()
    execute_result.scalar_one.return_value = 101
    connection.execute.return_value = execute_result

    records = [
        {
            "user_id": 1,
            "game_version_id": 10,
            "platform": "ios",
            "started_at": datetime(2026, 3, 1, 12, 0),
            "ended_at": datetime(2026, 3, 1, 12, 2),
            "end_reason": "completed",
        },
    ]

    original_records = [record.copy() for record in records]

    insert_initial_stage_session_records(
        connection=connection,
        session_records=records,
    )

    assert records == original_records


def test_insert_initial_stage_session_records_returns_empty_list_for_empty_input():
    connection = MagicMock()

    result = insert_initial_stage_session_records(
        connection=connection,
        session_records=[],
    )

    assert result == []
    connection.execute.assert_not_called()


def test_insert_initial_stage_session_records_uses_expected_insert_sql():
    connection = MagicMock()

    execute_result = MagicMock()
    execute_result.scalar_one.return_value = 101
    connection.execute.return_value = execute_result

    records = [
        {
            "user_id": 1,
            "game_version_id": 10,
            "platform": "ios",
            "started_at": datetime(2026, 3, 1, 12, 0),
            "ended_at": datetime(2026, 3, 1, 12, 2),
            "end_reason": "completed",
        },
    ]

    insert_initial_stage_session_records(
        connection=connection,
        session_records=records,
    )

    query = connection.execute.call_args.args[0]
    sql = " ".join(str(query).split())

    assert "INSERT INTO ops.sessions" in sql

    assert "user_id" in sql
    assert "game_version_id" in sql
    assert "platform" in sql
    assert "started_at" in sql
    assert "ended_at" in sql
    assert "end_reason" in sql

    assert ":user_id" in sql
    assert ":game_version_id" in sql
    assert ":platform" in sql
    assert ":started_at" in sql
    assert ":ended_at" in sql
    assert ":end_reason" in sql

    assert "RETURNING session_id" in sql
