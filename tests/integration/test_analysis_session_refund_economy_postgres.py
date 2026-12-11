"""Real owner: a fixed battle surrounds C; no future economics precede its refund.

Required diamond and pre-registered additional STARTER_PACK requests use unchanged
seed products. The latter exercises real gold/material revocation without changing
product data, extra-refund probabilities, or the owner's registration policy.
"""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generators import stage_attempt_generator as stage, refund_generator
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.repositories.refund_repository import fetch_refund_payment_context
from src.services import data_generation_service as owner, payment_service, stage_attempt_service as service
from test_analysis_period_payment_postgres import context, record, canonical_state, assert_ledger
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund


class FixedDraw:
    def __init__(self, rng, maximum): self.rng, self.maximum = rng, maximum
    def randint(self, minimum, maximum):
        self.rng.randint(minimum, maximum)
        return maximum if self.maximum else minimum


@pytest.fixture(params=["required", "additional"])
def inside(gap_owner, monkeypatch, request):
    g = gap_owner
    g.mode = request.param
    g.second = g.candidate - timedelta(seconds=40)
    g.rows[:] = [record(g.context, g.start, 1), record(g.context, g.second, 20)]
    g.current_payments, g.outcome, g.runtimes, g.steps, g.syncs, g.sql = True, "loss", [], [], [], []
    monkeypatch.setattr(owner, "determine_period_payment_budget", Mock(return_value=3))
    monkeypatch.setattr(stage, "determine_stage_attempt_count", Mock(return_value=4))
    def payment_times(**kwargs):
        began, ended, sid = kwargs["session_timing"]
        if began == g.start:
            return [(began, sid)]
        return [(began + timedelta(seconds=20), sid), (began + timedelta(seconds=60), sid)] if g.current_payments else []
    monkeypatch.setattr(owner, "generate_payment_times_for_session", payment_times)
    original_type = payment_service.select_payment_product_type
    def product_type(**kwargs):
        sampled = original_type(**kwargs)
        if g.mode == "additional" and "starter_pack" in kwargs["available_product_types"]:
            return "starter_pack"
        return "diamond" if "diamond" in kwargs["available_product_types"] else sampled
    monkeypatch.setattr(payment_service, "select_payment_product_type", product_type)
    duration, timing = stage.determine_stage_attempt_duration, stage.generate_stage_attempt_timing
    monkeypatch.setattr(stage, "determine_stage_attempt_duration", lambda **kw:
        duration(**{**kw, "rng": FixedDraw(kw["rng"], True)}))
    monkeypatch.setattr(stage, "generate_stage_attempt_timing", lambda **kw:
        timing(**{**kw, "rng": FixedDraw(kw["rng"], False)}))
    battle, crash, action = stage.determine_stage_battle_result, stage.should_generate_crash, stage.determine_post_loss_action
    def result(**kwargs): battle(**kwargs); return g.outcome
    def no_crash(**kwargs): crash(**kwargs); return False
    def loss_action(action_probabilities, rng):
        action(action_probabilities, rng)
        return next(name for name in ("growth_retry", "immediate_retry", "session_end", "previous_stage_repeat")
                    if action_probabilities[name] > 0)
    monkeypatch.setattr(stage, "determine_stage_battle_result", result)
    monkeypatch.setattr(stage, "should_generate_crash", no_crash)
    monkeypatch.setattr(stage, "determine_post_loss_action", loss_action)
    save = owner._save_analysis_session_events
    def saved(c, state, session, result):
        save(c, state, session, result)
        if session.record["started_at"] != g.start:
            return
        payment = g.seen.results[-1].payments[0]
        if g.mode == "additional":
            actual = fetch_refund_payment_context(c.connection, c.user_profile.user_id, payment.payment_id)
            prepared = refund_generator.prepare_refund_request(context=actual, refund_source="additional",
                request_limit=g.requested, completion_limit=g.requested+timedelta(days=1), rng=random.Random(19))
            prepared = replace(prepared, amount_krw=actual.amount_krw, requested_at=g.requested,
                               review_status="approved", completion_candidate_at=g.candidate)
            state.refund_plans.append(PlannedAnalysisRefund(prepared, state.next_refund_plan_sequence))
            state.next_refund_plan_sequence += 1
        # Fixture funding, after all real first-Session Daily actions. No balance UPDATE.
        for resource, desired in (("diamond", payment.prepared.grant_diamonds),
                                  ("gold", payment.prepared.grant_gold),
                                  ("growth_material", payment.prepared.grant_material),
                                  ("gacha_ticket", payment.prepared.grant_tickets)):
            current = c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type=:r"),
                                           dict(uid=c.user_profile.user_id, r=resource)).scalar_one()
            if current != desired:
                c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                    VALUES (:uid,:r,:delta,'admin_adjustment',:at)"""),
                    dict(uid=c.user_profile.user_id, r=resource, delta=desired-current, at=session.record["ended_at"]))
    monkeypatch.setattr(owner, "_save_analysis_session_events", saved)
    prepare_step = owner._prepare_stage_attempt_step
    def prepared(*args):
        step = prepare_step(*args)
        if step is not None:
            g.steps.append((step, deepcopy(step.attempt_record), dict(step.party_power_snapshot)))
        return step
    monkeypatch.setattr(owner, "_prepare_stage_attempt_step", prepared)
    advance, sync = owner._advance_analysis_economy, owner._sync_incremental_stage_resources
    def advancing(c, state, runtime):
        if runtime.active_session is not None and not any(runtime is r for r in g.runtimes):
            g.runtimes.append(runtime)
        return advance(c, state, runtime)
    monkeypatch.setattr(owner, "_advance_analysis_economy", advancing)
    def synchronized(connection, storage, at):
        before = deepcopy(storage.cursor.result.updated_player_state)
        pending = storage.cursor.pending_attempt
        batch = g.seen.states[0].economic_runtime.same_time_batch
        if batch is not None and batch.occurred_at == at:
            # D2 permits a settled boundary/start only with the sealed group's actual receipts.
            assert connection.execute(text("SELECT COUNT(*) FROM ops.resource_transactions WHERE user_id=:uid AND occurred_at>:at"),
                dict(uid=storage.records.prepared.user_id, at=at)).scalar_one() == 0
            actual = connection.execute(text("SELECT resource_transaction_id FROM ops.resource_transactions WHERE user_id=:uid AND occurred_at=:at ORDER BY resource_transaction_id"),
                dict(uid=storage.records.prepared.user_id, at=at)).scalars().all()
            assert actual == [i for key, ids in batch.receipts for i in ids]
        else:
            assert pending.attempt_record["attempted_at"] < at < pending.attempt_record["ended_at"]
            # Future result metadata already exists, while its reward/growth does not.
            assert connection.execute(text("SELECT COUNT(*) FROM ops.resource_transactions WHERE session_id=:sid AND transaction_type IN ('stage_reward','growth_cost')"),
                                      dict(sid=storage.context.session_id)).scalar_one() == 0
        sync(connection, storage, at)
        after = deepcopy(storage.cursor.result.updated_player_state)
        assert after.cleared_stage_ids == before.cleared_stage_ids
        assert after.attempt_counts_by_stage_id == before.attempt_counts_by_stage_id
        assert after.account_exp_total == before.account_exp_total and after.user_power == before.user_power
        g.syncs.append((before, after, pending))
    monkeypatch.setattr(owner, "_sync_incremental_stage_resources", synchronized)
    fetch = service.fetch_player_simulation_state
    def state_without_future(**kwargs):
        assert not any(r.stage_cursor is not None and r.stage_cursor.phase is stage._StageSessionPhase.STARTED for r in g.runtimes)
        return fetch(**kwargs)
    monkeypatch.setattr(service, "fetch_player_simulation_state", state_without_future)
    def trace(conn, cursor, statement, params, execution_context, many):
        g.sql.append((" ".join(statement.split()), params))
    event.listen(engine, "before_cursor_execute", trace)
    g.run = lambda: owner.generate_and_save_user_analysis_period(**g.context.arguments,
        **({"required_refund_source": "payment_error"} if g.mode == "required" else {}))
    try:
        yield g
    finally:
        event.remove(engine, "before_cursor_execute", trace)


@pytest.mark.parametrize("battle_result", ["loss", "win"])
def test_actual_owner_completes_between_start_and_end_and_uses_revoked_resources(inside, battle_result):
    g = inside
    g.outcome = battle_result
    g.run()
    assert len(g.runtimes) == 1 and len(g.complete_calls) == 1 and g.outcomes == ["completed"]
    assert len(g.syncs) == 1
    before, after, step = g.syncs[0]
    assert step.attempt_record["attempted_at"] == g.second < g.candidate < step.attempt_record["ended_at"]
    assert step.attempt_record["result"] == battle_result
    if g.mode == "additional":
        assert before.current_gold == 100000 and before.current_growth_material == 1200
        assert after.current_gold == after.current_growth_material == 0
    result = g.seen.results[-1].stage_records.prepared.result
    assert result.growth_retry_records == []
    assert all(step.attempt_record == record and step.party_power_snapshot == party for step, record, party in g.steps)
    assert all(actual is saved[0].attempt_record for actual, saved in zip(result.stage_attempt_records, g.steps))
    assert g.seen.states[0].actual_payment_count == 3
    assert g.seen.states[0].refund_plans[0].completion_succeeded is True
    with engine.connect() as connection:
        refund = saved_refund(connection, g.context.user_id)
        assert refund["status"] == "completed" and refund["completed_at"] == g.candidate
        transactions = rows(connection, g.context.user_id)
        revokes = [r for r in transactions if r["transaction_type"] == "refund_revoke"]
        assert revokes and all(r["occurred_at"] == g.candidate for r in revokes)
        first, last = min(r["resource_transaction_id"] for r in revokes), max(r["resource_transaction_id"] for r in revokes)
        assert all(r["occurred_at"] < g.candidate for r in transactions if r["resource_transaction_id"] < first)
        later = [r for r in transactions if r["resource_transaction_id"] > last]
        assert later and all(r["occurred_at"] > g.candidate for r in later)
        ids = g.seen.results[-1].stage_records.stage_attempt_ids
        assert len(ids) == len(set(ids)) == len(result.stage_attempt_records)
        assert connection.execute(text("SELECT COUNT(*) FROM ops.stage_party_members WHERE stage_attempt_id=ANY(:ids)"), dict(ids=ids)).scalar_one() == 3*len(ids)
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 3
        assert_ledger(connection, g.context.user_id)
    statements = [s for s, _ in g.sql]
    request_index = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO ops.refunds"))
    complete_index = next(i for i, s in enumerate(statements) if s.startswith("UPDATE ops.refunds"))
    attempt_index = next(i for i, s in enumerate(statements) if s.startswith("INSERT INTO ops.stage_attempts"))
    assert request_index < attempt_index < complete_index


@pytest.mark.parametrize("case", ["insufficient", "database-unapproved", "no-candidate"])
def test_internal_outcomes_do_not_fabricate_success_retry_or_revocation(inside, monkeypatch, case):
    g = inside
    if case == "no-candidate":
        g.candidate = None
    elif case == "database-unapproved":
        request = owner.save_prepared_refund_request_with_connection
        def save(**kwargs):
            rid = request(**kwargs)
            kwargs["connection"].execute(text("UPDATE ops.refunds SET status='requested' WHERE refund_id=:rid"), dict(rid=rid))
            return rid
        monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", save)
    else:
        g.current_payments = False
        saved = owner._save_analysis_session_events
        def spend(c, state, session, result):
            saved(c, state, session, result)
            if session.record["started_at"] == g.start:
                amount = c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"), dict(uid=c.user_profile.user_id)).scalar_one()
                c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                    VALUES (:uid,'diamond',:delta,'admin_adjustment',:at)"""), dict(uid=c.user_profile.user_id, delta=-amount, at=session.record["ended_at"]))
        monkeypatch.setattr(owner, "_save_analysis_session_events", spend)
    g.run()
    expected = {"insufficient": ["insufficient_resources"], "database-unapproved": ["skipped"], "no-candidate": []}[case]
    assert g.outcomes == expected and len(g.complete_calls) == len(expected) and not g.syncs
    state = g.seen.states[0]
    plan = state.refund_plans[0]
    assert plan.completion_attempted is (case == "insufficient")
    assert plan.completion_succeeded is (False if case == "insufficient" else None)
    if g.mode == "additional":
        assert g.seen.results[-1].stage_records.prepared.result.growth_retry_records  # No revoke => affordable growth survives.
    if case == "database-unapproved":
        assert state.economic_runtime.position.dispatched_completion_sequences == {plan.plan_sequence}
    with engine.connect() as connection:
        assert not [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]
        assert saved_refund(connection, g.context.user_id)["status"] == ("requested" if case == "database-unapproved" else "approved")
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("case,reason", [
    ("payment-tie", "request_only_same_time"), ("battle-end", "request_only_battle_boundary"),
    ("same-ledger", "request_only_database_frontier"), ("future-ledger", "request_only_database_frontier"),
    ("after-battles", "request_only_no_active_battle"),
    ("mission-unplanned", "request_only_unresolved_mission"),
])
def test_unproved_internal_cases_are_explicitly_request_only_without_false_attempts(inside, monkeypatch, caplog, case, reason):
    g = inside
    if case == "payment-tie":
        times = owner.generate_payment_times_for_session
        def payments(**kwargs):
            values = times(**kwargs)
            return [(g.candidate if at == g.second+timedelta(seconds=20) else at, sid) for at, sid in values]
        monkeypatch.setattr(owner, "generate_payment_times_for_session", payments)
    elif case == "battle-end": g.candidate = g.second+timedelta(seconds=90)
    elif case == "after-battles": g.candidate = g.second+timedelta(minutes=15)
    elif case in ("same-ledger", "future-ledger"):
        advance = owner._advance_analysis_economy
        inserted = False
        def advancing(c, state, runtime):
            nonlocal inserted
            tl = runtime.timeline_cursor
            if (not inserted and runtime.active_session is not None and tl is not None
                    and tl.next_event_index < len(tl.plan.events)
                    and tl.plan.events[tl.next_event_index][0] > g.candidate):
                c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                    VALUES (:uid,'diamond',1,'admin_adjustment',:at)"""), dict(uid=c.user_profile.user_id,
                        at=g.candidate+timedelta(microseconds=int(case == "future-ledger"))))
                inserted = True
            return advance(c, state, runtime)
        monkeypatch.setattr(owner, "_advance_analysis_economy", advancing)
    elif case == "crash":
        crash = stage.should_generate_crash
        first = True
        def once(**kwargs):
            nonlocal first
            crash(**kwargs)
            answer, first = first, False
            return answer
        monkeypatch.setattr(stage, "should_generate_crash", once)
    else:
        prepare = owner._prepare_analysis_session_economy
        def mission(c, state, session, queue):
            daily = state.event_plans[session.record["started_at"].date()]
            daily.mission_reward_ticket, daily.mission_session = 1, None
            daily.mission_completed_at = None
            return prepare(c, state, session, queue)
        monkeypatch.setattr(owner, "_prepare_analysis_session_economy", mission)
    if case == "mission-unplanned":
        # E1 cannot seal this deliberately unresolved source. In addition to
        # refusing the refund, the complete owner must roll back at its EOF.
        with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
        with pytest.raises(RuntimeError, match="e1_mission_source_unresolved"): g.run()
        assert reason in caplog.text
        assert not g.complete_calls and not g.outcomes and not g.syncs
        state = g.seen.states[0]
        assert state.period_barrier.phase == "failed"
        assert all(not p.completion_attempted and p.completion_succeeded is None for p in state.refund_plans)
        with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before
        return
    g.run()
    if case in ("payment-tie", "battle-end"):
        expected = "insufficient_resources" if case == "battle-end" and g.mode == "additional" else "completed"
        assert g.outcomes == [expected] and len(g.complete_calls) == 1
        batch = g.seen.states[0].economic_runtime.same_time_batch
        assert batch is not None and batch.finished
        kinds = [key.event_kind for key, ids in batch.receipts]
        assert kinds[-1] == "refund_completion"
        if case == "payment-tie": assert "payment" in kinds
        elif g.mode == "additional": assert "growth" in kinds
        with engine.connect() as connection:
            assert saved_refund(connection, g.context.user_id)["status"] == ("completed" if expected == "completed" else "approved")
            assert_ledger(connection, g.context.user_id)
        return
    assert reason in caplog.text
    assert not g.complete_calls and not g.outcomes and not g.syncs
    plan = g.seen.states[0].refund_plans[0]
    assert not plan.completion_attempted and plan.completion_succeeded is None
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "approved"
        assert not [r for r in rows(connection, g.context.user_id) if r["transaction_type"] == "refund_revoke"]
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("fault", ["completion", "sync"])
def test_actual_internal_database_failure_rolls_back_the_whole_owner_without_retry(inside, monkeypatch, fault):
    g = inside
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    if fault == "completion":
        original = owner.complete_refund_with_connection
        def failing(**kwargs):
            original(**kwargs)  # Real payment/refund/resource locks, revoke and SAVEPOINT.
            kwargs["connection"].execute(text("SELECT 1/0"))
        monkeypatch.setattr(owner, "complete_refund_with_connection", failing)
    else:
        original = owner._sync_incremental_stage_resources
        def failing(connection, storage, at):
            original(connection, storage, at)
            connection.execute(text("SELECT 1/0"))
        monkeypatch.setattr(owner, "_sync_incremental_stage_resources", failing)
    with pytest.raises(DBAPIError): g.run()
    runtime, = g.runtimes
    assert runtime.phase == "failed" and runtime.stage_cursor.phase is stage._StageSessionPhase.FAILED
    assert not runtime.completion_outcomes and not runtime.position.dispatched_completion_sequences
    with engine.connect() as connection:
        assert canonical_state(connection, g.context.user_id) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 0


def test_external_rollback_before_candidate_rejects_old_runtime_before_completion_sql(inside, monkeypatch):
    g = inside
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    advance = owner._advance_analysis_economy
    rolled_back = False
    def advancing(c, state, runtime):
        nonlocal rolled_back
        tl = runtime.timeline_cursor
        if (not rolled_back and runtime.active_session is not None and tl is not None
                and tl.next_event_index < len(tl.plan.events)
                and tl.plan.events[tl.next_event_index][0] > g.candidate):
            c.connection.rollback()
            rolled_back = True
        return advance(c, state, runtime)
    monkeypatch.setattr(owner, "_advance_analysis_economy", advancing)
    with pytest.raises(RuntimeError, match="original active transaction"): g.run()
    assert rolled_back and not g.complete_calls and not g.outcomes
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before
