"""Read-only shared guard and real owner evidence before cross-day dispatch."""
from datetime import timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text

from src.database import engine
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context, canonical_state, record
from test_analysis_refund_gap_completion_postgres import gap_owner


@pytest.mark.parametrize("resource,offset,expected", [
    ("diamond", 1, "request_only_database_frontier"),
    ("gold", 1, "request_only_database_frontier"),
    ("growth_material", 1, "request_only_database_frontier"),
    ("gacha_ticket", 1, "request_only_database_frontier"),
    ("stamina", 1, "request_only_database_frontier"),
    ("gold", 0, "request_only_database_frontier"),
    ("gold", -1, None), (None, None, None),
])
def test_real_latest_resource_guard_is_one_read_and_changes_no_ledger_or_balance(context, resource, offset, expected):
    from datetime import datetime
    from src.generation_config import GAME_TIMEZONE
    candidate = datetime(2026, 9, 30, 11, 1, 0, 123456, tzinfo=GAME_TIMEZONE)
    previous_end, next_start = candidate - timedelta(hours=1), candidate + timedelta(hours=1)
    with engine.begin() as connection:
        if resource is not None:
            # A Session-independent adjustment proves the guard reads the whole user's ledger.
            connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:resource,1,'admin_adjustment',:at)"""),
                dict(uid=context.user_id, resource=resource, at=candidate + timedelta(microseconds=offset)))
        before, transaction = canonical_state(connection, context.user_id), connection.get_transaction()
        captured = []
        def capture(conn, cursor, statement, params, execution_context, many):
            captured.append((" ".join(statement.split()), params))
        event.listen(connection, "before_cursor_execute", capture)
        try:
            result = owner._check_analysis_refund_gap_ledger_safety(
                connection, context.user_id, candidate.astimezone(timezone.utc), previous_end, next_start, 1)
        finally:
            event.remove(connection, "before_cursor_execute", capture)
        assert result == expected and len(captured) == 1
        sql, params = captured[0]
        assert sql.startswith("SELECT ") and "max(" in sql and "ops.resource_transactions" in sql
        assert set(params.values()) == {context.user_id, "diamond", "gold", "growth_material", "gacha_ticket", "stamina"}
        assert connection.get_transaction() is transaction and transaction.is_active
        assert connection.get_nested_transaction() is None
        assert canonical_state(connection, context.user_id) == before


@pytest.mark.parametrize("mission_reward", [0, 1], ids=["no-mission", "saved-mission"])
def test_actual_owner_keeps_previous_session_reference_at_the_next_day_first_execution(gap_owner, monkeypatch, mission_reward):
    g = gap_owner
    next_start = g.start + timedelta(days=1)
    g.rows[:] = [g.rows[0], record(g.context, next_start, 20)]
    g.candidate = g.start + timedelta(hours=15)  # Next KST day, strictly before its first normal Session.
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", Mock(return_value=mission_reward))
    guard = Mock(wraps=owner._check_analysis_refund_gap_ledger_safety)
    monkeypatch.setattr(owner, "_check_analysis_refund_gap_ledger_safety", guard)
    original_execute = owner._execute_analysis_session
    original_cross_day = owner._run_analysis_cross_day_refund_completion
    executed, checked = [], []
    statements = []
    def capture(conn, cursor, statement, params, execution_context, many): statements.append(statement)
    def cross_day(c, state, day, queue):
        if day == next_start.date():
            previous = executed[-1]
            daily = state.event_plans[g.start.date()]
            assert daily.growth_session is previous and daily.gacha_session is previous
            assert daily.growth_processed and daily.gacha_processed
            if mission_reward:
                assert daily.mission_saved and daily.mission_session is previous
            assert state.last_completed_session_economy == (previous.session_id, previous.record["ended_at"])
            assert previous.stage_records is None and previous.prepared_payments == ()
            assert state.required_refund_id == state.refund_plans[0].refund_id
            before = len(statements), c.rng.getstate()
            # The real owner generated the entire day queue, containing this one Session.
            checked.append(owner._check_analysis_cross_day_refund_sources(c, state, day, queue))
            assert (len(statements), c.rng.getstate()) == before
        return original_cross_day(c, state, day, queue)
    def execute(c, state, session):
        result = original_execute(c, state, session)
        executed.append(session)
        return result
    monkeypatch.setattr(owner, "_execute_analysis_session", execute)
    monkeypatch.setattr(owner, "_run_analysis_cross_day_refund_completion", cross_day)
    event.listen(engine, "before_cursor_execute", capture)
    try: g.run()
    finally: event.remove(engine, "before_cursor_execute", capture)
    assert checked == [None] and len(executed) == 2
    assert len(g.complete_calls) == 1 and g.outcomes == ["completed"]
    guard.assert_called_once()
