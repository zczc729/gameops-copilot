"""Actual owner routes compared with their former ledger-guard/service composition.

The reference substitutes only the old shared dispatch tail. Each real source adapter,
request scheduler, Session runner, Repository, SAVEPOINT and trigger still executes.
Generated IDs are checked against real references, then normalized for comparison.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import fields, is_dataclass
from datetime import timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.models.analysis_refund_models import AnalysisRefundCompletionOutcome as Outcome
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context, canonical_state, assert_ledger
from test_analysis_refund_gap_completion_postgres import gap_owner
from test_analysis_cross_day_refund_completion_postgres import overnight
from test_analysis_period_tail_refund_completion_postgres import tail_owner
from test_analysis_no_login_day_refund_completion_postgres import empty_day_owner

RANDOM = random.Random
ROUTES = {"gap_owner": "same_day_sessions", "overnight": "cross_day_sessions",
          "tail_owner": "period_tail", "empty_day_owner": "no_login_day"}


class TracedRandom:
    def __init__(self, seed):
        self.inner, self.calls = RANDOM(seed), []

    def getstate(self):
        return self.inner.getstate()

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, deepcopy(args), deepcopy(kwargs)))
            return getattr(self.inner, name)(*args, **kwargs)
        return call


@pytest.fixture(params=list(ROUTES), ids=list(ROUTES.values()))
def route(request):
    return request.getfixturevalue(request.param), ROUTES[request.param]


def legacy_dispatch(context, state, plan, previous_end, known_before, source):
    """Former tail, composed from the same unchanged safety and completion functions."""
    at = plan.prepared_request.completion_candidate_at
    reason = owner._check_analysis_refund_gap_ledger_safety(
        connection=context.connection, user_id=plan.prepared_request.user_id,
        completion_candidate_at=at, previous_end=previous_end, next_start=known_before,
        plan_sequence=plan.plan_sequence)
    if reason is not None:
        return reason
    result = owner._complete_analysis_refund_if_due(context, state, plan, at)
    return "request_only_saved_request_not_approved" if result is Outcome.SKIPPED else result.value


def logical_results(results):
    output = []
    for timeline in results:
        result = deepcopy(timeline.stage_records.prepared.result)
        for record in result.stage_attempt_records:
            record["session_id"] = "session"
        payments = [(p.prepared.payment_sequence, p.prepared.product_id, p.prepared.paid_at,
                     p.prepared.amount_krw, p.prepared.grant_diamonds, p.prepared.grant_gold,
                     p.prepared.grant_material, p.prepared.grant_tickets) for p in timeline.payments]
        missions = [m.planned for m in timeline.missions]
        cancelled = [p.payment_sequence for p in timeline.cancelled_payments]
        output.append((result, payments, missions, cancelled))
    return output


def logical_rng_arguments(value):
    # Session 후보는 eq=False이다. 다른 owner 실행의 객체 identity는 비교하지
    # 않되, 추첨 당시 record/순서/가중치/시각/나머지 필드는 전부 비교한다.
    if is_dataclass(value):
        return (type(value).__name__, {
            item.name: ("session" if item.name == "session_id" and getattr(value, item.name) is not None
                        else logical_rng_arguments(getattr(value, item.name)))
            for item in fields(value)})
    if isinstance(value, dict):
        return {key: ("session" if key == "session_id" and item is not None else logical_rng_arguments(item))
                for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [logical_rng_arguments(item) for item in value]
    return value


def refund_evidence(connection, g, state):
    saved = connection.execute(text("""SELECT r.refund_id,r.payment_id,r.status,r.reason,r.amount_krw,
        r.requested_at,r.completed_at,p.paid_at,p.product_id FROM ops.refunds r
        JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid ORDER BY r.requested_at,r.refund_id"""),
        dict(uid=g.context.user_id)).mappings().all()
    assert len(saved) == len([p for p in state.refund_plans if p.refund_id is not None])
    for plan in state.refund_plans:
        row, = [row for row in saved if row["refund_id"] == plan.refund_id]
        assert row["payment_id"] == plan.prepared_request.payment_id == state.required_payment_id
        assert row["refund_id"] == state.required_refund_id
        revokes = connection.execute(text("""SELECT reference_id FROM ops.resource_transactions
            WHERE user_id=:uid AND transaction_type='refund_revoke'"""), dict(uid=g.context.user_id)).scalars().all()
        assert all(rid == row["refund_id"] for rid in revokes)
    return [tuple(row[key] for key in ("status", "reason", "amount_krw", "requested_at", "completed_at", "paid_at", "product_id"))
            for row in saved]


@pytest.mark.parametrize("scenario", ["completed", "insufficient", "unapproved", "same-time-ledger", "future-ledger"])
def test_four_actual_owner_paths_match_previous_sql_rows_balances_results_and_rng(route, monkeypatch, scenario):
    g, source = route
    original_dispatch = owner._run_analysis_refund_gap_economy
    advance = owner._advance_analysis_economy
    deliveries, rngs, evidence, sql_capture = [], [], [], []
    def advancing(context, state, runtime):
        deliveries.append((context, state, runtime, tuple(runtime.source_boundaries)))
        return advance(context, state, runtime)
    monkeypatch.setattr(owner, "_advance_analysis_economy", advancing)
    def random_factory(seed):
        value = TracedRandom(seed)
        rngs.append(value)
        return value
    monkeypatch.setattr(owner.random, "Random", random_factory)

    if scenario == "unapproved":
        save_request = owner.save_prepared_refund_request_with_connection
        def unapproved(**kwargs):
            rid = save_request(**kwargs)
            kwargs["connection"].execute(text("UPDATE ops.refunds SET status='requested' WHERE refund_id=:rid"), dict(rid=rid))
            return rid
        monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", unapproved)

    @contextmanager
    def rollback_owner():
        with engine.connect() as connection:
            transaction = connection.begin()
            statements = []
            sql_capture[:] = [statements]
            def trace(conn, cursor, statement, params, execution_context, many):
                statements.append((" ".join(statement.split()), many))
            event.listen(connection, "before_cursor_execute", trace)
            try:
                yield connection
                event.remove(connection, "before_cursor_execute", trace)
                connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
                state = g.seen.states[0]
                assert_ledger(connection, g.context.user_id)
                evidence.append((statements, canonical_state(connection, g.context.user_id),
                    refund_evidence(connection, g, state), logical_results(g.seen.results),
                    [(r.getstate(), logical_rng_arguments(r.calls)) for r in rngs],
                    [(p.plan_sequence, p.prepared_request.requested_at, p.prepared_request.completion_candidate_at,
                      p.prepared_request.amount_krw, p.completion_attempted, p.completion_succeeded)
                     for p in state.refund_plans], tuple(g.outcomes)))
            finally:
                if event.contains(connection, "before_cursor_execute", trace):
                    event.remove(connection, "before_cursor_execute", trace)
                transaction.rollback()
    monkeypatch.setattr(owner, "engine", SimpleNamespace(begin=rollback_owner))
    for implementation in (legacy_dispatch, original_dispatch):
        rngs.clear()
        deliveries.clear()
        for value in vars(g.seen).values(): value.clear()
        g.complete_calls.clear(); g.outcomes.clear()
        injected = False
        def dispatch(context, state, plan, previous_end, known_before, actual_source):
            nonlocal injected
            assert actual_source == source
            if not injected and scenario == "insufficient":
                amount = context.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"), dict(uid=g.context.user_id)).scalar_one()
                context.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                    VALUES (:uid,'diamond',:delta,'admin_adjustment',:at)"""), dict(uid=g.context.user_id, delta=-amount, at=previous_end))
                injected = True
            elif not injected and scenario in ("same-time-ledger", "future-ledger"):
                at = plan.prepared_request.completion_candidate_at + timedelta(microseconds=int(scenario == "future-ledger"))
                context.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                    VALUES (:uid,'diamond',1,'admin_adjustment',:at)"""), dict(uid=g.context.user_id, at=at))
                injected = True
            result = implementation(context, state, plan, previous_end, known_before, actual_source)
            if implementation is original_dispatch and scenario == "unapproved":
                count, attempts = len(sql_capture[0]), len(g.complete_calls)
                assert implementation(context, state, plan, previous_end, known_before, actual_source) == result
                assert len(sql_capture[0]) == count and len(g.complete_calls) == attempts
                assert not plan.completion_attempted and plan.completion_succeeded is None
            return result
        monkeypatch.setattr(owner, "_run_analysis_refund_gap_economy", dispatch)
        g.run()
        if implementation is original_dispatch:
            assert len(deliveries) == 1
            context, state, runtime, sources = deliveries[0]
            assert sources == (source,) and runtime is state.economic_runtime
            assert runtime.connection is context.connection and runtime.phase == "ready"
            assert runtime.stage_cursor is runtime.timeline_cursor is None
            if scenario.endswith("ledger"):
                assert runtime.wait_reason == "request_only_database_frontier"
                assert not runtime.position.dispatched_completion_sequences and not g.complete_calls
            else:
                expected = {"completed": Outcome.COMPLETED, "insufficient": Outcome.INSUFFICIENT_RESOURCES,
                            "unapproved": Outcome.SKIPPED}[scenario]
                assert tuple(runtime.completion_outcomes.values()) == (expected,)
                assert runtime.position.dispatched_completion_sequences == {1}
                assert len(g.complete_calls) == 1
    assert evidence[0] == evidence[1]


def test_no_refund_owner_never_allocates_runtime_or_changes_sql_rng_stage_or_timeline(route, monkeypatch):
    # Original dispatch comparison: avoid a new free acquisition introducing
    # generated character IDs into its legacy raw RNG-argument trace.
    from src.services import free_gacha_service
    monkeypatch.setattr(free_gacha_service, 'should_use_free_gacha', lambda *args: False)
    g, source = route
    statements, observations, rngs = [], [], []
    def random_factory(seed):
        value = TracedRandom(seed); rngs.append(value); return value
    monkeypatch.setattr(owner.random, "Random", random_factory)
    advance = Mock(side_effect=AssertionError("no refund must not dispatch"))
    monkeypatch.setattr(owner, "_advance_analysis_economy", advance)
    @contextmanager
    def rollback_owner():
        with engine.connect() as connection:
            transaction = connection.begin()
            def trace(conn, cursor, statement, params, execution_context, many):
                statements.append((" ".join(statement.split()), many))
            event.listen(connection, "before_cursor_execute", trace)
            try:
                yield connection
                event.remove(connection, "before_cursor_execute", trace)
                assert g.seen.states[0].economic_runtime is None
                observations.append((list(statements), canonical_state(connection, g.context.user_id),
                    logical_results(g.seen.results), [(r.getstate(), logical_rng_arguments(r.calls)) for r in rngs]))
            finally:
                if event.contains(connection, "before_cursor_execute", trace): event.remove(connection, "before_cursor_execute", trace)
                transaction.rollback()
    monkeypatch.setattr(owner, "engine", SimpleNamespace(begin=rollback_owner))
    original = owner._run_analysis_refund_gap_economy
    for implementation in (legacy_dispatch, original):
        statements.clear(); rngs.clear()
        for value in vars(g.seen).values(): value.clear()
        monkeypatch.setattr(owner, "_run_analysis_refund_gap_economy", implementation)
        owner.generate_and_save_user_analysis_period(**g.context.arguments)
    assert observations[0] == observations[1]
    advance.assert_not_called()


def test_error_after_real_completion_savepoint_rolls_back_whole_owner_and_poisoned_runtime_cannot_retry(route, monkeypatch):
    g, source = route
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    complete, advance = owner.complete_refund_with_connection, owner._advance_analysis_economy
    seen = []
    def failure(**kwargs):
        complete(**kwargs)  # Real locks, refund UPDATE, revoke trigger and SAVEPOINT first.
        kwargs["connection"].execute(text("SELECT 1 / 0"))
    def advancing(context, state, runtime):
        seen.append((context, state, runtime))
        return advance(context, state, runtime)
    monkeypatch.setattr(owner, "complete_refund_with_connection", failure)
    monkeypatch.setattr(owner, "_advance_analysis_economy", advancing)
    with pytest.raises(DBAPIError): g.run()
    context, state, runtime = seen[-1]
    assert tuple(runtime.source_boundaries) == (source,) and runtime.phase == "failed"
    assert not runtime.completion_outcomes and not runtime.position.dispatched_completion_sequences
    assert not state.refund_plans[0].completion_attempted
    with pytest.raises(RuntimeError, match="cannot resume"): advance(context, state, runtime)
    with engine.connect() as connection:
        assert canonical_state(connection, g.context.user_id) == before
        for table in ("payments", "refunds"):
            query = ("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid" if table == "payments" else
                     "SELECT COUNT(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid")
            assert connection.execute(text(query), dict(uid=g.context.user_id)).scalar_one() == 0
