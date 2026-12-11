"""Actual synthetic owner: C1 multi-request plans use the existing real refund Service."""
from dataclasses import replace
from datetime import datetime, time, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import refund_generator
from src.services import data_generation_service as owner
from test_analysis_refund_gap_completion_postgres import gap_owner, rows
from test_analysis_period_payment_postgres import context, assert_ledger, record


@pytest.fixture
def multi(gap_owner, monkeypatch):
    g=gap_owner
    g.prepared_contexts=[];g.trace=[];g.mode="reverse";g.fail=False;g.shortage=False;g.unapproved=False
    monkeypatch.setattr(owner,"should_generate_additional_refund",Mock(return_value=True))
    def prepare(**kw):
        g.prepared_contexts.append((kw["refund_source"],kw["context"].reserved_refund_amount_krw))
        request=refund_generator.prepare_refund_request(**kw)
        additional=kw["refund_source"]=="additional"
        requested=g.start+timedelta(minutes=2 if additional else 1)
        candidate=g.start+timedelta(hours=2 if additional else 3)
        if g.mode=="interleaved":
            requested=g.start+timedelta(hours=2,minutes=15) if additional else g.start+timedelta(minutes=1)
            candidate=g.start+timedelta(hours=3,minutes=30) if additional else g.candidate
        if g.mode=="same-time": candidate=g.candidate
        if g.mode=="region":
            candidate=g.completion_times[int(additional)]
            requested=candidate-timedelta(hours=1)
        remaining=refund_generator.calculate_remaining_refundable_amount(
            kw["context"].amount_krw,kw["context"].reserved_refund_amount_krw)
        amount=refund_generator.calculate_refund_requested_amount(remaining,25)
        return replace(request,amount_krw=amount,requested_at=requested,review_status="approved",completion_candidate_at=candidate)
    monkeypatch.setattr(owner,"prepare_refund_request",prepare)
    save=owner._save_analysis_session_events
    def fund(c,state,session,result):
        save(c,state,session,result)
        if session.record["started_at"]==g.start:
            payments=g.seen.results[-1].payments
            for resource,desired in [("diamond",sum(p.prepared.grant_diamonds for p in payments)),
                                     ("gacha_ticket",sum(p.prepared.grant_tickets for p in payments))]:
                current=c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type=:r"),dict(uid=g.context.user_id,r=resource)).scalar_one_or_none() or 0
                if g.shortage and resource=="diamond": desired=0
                delta=desired-current
                if delta:
                    c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,
                        transaction_type,occurred_at) VALUES (:uid,:r,:delta,'admin_adjustment',:at)"""),
                        dict(uid=g.context.user_id,r=resource,delta=delta,at=session.record["ended_at"]))
    monkeypatch.setattr(owner,"_save_analysis_session_events",fund)
    request_save=owner.save_prepared_refund_request_with_connection
    def requested(**kw):
        result=request_save(**kw)
        g.trace.append(("request",kw["prepared_request"].requested_at,result))
        if g.unapproved:
            kw["connection"].execute(text("UPDATE ops.refunds SET status='requested' WHERE refund_id=:rid"),dict(rid=result))
        return result
    monkeypatch.setattr(owner,"save_prepared_refund_request_with_connection",requested)
    complete=owner.complete_refund_with_connection
    def completed(**kw):
        if g.fail: kw["connection"].execute(text("SELECT c1_intentional_missing_column"))
        result=complete(**kw)
        g.trace.append(("completion",kw["completed_at"],kw["refund_id"]))
        return result
    monkeypatch.setattr(owner,"complete_refund_with_connection",completed)
    g.run=lambda: owner.generate_and_save_user_analysis_period(**g.context.arguments,required_refund_source="balance_complaint")
    return g


@pytest.mark.parametrize("mode",["reverse","interleaved"])
def test_real_owner_two_partial_refunds_same_payment_are_cumulative_and_time_ordered(multi,mode):
    g=multi;g.mode=mode;g.run()
    state=g.seen.states[0]
    assert len(state.refund_plans)==2 and len({p.prepared_request.payment_id for p in state.refund_plans})==1
    assert [p.is_required for p in state.refund_plans]==[True,False]
    assert [p.payment_sequence for p in state.refund_plans]==[1,1]
    assert g.prepared_contexts == [("balance_complaint",0),("additional",8250)]
    assert all(p.completion_attempted and p.completion_succeeded for p in state.refund_plans)
    assert state.actual_payment_count==1 and not any(state.unsaved_refund_reservations.values())
    assert owner.should_generate_additional_refund.call_count==1
    completed=[t for t in g.trace if t[0]=="completion"]
    assert [t[1] for t in completed] == sorted(t[1] for t in completed)
    assert [t[2] for t in completed] == ([state.refund_plans[1].refund_id,state.refund_plans[0].refund_id] if mode=="reverse" else [p.refund_id for p in state.refund_plans])
    if mode=="interleaved": assert [t[0] for t in g.trace]==["request","completion","request","completion"]
    with engine.connect() as c:
        records=c.execute(text("SELECT r.status,r.amount_krw FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid ORDER BY refund_id"),dict(uid=g.context.user_id)).all()
        assert records==[("completed",8250),("completed",6187)]
        ledger=rows(c,g.context.user_id)
        revokes=[r for r in ledger if r["transaction_type"]=="refund_revoke"]
        assert sum(r["amount_delta"] for r in revokes if r["resource_type"]=="diamond")==-218
        assert sum(r["amount_delta"] for r in revokes if r["resource_type"]=="gacha_ticket")==-13
        first_revoke=min(r["resource_transaction_id"] for r in revokes)
        last_revoke=max(r["resource_transaction_id"] for r in revokes)
        assert all(r["occurred_at"] < min(t[1] for t in completed) for r in ledger if r["resource_transaction_id"]<first_revoke)
        assert all(r["occurred_at"] > max(t[1] for t in completed) for r in ledger if r["resource_transaction_id"]>last_revoke)
        assert_ledger(c,g.context.user_id)


def test_equal_completion_candidates_use_d2_sequence_with_original_c1_reservations(multi):
    g=multi;g.mode="same-time";g.run()
    state=g.seen.states[0]
    assert all(p.completion_attempted and p.completion_succeeded for p in state.refund_plans)
    assert [item[2] for item in g.trace if item[0]=="completion"] == [p.refund_id for p in state.refund_plans]
    batch=state.economic_runtime.same_time_batch
    assert batch.finished and [key.source_order for key,ids in batch.receipts]==[1,2]
    assert not state.economic_runtime.blocked_completion_sequences
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid AND r.status='completed'"),dict(uid=g.context.user_id)).scalar_one()==2
        revokes=[r for r in rows(c,g.context.user_id) if r["transaction_type"]=="refund_revoke"]
        assert sum(r["amount_delta"] for r in revokes if r["resource_type"]=="diamond")==-218
        assert sum(r["amount_delta"] for r in revokes if r["resource_type"]=="gacha_ticket")==-13
        assert_ledger(c,g.context.user_id)


def test_real_owner_completion_database_error_rolls_back_payments_requests_and_ledger(multi):
    g=multi;g.fail=True
    with engine.connect() as c:
        original={table:c.execute(text(f"SELECT count(*) FROM ops.{table} WHERE user_id=:uid"),dict(uid=g.context.user_id)).scalar_one() for table in ("payments","sessions","resource_transactions")}
    with pytest.raises(DBAPIError):g.run()
    with engine.connect() as c:
        for table,count in original.items():
            assert c.execute(text(f"SELECT count(*) FROM ops.{table} WHERE user_id=:uid"),dict(uid=g.context.user_id)).scalar_one()==count
        assert c.execute(text("SELECT count(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"),dict(uid=g.context.user_id)).scalar_one()==0


@pytest.mark.parametrize("region",["cross-day","second-third-empty","tail","internal"])
def test_real_owner_multi_candidates_use_existing_regional_source_proofs(multi,region):
    g=multi;g.mode="region"
    if region=="cross-day":
        g.start=g.start.replace(hour=22)
        g.completion_times=(g.start+timedelta(hours=3,minutes=30),g.start+timedelta(hours=2,minutes=30))
        g.rows[:]=[record(g.context,g.start,20),record(g.context,g.start+timedelta(hours=10),20)]
    elif region=="second-third-empty":
        g.context.arguments["start_date"]=g.start.date()
        g.context.arguments["end_date"]=(g.start+timedelta(days=6)).date()
        g.completion_times=(g.start+timedelta(days=3,hours=2),g.start+timedelta(days=2,hours=2))
        g.rows[:]=[record(g.context,g.start,20),record(g.context,g.start+timedelta(days=4),20)]
    elif region=="tail":
        g.start=datetime.combine(g.context.arguments["end_date"],time(18),tzinfo=GAME_TIMEZONE)
        g.completion_times=(g.start+timedelta(hours=3),g.start+timedelta(hours=2))
        g.rows[:]=[record(g.context,g.start,20)]
    else:
        g.completion_times=(g.start+timedelta(hours=3),g.start+timedelta(hours=2))
        g.rows[:]=[record(g.context,g.start,210)]
    g.run()
    state=g.seen.states[0]
    assert len(state.refund_plans)==2
    assert all(p.completion_attempted and p.completion_succeeded for p in state.refund_plans)
    assert [t[1] for t in g.trace if t[0]=="completion"]==sorted(g.completion_times)
    assert len(state.economic_runtime.position.dispatched_completion_sequences)==2
    with engine.connect() as c:
        assert_ledger(c,g.context.user_id)
        assert c.execute(text("SELECT count(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid AND r.status='completed'"),dict(uid=g.context.user_id)).scalar_one()==2


@pytest.mark.parametrize("outcome",["insufficient_resources","skipped"])
def test_actual_multi_owner_shortage_and_unapproved_are_not_retried(multi,outcome):
    g=multi;g.shortage=outcome=="insufficient_resources";g.unapproved=outcome=="skipped"
    g.run()
    state=g.seen.states[0]
    assert g.outcomes==[outcome,outcome] and len(g.complete_calls)==2
    assert not [t for t in g.trace if t[0]=="completion"]
    assert len(state.economic_runtime.position.dispatched_completion_sequences)==2
    for p in state.refund_plans:
        assert p.completion_attempted is (outcome=="insufficient_resources")
        assert p.completion_succeeded is (False if outcome=="insufficient_resources" else None)
    with engine.connect() as c:
        assert not [r for r in rows(c,g.context.user_id) if r["transaction_type"]=="refund_revoke"]
        statuses=c.execute(text("SELECT r.status FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"),dict(uid=g.context.user_id)).scalars().all()
        assert statuses==["approved" if outcome=="insufficient_resources" else "requested"]*2
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize("internal",[False,True])
def test_first_natural_additional_payment_works_without_required_owner(multi,monkeypatch,internal):
    g=multi
    if internal:g.rows[:]=[record(g.context,g.start,210)]
    monkeypatch.setattr(owner,"generate_payment_times_for_session",lambda **kw:
        [(kw["session_timing"][0],kw["session_timing"][2])] if kw["session_timing"][0]==g.start else [])
    owner.generate_and_save_user_analysis_period(**g.context.arguments)
    state=g.seen.states[0]
    assert len(state.refund_plans)==1 and not state.refund_plans[0].is_required
    assert state.refund_plans[0].completion_succeeded is True
    assert state.required_payment_id is None and state.required_refund_id is None
    assert state.actual_payment_count==1
    with engine.connect() as c:assert_ledger(c,g.context.user_id)


def test_multiple_completions_after_resolved_crash_precede_actual_reconnection(multi,monkeypatch):
    from test_analysis_mission_crash_economy_postgres import crash_once
    g=multi;g.mode="region"
    second=g.start+timedelta(hours=1,minutes=10)
    g.completion_times=(second+timedelta(minutes=5),second+timedelta(minutes=3))
    g.rows[:]=[record(g.context,g.start,20),record(g.context,second,20)]
    # One battle before the second Session; only the second actual battle is interrupted.
    monkeypatch.setattr(owner,"determine_period_payment_budget",Mock(return_value=1))
    from src.generators import stage_attempt_generator as stage
    monkeypatch.setattr(stage,"determine_stage_attempt_count",Mock(return_value=1))
    from test_analysis_session_refund_economy_postgres import FixedDraw
    duration,timing=stage.determine_stage_attempt_duration,stage.generate_stage_attempt_timing
    monkeypatch.setattr(stage,"determine_stage_attempt_duration",lambda **kw: duration(**{**kw,"rng":FixedDraw(kw["rng"],True)}))
    monkeypatch.setattr(stage,"generate_stage_attempt_timing",lambda **kw: timing(**{**kw,"rng":FixedDraw(kw["rng"],False)}))
    crash_once(monkeypatch,2)
    draw=owner.generate_reconnection_started_at
    def reconnect(**kw):
        draw(**kw)
        return kw["crashed_at"]+timedelta(minutes=10)
    monkeypatch.setattr(owner,"generate_reconnection_started_at",reconnect)
    g.run()
    state=g.seen.states[0]
    assert state.last_resolved_crash_at is not None
    assert all(p.completion_succeeded for p in state.refund_plans)
    with engine.connect() as c:
        crash_at,reconnected=c.execute(text("SELECT occurred_at,reconnected_at FROM ops.crash_events WHERE user_id=:uid"),dict(uid=g.context.user_id)).one()
        assert crash_at < min(g.completion_times) < max(g.completion_times) < reconnected
        assert_ledger(c,g.context.user_id)


def test_multiple_natural_payments_keep_separate_origins_ids_and_completion_order(multi,monkeypatch):
    g=multi
    monkeypatch.setattr(owner,"determine_period_payment_budget",Mock(return_value=2))
    monkeypatch.setattr(owner,"generate_payment_times_for_session",lambda **kw:
        [(g.start,kw["session_timing"][2]),(g.start+timedelta(seconds=30),kw["session_timing"][2])]
        if kw["session_timing"][0]==g.start else [])
    generated=[]
    def prepare(**kw):
        request=refund_generator.prepare_refund_request(**kw)
        i=len(generated);generated.append(request)
        return replace(request,amount_krw=max(1,kw["context"].amount_krw//4),review_status="approved",
            requested_at=g.start+timedelta(minutes=i+1),completion_candidate_at=g.start+timedelta(hours=3-i))
    monkeypatch.setattr(owner,"prepare_refund_request",prepare)
    owner.generate_and_save_user_analysis_period(**g.context.arguments)
    state=g.seen.states[0]
    assert state.actual_payment_count==2
    assert [p.payment_sequence for p in state.refund_plans]==[1,2]
    assert len({p.prepared_request.payment_id for p in state.refund_plans})==2
    assert set(state.additional_refund_decisions)=={1,2}
    assert owner.should_generate_additional_refund.call_count==2
    assert all(p.completion_succeeded for p in state.refund_plans)
    with engine.connect() as c:
        actual=dict(c.execute(text("SELECT r.refund_id,r.payment_id FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid"),dict(uid=g.context.user_id)).all())
        assert actual=={p.refund_id:p.prepared_request.payment_id for p in state.refund_plans}
        assert_ledger(c,g.context.user_id)


def test_negative_additional_trials_add_no_sql_or_user_rng_and_keep_game_results(multi,monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from test_analysis_period_payment_postgres import canonical_state
    from test_analysis_economic_runtime_postgres import TracedRandom, logical_results, logical_rng_arguments
    g=multi;g.rows[:]=[record(g.context,g.start,210)]
    monkeypatch.setattr(owner,"generate_payment_times_for_session",lambda **kw:
        [(g.start,kw["session_timing"][2])] if kw["session_timing"][0]==g.start else [])
    monkeypatch.setattr(owner,"should_generate_additional_refund",Mock(return_value=False))
    rngs=[]
    def random(seed):
        rng=TracedRandom(seed);rngs.append(rng);return rng
    monkeypatch.setattr(owner.random,"Random",random)
    sql=[];observations=[]
    @contextmanager
    def rollback():
        with engine.connect() as c:
            tx=c.begin()
            def trace(conn,cursor,statement,params,context,many):sql.append(" ".join(statement.split()))
            event.listen(c,"before_cursor_execute",trace)
            try:
                yield c
                event.remove(c,"before_cursor_execute",trace)
                observations.append((list(sql),canonical_state(c,g.context.user_id),logical_results(g.seen.results),
                    logical_rng_arguments(rngs[-1].calls),rngs[-1].getstate()))
                assert_ledger(c,g.context.user_id)
            finally:
                if event.contains(c,"before_cursor_execute",trace):event.remove(c,"before_cursor_execute",trace)
                tx.rollback()
    monkeypatch.setattr(owner,"engine",SimpleNamespace(begin=rollback))
    observer=owner._observe_saved_analysis_payment
    def without_additional(c,state,session,payment,payments):
        selected=owner._confirm_required_refund_payment(c,state,session,payments,session_complete=False)
        return None if selected is None else owner._plan_required_analysis_refund(c,state,selected)
    for implementation in (without_additional,observer):
        sql.clear();rngs.clear()
        for value in vars(g.seen).values():value.clear()
        monkeypatch.setattr(owner,"_observe_saved_analysis_payment",implementation)
        owner.generate_and_save_user_analysis_period(**g.context.arguments)
        assert not g.seen.states[-1].refund_plans
    assert owner.should_generate_additional_refund.call_count==1
    assert observations[0]==observations[1]
