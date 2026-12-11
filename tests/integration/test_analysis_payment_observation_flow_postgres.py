"""Compare immediate observation with the previous Session-end-only selection."""
from dataclasses import asdict, replace
from datetime import date, timedelta
import random
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text

from src.database import engine
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as owner
from test_analysis_session_timeline_postgres import (
    END, START, context, force_battles, mission, payment, prepare, save_records, snapshot,
)
from test_analysis_timeline_resume_postgres import normalized_state_and_result
from test_analysis_period_payment_postgres import (
    context as owner_context, canonical_state, fixed_sessions, force_losses, observe,
    record, set_payer,
)


@pytest.fixture
def observation_context(context):
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO simulation.user_profiles(user_id,player_type,payer_profile,login_probability,
                failure_sensitivity,crash_sensitivity,random_seed)
            VALUES (:uid,'normal','middle',0.8,0.5,0.5,1729)
        """), dict(uid=context.user_id))
    try:
        yield context
    finally:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM simulation.user_profiles WHERE user_id=:uid"), dict(uid=context.user_id))


def session_inputs(context, source, scenario):
    product = 3 if source != "balance_complaint" else 5
    candidate = payment(context, 95, product, 11)
    payments = [candidate]
    if scenario in ("natural-first", "fallback", "same-time"):
        payments = [payment(context, 500 if scenario == "same-time" else 95, product, 10),
                    payment(context, 500, 2 if scenario == "fallback" else product, 11)]
        if scenario == "same-time": payments.reverse()
    elif scenario == "natural-only":
        payments = [payment(context, 95, product, 10)]
    elif scenario == "ineligible":
        payments = [payment(context, 95, 2, 11)]
    elif scenario == "empty":
        payments = []
    elif scenario == "end-payment":
        payments = [payment(context, 1800, product, 11)]
    elif scenario == "after-confirmed":
        payments.append(payment(context, 500, product, 12))
    elif scenario == "crash-cancelled":
        payments = [payment(context, 200, product, 10), payment(context, 252, product, 11)]
    return payments


def run_session(context, monkeypatch, source, scenario, early):
    payments = session_inputs(context, source, scenario)
    crash = scenario == "crash-cancelled"
    with monkeypatch.context() as patch:
        force_battles(patch, results=("loss",) * 4 if crash else ("win", "loss", "loss", "loss"), crash=crash)
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                prepared, stage_rng, incident = prepare(connection, context, payments, crash=crash)
                saved = save_records(connection, context, prepared, incident)
                end = START + timedelta(seconds=252) if crash else END
                session = owner._PlannedAnalysisSession(
                    record=dict(started_at=START, ended_at=end, end_reason="crash" if crash else "logout"),
                    session_id=context.session_id, stage_records=saved, prepared_payments=tuple(payments))
                analysis = owner._AnalysisPeriodContext(
                    connection=connection, user_profile=SessionUserProfile(context.user_id, "ios", "normal", .8, 1729),
                    start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
                    stage_configs_by_id=context.stages, required_exp_by_level=context.levels,
                    characters_by_id=context.characters, game_versions=[], incident_rule=incident or {},
                    behavior_probabilities={}, next_day_login_penalty_pp={}, rng=random.Random(1729),
                    required_refund_source=source)
                state = owner._AnalysisPeriodState(payer_profile="middle", target_payment_count=7,
                    required_refund_prepared_payment_sequence=None if scenario == "natural-only" else 11)
                completion = mission(context, 200 if crash else 500)
                state.event_plans[START.date()] = owner._DailyAnalysisEventPlan(
                    mission_reward_ticket=1, mission_session=session, mission_completed_at=completion.completed_at)
                sql, controls, cursors, observations, draws = [], [], [], [], []
                original_create = owner._create_analysis_timeline_cursor
                original_observe, original_prepare = owner._observe_saved_analysis_payment, owner.prepare_refund_request
                def create(**kwargs):
                    cursor = original_create(**kwargs)
                    cursors.append(cursor)
                    return cursor

                def observer(context, state, session, payment, payments):
                    cursor = cursors[0]
                    assert payment is cursor.payments[-1] and payments is cursor.payments
                    assert cursor.plan.events[cursor.next_event_index - 1][4] is payment.prepared
                    assert state.actual_payment_count == 0 and state.required_refund_id is None
                    assert cursor.finalized_result is None and session.prepared_payments
                    # The real payment Service has finished the entire grant before observation.
                    assert sql[-1].startswith("INSERT INTO ops.resource_transactions ")
                    start = len(sql)
                    planned = original_observe(context, state, session, payment, payments) if early else None
                    assert all(statement.startswith("SELECT ") for statement in sql[start:])
                    observations.append((payment.prepared.payment_sequence, len(payments), len(sql) - start, planned))
                    return planned

                def prepare_refund(**kwargs):
                    request = original_prepare(**kwargs)
                    draws.append(kwargs["rng"].getstate())
                    return request

                def trace(conn, db_cursor, statement, parameters, execution_context, executemany):
                    sql.append(" ".join(statement.split()))

                patch.setattr(owner, "_create_analysis_timeline_cursor", create)
                patch.setattr(owner, "_observe_saved_analysis_payment", observer)
                patch.setattr(owner, "prepare_refund_request", prepare_refund)
                forbidden = Mock(side_effect=AssertionError("refund execution must remain at existing owner checkpoints"))
                for name in ("_run_due_analysis_refund_requests", "_save_analysis_refund_request_if_due",
                             "_complete_analysis_refund_if_due", "complete_refund_with_connection",
                             "save_prepared_refund_request_with_connection"):
                    patch.setattr(owner, name, forbidden)
                stage_before, shared_before, global_before = stage_rng.getstate(), analysis.rng.getstate(), random.getstate()
                event.listen(connection, "before_cursor_execute", trace)
                event.listen(connection, "commit", lambda conn: controls.append("commit"))
                event.listen(connection, "rollback", lambda conn: controls.append("rollback"))
                event.listen(connection, "savepoint", lambda conn, name: controls.append("savepoint"))
                try:
                    owner._save_analysis_session_events(analysis, state, session, prepared.result)
                finally:
                    event.remove(connection, "before_cursor_execute", trace)
                forbidden.assert_not_called()
                assert connection.get_transaction() is transaction and transaction.is_active and controls == []
                assert stage_rng.getstate() == stage_before and analysis.rng.getstate() == shared_before
                assert random.getstate() == global_before
                cursor = cursors[0]
                returned = cursor.finalized_result
                assert cursor.phase is owner._AnalysisTimelinePhase.FINALIZED
                assert state.actual_payment_count == len(returned.payments)
                assert state.event_plans[START.date()].mission_saved
                assert session.stage_records is None and session.prepared_payments == ()
                assert state.required_refund_id is None
                assert connection.execute(text("""SELECT COUNT(*) FROM ops.refunds r
                    JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"""), dict(uid=context.user_id)).scalar_one() == 0
                sequence_by_id = {item.payment_id: item.prepared.payment_sequence for item in returned.payments}
                plans = []
                for plan in state.refund_plans:
                    value = asdict(plan)
                    value["prepared_request"]["payment_id"] = sequence_by_id[plan.prepared_request.payment_id]
                    plans.append(value)
                    assert plan.refund_id is None and not plan.completion_attempted and plan.completion_succeeded is None
                evidence = dict(
                    economy=normalized_state_and_result(connection, context, returned), plans=plans, draws=draws,
                    selected=sequence_by_id.get(state.required_payment_id),
                    pending=state.required_refund_prepared_payment_sequence,
                    next_sequence=state.next_refund_plan_sequence, count=state.actual_payment_count,
                    dml=[statement for statement in sql if statement.startswith(("INSERT ", "UPDATE ", "DELETE "))],
                    stage_rng=stage_rng.getstate(), owner_rng=analysis.rng.getstate(), observations=observations,
                    sql=sql)
            finally:
                transaction.rollback()
            assert controls == ["rollback"]
            del cursor, session, saved, prepared
    return evidence


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
@pytest.mark.parametrize("scenario", ["required", "natural-first", "fallback", "same-time", "natural-only",
                                      "ineligible", "empty", "after-confirmed", "crash-cancelled", "end-payment"])
def test_immediate_observation_matches_session_end_plans_dml_balances_and_rng(observation_context, monkeypatch, source, scenario):
    context = observation_context
    with engine.connect() as connection:
        before = snapshot(connection, context)
    previous = run_session(context, monkeypatch, source, scenario, early=False)
    current = run_session(context, monkeypatch, source, scenario, early=True)
    for field in ("economy", "plans", "draws", "selected", "pending", "next_sequence", "count", "dml", "stage_rng", "owner_rng"):
        assert current[field] == previous[field], field
    expected = None if scenario in ("ineligible", "empty") else 10 if scenario in (
        "natural-first", "same-time", "fallback", "natural-only", "crash-cancelled") else 11
    assert current["selected"] == expected and len(current["plans"]) == int(expected is not None)
    if scenario in ("natural-first", "fallback", "same-time"):
        assert current["observations"][0][2] == 5
        assert current["observations"][1][2:] == (0, None)
    elif scenario in ("required", "natural-only", "after-confirmed", "end-payment"):
        assert current["observations"][0][2] == 5  # Product + actual payment/grant/refund context.
        assert all(item[2] == 0 for item in current["observations"][1:])
    elif scenario == "crash-cancelled":
        assert [item[:3] for item in current["observations"]] == [(10, 1, 5)]
    elif scenario == "ineligible":
        assert current["observations"][0][2:] == (1, None)
        assert len(current["sql"]) == len(previous["sql"]) + 1  # Rechecked at Session completion.
    with engine.connect() as connection:
        assert snapshot(connection, context) == before


def test_user_without_required_refund_keeps_every_sql_and_result_identical(observation_context, monkeypatch):
    context = observation_context
    with engine.connect() as connection:
        before = snapshot(connection, context)
    previous = run_session(context, monkeypatch, None, "after-confirmed", early=False)
    current = run_session(context, monkeypatch, None, "after-confirmed", early=True)
    for field in ("economy", "plans", "draws", "selected", "pending", "next_sequence", "count", "dml", "stage_rng", "owner_rng", "sql"):
        assert current[field] == previous[field], field
    assert current["plans"] == current["draws"] == [] and current["selected"] is None
    assert all(item[2:] == (0, None) for item in current["observations"])
    with engine.connect() as connection:
        assert snapshot(connection, context) == before


@pytest.mark.parametrize("failure", ["before-confirmation", "after-planning", "later-payment"])
def test_observer_failure_rolls_back_entire_real_user_without_counting_or_request_execution(owner_context, monkeypatch, failure):
    monkeypatch.setattr(owner, "should_generate_additional_refund", lambda profile, rng: False)
    context = owner_context
    set_payer(context, "high")
    fixed_sessions(context, monkeypatch, [record(context, START)])
    force_losses(monkeypatch)
    context.arguments["required_refund_source"] = "payment_error"
    monkeypatch.setattr(owner, "generate_payment_times_for_session", lambda **kw: [
        (kw["session_timing"][0], kw["session_timing"][2]),
        (kw["session_timing"][0] + timedelta(seconds=120), kw["session_timing"][2])])
    seen = observe(monkeypatch)
    original = owner._observe_saved_analysis_payment
    marker = RuntimeError("observer failed after a real successful Payment")
    observed = []
    def fail(context, state, session, payment, payments):
        assert payment is payments[-1] and state.actual_payment_count == 0
        observed.append(payment)
        if failure != "before-confirmation": original(context, state, session, payment, payments)
        if failure != "later-payment" or len(observed) == 2: raise marker
    monkeypatch.setattr(owner, "_observe_saved_analysis_payment", fail)
    with engine.connect() as connection:
        before, other = canonical_state(connection, context.user_id), canonical_state(connection, context.other_id)
    with pytest.raises(RuntimeError) as caught:
        owner.generate_and_save_user_analysis_period(**context.arguments)
    assert caught.value is marker and len(observed) == (2 if failure == "later-payment" else 1)
    state = seen.states[0]
    assert state.actual_payment_count == 0 and state.required_refund_id is None and seen.results == []
    assert len(state.refund_plans) == int(failure != "before-confirmation")
    with engine.connect() as connection:
        assert canonical_state(connection, context.user_id) == before
        assert canonical_state(connection, context.other_id) == other
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"),
                                  dict(uid=context.user_id)).scalar_one() == 0
        assert connection.execute(text("""SELECT COUNT(*) FROM ops.refunds r
            JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"""), dict(uid=context.user_id)).scalar_one() == 0
