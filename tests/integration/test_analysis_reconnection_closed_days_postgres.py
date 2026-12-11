"""Real owner queue transitions and cumulative empty-day proofs, no replay or new policy."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.services import data_generation_service as owner, refund_service, stage_attempt_service
from test_analysis_period_payment_postgres import context, record, assert_ledger, canonical_state
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_mission_crash_economy_postgres import crash_once
from test_analysis_no_login_day_refund_completion_postgres import empty_day_owner
from test_analysis_economic_runtime_postgres import TracedRandom, logical_results, logical_rng_arguments


@pytest.fixture
def reconnect_owner(inside, monkeypatch):
    g = inside
    g.candidate += timedelta(minutes=2)
    g.current_payments = False
    crash_once(monkeypatch, 1)
    reconnect = owner.generate_reconnection_started_at
    def delayed(**kwargs):
        reconnect(**kwargs)
        g.reconnect_start = kwargs["crashed_at"]+timedelta(minutes=10)
        return g.reconnect_start
    monkeypatch.setattr(owner, "generate_reconnection_started_at", delayed)
    g.trace, g.stage_balances, g.gap_results = [], [], []
    complete = owner.complete_refund_with_connection
    def completed(**kwargs):
        g.trace.append(("complete", kwargs["completed_at"]))
        return complete(**kwargs)
    monkeypatch.setattr(owner, "complete_refund_with_connection", completed)
    insert = owner.insert_session_records
    def inserted(connection, records):
        g.trace.append(("insert", records[0]["started_at"]))
        return insert(connection, records)
    monkeypatch.setattr(owner, "insert_session_records", inserted)
    recovery = owner.generate_and_save_daily_stamina_recovery_with_connection
    def recovered(**kwargs):
        g.trace.append(("recovery", kwargs["occurred_at"]))
        return recovery(**kwargs)
    monkeypatch.setattr(owner, "generate_and_save_daily_stamina_recovery_with_connection", recovered)
    fetch = stage_attempt_service.fetch_player_simulation_state
    def fetched(**kwargs):
        result = fetch(**kwargs)
        if any(kind == "complete" for kind, _ in g.trace):
            balances = dict(kwargs["connection"].execute(text(
                "SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"),
                dict(uid=g.context.user_id)).all())
            assert (result.current_gold, result.current_growth_material, result.current_stamina) == (
                balances["gold"], balances["growth_material"], balances["stamina"])
            g.stage_balances.append(balances)
        return result
    monkeypatch.setattr(stage_attempt_service, "fetch_player_simulation_state", fetched)
    run = owner._run_analysis_reconnection_refund_completion
    g.before_gap = None
    def gap(c, state, upcoming):
        if g.before_gap is not None: g.before_gap(c, state, upcoming)
        before = c.rng.getstate()
        result = run(c, state, upcoming)
        assert c.rng.getstate() == before
        g.gap_results.append(result)
        return result
    monkeypatch.setattr(owner, "_run_analysis_reconnection_refund_completion", gap)
    return g


def test_resolved_crash_completes_before_reconnect_insert_and_uses_revoked_balance(reconnect_owner):
    g = reconnect_owner
    g.run()
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    assert g.gap_results[0] == "completed"
    assert g.trace.index(("complete", g.candidate)) < g.trace.index(("insert", g.reconnect_start))
    assert g.stage_balances
    if g.mode == "additional":
        assert g.stage_balances[0]["gold"] == g.stage_balances[0]["growth_material"] == 0
    state = g.seen.states[0]
    assert state.pending_crash_effects is None
    assert state.resolved_reconnection.reconnect_crash_event_id is not None
    with engine.connect() as connection:
        refund = saved_refund(connection, g.context.user_id)
        assert refund["completed_at"] == g.candidate and refund["status"] == "completed"
        ledger = rows(connection, g.context.user_id)
        revokes = [r for r in ledger if r["transaction_type"] == "refund_revoke"]
        assert revokes and all(r["occurred_at"] == g.candidate for r in revokes)
        assert all(r["occurred_at"] < g.candidate for r in ledger if r["resource_transaction_id"] < revokes[0]["resource_transaction_id"])
        assert all(r["occurred_at"] > g.candidate for r in ledger if r["resource_transaction_id"] > revokes[-1]["resource_transaction_id"])
        assert_ledger(connection, g.context.user_id)


def test_next_day_pending_reconnection_is_merged_before_refund_then_insert_and_recovery(reconnect_owner):
    g = reconnect_owner
    g.second = g.start.replace(hour=23, minute=58)
    g.candidate = g.start.replace(hour=0)+timedelta(days=1, minutes=2)
    g.rows[:] = [record(g.context, g.start, 1), record(g.context, g.second, 20)]
    g.run()
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    assert g.second.date() < g.reconnect_start.date() == g.candidate.date()
    assert g.trace.index(("complete", g.candidate)) < g.trace.index(("insert", g.reconnect_start)) < g.trace.index(("recovery", g.reconnect_start))
    assert g.stage_balances
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "completed"
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("issue,reason", [
    ("pending", "request_only_crash_followups_unresolved"),
    ("unconfirmed-plan", "request_only_reconnection_source"),
    ("mission", "request_only_unresolved_mission"),
    ("daily", "request_only_unclosed_daily_action"),
    ("fallback", "unresolved_refund_fallback"),
    ("multiple", "refund_plan_unconfirmed"),
    ("equal-ledger", "request_only_database_frontier"),
    ("future-ledger", "request_only_database_frontier"),
])
def test_unresolved_reconnection_sources_do_not_dispatch(reconnect_owner, issue, reason):
    g = reconnect_owner
    def alter(c, state, upcoming):
        if len(g.gap_results): return
        daily = state.event_plans[g.second.date()]
        if issue == "pending": state.pending_crash_effects = (123, state.last_session_ended_at)
        elif issue == "unconfirmed-plan": state.resolved_reconnection = None
        elif issue == "mission":
            daily.mission_reward_ticket, daily.mission_completed_at = 1, g.candidate
            daily.mission_session = upcoming[0]
        elif issue == "daily":
            daily.growth_session, daily.growth_processed = state.last_completed_session, False
        elif issue == "fallback": state.required_refund_prepared_payment_sequence = 0; state.required_payment_id = 0
        elif issue == "multiple": state.refund_plans.append(replace(state.refund_plans[0], plan_sequence=2, payment_sequence=None))
        else:
            c.connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'stamina',1,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id, at=g.candidate+timedelta(microseconds=int(issue == "future-ledger"))))
    g.before_gap = alter
    # Alter only at the gap; keep actual later execution valid so no policy is simulated.
    run = owner._run_analysis_reconnection_refund_completion
    # The wrapper above invokes alter; restore mutated source fields after its decision.
    def once(c, state, upcoming):
        plan_values = list(state.refund_plans)
        fields = {name: getattr(state, name) for name in ("pending_crash_effects", "resolved_reconnection",
                  "required_refund_prepared_payment_sequence", "required_payment_id")}
        daily = state.event_plans[g.second.date()]
        daily_fields = vars(daily).copy()
        try: return run(c, state, upcoming)
        finally:
            for name, value in fields.items(): setattr(state, name, value)
            for name, value in daily_fields.items(): setattr(daily, name, value)
            state.refund_plans[:] = plan_values
    g.before_gap = None
    from unittest.mock import patch
    with patch.object(owner, "_run_analysis_reconnection_refund_completion", once):
        g.before_gap = alter
        g.run()
    assert g.gap_results[0] == reason and not g.complete_calls
    assert not g.seen.states[0].refund_plans[0].completion_attempted


def test_reconnection_internal_fixed_battle_uses_existing_session_coordinator(reconnect_owner):
    g = reconnect_owner
    # Actual first Crash battle is 90 seconds; original delay is 10 minutes.
    g.candidate = g.second+timedelta(seconds=90, minutes=10, microseconds=1)
    g.run()
    assert g.outcomes == ["completed"] and len(g.syncs) == 1
    assert g.reconnect_start < g.candidate < g.reconnect_start+timedelta(seconds=90)
    assert g.runtimes and g.seen.states[0].refund_plans[0].completion_succeeded


@pytest.mark.parametrize("boundary", ["previous-end", "reconnect-start"])
def test_reconnection_gap_equality_does_not_invent_same_time_priority(reconnect_owner, boundary):
    g = reconnect_owner
    g.candidate = g.second+timedelta(seconds=90, minutes=10 if boundary == "reconnect-start" else 0)
    g.run()
    assert g.gap_results[0] == "request_only_gap_time_window"
    assert not g.complete_calls and not g.seen.states[0].refund_plans[0].completion_attempted
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "approved"
        assert not [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]


@pytest.mark.parametrize("result", ["insufficient_resources", "skipped"])
def test_reconnection_outcomes_are_not_automatically_retried(reconnect_owner, monkeypatch, result):
    g = reconnect_owner
    if result == "insufficient_resources":
        def spend(c, state, upcoming):
            if g.gap_results: return
            resource = "gold" if g.mode == "additional" else "diamond"
            amount = c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type=:r"),
                                          dict(uid=g.context.user_id, r=resource)).scalar_one()
            c.connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:r,:delta,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id, r=resource, delta=-amount, at=state.last_session_ended_at))
        g.before_gap = spend
    else:
        save = owner.save_prepared_refund_request_with_connection
        monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", lambda **kw:
            save(connection=kw["connection"], prepared_request=replace(kw["prepared_request"], review_status="requested")))
    g.run()
    assert g.outcomes == [result] and len(g.complete_calls) == 1
    plan = g.seen.states[0].refund_plans[0]
    assert plan.completion_attempted is (result == "insufficient_resources")
    runtime = g.seen.states[0].economic_runtime
    assert runtime.position.dispatched_completion_sequences == {plan.plan_sequence}
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == ("approved" if result == "insufficient_resources" else "requested")
        assert not [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("empty_count", [2, 3, 4])
@pytest.mark.parametrize("month_end", [False, True], ids=["month", "year"])
def test_cumulative_empty_dates_complete_before_next_owner_session(empty_day_owner, monkeypatch, empty_count, month_end):
    g = empty_day_owner
    delta = date(2027, 1, 1)-g.day if month_end else timedelta(0)
    for name in ("start", "end", "midnight", "horizon", "next_start", "requested", "candidate"):
        setattr(g, name, getattr(g, name)+delta)
    g.day += delta
    g.context.arguments.update(start_date=g.day-timedelta(days=1), end_date=g.day+timedelta(days=5))
    g.next_start += timedelta(days=empty_count-1)
    g.candidate += timedelta(days=empty_count-1)
    g.rows[:] = [record(g.context, g.start, 30), record(g.context, g.next_start, 20)]
    fetch = owner.fetch_crash_incident_rule
    monkeypatch.setattr(owner, "fetch_crash_incident_rule", lambda connection, code:
        {**fetch(connection, code), "starts_at": datetime(2099, 1, 1, tzinfo=GAME_TIMEZONE)})
    g.run()
    due = g.day+timedelta(days=empty_count-1)
    assert dict(g.empty_results)[due] == "completed" and g.outcomes == ["completed"]
    assert all(g.initial[g.day+timedelta(days=i)] == () for i in range(empty_count))
    assert g.trace.index(("complete", g.complete_calls[0][0], g.candidate)) < g.trace.index(("insert", g.complete_calls[0][0], g.next_start))
    assert g.after_revoke["diamond"] == g.next_stage_balances["diamond"] == 0
    with engine.connect() as connection:
        revoke, = [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]
        assert revoke["occurred_at"] == g.candidate and revoke["balance_after"] == 0
        assert_ledger(connection, g.context.user_id)


def test_completion_database_error_rolls_back_whole_owner(reconnect_owner, monkeypatch):
    g = reconnect_owner
    before = None
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    revoke = refund_service.insert_refund_revoke_transactions_with_connection
    def failure(**kwargs):
        revoke(**kwargs)
        kwargs["connection"].execute(text("SELECT 1/0"))
    monkeypatch.setattr(refund_service, "insert_refund_revoke_transactions_with_connection", failure)
    with pytest.raises(DBAPIError): g.run()
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before


def test_second_empty_day_service_failure_rolls_back_closed_days_and_payments(empty_day_owner, monkeypatch):
    g = empty_day_owner
    g.candidate += timedelta(days=1)
    g.next_start += timedelta(days=2)
    g.rows[-1] = record(g.context, g.next_start, 20)
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    revoke = refund_service.insert_refund_revoke_transactions_with_connection
    def fail(**kwargs):
        revoke(**kwargs)
        kwargs["connection"].execute(text("SELECT 1/0"))
    monkeypatch.setattr(refund_service, "insert_refund_revoke_transactions_with_connection", fail)
    with pytest.raises(DBAPIError): g.run()
    assert g.seen.states[0].no_login_day_closure.closed_through == g.day
    assert len(g.complete_calls) == 1 and g.outcomes == []
    assert not any(kind == "insert" and at == g.next_start for kind, _, at in g.trace)
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before


@pytest.mark.parametrize("issue", ["mission", "daily", "fallback", "pending"])
def test_second_empty_day_rechecks_current_sources_before_reusing_closure(empty_day_owner, issue):
    g = empty_day_owner
    g.candidate += timedelta(days=1)
    g.next_start += timedelta(days=2)
    g.rows[-1] = record(g.context, g.next_start, 20)
    def invalidate(c, state, day, initial):
        if day != g.day+timedelta(days=1): return
        assert state.no_login_day_closure.closed_through == g.day
        daily = state.event_plans[day]
        if issue == "mission": daily.mission_reward_ticket = 1
        elif issue == "daily": daily.growth_session = state.last_completed_session
        elif issue == "fallback": state.required_payment_id = None
        else: state.pending_reconnections[day] = [state.last_completed_session]
    g.before_empty = invalidate
    # Pending data is a fault injection, not a generated reconnection; stop before
    # the next day's planner can consume that deliberately inconsistent queue.
    generate = owner._generate_daily_analysis_sessions
    from unittest.mock import patch
    def stop(c, state, day, reconnects):
        if day == g.day+timedelta(days=2): raise RuntimeError("stop after blocked day")
        return generate(c, state, day, reconnects)
    with patch.object(owner, "_generate_daily_analysis_sessions", stop):
        with pytest.raises(RuntimeError, match="stop after blocked day"): g.run()
    expected = {"mission": "unresolved_mission_source", "daily": "unresolved_daily_action_source",
                "fallback": "unresolved_refund_fallback", "pending": "reconnection_possible"}[issue]
    assert dict(g.empty_results)[g.day+timedelta(days=1)] == expected
    assert not g.complete_calls and not g.ledger.called


def test_intervening_cross_midnight_activity_cannot_reuse_old_empty_day_proof(empty_day_owner, monkeypatch):
    g = empty_day_owner
    g.candidate += timedelta(days=2)
    middle = g.horizon+timedelta(hours=23, minutes=50)
    g.next_start += timedelta(days=3)
    g.rows[:] = [g.rows[0], record(g.context, middle, 20), record(g.context, g.next_start, 20)]
    daily = owner._run_daily_analysis_sessions
    observed = []
    def runner(c, state, day, queue):
        if day == middle.date(): observed.append(state.no_login_day_closure)
        return daily(c, state, day, queue)
    monkeypatch.setattr(owner, "_run_daily_analysis_sessions", runner)
    g.run()
    assert observed == [None]
    assert dict(g.empty_results)[g.candidate.date()] == "no_login_day_time_window_invalid"
    assert not g.complete_calls


@pytest.mark.parametrize("has_crash", [False, True])
def test_no_refund_reconnect_and_empty_dates_preserve_sql_rng_stage_and_timeline(gap_owner, monkeypatch, has_crash):
    g = gap_owner
    g.rows[:] = [record(g.context, g.start, 20), record(g.context, g.start+timedelta(days=3), 20)]
    rngs, outputs = [], []
    def random(seed):
        value = TracedRandom(seed); rngs.append(value); return value
    monkeypatch.setattr(owner.random, "Random", random)
    @contextmanager
    def rollback():
        with engine.connect() as connection:
            tx, sql = connection.begin(), []
            def capture(conn, cursor, statement, params, context, many): sql.append((" ".join(statement.split()), many))
            event.listen(connection, "before_cursor_execute", capture)
            try:
                yield connection
                event.remove(connection, "before_cursor_execute", capture)
                crashes = dict(connection.execute(text("SELECT crash_event_id,occurred_at FROM ops.crash_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).all())
                def normalize(value):
                    if isinstance(value, dict):
                        return {k: (crashes[v] if k == "reconnect_crash_event_id" and v is not None else normalize(v)) for k, v in value.items()}
                    if isinstance(value, (tuple, list)): return [normalize(v) for v in value]
                    return value
                outputs.append((sql, canonical_state(connection, g.context.user_id), logical_results(g.seen.results),
                                [(r.getstate(), normalize(logical_rng_arguments(r.calls))) for r in rngs]))
            finally:
                if event.contains(connection, "before_cursor_execute", capture): event.remove(connection, "before_cursor_execute", capture)
                tx.rollback()
    monkeypatch.setattr(owner, "engine", SimpleNamespace(begin=rollback))
    activity = owner._check_analysis_no_login_day_activity_sources
    for enabled in (False, True):
        for values in vars(g.seen).values(): values.clear()
        rngs.clear()
        with monkeypatch.context() as patch:
            if has_crash: crash_once(patch, 1)
            patch.setattr(owner, "_check_analysis_no_login_day_activity_sources", activity if enabled else lambda *args: "previous_owner_no_closure")
            owner.generate_and_save_user_analysis_period(**g.context.arguments)
            assert g.seen.states[0].economic_runtime is None
    assert outputs[0] == outputs[1]
