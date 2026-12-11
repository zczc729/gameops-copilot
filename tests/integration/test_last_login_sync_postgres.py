"""Real Session state, owner rollback and E1 outside reconnect login regression."""
from datetime import datetime, time, timedelta

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.repositories.user_repository import sync_user_last_login_with_connection
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context, record
from test_analysis_refund_gap_completion_postgres import gap_owner
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_reconnection_closed_days_postgres import reconnect_owner


def login_state(connection, uid):
    return connection.execute(text("""
        SELECT u.last_login_at, MAX(s.started_at) AS actual,
               COUNT(s.session_id) AS sessions
        FROM ops.users u LEFT JOIN ops.sessions s USING(user_id)
        WHERE u.user_id=:uid GROUP BY u.user_id
    """), dict(uid=uid)).one()


def test_sync_uses_latest_persisted_session_and_leaves_other_user_unchanged(postgres_sample):
    uid, other = postgres_sample
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            baseline = login_state(connection, uid)
            other_before = login_state(connection, other)
            # Persist a newer and then an older Session; insertion order is irrelevant.
            for offset in (3, 1):
                start = baseline.actual + timedelta(hours=offset)
                connection.execute(text("""
                    INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
                    VALUES(:uid,1,'ios',:start,:end,'logout')
                """), dict(uid=uid, start=start, end=start+timedelta(minutes=5)))
            sync_user_last_login_with_connection(connection, uid)
            state = login_state(connection, uid)
            assert state.last_login_at == state.actual == baseline.actual+timedelta(hours=3)
            assert login_state(connection, other) == other_before
            sync_user_last_login_with_connection(connection, uid)
            assert login_state(connection, uid) == state
        finally:
            transaction.rollback()
    with engine.connect() as connection:
        assert login_state(connection, uid) == baseline


def test_sync_without_sessions_keeps_null(postgres_sample):
    uid = postgres_sample[0]
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text('DELETE FROM ops.sessions WHERE user_id=:uid'), dict(uid=uid))
            sync_user_last_login_with_connection(connection, uid)
            assert login_state(connection, uid) == (None, None, 0)
        finally:
            transaction.rollback()


def test_real_analysis_owner_commits_latest_actual_login(context):
    owner.generate_and_save_user_analysis_period(**context.arguments)
    with engine.connect() as connection:
        state = login_state(connection, context.user_id)
        assert state.sessions > 1 and state.last_login_at == state.actual
        assert login_state(connection, context.other_id).last_login_at is None


def test_login_sync_failure_rolls_back_all_owner_activity(context, monkeypatch):
    with engine.connect() as connection:
        before = login_state(connection, context.user_id)
    sync = owner.sync_user_last_login_with_connection
    def fail_after_sync(connection, uid):
        sync(connection, uid)
        assert login_state(connection, uid).last_login_at is not None
        raise RuntimeError('injected failure after last-login update')
    monkeypatch.setattr(owner, 'sync_user_last_login_with_connection', fail_after_sync)
    with pytest.raises(RuntimeError, match='injected failure'):
        owner.generate_and_save_user_analysis_period(**context.arguments)
    with engine.connect() as connection:
        assert login_state(connection, context.user_id) == before


@pytest.mark.parametrize('inside', ['required'], indirect=True)
def test_last_login_includes_real_outside_reconnect_after_e1(reconnect_owner):
    g = reconnect_owner
    h = datetime.combine(g.context.arguments['end_date']+timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    g.second = h-timedelta(minutes=2)
    g.candidate = h-timedelta(microseconds=1)
    g.rows[:] = [record(g.context, g.start, 1), record(g.context, g.second, 20)]
    g.run()
    assert g.reconnect_start >= h
    with engine.connect() as connection:
        state = login_state(connection, g.context.user_id)
        assert state.last_login_at == state.actual == g.reconnect_start
