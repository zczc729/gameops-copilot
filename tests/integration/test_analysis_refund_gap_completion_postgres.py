"""Real owner transaction: complete only a proved gap before next Session writes."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import (
    context, set_payer, fixed_sessions, record, observe, canonical_state, assert_ledger,
)


@pytest.fixture
def gap_owner(context, monkeypatch):
    # These existing tests isolate Refund scheduling with unspent diamond grants.
    # Keep the new independent spend decision negative here; actual positive
    # spends/shortage/restored funds are covered by test_diamond_gacha_postgres.
    from src.services import diamond_gacha_service
    monkeypatch.setattr(diamond_gacha_service, 'should_use_diamond_gacha', lambda *args: False)
    # Existing single-request scenarios stay isolated; C1 owner tests enable the extra trial explicitly.
    monkeypatch.setattr(owner, "should_generate_additional_refund", lambda profile, rng: False)
    set_payer(context, "middle", seed=7)
    # The shared sample has stage_id=3 without clear history. Start this new
    # owner fixture at stage 1 so the real repeat-selection validation applies.
    with engine.begin() as connection:
        connection.execute(text("UPDATE ops.users SET current_stage_id=1 WHERE user_id=:uid"), dict(uid=context.user_id))
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    data = SimpleNamespace(context=context, start=start, requested=start + timedelta(minutes=1),
        candidate=start + timedelta(hours=1, minutes=1), complete_calls=[], outcomes=[], inserts=[])
    data.rows = [record(context, start, 20), record(context, start + timedelta(hours=4), 20),
                 record(context, start + timedelta(hours=7), 20)]
    fixed_sessions(context, monkeypatch, data.rows)
    monkeypatch.setattr(owner, "generate_payment_times_for_session", Mock(return_value=[]))
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", Mock(return_value=0))
    monkeypatch.setattr(stage, "determine_stage_attempt_count", Mock(return_value=2))
    fetch_rule = owner.fetch_crash_incident_rule
    monkeypatch.setattr(owner, "fetch_crash_incident_rule", lambda connection, code:
        {**fetch_rule(connection, code), "starts_at": datetime(2027, 1, 1, tzinfo=GAME_TIMEZONE)})
    original_prepare = owner.prepare_refund_request
    def prepare(**kwargs):
        # Force a valid existing Generator outcome, keeping its dedicated draws intact.
        prepared = original_prepare(**kwargs)
        return replace(prepared, requested_at=data.requested, review_status="approved",
                       completion_candidate_at=data.candidate)
    monkeypatch.setattr(owner, "prepare_refund_request", prepare)
    original_complete = owner._complete_analysis_refund_if_due
    def complete(c, s, plan, as_of):
        data.complete_calls.append((c.connection, plan, as_of))
        outcome = original_complete(c, s, plan, as_of)
        data.outcomes.append(outcome.value)
        return outcome
    monkeypatch.setattr(owner, "_complete_analysis_refund_if_due", complete)
    original_insert = owner.insert_session_records
    def insert(connection, rows):
        if rows[0]["started_at"] > start:
            saved = connection.execute(text("""SELECT r.status,r.completed_at FROM ops.refunds r
                JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"""), dict(uid=context.user_id)).mappings().all()
            data.inserts.append((rows[0]["started_at"], [dict(row) for row in saved]))
        return original_insert(connection, rows)
    monkeypatch.setattr(owner, "insert_session_records", insert)
    data.seen = observe(monkeypatch)
    data.run = lambda: owner.generate_and_save_user_analysis_period(
        **context.arguments, required_refund_source="payment_error")
    return data


def rows(connection, uid):
    return connection.execute(text("""SELECT resource_transaction_id,resource_type,amount_delta,
        balance_after,transaction_type,occurred_at FROM ops.resource_transactions
        WHERE user_id=:uid ORDER BY resource_transaction_id"""), dict(uid=uid)).mappings().all()


def saved_refund(connection, uid):
    return connection.execute(text("""SELECT r.* FROM ops.refunds r JOIN ops.payments p USING(payment_id)
        WHERE p.user_id=:uid"""), dict(uid=uid)).mappings().one()


def test_real_safe_gap_requests_precede_completion_and_next_session_with_correct_balances(gap_owner, monkeypatch):
    g = gap_owner
    original_request = owner.save_prepared_refund_request_with_connection
    trace = []
    def request(**kwargs):
        rid = original_request(**kwargs)
        trace.append(("requested", kwargs["connection"], rid))
        return rid
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", request)
    original_service = owner.complete_refund_with_connection
    def service(**kwargs):
        assert trace and trace[0][0] == "requested"
        assert kwargs["connection"] is trace[0][1]
        assert kwargs["completed_at"] == g.candidate
        trace.append(("complete", kwargs["connection"], kwargs["refund_id"]))
        return original_service(**kwargs)
    monkeypatch.setattr(owner, "complete_refund_with_connection", service)
    g.run()
    assert [item[0] for item in trace] == ["requested", "complete"]
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    assert all(status["status"] == "completed" and status["completed_at"] == g.candidate
               for _, statuses in g.inserts for status in statuses)
    state = g.seen.states[0]
    assert state.actual_payment_count == 1 and state.refund_plans[0].completion_succeeded is True
    with engine.connect() as connection:
        refund = saved_refund(connection, g.context.user_id)
        assert refund["status"] == "completed" and refund["completed_at"] == g.candidate
        transactions = rows(connection, g.context.user_id)
        revokes = [row for row in transactions if row["transaction_type"] == "refund_revoke"]
        assert len(revokes) == 1 and revokes[0]["resource_type"] == "diamond"
        assert revokes[0]["occurred_at"] == g.candidate and revokes[0]["balance_after"] == 0
        revoke_id = revokes[0]["resource_transaction_id"]
        assert all(row["occurred_at"] < g.candidate for row in transactions if row["resource_transaction_id"] < revoke_id)
        assert all(row["occurred_at"] > g.candidate for row in transactions if row["resource_transaction_id"] > revoke_id)
        assert connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),
                                  dict(uid=g.context.user_id)).scalar_one() == 0
        assert_ledger(connection, g.context.user_id)


def test_real_insufficient_resources_keeps_approved_and_never_retries(gap_owner, monkeypatch):
    g = gap_owner
    save = owner._save_analysis_session_events
    def spend(c, s, session, result):
        save(c, s, session, result)
        if session.record["started_at"] == g.start:
            amount = c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),
                                          dict(uid=g.context.user_id)).scalar_one()
            c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,
                transaction_type,occurred_at) VALUES (:uid,'diamond',:delta,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id, delta=-amount, at=session.record["ended_at"]))
    monkeypatch.setattr(owner, "_save_analysis_session_events", spend)
    g.run()
    assert g.outcomes == ["insufficient_resources"] and len(g.complete_calls) == 1
    plan = g.seen.states[0].refund_plans[0]
    assert plan.completion_attempted is True and plan.completion_succeeded is False
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "approved"
        assert not [row for row in rows(connection, g.context.user_id) if row["transaction_type"] == "refund_revoke"]
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("case,reason", [
    ("no-candidate", None), ("inside-session", "request_only_past_candidate"),
    ("next-tie", "request_only_same_time"), ("previous-tie", "request_only_same_time"),
    ("mission", "request_only_unresolved_mission"),
])
def test_real_unsupported_paths_stay_request_only_without_false_attempts(gap_owner, monkeypatch, caplog, case, reason):
    g = gap_owner
    if case == "no-candidate": g.candidate = None
    elif case == "inside-session":
        g.rows.insert(1, record(g.context, g.start + timedelta(minutes=45), 30))
    elif case == "next-tie": g.rows[1] = record(g.context, g.candidate, 20)
    elif case == "previous-tie":
        g.rows.insert(1, record(g.context, g.start + timedelta(minutes=45), 16))
    elif case == "mission":
        original = owner._run_analysis_refund_completion_between_sessions
        def unresolved(c, state, previous, future):
            daily = state.event_plans[g.start.date()]
            daily.mission_reward_ticket = None
            try: return original(c, state, previous, future)
            finally: daily.mission_reward_ticket = 0
        monkeypatch.setattr(owner, "_run_analysis_refund_completion_between_sessions", unresolved)
    g.run()
    assert g.complete_calls == [] and g.outcomes == []
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    if reason: assert reason in caplog.text
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "approved"
        assert not [row for row in rows(connection, g.context.user_id) if row["transaction_type"] == "refund_revoke"]


def test_real_db_error_after_service_savepoint_rolls_back_entire_user_before_next_session(gap_owner, monkeypatch):
    g = gap_owner
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    original = owner.complete_refund_with_connection
    def fail_after_inner_savepoint(**kwargs):
        original(**kwargs)
        kwargs["connection"].execute(text("SELECT 1 / 0"))
    monkeypatch.setattr(owner, "complete_refund_with_connection", fail_after_inner_savepoint)
    with pytest.raises(DBAPIError): g.run()
    assert len(g.complete_calls) == 1 and g.inserts == []
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    with engine.connect() as connection:
        assert canonical_state(connection, g.context.user_id) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 0
        assert connection.execute(text("SELECT COUNT(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 0


def test_due_but_db_unapproved_is_skipped_once_without_consumption_or_later_retry(gap_owner, monkeypatch, caplog):
    g = gap_owner
    save_request = owner.save_prepared_refund_request_with_connection
    def pending_in_database(**kwargs):
        return save_request(connection=kwargs["connection"],
            prepared_request=replace(kwargs["prepared_request"], review_status="requested"))
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", pending_in_database)
    service = Mock(side_effect=AssertionError("unapproved request must not reach completion Service"))
    monkeypatch.setattr(owner, "complete_refund_with_connection", service)
    g.run()
    assert g.outcomes == ["skipped"] and len(g.complete_calls) == 1
    assert g.complete_calls[0][2] == g.candidate
    assert "request_only_saved_request_not_approved" in caplog.text
    assert "request_only_past_candidate" in caplog.text  # Third Session does not retry the old candidate.
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    service.assert_not_called()
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "requested"
        assert not [row for row in rows(connection, g.context.user_id) if row["transaction_type"] == "refund_revoke"]


def test_no_refund_owner_has_identical_stage_timeline_sql_and_shared_rng(gap_owner, monkeypatch):
    g = gap_owner
    outputs, statements = [], []
    forbidden = Mock(side_effect=AssertionError("no refund plan must never enter completion integration"))
    monkeypatch.setattr(owner, "_run_analysis_refund_completion_between_sessions", forbidden)
    @contextmanager
    def rollback_owner():
        with engine.connect() as connection:
            transaction = connection.begin()
            sql = []
            def capture(conn, cursor, statement, params, execution_context, many): sql.append(" ".join(statement.split()))
            event.listen(connection, "before_cursor_execute", capture)
            try:
                yield connection
                event.remove(connection, "before_cursor_execute", capture)
                statements.append(sql)
                outputs.append((canonical_state(connection, g.context.user_id), g.seen.rngs[-1].getstate()))
            finally:
                if event.contains(connection, "before_cursor_execute", capture): event.remove(connection, "before_cursor_execute", capture)
                transaction.rollback()
    monkeypatch.setattr(owner, "engine", SimpleNamespace(begin=rollback_owner))
    for _ in range(2):
        g.seen.connections.clear()
        g.seen.rngs.clear()
        owner.generate_and_save_user_analysis_period(**g.context.arguments)
    assert outputs[0] == outputs[1] and statements[0] == statements[1]
    forbidden.assert_not_called()
