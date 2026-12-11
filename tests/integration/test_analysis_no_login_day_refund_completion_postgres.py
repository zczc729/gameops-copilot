"""Real owner: complete only on the first proved empty day, before future economics."""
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
from src.services import data_generation_service as owner, refund_service, stage_attempt_service
from test_analysis_period_payment_postgres import context, canonical_state, record, assert_ledger
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund


def balances(connection, uid):
    return dict(connection.execute(text(
        "SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"
    ), dict(uid=uid)).all())


@pytest.fixture
def empty_day_owner(gap_owner, monkeypatch):
    g = gap_owner
    g.day = date(2026, 10, 1)
    g.midnight = datetime.combine(g.day, time.min, tzinfo=GAME_TIMEZONE)
    g.horizon = g.midnight + timedelta(days=1)
    g.start, g.end = g.midnight - timedelta(minutes=90), g.midnight - timedelta(hours=1)
    g.next_start = g.horizon + timedelta(hours=10)
    g.context.arguments.update(start_date=g.day - timedelta(days=1), end_date=g.day + timedelta(days=5))
    g.rows[:] = [record(g.context, g.start, 30), record(g.context, g.next_start, 20)]
    g.requested, g.candidate = g.midnight + timedelta(minutes=15), g.midnight + timedelta(minutes=75)
    g.trace, g.sql, g.empty_results, g.initial = [], [], [], {}
    g.before_empty, g.repeat, g.probing = None, False, False
    g.before_rows, g.after_rows = {}, {}

    def inspect(fn, *args):
        g.probing = True
        try: return fn(*args)
        finally: g.probing = False

    prepare = owner.prepare_refund_request
    monkeypatch.setattr(owner, "prepare_refund_request", lambda **kw:
        replace(prepare(**kw), amount_krw=kw["context"].amount_krw))
    generate = owner._generate_daily_analysis_sessions
    def generated(c, state, day, reconnects):
        g.trace.append(("generate", c.connection, day))
        return generate(c, state, day, reconnects)
    monkeypatch.setattr(owner, "_generate_daily_analysis_sessions", generated)
    daily = owner._run_daily_analysis_sessions
    def run_daily(c, state, day, queue):
        g.initial[day] = tuple(queue)
        g.trace.append(("daily-start", c.connection, day))
        result = daily(c, state, day, queue)
        g.trace.append(("daily-end", c.connection, day))
        return result
    monkeypatch.setattr(owner, "_run_daily_analysis_sessions", run_daily)
    requests = owner._run_due_analysis_refund_requests
    def flush(c, state, until):
        result = requests(c, state, until)
        if until.time() == time.max:
            g.trace.append(("day-request-flush", c.connection, until.date()))
        return result
    monkeypatch.setattr(owner, "_run_due_analysis_refund_requests", flush)
    request = owner.save_prepared_refund_request_with_connection
    def request_saved(**kw):
        result = request(**kw)
        g.trace.append(("request", kw["connection"], kw["prepared_request"].requested_at))
        return result
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", request_saved)
    complete = owner.complete_refund_with_connection
    def service(**kw):
        result = complete(**kw)
        g.after_revoke = inspect(balances, kw["connection"], g.context.user_id)
        g.trace.append(("complete", kw["connection"], kw["completed_at"]))
        return result
    monkeypatch.setattr(owner, "complete_refund_with_connection", service)
    insert = owner.insert_session_records
    def inserting(connection, records):
        g.trace.append(("insert", connection, records[0]["started_at"]))
        return insert(connection, records)
    monkeypatch.setattr(owner, "insert_session_records", inserting)
    recovery = owner.generate_and_save_daily_stamina_recovery_with_connection
    def recover(**kw):
        g.trace.append(("recovery", kw["connection"], kw["occurred_at"]))
        return recovery(**kw)
    monkeypatch.setattr(owner, "generate_and_save_daily_stamina_recovery_with_connection", recover)
    fetch_state = stage_attempt_service.fetch_player_simulation_state
    def player_state(**kw):
        state = fetch_state(**kw)
        if g.trace[-1][0] in ("insert", "recovery") and g.trace[-1][2] == g.next_start:
            stored = inspect(balances, kw["connection"], g.context.user_id)
            g.next_stage_balances = stored
            assert (state.current_gold, state.current_growth_material, state.current_stamina) == (
                stored["gold"], stored["growth_material"], stored["stamina"])
            g.trace.append(("stage-state", kw["connection"], g.next_start))
        return state
    monkeypatch.setattr(stage_attempt_service, "fetch_player_simulation_state", player_state)
    g.source = Mock(wraps=owner._check_analysis_no_login_day_refund_sources)
    g.ledger = Mock(wraps=owner._check_analysis_refund_gap_ledger_safety)
    monkeypatch.setattr(owner, "_check_analysis_no_login_day_refund_sources", g.source)
    monkeypatch.setattr(owner, "_check_analysis_refund_gap_ledger_safety", g.ledger)
    dispatch = owner._run_analysis_no_login_day_refund_completion
    def run_empty(c, state, day, initial_queue):
        assert isinstance(initial_queue, tuple) and initial_queue == g.initial[day] == ()
        assert g.trace[-1] == ("day-request-flush", c.connection, day)
        g.trace.append(("empty-dispatch", c.connection, day))
        before_rng = c.rng.getstate()
        cleanup = g.before_empty(c, state, day, initial_queue) if g.before_empty is not None else None
        g.before_rows[day] = inspect(rows, c.connection, g.context.user_id)
        try:
            result = dispatch(c, state, day, initial_queue)
            g.empty_results.append((day, result))
            g.after_rows[day] = inspect(rows, c.connection, g.context.user_id)
            if day == g.day and g.repeat:
                count = len(g.sql)
                g.repeated_result = dispatch(c, state, day, initial_queue)
                assert len(g.sql) == count
            assert c.rng.getstate() == before_rng
            return result
        finally:
            if cleanup is not None: cleanup()
    monkeypatch.setattr(owner, "_run_analysis_no_login_day_refund_completion", run_empty)
    def capture(conn, cursor, statement, params, execution_context, many):
        if not g.probing: g.sql.append((" ".join(statement.split()), params))
    event.listen(engine, "before_cursor_execute", capture)
    yield g
    event.remove(engine, "before_cursor_execute", capture)


def assert_not_attempted(g, reason, *, ledger=False, completion_checked=False):
    assert dict(g.empty_results)[g.day] == reason
    if ledger: g.ledger.assert_called_once()
    else: g.ledger.assert_not_called()
    assert g.outcomes == (["skipped"] if completion_checked else [])
    assert len(g.complete_calls) == int(completion_checked)
    assert not any(kind == "complete" for kind, _, _ in g.trace)
    assert g.before_rows[g.day] == g.after_rows[g.day]
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    with engine.connect() as connection:
        assert not [row for row in rows(connection, g.context.user_id) if row["transaction_type"] == "refund_revoke"]
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("day,at_last_microsecond", [
    (date(2026, 10, 1), False), (date(2027, 1, 1), False), (date(2026, 10, 1), True),
])
def test_real_owner_empty_day_completes_before_future_generation_and_session_economics(empty_day_owner, monkeypatch, day, at_last_microsecond):
    g = empty_day_owner
    delta = day - g.day
    g.context.arguments.update(start_date=day - timedelta(days=1), end_date=day + timedelta(days=5))
    for field in ("start", "end", "midnight", "horizon", "next_start", "requested", "candidate"):
        setattr(g, field, getattr(g, field) + delta)
    g.day = day
    g.rows[:] = [record(g.context, g.start, 30), record(g.context, g.next_start, 20)]
    if at_last_microsecond: g.candidate = g.horizon - timedelta(microseconds=1)
    # Keep the existing incident disabled for calendar-boundary variants as well.
    fetch_rule = owner.fetch_crash_incident_rule
    monkeypatch.setattr(owner, "fetch_crash_incident_rule", lambda connection, code:
        {**fetch_rule(connection, code), "starts_at": datetime(2099, 1, 1, tzinfo=GAME_TIMEZONE)})
    g.repeat = True
    g.run()
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    assert dict(g.empty_results)[day] == "completed" and g.repeated_result == "skipped_already_attempted"
    assert all(result == "skipped_already_attempted" for d, result in g.empty_results if d != day)
    assert g.initial[day] == () and g.initial[day - timedelta(days=1)] and g.initial[day + timedelta(days=1)]
    g.source.assert_called_once()
    g.ledger.assert_called_once_with(connection=g.complete_calls[0][0], user_id=g.context.user_id,
        completion_candidate_at=g.candidate, previous_end=g.end, next_start=g.horizon, plan_sequence=1)
    points = [(kind, at) for kind, _, at in g.trace]
    assert points.index(("daily-end", day)) < points.index(("request", g.requested))
    assert points.index(("request", g.requested)) < points.index(("day-request-flush", day))
    assert points.index(("day-request-flush", day)) < points.index(("empty-dispatch", day))
    assert points.index(("empty-dispatch", day)) < points.index(("complete", g.candidate))
    assert points.index(("complete", g.candidate)) < points.index(("generate", day + timedelta(days=1)))
    assert points.index(("generate", day + timedelta(days=1))) < points.index(("insert", g.next_start))
    assert points.index(("insert", g.next_start)) < points.index(("recovery", g.next_start)) < points.index(("stage-state", g.next_start))
    assert len({id(conn) for _, conn, _ in g.trace}) == 1
    assert g.after_revoke["diamond"] == g.next_stage_balances["diamond"] == 0
    assert g.after_revoke["gold"] == g.next_stage_balances["gold"]
    assert g.after_revoke["growth_material"] == g.next_stage_balances["growth_material"]
    sql = [statement for statement, _ in g.sql]
    requested = next(i for i, s in enumerate(sql) if s.startswith("INSERT INTO ops.refunds"))
    completed = next(i for i, s in enumerate(sql) if s.startswith("UPDATE ops.refunds"))
    session_inserts = [i for i, s in enumerate(sql) if s.startswith("INSERT INTO ops.sessions")]
    assert session_inserts[0] < requested < completed < session_inserts[1]
    assert sum(s.startswith("SAVEPOINT ") for s in sql) == sum(s.startswith("RELEASE SAVEPOINT ") for s in sql) == 1
    plan = g.seen.states[0].refund_plans[0]
    assert plan.completion_attempted and plan.completion_succeeded is True
    with engine.connect() as connection:
        refund = saved_refund(connection, g.context.user_id)
        assert refund["status"] == "completed" and refund["completed_at"] == g.candidate
        assert refund["requested_at"] == g.requested
        transactions = rows(connection, g.context.user_id)
        revoke, = [row for row in transactions if row["transaction_type"] == "refund_revoke"]
        assert revoke["occurred_at"] == g.candidate and revoke["balance_after"] == 0
        assert all(row["occurred_at"] < g.candidate for row in transactions if row["resource_transaction_id"] < revoke["resource_transaction_id"])
        assert all(row["occurred_at"] > g.candidate for row in transactions if row["resource_transaction_id"] > revoke["resource_transaction_id"])
        assert balances(connection, g.context.user_id)["diamond"] == 0
        assert_ledger(connection, g.context.user_id)


def test_insufficient_resources_is_not_retried_on_future_dates(empty_day_owner, monkeypatch):
    g = empty_day_owner
    save = owner._save_analysis_session_events
    def spend(c, state, session, result):
        save(c, state, session, result)
        if session.record["started_at"] == g.start:
            c.connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'diamond',:amount,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id, amount=-balances(c.connection, g.context.user_id)["diamond"], at=g.end))
    monkeypatch.setattr(owner, "_save_analysis_session_events", spend)
    g.repeat = True
    g.run()
    assert g.outcomes == ["insufficient_resources"] and len(g.complete_calls) == 1
    assert dict(g.empty_results)[g.day] == "insufficient_resources"
    assert g.repeated_result == "skipped_already_attempted"
    assert g.before_rows[g.day] == g.after_rows[g.day]
    assert not any(kind == "complete" for kind, _, _ in g.trace)
    plan = g.seen.states[0].refund_plans[0]
    assert plan.completion_attempted and plan.completion_succeeded is False
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "approved"
        assert not [row for row in rows(connection, g.context.user_id) if row["transaction_type"] == "refund_revoke"]
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("case", ["no-candidate", "database-unapproved"])
def test_absent_candidate_or_unapproved_database_request_is_not_consumed(empty_day_owner, monkeypatch, case):
    g = empty_day_owner
    if case == "no-candidate": g.candidate = None
    else:
        request = owner.save_prepared_refund_request_with_connection
        monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", lambda **kw:
            request(connection=kw["connection"], prepared_request=replace(kw["prepared_request"], review_status="requested")))
    g.run()
    assert_not_attempted(g, "skipped_no_candidate" if case == "no-candidate" else "request_only_saved_request_not_approved",
                         ledger=case != "no-candidate", completion_checked=case != "no-candidate")
    assert len([day for day, _ in g.empty_results if day == g.day]) == 1
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == ("approved" if case == "no-candidate" else "requested")


@pytest.mark.parametrize("case,reason", [
    ("mission", "unresolved_mission_source"), ("cancelled-mission", "unresolved_mission_source"),
    ("daily", "unresolved_daily_action_source"), ("snapshot", "missing_economy_snapshot"),
    ("reference", "previous_session_unverifiable"), ("payment", "unresolved_refund_fallback"),
    ("fallback", "unresolved_refund_fallback"), ("request", "refund_request_unconfirmed"),
    ("multiple", "refund_plan_unconfirmed"), ("pending", "reconnection_possible"),
])
def test_unresolved_sources_stop_before_ledger_or_completion(empty_day_owner, caplog, case, reason):
    g = empty_day_owner
    def unresolved(c, state, day, queue):
        if day != g.day: return None
        daily = state.event_plans[day]
        before_daily = vars(daily).copy()
        before = {name: getattr(state, name) for name in (
            "last_completed_session_economy", "required_payment_id", "required_refund_prepared_payment_sequence",
            "required_refund_id", "pending_reconnections")}
        plan = state.refund_plans[0]
        if case in ("mission", "cancelled-mission"):
            daily.mission_reward_ticket = 1
            if case == "mission":
                daily.mission_session = state.event_plans[day - timedelta(days=1)].growth_session
                daily.mission_completed_at = g.candidate
        elif case == "daily": daily.growth_session = state.event_plans[day - timedelta(days=1)].growth_session
        elif case == "snapshot": state.last_completed_session_economy = None
        elif case == "reference":
            past = state.event_plans[day - timedelta(days=1)]
            old_refs = past.growth_session, past.gacha_session
            past.growth_session = past.gacha_session = None
        elif case == "payment": state.required_payment_id = None
        elif case == "fallback": state.required_refund_prepared_payment_sequence = None
        elif case == "request": state.required_refund_id = None
        elif case == "multiple": state.refund_plans.append(replace(plan, plan_sequence=2, refund_id=None, is_required=False, payment_sequence=None))
        else: state.pending_reconnections = {day + timedelta(days=1): [state.event_plans[day - timedelta(days=1)].growth_session]}
        def restore():
            for name, value in before_daily.items(): setattr(daily, name, value)
            for name, value in before.items(): setattr(state, name, value)
            if case == "reference": past.growth_session, past.gacha_session = old_refs
            if case == "multiple": state.refund_plans.pop()
        return restore
    g.before_empty = unresolved
    g.run()
    assert_not_attempted(g, reason)
    assert reason in caplog.text


@pytest.mark.parametrize("boundary", ["midnight", "next-midnight"])
def test_midnight_equality_remains_unsupported(empty_day_owner, boundary):
    g = empty_day_owner
    g.candidate = g.midnight if boundary == "midnight" else g.horizon
    g.requested = min(g.requested, g.candidate - timedelta(hours=1))
    g.run()
    assert_not_attempted(g, "no_login_day_time_window_invalid")


@pytest.mark.parametrize("resource,offset", [
    ("diamond", 0), ("gold", 1), ("growth_material", 1), ("gacha_ticket", 1), ("stamina", 1),
])
def test_equal_or_future_ledger_for_each_resource_blocks_completion(empty_day_owner, resource, offset):
    g = empty_day_owner
    def future(c, state, day, queue):
        if day == g.day:
            c.connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:resource,1,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id, resource=resource, at=g.candidate + timedelta(microseconds=offset)))
    g.before_empty = future
    g.run()
    assert_not_attempted(g, "request_only_database_frontier", ledger=True)


def test_second_consecutive_empty_day_executes_after_both_dates_are_closed(empty_day_owner):
    g = empty_day_owner
    g.next_start += timedelta(days=1)
    g.rows[-1] = record(g.context, g.next_start, 20)
    g.candidate += timedelta(days=1)
    g.run()
    assert dict(g.empty_results)[g.day] == "no_login_day_time_window_invalid"
    assert g.before_rows[g.day] == g.after_rows[g.day]
    assert dict(g.empty_results)[g.day + timedelta(days=1)] == "completed"
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["completed_at"] == g.candidate
        assert_ledger(connection, g.context.user_id)
    assert g.initial[g.day] == g.initial[g.day + timedelta(days=1)] == ()


def test_actual_session_crossing_into_empty_day_is_out_of_scope(empty_day_owner):
    g = empty_day_owner
    g.rows[0] = record(g.context, g.start, 120)
    g.run()
    assert_not_attempted(g, "no_login_day_time_window_invalid")
    assert g.seen.states[0].actual_session_timings[0][1].date() == g.day


@pytest.mark.parametrize("reconnect", [False, True])
def test_crash_blocks_empty_day_but_resolved_reconnection_allows_later_gap(empty_day_owner, monkeypatch, reconnect):
    g = empty_day_owner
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
    g.run()
    if reconnect:
        assert g.day not in dict(g.empty_results)  # The initial full queue actually contains a reconnect.
        assert g.initial[g.day][0].reconnect_crash_event_id is not None
    else:
        assert dict(g.empty_results)[g.day] == "crash_history_present"
    if reconnect:
        assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
        g.ledger.assert_called_once()
    else:
        g.ledger.assert_not_called()
        assert not g.complete_calls
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM ops.crash_events WHERE user_id=:uid"),
                                  dict(uid=g.context.user_id)).scalar_one() == 1


def test_error_inside_service_savepoint_rolls_back_user_and_stops_before_next_day_generation(empty_day_owner, monkeypatch):
    g = empty_day_owner
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    revoke = refund_service.insert_refund_revoke_transactions_with_connection
    def fail(**kw):
        revoke(**kw)
        kw["connection"].execute(text("SELECT 1 / 0"))
    monkeypatch.setattr(refund_service, "insert_refund_revoke_transactions_with_connection", fail)
    with pytest.raises(DBAPIError): g.run()
    assert len(g.complete_calls) == 1 and g.outcomes == []
    assert not any(kind == "generate" and at == g.day + timedelta(days=1) for kind, _, at in g.trace)
    assert not any(kind == "insert" and at == g.next_start for kind, _, at in g.trace)
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    assert any(sql.startswith("ROLLBACK TO SAVEPOINT ") for sql, _ in g.sql)
    with engine.connect() as connection:
        assert canonical_state(connection, g.context.user_id) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 0
        assert connection.execute(text("SELECT COUNT(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 0


@pytest.mark.parametrize("ordinary_payment", [False, True])
def test_no_refund_three_day_owner_preserves_sql_stage_timeline_and_rng(empty_day_owner, monkeypatch, ordinary_payment):
    g = empty_day_owner
    if ordinary_payment:
        monkeypatch.setattr(owner, "generate_payment_times_for_session", lambda **kw:
            [(kw["session_timing"][0] + timedelta(seconds=1), kw["session_timing"][2])])
    forbidden = Mock(side_effect=AssertionError("no refund must not enter empty-day completion"))
    monkeypatch.setattr(owner, "_run_analysis_no_login_day_refund_completion", forbidden)
    outputs = []
    @contextmanager
    def rollback_owner():
        with engine.connect() as connection:
            transaction = connection.begin()
            sql = []
            def capture(conn, cursor, statement, params, execution_context, many):
                sql.append(" ".join(statement.split()))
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
    g.ledger.assert_not_called()
