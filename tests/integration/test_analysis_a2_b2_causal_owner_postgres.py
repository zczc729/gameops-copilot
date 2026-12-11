"""Approved mission-a2-required-payment-b2-v1, real owner and PostgreSQL effects."""
from dataclasses import replace
from datetime import time, timedelta

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generators import resource_generator, stage_attempt_generator as stage
from src.services import data_generation_service as owner, refund_service
from test_analysis_period_payment_postgres import context, record, assert_ledger, canonical_state
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_mission_crash_economy_postgres import crash_once


@pytest.mark.parametrize("offset", [1, 20, 1200], ids=["before-refund", "after-refund", "cancel-then-replan"])
def test_a2_midnight_mission_is_drawn_from_planned_activity_before_crash_not_its_future_end(inside, monkeypatch, offset):
    g = inside
    g.second = g.start.replace(hour=23, minute=59, second=20)
    midnight = g.second.replace(hour=0, minute=0, second=0)+timedelta(days=1)
    g.candidate = midnight+timedelta(seconds=10)
    g.rows[:] = [record(g.context, g.start, 1), record(g.context, g.second, 30)]
    reward, timer = resource_generator.determine_daily_mission_gacha_ticket_reward, resource_generator.generate_daily_mission_completed_at
    rewards, draws = [], []
    def participate(**kwargs):
        reward(**kwargs)
        rewards.append(kwargs["rng"])
        return int(len(rewards) > 1)
    def complete_at(**kwargs):
        timer(**kwargs)
        ranges = kwargs["session_time_ranges"]
        if not draws:
            assert ranges == [(midnight, g.second+timedelta(minutes=30))]
            assert not g.complete_calls  # The future refund/Crash has not been executed.
            at = midnight+timedelta(seconds=offset)
        else:
            at = ranges[0][0]+timedelta(seconds=1)
            assert at > g.candidate
        assert any(a <= at < b for a, b in ranges)
        draws.append((tuple(ranges), at))
        return at
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", participate)
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", complete_at)
    crash_once(monkeypatch, 1)
    g.run()
    assert owner._ANALYSIS_CAUSAL_POLICY_VERSION == "mission-a2-required-payment-b2-v1"
    assert len(rewards) == 2 and len(draws) == (2 if offset == 1200 else 1)
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1
    plan = g.seen.states[0].event_plans[midnight.date()]
    assert plan.mission_planned_at == midnight and plan.mission_saved
    with engine.connect() as connection:
        mission, = connection.execute(text("SELECT completed_at FROM ops.daily_mission_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalars().all()
        assert mission == draws[-1][1]
        crash_at = connection.execute(text("SELECT occurred_at FROM ops.crash_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one()
        if offset == 1200: assert g.candidate < crash_at < mission
        else: assert mission < crash_at
        entries = rows(connection, g.context.user_id)
        assert len([r for r in entries if r["transaction_type"] == "daily_mission_reward"]) == 1
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("outcome", ["completed", "insufficient_resources", "skipped", "no-candidate", "db-error"])
def test_b2_first_saved_payment_request_and_completion_within_the_same_long_session(gap_owner, monkeypatch, outcome):
    g = gap_owner
    g.rows[:] = [record(g.context, g.start, 90)]
    observed, sql = [], []
    observe = owner._observe_saved_analysis_payment
    def observing(c, state, session, payment, saved):
        assert state.actual_payment_count == 0 and state.required_payment_id is None
        result = observe(c, state, session, payment, saved)
        assert state.required_payment_id == payment.payment_id and result is state.refund_plans[0]
        assert not g.complete_calls
        observed.append((session, payment, result))
        return result
    monkeypatch.setattr(owner, "_observe_saved_analysis_payment", observing)
    if outcome == "no-candidate": g.candidate = None
    if outcome == "skipped":
        save = owner.save_prepared_refund_request_with_connection
        monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", lambda **kw:
            save(connection=kw["connection"], prepared_request=replace(kw["prepared_request"], review_status="requested")))
    if outcome == "insufficient_resources":
        register = owner._plan_required_analysis_refund
        def empty(c, state, payment):
            result = register(c, state, payment)
            amount = c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"), dict(uid=g.context.user_id)).scalar_one()
            c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'diamond',:delta,'admin_adjustment',:at)"""), dict(uid=g.context.user_id, delta=-amount, at=payment.prepared.paid_at))
            return result
        monkeypatch.setattr(owner, "_plan_required_analysis_refund", empty)
    if outcome == "db-error":
        revoke = refund_service.insert_refund_revoke_transactions_with_connection
        def fail(**kwargs):
            revoke(**kwargs)
            kwargs["connection"].execute(text("SELECT 1/0"))
        monkeypatch.setattr(refund_service, "insert_refund_revoke_transactions_with_connection", fail)
    def capture(conn, cursor, statement, params, context, many): sql.append(" ".join(statement.split()))
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        if outcome == "db-error":
            with pytest.raises(DBAPIError): g.run()
            with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before
            return
        g.run()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(observed) == 1 and g.seen.states[0].actual_payment_count == 1
    assert len(g.complete_calls) == int(outcome != "no-candidate")
    assert g.outcomes == ([] if outcome == "no-candidate" else [outcome])
    if outcome == "completed":
        request = next(i for i, q in enumerate(sql) if q.startswith("INSERT INTO ops.refunds"))
        completion = next(i for i, q in enumerate(sql) if q.startswith("UPDATE ops.refunds"))
        payment = next(i for i, q in enumerate(sql) if q.startswith("INSERT INTO ops.payments"))
        assert payment < request < completion
    with engine.connect() as connection:
        saved = saved_refund(connection, g.context.user_id)
        assert saved["status"] == ("completed" if outcome == "completed" else "requested" if outcome == "skipped" else "approved")
        if outcome == "completed": assert g.start < saved["completed_at"] < g.rows[0]["ended_at"]
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
def test_b2_owner_selects_saved_natural_before_future_forced_payment_is_crash_cancelled(gap_owner, monkeypatch, source):
    g = gap_owner
    g.rows[:] = [record(g.context, g.start, 30)]
    monkeypatch.setattr(owner, "generate_payment_times_for_session", lambda **kw:
        [(kw["session_timing"][0], kw["session_timing"][2]),
         (kw["session_timing"][0]+timedelta(minutes=3), kw["session_timing"][2])])
    prepare = owner.prepare_payment_records_with_connection
    def reordered(**kwargs):
        plans = prepare(**kwargs)
        assert len(plans) == 2
        # Exercise B2's general input, retaining real prepared products/IDs and
        # the owner's reserved forced sequence, without changing normal generation.
        forced = replace(plans[0], paid_at=g.start+timedelta(minutes=3))
        natural = replace(plans[0], paid_at=g.start, payment_sequence=plans[1].payment_sequence,
                          provider_reference=plans[1].provider_reference)
        return [natural, forced]
    monkeypatch.setattr(owner, "prepare_payment_records_with_connection", reordered)
    duration = stage.determine_stage_attempt_duration
    def short(**kwargs): duration(**kwargs); return 30
    monkeypatch.setattr(stage, "determine_stage_attempt_duration", short)
    crash_once(monkeypatch, 1, "stop_playing_same_day")
    observe = owner._observe_saved_analysis_payment
    chosen = []
    def observing(c, state, session, payment, saved):
        assert state.required_refund_prepared_payment_sequence != payment.prepared.payment_sequence
        rng = c.rng.getstate()
        plan = observe(c, state, session, payment, saved)
        assert c.rng.getstate() == rng
        chosen.append((payment, plan))
        return plan
    monkeypatch.setattr(owner, "_observe_saved_analysis_payment", observing)
    owner.generate_and_save_user_analysis_period(**g.context.arguments, required_refund_source=source)
    state = g.seen.states[0]
    payment, plan = chosen[0]
    assert len(chosen) == len(state.refund_plans) == 1
    assert payment.prepared.payment_sequence == state.required_refund_prepared_payment_sequence == 2
    assert plan.prepared_request.payment_id == state.required_payment_id == payment.payment_id
    assert plan.prepared_request.requested_at >= payment.prepared.paid_at
    assert state.actual_payment_count == 1 and state.required_refund_id == plan.refund_id
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 1
        assert connection.execute(text("SELECT COUNT(*) FROM ops.refunds WHERE refund_id=:rid"), dict(rid=plan.refund_id)).scalar_one() == 1
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("offset", [1, 20], ids=["before-refund", "after-refund"])
def test_a2_midnight_mission_error_rolls_back_prior_refund_and_all_user_events(inside, monkeypatch, offset):
    from src.services import analysis_session_timeline_service as timeline
    g = inside
    g.second = g.start.replace(hour=23, minute=59, second=20)
    midnight = g.second.replace(hour=0, minute=0, second=0)+timedelta(days=1)
    g.candidate = midnight+timedelta(seconds=10)
    g.rows[:] = [record(g.context, g.start, 1), record(g.context, g.second, 30)]
    reward, timer = resource_generator.determine_daily_mission_gacha_ticket_reward, resource_generator.generate_daily_mission_completed_at
    calls = []
    def participate(**kwargs):
        reward(**kwargs); calls.append(1); return int(len(calls) > 1)
    def complete_at(**kwargs): timer(**kwargs); return midnight+timedelta(seconds=offset)
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", participate)
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", complete_at)
    crash_once(monkeypatch, 1)
    save = timeline.save_completed_daily_mission
    def fail(**kwargs):
        save(**kwargs)
        kwargs["connection"].execute(text("SELECT 1/0"))
    monkeypatch.setattr(timeline, "save_completed_daily_mission", fail)
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    with pytest.raises(DBAPIError): g.run()
    assert g.outcomes == (["completed"] if offset > 10 else [])
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before
