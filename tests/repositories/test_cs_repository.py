from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.db_tables import cs_tickets
from src.repositories.cs_repository import insert_crash_cs_ticket


def test_insert_crash_cs_ticket_returns_inserted_id():
    connection = Mock(spec=Connection)
    connection.execute.return_value.scalar_one.return_value = 10001

    record = {
        "user_id": 1,
        "created_at": datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc),
        "category": "crash",
        "subject": "전투 중 게임이 종료됩니다",
        "content": "전투 중 앱이 갑자기 종료됐습니다.",
        "status": "open",
        "related_stage_id": 3,
        "related_payment_id": None,
        "related_crash_event_id": 101,
    }

    result = insert_crash_cs_ticket(
        connection=connection,
        record=record,
    )

    assert result == 10001

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]

    assert query.table is cs_tickets
    assert query.compile().params == record
    assert "RETURNING ops.cs_tickets.cs_ticket_id" in str(query)

    connection.execute.return_value.scalar_one.assert_called_once_with()

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_insert_crash_cs_ticket_propagates_database_error():
    connection = Mock(spec=Connection)
    connection.execute.side_effect = RuntimeError("database insert failed")

    with pytest.raises(RuntimeError, match="database insert failed"):
        insert_crash_cs_ticket(
            connection=connection,
            record={"user_id": 1},
        )

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
