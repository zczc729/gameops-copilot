"""Real owner transactions: only a proved open overnight gap may revoke resources."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.services import data_generation_service as owner, stage_attempt_service
from test_analysis_period_payment_postgres import context, canonical_state, record, assert_ledger
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund


def balances(connection, uid):
    return dict(connection.execute(text("SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"),
                                   dict(uid=uid)).all())


@pytest.fixture
def overnight(gap_owner, monkeypatch):
    g = gap_owner
    g.day = date(2026, 10, 1)
    g.midnight = datetime.combine(g.day, time.min, tzinfo=GAME_TIMEZONE)
    g.start = g.midnight - timedelta(minutes=90)
    g.next_start = g.midnight + timedelta(hours=10)
    g.requested, g.candidate = g.midnight + timedelta(minutes=15), g.midnight + timedelta(minutes=75)
    g.rows[:] = [record(g.context, g.start, 30), record(g.context, g.next_start, 20),
                 record(g.context, g.next_start + timedelta(hours=4), 20),
                 record(g.context, g.next_start + timedelta(days=1), 20)]
    g.trace, g.cross_results, g.sql = [], [], []
    g.before_cross = None
    prepare = owner.prepare_refund_request
    monkeypatch.setattr(owner, "prepare_refund_request", lambda **kwargs:
        replace(prepare(**kwargs), amount_krw=kwargs["context"].amount_krw))
    request = owner.save_prepared_refund_request_with_connection
    def save_request(**kwargs):
        result = request(**kwargs)
        g.trace.append(("request", kwargs["connection"], kwargs["prepared_request"].requested_at))
        return result
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", save_request)
    complete = owner.complete_refund_with_connection
    def service(**kwargs):
        result = complete(**kwargs)
        g.after_revoke = balances(kwargs["connection"], g.context.user_id)
        g.trace.append(("complete", kwargs["connection"], kwargs["completed_at"]))
        return result
    monkeypatch.setattr(owner, "complete_refund_with_connection", service)
    insert = owner.insert_session_records
    def inserting(connection, records):
        g.trace.append(("insert", connection, records[0]["started_at"]))
        return insert(connection, records)
    monkeypatch.setattr(owner, "insert_session_records", inserting)
    recovery = owner.generate_and_save_daily_stamina_recovery_with_connection
    def recover(**kwargs):
        g.trace.append(("recovery", kwargs["connection"], kwargs["occurred_at"]))
        return recovery(**kwargs)
    monkeypatch.setattr(owner, "generate_and_save_daily_stamina_recovery_with_connection", recover)
    fetch_state = stage_attempt_service.fetch_player_simulation_state
    def player_state(**kwargs):
        state = fetch_state(**kwargs)
        if g.trace[-1][0] in ("recovery", "insert") and g.trace[-1][2] == g.next_start:
            stored = balances(kwargs["connection"], g.context.user_id)
            g.first_stage_balances = stored
            assert state.current_gold == stored["gold"]
            assert state.current_growth_material == stored["growth_material"]
            assert state.current_stamina == stored["stamina"]
            g.trace.append(("stage-state", kwargs["connection"], g.next_start))
        return state
    monkeypatch.setattr(stage_attempt_service, "fetch_player_simulation_state", player_state)
    cross = owner._run_analysis_cross_day_refund_completion
    def run_cross(c, state, day, queue):
        assert queue and queue[0].session_id is None
        assert all(s.session_id is None and not s.prepared_payments for s in queue)
        assert day in state.event_plans
        before_rng = c.rng.getstate()
        cleanup = g.before_cross(c, state, day, queue) if g.before_cross is not None else None
        try:
            result = cross(c, state, day, queue)
            g.cross_results.append((day, result))
            assert c.rng.getstate() == before_rng
            return result
        finally:
            if cleanup is not None: cleanup()
    monkeypatch.setattr(owner, "_run_analysis_cross_day_refund_completion", run_cross)
    g.ledger = Mock(wraps=owner._check_analysis_refund_gap_ledger_safety)
    monkeypatch.setattr(owner, "_check_analysis_refund_gap_ledger_safety", g.ledger)
    def capture(conn, cursor, statement, params, execution_context, many):
        g.sql.append((" ".join(statement.split()), params))
    event.listen(engine, "before_cursor_execute", capture)
    yield g
    event.remove(engine, "before_cursor_execute", capture)


@pytest.mark.parametrize("day,candidate_microseconds", [
    (date(2026, 10, 1), 0), (date(2027, 1, 1), 0), (date(2026, 10, 1), 1),
])
def test_actual_owner_completes_before_next_insert_recovery_and_economic_preparation(overnight, monkeypatch, day, candidate_microseconds):
    g = overnight
    delta = day - g.day
    if delta:
        g.context.arguments.update(start_date=day - timedelta(days=1), end_date=day + timedelta(days=5))
        for row in g.rows:
            row["started_at"] += delta
            row["ended_at"] += delta
        g.day = day
        g.start, g.midnight, g.next_start = g.start + delta, g.midnight + delta, g.next_start + delta
        g.requested, g.candidate = g.requested + delta, g.candidate + delta
        fetch_rule = owner.fetch_crash_incident_rule
        monkeypatch.setattr(owner, "fetch_crash_incident_rule", lambda connection, code:
            {**fetch_rule(connection, code), "starts_at": datetime(2099, 1, 1, tzinfo=GAME_TIMEZONE)})
    g.candidate += timedelta(microseconds=candidate_microseconds)
    g.run()
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    assert g.cross_results == [(day, "completed"), (day + timedelta(days=1), "skipped_already_attempted")]
    ordered = [kind for kind, _, at in g.trace if kind in ("request", "complete") or at == g.next_start]
    assert ordered == ["request", "complete", "insert", "recovery", "stage-state"]
    assert len({id(connection) for _, connection, _ in g.trace}) == 1
    assert g.after_revoke["diamond"] == g.first_stage_balances["diamond"] == 0
    assert g.after_revoke["gold"] == g.first_stage_balances["gold"]
    assert g.after_revoke["growth_material"] == g.first_stage_balances["growth_material"]
    g.ledger.assert_called_once()
    statements = [s for s, _ in g.sql]
    request_index = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO ops.refunds"))
    update_index = next(i for i, s in enumerate(statements) if s.startswith("UPDATE ops.refunds"))
    session_inserts = [i for i, s in enumerate(statements) if s.startswith("INSERT INTO ops.sessions")]
    assert request_index < update_index < session_inserts[1]
    with engine.connect() as connection:
        refund = saved_refund(connection, g.context.user_id)
        assert refund["status"] == "completed" and refund["completed_at"] == g.candidate
        transactions = rows(connection, g.context.user_id)
        revoke, = [r for r in transactions if r["transaction_type"] == "refund_revoke"]
        assert revoke["occurred_at"] == g.candidate and revoke["balance_after"] == 0
        assert all(r["occurred_at"] < g.candidate for r in transactions if r["resource_transaction_id"] < revoke["resource_transaction_id"])
        assert all(r["occurred_at"] > g.candidate for r in transactions if r["resource_transaction_id"] > revoke["resource_transaction_id"])
        assert_ledger(connection, g.context.user_id)
    assert g.seen.states[0].actual_payment_count == 1
    plan = g.seen.states[0].refund_plans[0]
    assert plan.completion_attempted and plan.completion_succeeded is True


def test_shortage_keeps_approved_and_does_not_retry_later_sessions_or_days(overnight, monkeypatch):
    g = overnight
    save = owner._save_analysis_session_events
    def spend(c, state, session, result):
        save(c, state, session, result)
        if session.record["started_at"] == g.start:
            amount = balances(c.connection, g.context.user_id)["diamond"]
            c.connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'diamond',:amount,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id, amount=-amount, at=session.record["ended_at"]))
    monkeypatch.setattr(owner, "_save_analysis_session_events", spend)
    g.run()
    assert g.outcomes == ["insufficient_resources"] and len(g.complete_calls) == 1
    assert g.cross_results[-1][1] == "skipped_already_attempted"
    plan = g.seen.states[0].refund_plans[0]
    assert plan.completion_attempted and plan.completion_succeeded is False
    assert not any(kind == "complete" for kind, _, _ in g.trace)
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "approved"
        assert not [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("case,expected", [("no-candidate", "skipped_no_candidate"),
                                          ("database-unapproved", "request_only_saved_request_not_approved")])
def test_no_candidate_and_actual_database_unapproved_are_not_consumed(overnight, monkeypatch, case, expected):
    g = overnight
    if case == "no-candidate": g.candidate = None
    else:
        save = owner.save_prepared_refund_request_with_connection
        monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", lambda **kw:
            save(connection=kw["connection"], prepared_request=replace(kw["prepared_request"], review_status="requested")))
    g.run()
    assert g.cross_results[0][1] == expected
    assert g.outcomes == ([] if case == "no-candidate" else ["skipped"])
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == ("approved" if case == "no-candidate" else "requested")
        assert not [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]


@pytest.mark.parametrize("case,reason", [
    ("mission", "unresolved_mission_source"), ("daily", "unresolved_daily_action_source"),
    ("fallback", "unresolved_refund_fallback"), ("multiple", "refund_plan_unconfirmed"),
])
def test_unresolved_sources_stop_before_any_database_guard_or_completion(overnight, caplog, case, reason):
    g = overnight
    def unresolved(c, state, day, queue):
        if day != g.day: return None
        daily = state.event_plans[day]
        before = vars(daily).copy(), state.required_refund_prepared_payment_sequence
        if case == "mission":
            daily.mission_reward_ticket = None
            daily.mission_session = daily.mission_completed_at = None
        elif case == "daily": daily.growth_session = None
        elif case == "fallback": state.required_refund_prepared_payment_sequence = None
        else: state.refund_plans.append(replace(state.refund_plans[0], plan_sequence=2, refund_id=None, is_required=False, payment_sequence=None))
        def restore():
            for name, value in before[0].items(): setattr(daily, name, value)
            state.required_refund_prepared_payment_sequence = before[1]
            if case == "multiple": state.refund_plans.pop()
        return restore
    g.before_cross = unresolved
    g.run()
    assert g.cross_results[0][1] == reason and reason in caplog.text
    g.ledger.assert_not_called()
    assert g.complete_calls == [] and not g.seen.states[0].refund_plans[0].completion_attempted


@pytest.mark.parametrize("boundary", ["midnight", "session-start", "previous-day", "after-start"])
def test_outside_open_overnight_window_is_never_executed(overnight, caplog, boundary):
    g = overnight
    g.candidate = {"midnight": g.midnight, "session-start": g.next_start,
                   "previous-day": g.midnight - timedelta(microseconds=1),
                   "after-start": g.next_start + timedelta(microseconds=1)}[boundary]
    # Preserve the existing request-before-candidate and minimum delay contract.
    g.requested = min(g.requested, g.candidate - timedelta(hours=1))
    g.run()
    assert g.cross_results[0][1] == "cross_day_time_window_invalid"
    assert "cross_day_time_window_invalid" in caplog.text
    g.ledger.assert_not_called()
    assert g.complete_calls == [] and not g.seen.states[0].refund_plans[0].completion_attempted


@pytest.mark.parametrize("resource,offset", [("diamond", 0), ("gold", 1), ("growth_material", 1),
                                          ("gacha_ticket", 1), ("stamina", 1)])
def test_actual_future_or_equal_ledger_for_any_resource_blocks_completion(overnight, caplog, resource, offset):
    g = overnight
    def future_transaction(c, state, day, queue):
        if day == g.day:
            c.connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:resource,1,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id, resource=resource, at=g.candidate + timedelta(microseconds=offset)))
    g.before_cross = future_transaction
    g.run()
    assert g.cross_results[0][1] == "request_only_database_frontier"
    assert "request_only_database_frontier" in caplog.text
    g.ledger.assert_called_once()
    assert g.complete_calls == [] and not g.seen.states[0].refund_plans[0].completion_attempted
    with engine.connect() as connection: assert_ledger(connection, g.context.user_id)


def test_real_last_session_without_retained_daily_reference_is_blocked(overnight, monkeypatch, caplog):
    g = overnight
    g.rows.insert(1, record(g.context, g.start + timedelta(minutes=45), 20))
    refresh = owner._refresh_daily_event_plan
    def choose_first(c, state, day, sessions, **kwargs):
        refresh(c, state, day, sessions, **kwargs)
        if day == g.start.date():
            daily = state.event_plans[day]
            for action in ("growth", "gacha"):
                if not getattr(daily, action + "_processed"):
                    setattr(daily, action + "_session", sessions[0])
    monkeypatch.setattr(owner, "_refresh_daily_event_plan", choose_first)
    g.run()
    assert g.cross_results[0][1] == "previous_session_unverifiable"
    assert "previous_session_unverifiable" in caplog.text
    g.ledger.assert_not_called()
    assert g.complete_calls == []


@pytest.mark.parametrize("reconnect", [False, True], ids=["actual-crash-history", "actual-next-day-reconnect"])
def test_cross_day_adapter_still_blocks_crash_but_resolved_reconnect_gap_can_complete(overnight, monkeypatch, reconnect):
    g = overnight
    with engine.begin() as connection:
        connection.execute(text("UPDATE ops.users SET current_stage_id=3 WHERE user_id=:uid"), dict(uid=g.context.user_id))
    g.start = g.midnight - timedelta(seconds=90)
    g.rows[0] = record(g.context, g.start, 20)
    monkeypatch.setattr(stage, "should_attempt_new_stage", Mock(return_value=True))
    monkeypatch.setattr(stage, "determine_stage_attempt_duration", Mock(return_value=60))
    timing = stage.generate_stage_attempt_timing
    fixed = SimpleNamespace(randint=lambda lo, hi: lo)
    monkeypatch.setattr(stage, "generate_stage_attempt_timing", lambda **kw: timing(**{**kw, "rng": fixed}))
    steps = iter([True])
    monkeypatch.setattr(stage, "should_generate_crash", lambda **kw: next(steps, False))
    monkeypatch.setattr(owner, "select_post_crash_behavior", Mock(return_value=(
        "reconnect_within_10_minutes" if reconnect else "stop_playing_same_day")))
    monkeypatch.setattr(owner, "generate_reconnection_started_at", lambda crashed_at, rng: crashed_at + timedelta(minutes=10))
    queues = []
    g.before_cross = lambda c, state, day, queue: queues.append((day, tuple(queue), set(state.stopped_dates)))
    g.run()
    assert g.cross_results[0][1] == "crash_history_present"
    assert queues[0][2] == {g.start.date()}
    if reconnect:
        assert queues[0][1][0].reconnect_crash_event_id is not None
        assert queues[0][1][0].record["started_at"].date() == g.day
        g.ledger.assert_called_once()
        assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
        assert g.trace.index(("complete", g.complete_calls[0][0], g.candidate)) < g.trace.index(("insert", g.complete_calls[0][0], g.next_start))
    else:
        g.ledger.assert_not_called()
        assert g.complete_calls == []
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM ops.crash_events WHERE user_id=:uid"),
                                  dict(uid=g.context.user_id)).scalar_one() == 1
        if reconnect:
            assert saved_refund(connection, g.context.user_id)["completed_at"] == g.candidate
            assert_ledger(connection, g.context.user_id)


def test_real_database_failure_after_completion_savepoint_rolls_back_entire_owner(overnight, monkeypatch):
    g = overnight
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    service = owner.complete_refund_with_connection
    def fail(**kwargs):
        service(**kwargs)
        kwargs["connection"].execute(text("SELECT 1 / 0"))
    monkeypatch.setattr(owner, "complete_refund_with_connection", fail)
    with pytest.raises(DBAPIError): g.run()
    assert len(g.complete_calls) == 1
    assert not any(kind == "insert" and at == g.next_start for kind, _, at in g.trace)
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    with engine.connect() as connection:
        assert canonical_state(connection, g.context.user_id) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"),
                                  dict(uid=g.context.user_id)).scalar_one() == 0


def test_no_refund_two_day_owner_preserves_sql_game_results_and_rng(overnight, monkeypatch):
    g = overnight
    g.rows[:] = g.rows[:2]
    outputs = []
    forbidden = Mock(side_effect=AssertionError("no refund must not enter the new overnight path"))
    monkeypatch.setattr(owner, "_run_analysis_cross_day_refund_completion", forbidden)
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
                outputs.append((sql, canonical_state(connection, g.context.user_id), g.seen.rngs[-1].getstate()))
            finally:
                if event.contains(connection, "before_cursor_execute", capture): event.remove(connection, "before_cursor_execute", capture)
                transaction.rollback()
    monkeypatch.setattr(owner, "engine", SimpleNamespace(begin=rollback_owner))
    for _ in range(2):
        g.seen.connections.clear()
        g.seen.rngs.clear()
        owner.generate_and_save_user_analysis_period(**g.context.arguments)
    assert outputs[0] == outputs[1]
    forbidden.assert_not_called()
