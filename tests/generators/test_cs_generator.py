"""Crash CS의 참조 ID·지연 경계·RNG 호출과 입력 검증을 확인한다."""

import random
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from src.generators.cs_generator import (
    generate_crash_cs_ticket_record,
    CRASH_CS_TICKET_TEMPLATES,
)


@pytest.mark.parametrize("random_seconds", [60, 86400])
def test_generate_crash_cs_ticket_record_returns_expected_record(random_seconds):
    rng = Mock(spec=random.Random)
    rng.choice.return_value = CRASH_CS_TICKET_TEMPLATES[1]
    rng.randint.return_value = random_seconds

    user_id = 1
    crash_event_id = 10001
    related_stage_id = 101
    crashed_at = datetime(2026, 9, 27, 12, 0, 0)

    result = generate_crash_cs_ticket_record(
        user_id=user_id,
        crash_event_id=crash_event_id,
        related_stage_id=related_stage_id,
        crashed_at=crashed_at,
        rng=rng,
    )

    expect_value = {
        "user_id": user_id,
        "created_at": crashed_at + timedelta(seconds=random_seconds),
        "category": "crash",
        "subject": CRASH_CS_TICKET_TEMPLATES[1][0],
        "content": CRASH_CS_TICKET_TEMPLATES[1][1],
        "status": "open",
        "related_stage_id": related_stage_id,
        "related_payment_id": None,
        "related_crash_event_id": crash_event_id,
    }

    assert result == expect_value

    rng.choice.assert_called_once_with(CRASH_CS_TICKET_TEMPLATES)
    rng.randint.assert_called_once_with(60, 86_400)


@pytest.mark.parametrize(
    ("user_id", "crash_event_id", "related_stage_id"),
    [
        (0, 10001, 101),
        (1, -1, 101),
        (1, 10001, 0),
    ],
)
def test_generate_crash_cs_ticket_record_rejects_invalid_ids(
    user_id,
    crash_event_id,
    related_stage_id,
):
    rng = Mock(spec=random.Random)
    crashed_at = datetime(2026, 9, 27, 12, 0, 0)

    with pytest.raises(
        ValueError, match="user_id, crash_event_id, related_stage_id must be positive"
    ):
        generate_crash_cs_ticket_record(
            user_id=user_id,
            crash_event_id=crash_event_id,
            related_stage_id=related_stage_id,
            crashed_at=crashed_at,
            rng=rng,
        )

    rng.choice.assert_not_called()
    rng.randint.assert_not_called()


@pytest.mark.parametrize(
    ("subject", "content", "error"),
    [
        ("t" * 201, "test", "subject must be non-empty and at most 200 characters"),
        ("", "test", "subject must be non-empty and at most 200 characters"),
        ("test", "", "content must not be empty"),
    ],
)
def test_generate_crash_cs_ticket_record_rejects_invalid_template(
    subject,
    content,
    error,
):

    rng = Mock(spec=random.Random)
    rng.choice.return_value = subject, content
    rng.randint.return_value = 60

    with pytest.raises(
        ValueError,
        match=error,
    ):
        generate_crash_cs_ticket_record(
            user_id=1,
            crash_event_id=10001,
            related_stage_id=101,
            crashed_at=datetime(2026, 9, 27, 12, 0, 0),
            rng=rng,
        )
