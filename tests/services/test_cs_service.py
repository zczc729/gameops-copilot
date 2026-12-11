import random
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from sqlalchemy.engine import Connection

from src.services.cs_service import (
    generate_and_save_crash_cs_ticket_with_connection,
)


def test_generate_and_save_crash_cs_ticket_returns_none():
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)

    with (
        patch(
            "src.services.cs_service.should_generate_crash_cs_ticket",
            return_value=False,
        ) as mock_should_generate,
        patch(
            "src.services.cs_service.generate_crash_cs_ticket_record",
        ) as mock_generate_record,
        patch(
            "src.services.cs_service.insert_crash_cs_ticket",
        ) as mock_insert,
    ):
        result = generate_and_save_crash_cs_ticket_with_connection(
            connection=connection,
            user_id=1,
            crash_event_id=10001,
            related_stage_id=3,
            crashed_at=datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc),
            cs_ticket_probability=0.25,
            rng=rng,
        )

    assert result is None

    mock_should_generate.assert_called_once_with(
        cs_ticket_probability=0.25,
        rng=rng,
    )

    mock_generate_record.assert_not_called()
    mock_insert.assert_not_called()


def test_generate_and_save_crash_cs_ticket_returns_inserted_id():
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)

    crashed_at = datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc)

    record = {
        "user_id": 1,
        "category": "crash",
        "subject": "전투 중 게임 종료",
        "content": "전투 중 앱이 종료됐습니다.",
    }

    with (
        patch(
            "src.services.cs_service.should_generate_crash_cs_ticket",
            return_value=True,
        ) as mock_should_generate,
        patch(
            "src.services.cs_service.generate_crash_cs_ticket_record",
            return_value=record,
        ) as mock_generate_record,
        patch(
            "src.services.cs_service.insert_crash_cs_ticket",
            return_value=10002,
        ) as mock_insert,
    ):
        result = generate_and_save_crash_cs_ticket_with_connection(
            connection=connection,
            user_id=1,
            crash_event_id=10001,
            related_stage_id=3,
            crashed_at=crashed_at,
            cs_ticket_probability=0.25,
            rng=rng,
        )

    assert result == 10002

    mock_should_generate.assert_called_once_with(
        cs_ticket_probability=0.25,
        rng=rng,
    )

    mock_generate_record.assert_called_once_with(
        user_id=1,
        crash_event_id=10001,
        related_stage_id=3,
        crashed_at=crashed_at,
        rng=rng,
    )

    mock_insert.assert_called_once_with(
        connection=connection,
        record=record,
    )

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_cs_service_propagates_repository_failure_without_transaction_control(monkeypatch):
    import pytest
    from src.services import cs_service
    connection = Mock(spec=Connection)
    rng = random.Random(42)
    insert = Mock(side_effect=RuntimeError("CS repository failed"))
    monkeypatch.setattr(cs_service, "insert_crash_cs_ticket", insert)
    with pytest.raises(RuntimeError, match="CS repository failed"):
        generate_and_save_crash_cs_ticket_with_connection(
            connection, 1, 10001, 3, datetime(2026, 9, 30, tzinfo=timezone.utc), 1.0, rng,
        )
    insert.assert_called_once()
    assert insert.call_args.kwargs["connection"] is connection
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
