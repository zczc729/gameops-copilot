from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text


@pytest.fixture
def postgres_sample():
    """격리된 테스트 DB에 두 소형 owner를 준비하고 해당 fixture 데이터만 제거한다."""
    from src.database import engine
    database = engine.url.database or ""
    if not database.startswith(("gameops_verify_", "gameops_test_")):
        pytest.fail("postgres_sample requires an isolated gameops_test_* or gameops_verify_* database")
    ids = [8_000_000_000_000_000_000 + uuid4().int % 1_000_000_000_000_000_000 for _ in range(2)]
    started_at = datetime(2026, 9, 20, 12, tzinfo=timezone(timedelta(hours=9)))
    try:
        with engine.begin() as connection:
            for user_id in ids:
                connection.execute(text("""
                    INSERT INTO ops.users (user_id, signup_at, platform, account_level,
                        account_exp_total, current_power, current_stage_id, created_at)
                    VALUES (:uid, :signup, 'ios', 1, 0, 900, 3, :start)
                """), {"uid": user_id, "signup": started_at - timedelta(days=30), "start": started_at})
                connection.execute(text("""
                    INSERT INTO ops.sessions (user_id, game_version_id, platform, started_at, ended_at, end_reason)
                    VALUES (:uid, 1, 'ios', :start, :end, 'logout')
                """), {"uid": user_id, "start": started_at, "end": started_at + timedelta(minutes=30)})
                for character_id in (1, 2, 3):
                    connection.execute(text("""
                        INSERT INTO ops.user_characters (user_id, character_id, acquired_at,
                            acquisition_source, breakthrough_level, power_contribution)
                        VALUES (:uid, :cid, :start, 'historical', 0, 300)
                    """), {"uid": user_id, "cid": character_id, "start": started_at - timedelta(days=1)})
                for resource, balance in {"gold": 10000, "growth_material": 1000,
                                          "stamina": 120, "gacha_ticket": 10}.items():
                    connection.execute(text("""
                        INSERT INTO ops.resource_transactions
                            (user_id, resource_type, amount_delta, transaction_type, occurred_at)
                        VALUES (:uid, :resource, :balance, 'initial_balance', :start)
                    """), {"uid": user_id, "resource": resource, "balance": balance, "start": started_at})
        yield ids
    finally:
        with engine.begin() as connection:
            for table in ("cs_tickets", "crash_events", "growth_events", "gacha_pulls", "daily_mission_events",
                          "resource_transactions", "user_resources", "user_characters", "sessions", "users"):
                connection.execute(text(f"DELETE FROM ops.{table} WHERE user_id = ANY(:ids)"), {"ids": ids})
