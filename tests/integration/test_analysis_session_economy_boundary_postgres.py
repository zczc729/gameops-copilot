"""Economy completion evidence adds no SQL and never enables cross-day refunds."""
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context, canonical_state, record
from test_analysis_refund_gap_completion_postgres import gap_owner


def test_real_checkpoint_is_after_end_requests_and_adds_no_sql_or_rng(gap_owner, monkeypatch):
    g = gap_owner
    original_state = owner._AnalysisPeriodState
    original_requests = owner._run_due_analysis_refund_requests
    statements, checkpoints = [], []
    last_request_count = [None]
    def capture(conn, cursor, statement, params, execution_context, many): statements.append(statement)
    class ObservedState(original_state):
        def __setattr__(self, name, value):
            if name == "last_completed_session_economy" and value is not None:
                assert len(statements) == last_request_count[0]
                rng = g.seen.rngs[-1]
                before = rng.getstate(), len(statements)
                super().__setattr__(name, value)
                assert (rng.getstate(), len(statements)) == before
                checkpoints.append(value)
            else: super().__setattr__(name, value)
    monkeypatch.setattr(owner, "_AnalysisPeriodState", ObservedState)
    def requests(c, state, until):
        previous = state.last_completed_session_economy
        result = original_requests(c, state, until)
        assert state.last_completed_session_economy is previous
        last_request_count[0] = len(statements)
        return result
    monkeypatch.setattr(owner, "_run_due_analysis_refund_requests", requests)
    event.listen(engine, "before_cursor_execute", capture)
    try: g.run()
    finally: event.remove(engine, "before_cursor_execute", capture)
    assert len(checkpoints) == 3
    assert [at for _, at in checkpoints] == [row["ended_at"] for row in g.rows]
    assert all(at.tzinfo is GAME_TIMEZONE for _, at in checkpoints)
    state = g.seen.states[0]
    assert state.last_completed_session_economy is checkpoints[-1]
    assert g.outcomes == ["completed"]  # Existing same-day integration remains active.
    with engine.connect() as connection:
        sessions = connection.execute(text("""SELECT session_id,ended_at FROM ops.sessions
            WHERE user_id=:uid AND started_at>=:start ORDER BY started_at"""),
            dict(uid=g.context.user_id, start=g.start)).all()
        assert checkpoints == [tuple(row) for row in sessions]


def test_state_keeps_evidence_across_days_and_empty_days_without_enabling_cross_day_completion(gap_owner, monkeypatch):
    g = gap_owner
    next_start = g.start + timedelta(days=1)
    g.rows[:] = [g.rows[0], record(g.context, next_start, 20)]
    forbidden = Mock(side_effect=AssertionError("stored evidence must not enable cross-day completion"))
    monkeypatch.setattr(owner, "_run_analysis_refund_completion_between_sessions", forbidden)
    original_day = owner._run_daily_analysis_sessions
    entries, exits = [], []
    def daily(c, state, day, sessions):
        entries.append((day, state.last_completed_session_economy))
        result = original_day(c, state, day, sessions)
        exits.append((day, state.last_completed_session_economy))
        return result
    monkeypatch.setattr(owner, "_run_daily_analysis_sessions", daily)
    g.run()
    assert entries[0][1] is None and entries[1][1] is exits[0][1]
    assert exits[0][1][1] == g.rows[0]["ended_at"]
    assert exits[1][1][1] == g.rows[1]["ended_at"]
    assert all(value is exits[1][1] for _, value in exits[2:])
    assert len(g.seen.states[0].actual_session_timings) == 2
    forbidden.assert_not_called()
    assert g.complete_calls == []
    with engine.connect() as connection:
        assert connection.execute(text("""SELECT r.status FROM ops.refunds r JOIN ops.payments p USING(payment_id)
            WHERE p.user_id=:uid"""), dict(uid=g.context.user_id)).scalar_one() == "approved"
        assert connection.execute(text("""SELECT COUNT(*) FROM ops.resource_transactions
            WHERE user_id=:uid AND transaction_type='refund_revoke'"""), dict(uid=g.context.user_id)).scalar_one() == 0


def test_outer_rollback_invalidates_evidence_and_new_owner_uses_fresh_state(gap_owner, monkeypatch):
    g = gap_owner
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    state_class = owner._AnalysisPeriodState
    constructed = []
    def create_state():
        state = state_class()
        assert state.last_completed_session_economy is None
        constructed.append(state)
        return state
    monkeypatch.setattr(owner, "_AnalysisPeriodState", create_state)
    original_service = owner.complete_refund_with_connection
    def fail(**kwargs):
        original_service(**kwargs)
        kwargs["connection"].execute(text("SELECT 1 / 0"))
    monkeypatch.setattr(owner, "complete_refund_with_connection", fail)
    with pytest.raises(DBAPIError): g.run()
    failed_state = constructed[0]
    stale_evidence = failed_state.last_completed_session_economy
    assert stale_evidence is not None and stale_evidence[1] == g.rows[0]["ended_at"]
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before
    # Inspect the discarded state, but never pass it back to a participant or owner.
    monkeypatch.setattr(owner, "complete_refund_with_connection", original_service)
    g.seen.connections.clear()
    g.seen.rngs.clear()
    g.run()
    assert len(constructed) == 2 and constructed[1] is not failed_state
    assert failed_state.last_completed_session_economy is stale_evidence
    assert constructed[1].last_completed_session_economy[1] == g.rows[-1]["ended_at"]
