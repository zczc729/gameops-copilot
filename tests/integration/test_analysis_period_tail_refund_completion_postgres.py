"""Real owner finalization: commit only after a proved period-tail completion."""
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
from src.services import data_generation_service as owner, refund_service
from test_analysis_period_payment_postgres import context, canonical_state, record, assert_ledger
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund


@pytest.fixture
def tail_owner(gap_owner, monkeypatch):
    g = gap_owner
    g.final_day = g.context.arguments["end_date"]
    g.start = datetime.combine(g.final_day, time(18), tzinfo=GAME_TIMEZONE)
    g.end = g.start + timedelta(minutes=20)
    g.limit = datetime.combine(g.final_day, time.max, tzinfo=GAME_TIMEZONE)
    g.horizon = datetime.combine(g.final_day + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    g.requested, g.candidate = g.end + timedelta(minutes=5), g.end + timedelta(hours=1, minutes=5)
    g.rows[:] = [record(g.context, g.start, 20)]
    g.trace, g.sql, g.tail_results, g.snapshots = [], [], [], []
    g.before_tail, g.repeat = None, False
    g.required_source = "payment_error"
    prepare = owner.prepare_refund_request
    monkeypatch.setattr(owner, "prepare_refund_request", lambda **kw:
        replace(prepare(**kw), amount_krw=kw["context"].amount_krw))
    request = owner.save_prepared_refund_request_with_connection
    def request_saved(**kw):
        result = request(**kw)
        g.trace.append(("request", kw["connection"], kw["prepared_request"].requested_at))
        return result
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", request_saved)
    requests = owner._run_due_analysis_refund_requests
    def flush(c, state, until):
        result = requests(c, state, until)
        if until == g.limit: g.trace.append(("flush-Q", c.connection, until))
        return result
    monkeypatch.setattr(owner, "_run_due_analysis_refund_requests", flush)
    complete = owner.complete_refund_with_connection
    def service(**kw):
        g.trace.append(("service", kw["connection"], kw["completed_at"]))
        result = complete(**kw)
        g.trace.append(("completed", kw["connection"], kw["completed_at"]))
        return result
    monkeypatch.setattr(owner, "complete_refund_with_connection", service)
    daily = owner._run_daily_analysis_sessions
    def run_daily(c, state, day, queue):
        result = daily(c, state, day, queue)
        snapshot = state.last_completed_session_economy
        if snapshot is not None and snapshot not in g.snapshots: g.snapshots.append(snapshot)
        return result
    monkeypatch.setattr(owner, "_run_daily_analysis_sessions", run_daily)
    source = owner._check_analysis_period_tail_refund_sources
    g.source = Mock(wraps=source)
    g.ledger = Mock(wraps=owner._check_analysis_refund_gap_ledger_safety)
    monkeypatch.setattr(owner, "_check_analysis_period_tail_refund_sources", g.source)
    monkeypatch.setattr(owner, "_check_analysis_refund_gap_ledger_safety", g.ledger)
    dispatch = owner._run_analysis_period_tail_refund_completion
    def run_tail(c, state, processing_date):
        g.tail_context, g.tail_state, g.processing_date = c, state, processing_date
        assert state.required_payment_id is not None and state.required_refund_id is not None
        g.trace.append(("tail", c.connection, processing_date))
        before_rng = c.rng.getstate()
        cleanup = g.before_tail(c, state, processing_date) if g.before_tail is not None else None
        g.before_rows = rows(c.connection, g.context.user_id)
        try:
            result = dispatch(c, state, processing_date)
            g.tail_results.append(result)
            g.after_rows = rows(c.connection, g.context.user_id)
            if g.repeat:
                count = len(g.sql)
                g.repeated_result = dispatch(c, state, processing_date)
                assert len(g.sql) == count  # No repeated SELECT, UPDATE or revoke.
            assert c.rng.getstate() == before_rng
            g.trace.append(("tail-result", c.connection, result))
            return result
        finally:
            if cleanup is not None: cleanup()
    monkeypatch.setattr(owner, "_run_analysis_period_tail_refund_completion", run_tail)
    def capture(conn, cursor, statement, params, execution_context, many):
        g.sql.append((" ".join(statement.split()), params))
    def committed(connection): g.trace.append(("commit", connection, None))
    event.listen(engine, "before_cursor_execute", capture)
    event.listen(engine, "commit", committed)
    g.run = lambda: owner.generate_and_save_user_analysis_period(
        **g.context.arguments, required_refund_source=g.required_source)
    yield g
    event.remove(engine, "before_cursor_execute", capture)
    event.remove(engine, "commit", committed)


def assert_request_only(g, expected, *, ledger=False, completion_checked=False):
    assert g.tail_results == [expected]
    if ledger: g.ledger.assert_called_once()
    else: g.ledger.assert_not_called()
    if completion_checked:
        assert len(g.complete_calls) == 1 and g.outcomes == ["skipped"]
    else:
        assert g.complete_calls == []
    assert not any(kind == "service" for kind, _, _ in g.trace)
    assert g.before_rows == g.after_rows
    plan = g.tail_state.refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    with engine.connect() as connection:
        assert not [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]


@pytest.mark.parametrize("final_day,at_limit,microseconds", [
    (date(2026, 10, 6), False, 0), (date(2026, 10, 31), False, 1),
    (date(2026, 12, 31), True, 0), (date(2026, 10, 6), True, 0),
])
def test_real_final_day_completes_after_last_economy_requests_and_before_commit(tail_owner, final_day, at_limit, microseconds):
    g = tail_owner
    delta = final_day - g.final_day
    g.context.arguments.update(start_date=final_day - timedelta(days=6), end_date=final_day)
    for field in ("start", "end", "limit", "horizon", "requested", "candidate"):
        setattr(g, field, getattr(g, field) + delta)
    g.final_day = final_day
    g.rows[:] = [record(g.context, g.start, 20)]
    g.candidate = g.limit if at_limit else g.candidate + timedelta(microseconds=microseconds)
    g.run()
    assert g.tail_results == ["completed"] and g.outcomes == ["completed"]
    assert len(g.complete_calls) == 1
    assert g.processing_date == g.final_day + timedelta(days=1)
    assert g.tail_state.last_completed_session_economy == g.snapshots[-1]
    assert g.snapshots[-1][1] == g.end < g.candidate <= g.limit < g.horizon
    g.source.assert_called_once_with(g.tail_context, g.tail_state, g.processing_date)
    g.ledger.assert_called_once_with(connection=g.tail_context.connection, user_id=g.context.user_id,
        completion_candidate_at=g.candidate, previous_end=g.end, next_start=g.horizon, plan_sequence=1)
    kinds = [kind for kind, _, _ in g.trace]
    assert kinds == ["request", "flush-Q", "flush-Q", "tail", "service", "completed", "tail-result", "commit"]
    assert len({id(conn) for _, conn, _ in g.trace}) == 1
    statements = [sql for sql, _ in g.sql]
    requested = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO ops.refunds"))
    updated = next(i for i, s in enumerate(statements) if s.startswith("UPDATE ops.refunds"))
    revokes = [i for i, (s, p) in enumerate(g.sql) if s.startswith("INSERT INTO ops.resource_transactions") and p.get("transaction_type") == "refund_revoke"]
    earlier = [i for i, (s, p) in enumerate(g.sql) if s.startswith("INSERT INTO ops.resource_transactions") and p.get("transaction_type") != "refund_revoke"]
    assert revokes and earlier and max(earlier) < requested < updated < min(revokes)
    assert sum(s.startswith("SAVEPOINT ") for s in statements) == 1
    assert sum(s.startswith("RELEASE SAVEPOINT ") for s in statements) == 1
    plan = g.tail_state.refund_plans[0]
    assert plan.completion_attempted and plan.completion_succeeded is True
    with engine.connect() as connection:
        refund = saved_refund(connection, g.context.user_id)
        assert refund["status"] == "completed" and refund["completed_at"] == g.candidate
        assert refund["requested_at"] == g.requested
        revoke, = [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]
        assert revoke["occurred_at"] == g.candidate and revoke["balance_after"] == 0
        assert connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),
                                  dict(uid=g.context.user_id)).scalar_one() == 0
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("case", ["no-candidate", "after-limit"])
def test_absent_and_out_of_period_candidates_are_never_corrected_or_executed(tail_owner, case):
    g = tail_owner
    g.candidate = None if case == "no-candidate" else g.horizon
    g.run()
    assert_request_only(g, "skipped_no_candidate" if case == "no-candidate" else "period_tail_time_window_invalid")


def test_candidate_equal_to_final_session_end_is_blocked_with_valid_earlier_payment(tail_owner):
    g = tail_owner
    g.required_source = "balance_complaint"
    earlier = datetime.combine(g.context.arguments["start_date"], time(18), tzinfo=GAME_TIMEZONE)
    g.rows.insert(0, record(g.context, earlier, 20))
    g.candidate, g.requested = g.end, g.end - timedelta(hours=1)
    g.run()
    assert_request_only(g, "period_tail_time_window_invalid")


def test_actual_special_session_is_finished_and_snapshotted_before_tail_execution(tail_owner, monkeypatch):
    g = tail_owner
    g.rows.clear()
    monkeypatch.setattr(owner, "generate_session_timing", Mock(return_value=(g.start, g.end, 20)))
    build = owner._build_required_refund_session
    planned = []
    def special(c, state):
        assert not g.tail_results and not g.complete_calls
        assert state.last_completed_session_economy is None
        result = build(c, state)
        assert result.session_id is None
        planned.append(result)
        return result
    monkeypatch.setattr(owner, "_build_required_refund_session", special)
    g.run()
    assert g.tail_results == ["completed"] and len(planned) == 1
    session = planned[0]
    assert session.stage_records is None and session.prepared_payments == ()
    assert g.tail_state.last_completed_session_economy == (session.session_id, session.record["ended_at"])
    assert g.tail_state.required_refund_session_id == session.session_id


def test_actual_special_session_with_stale_prior_snapshot_is_rejected(tail_owner, monkeypatch):
    g = tail_owner
    g.required_source = "balance_complaint"
    g.final_day = date(2026, 9, 30)
    g.context.arguments.update(start_date=date(2026, 9, 24), end_date=g.final_day)
    g.start = datetime.combine(g.final_day, time(18), tzinfo=GAME_TIMEZONE)
    g.end = g.start + timedelta(minutes=20)
    g.limit = datetime.combine(g.final_day, time.max, tzinfo=GAME_TIMEZONE)
    g.horizon = g.limit + timedelta(microseconds=1)
    g.requested, g.candidate = g.end + timedelta(minutes=5), g.end + timedelta(hours=1, minutes=5)
    g.rows[:] = [record(g.context, g.start - timedelta(days=6), 20)]
    monkeypatch.setattr(owner, "generate_session_timing", Mock(return_value=(g.start, g.end, 20)))
    def stale(c, state, day):
        assert len(g.snapshots) == 2
        assert state.last_completed_session_economy == g.snapshots[-1]
        snapshot = state.last_completed_session_economy
        state.last_completed_session_economy = g.snapshots[0]
        return lambda: setattr(state, "last_completed_session_economy", snapshot)
    g.before_tail = stale
    g.run()
    assert_request_only(g, "economy_snapshot_mismatch")


@pytest.mark.parametrize("case,reason", [
    ("last-reference", "last_session_unverifiable"),
    ("mission", "unresolved_mission_source"), ("growth", "unresolved_daily_action_source"),
    ("gacha", "unresolved_daily_action_source"), ("plan", "refund_plan_unconfirmed"),
    ("request-id", "refund_request_unconfirmed"), ("fallback", "unresolved_refund_fallback"),
])
def test_unresolved_sources_stop_before_ledger_and_leave_balances_unchanged(tail_owner, caplog, case, reason):
    g = tail_owner
    def unresolved(c, state, day):
        daily, plan = state.event_plans[g.final_day], state.refund_plans[0]
        fields = vars(daily).copy(), vars(plan).copy(), state.required_refund_prepared_payment_sequence
        if case == "last-reference": daily.mission_session = daily.growth_session = daily.gacha_session = None
        elif case == "mission":
            daily.mission_reward_ticket, daily.mission_saved = 1, False
            daily.mission_session = daily.growth_session
            daily.mission_completed_at = g.start + timedelta(seconds=1)
        elif case in ("growth", "gacha"): setattr(daily, case + "_processed", False)
        elif case == "plan": plan.is_required = False
        elif case == "request-id": plan.refund_id = None
        else: state.required_refund_prepared_payment_sequence = None
        def restore():
            for name, value in fields[0].items(): setattr(daily, name, value)
            for name, value in fields[1].items(): setattr(plan, name, value)
            state.required_refund_prepared_payment_sequence = fields[2]
        return restore
    g.before_tail = unresolved
    g.run()
    assert_request_only(g, reason)
    assert reason in caplog.text


def test_existing_required_id_validation_still_precedes_tail_and_rolls_back(tail_owner, monkeypatch):
    g = tail_owner
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    requests = owner._run_due_analysis_refund_requests
    def lose_id(c, state, until):
        result = requests(c, state, until)
        if until == g.limit: state.required_refund_id = None
        return result
    monkeypatch.setattr(owner, "_run_due_analysis_refund_requests", lose_id)
    with pytest.raises(RuntimeError, match="required refund request was not saved"): g.run()
    assert not g.tail_results and not g.complete_calls
    g.source.assert_not_called()
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before


@pytest.mark.parametrize("resource,offset", [("diamond", 0), ("gold", 1), ("growth_material", 1),
                                          ("gacha_ticket", 1), ("stamina", 1)])
def test_actual_equal_or_later_ledger_blocks_without_rewriting_balance_after(tail_owner, resource, offset):
    g = tail_owner
    def future(c, state, day):
        c.connection.execute(text("""INSERT INTO ops.resource_transactions
            (user_id,resource_type,amount_delta,transaction_type,occurred_at)
            VALUES (:uid,:resource,1,'admin_adjustment',:at)"""),
            dict(uid=g.context.user_id, resource=resource, at=g.candidate + timedelta(microseconds=offset)))
    g.before_tail = future
    g.run()
    assert_request_only(g, "request_only_database_frontier", ledger=True)
    with engine.connect() as connection: assert_ledger(connection, g.context.user_id)


def test_insufficient_resources_remain_approved_and_repeated_dispatch_is_sql_free(tail_owner, monkeypatch):
    g = tail_owner
    save = owner._save_analysis_session_events
    def spend(c, state, session, result):
        save(c, state, session, result)
        amount = c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),
                                      dict(uid=g.context.user_id)).scalar_one()
        c.connection.execute(text("""INSERT INTO ops.resource_transactions
            (user_id,resource_type,amount_delta,transaction_type,occurred_at)
            VALUES (:uid,'diamond',:amount,'admin_adjustment',:at)"""),
            dict(uid=g.context.user_id, amount=-amount, at=session.record["ended_at"]))
    monkeypatch.setattr(owner, "_save_analysis_session_events", spend)
    g.repeat = True
    g.run()
    assert g.tail_results == ["insufficient_resources"] and g.outcomes == ["insufficient_resources"]
    assert g.repeated_result == "skipped_already_attempted" and len(g.complete_calls) == 1
    assert g.before_rows == g.after_rows
    assert g.tail_state.refund_plans[0].completion_succeeded is False
    with engine.connect() as connection: assert saved_refund(connection, g.context.user_id)["status"] == "approved"


def test_successful_plan_is_not_updated_or_revoked_twice(tail_owner):
    g = tail_owner
    g.repeat = True
    g.run()
    assert g.tail_results == ["completed"] and g.repeated_result == "skipped_already_attempted"
    assert len(g.complete_calls) == 1
    g.source.assert_called_once()
    g.ledger.assert_called_once()
    with engine.connect() as connection:
        assert len([r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]) == 1


def test_actual_db_unapproved_request_is_skipped_without_consumption(tail_owner, monkeypatch):
    g = tail_owner
    request = owner.save_prepared_refund_request_with_connection
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", lambda **kw:
        request(connection=kw["connection"], prepared_request=replace(kw["prepared_request"], review_status="requested")))
    g.run()
    assert g.outcomes == ["skipped"]
    assert_request_only(g, "request_only_saved_request_not_approved", ledger=True, completion_checked=True)
    with engine.connect() as connection: assert saved_refund(connection, g.context.user_id)["status"] == "requested"


@pytest.mark.parametrize("outside_reconnect", [False, True], ids=["crash-history", "outside-period-reconnect"])
def test_e1_resolved_crash_tail_completes_before_any_outside_reconnection(tail_owner, monkeypatch, outside_reconnect):
    g = tail_owner
    if outside_reconnect:
        crash_start = datetime.combine(g.final_day, time(23, 58, 30), tzinfo=GAME_TIMEZONE)
        g.rows.append(record(g.context, crash_start, 20))
        g.candidate = g.limit
    else:
        crash_start = g.start
        with engine.begin() as connection:
            connection.execute(text("UPDATE ops.users SET current_stage_id=3 WHERE user_id=:uid"), dict(uid=g.context.user_id))
    active = [False]
    prepare = owner.prepare_stage_session_with_connection
    def crash_scope(**kw):
        active[0] = kw["session_started_at"] == crash_start
        try: return prepare(**kw)
        finally: active[0] = False
    monkeypatch.setattr(owner, "prepare_stage_session_with_connection", crash_scope)
    # E1 can keep the final crossing Session incremental. Scope the same Crash
    # draw around its real prepare call too, instead of relying on bulk execution.
    step = owner._prepare_stage_attempt_step
    def incremental_crash_scope(context, cursor):
        active[0] = context.session_started_at == crash_start
        try: return step(context, cursor)
        finally: active[0] = False
    monkeypatch.setattr(owner, "_prepare_stage_attempt_step", incremental_crash_scope)
    monkeypatch.setattr(stage, "should_attempt_new_stage", Mock(return_value=True))
    monkeypatch.setattr(stage, "determine_stage_battle_result", Mock(return_value="win"))
    monkeypatch.setattr(stage, "should_generate_crash", lambda **kw: active[0])
    monkeypatch.setattr(stage, "determine_stage_attempt_duration", Mock(return_value=60))
    timing = stage.generate_stage_attempt_timing
    fixed = SimpleNamespace(randint=lambda lo, hi: lo)
    monkeypatch.setattr(stage, "generate_stage_attempt_timing", lambda **kw: timing(**{**kw, "rng": fixed}))
    monkeypatch.setattr(owner, "select_post_crash_behavior", Mock(return_value=(
        "reconnect_within_10_minutes" if outside_reconnect else "stop_playing_same_day")))
    monkeypatch.setattr(owner, "generate_reconnection_started_at", lambda crashed_at, rng: crashed_at + timedelta(minutes=10))
    monkeypatch.setattr(owner, "determine_session_duration", Mock(return_value=20))
    g.run()
    # The old narrow adapter still refuses Crash history; E1 now proves the
    # resolved EOF and completes before outside economic INSERTs can run.
    assert g.tail_results == ["crash_history_present"]
    assert g.before_rows == g.after_rows
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    assert g.tail_state.period_barrier.phase == "passed"
    assert g.tail_state.pending_crash_effects is None
    assert g.ledger.call_count == 1
    kinds = [kind for kind, _, _ in g.trace]
    assert kinds.index("tail-result") < kinds.index("service") < max(i for i, kind in enumerate(kinds) if kind == "commit")
    with engine.connect() as connection:
        ledger = rows(connection, g.context.user_id)
        revokes = [r for r in ledger if r["transaction_type"] == "refund_revoke"]
        assert revokes and all(r["occurred_at"] == g.candidate for r in revokes)
        assert all(r["occurred_at"] <= g.candidate for r in ledger if r["resource_transaction_id"] < revokes[0]["resource_transaction_id"])
        if outside_reconnect:
            assert g.processing_date == g.final_day + timedelta(days=1)
            assert all(r["occurred_at"] > g.limit for r in ledger if r["resource_transaction_id"] > revokes[-1]["resource_transaction_id"])
            assert any(r["occurred_at"] > g.limit for r in ledger)
            assert not g.tail_state.pending_reconnections
        assert_ledger(connection, g.context.user_id)


def test_error_inside_completion_savepoint_rolls_back_the_entire_owner(tail_owner, monkeypatch):
    g = tail_owner
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    revoke = refund_service.insert_refund_revoke_transactions_with_connection
    def fail(**kw):
        revoke(**kw)
        kw["connection"].execute(text("SELECT 1 / 0"))
    monkeypatch.setattr(refund_service, "insert_refund_revoke_transactions_with_connection", fail)
    with pytest.raises(DBAPIError): g.run()
    assert len(g.complete_calls) == 1 and not g.tail_results
    assert not g.tail_state.refund_plans[0].completion_attempted
    assert g.tail_state.refund_plans[0].completion_succeeded is None
    assert any(sql.startswith("ROLLBACK TO SAVEPOINT ") for sql, _ in g.sql)
    with engine.connect() as connection:
        assert canonical_state(connection, g.context.user_id) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"),
                                  dict(uid=g.context.user_id)).scalar_one() == 0


@pytest.mark.parametrize("ordinary_payment", [False, True])
def test_no_refund_owner_preserves_sql_game_balances_and_rng(tail_owner, monkeypatch, ordinary_payment):
    g = tail_owner
    if ordinary_payment:
        monkeypatch.setattr(owner, "generate_payment_times_for_session", lambda **kw:
            [(kw["session_timing"][0] + timedelta(seconds=1), kw["session_timing"][2])])
    forbidden = Mock(side_effect=AssertionError("no refund plan must not enter tail execution"))
    monkeypatch.setattr(owner, "_run_analysis_period_tail_refund_completion", forbidden)
    outputs = []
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
    assert bool(g.seen.prepared) is ordinary_payment
    forbidden.assert_not_called()
    g.source.assert_not_called()
