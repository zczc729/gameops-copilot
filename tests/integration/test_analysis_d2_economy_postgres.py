"""D2 uses real owner queues, incremental Stage and real Refund Service/trigger."""
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generators import stage_attempt_generator as stage
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context, assert_ledger
from test_analysis_refund_gap_completion_postgres import gap_owner, rows
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_mission_crash_economy_postgres import positive_mission
from test_analysis_c1_refunds_postgres import multi


def assert_owned_ids(state,connection,uid,at):
    batch=state.economic_runtime.same_time_batch
    assert batch is not None and batch.finished and batch.occurred_at==at
    actual=[r["resource_transaction_id"] for r in rows(connection,uid) if r["occurred_at"]==at]
    recorded=[i for key,ids in batch.receipts for i in ids]
    assert actual==recorded and len(recorded)==len(set(recorded))
    return batch


def test_payment_at_completion_time_is_paid_before_revocation_and_mission(inside,monkeypatch):
    g=inside
    def times(**kw):
        began,ended,sid=kw["session_timing"]
        return [(began,sid)] if began==g.start else [(g.candidate,sid),(g.candidate+timedelta(seconds=20),sid)]
    monkeypatch.setattr(owner,"generate_payment_times_for_session",times)
    positive_mission(g,monkeypatch,40)
    g.run()
    assert g.outcomes==["completed"] and g.proofs[0][0] is True
    with engine.connect() as c:
        batch=assert_owned_ids(g.seen.states[0],c,g.context.user_id,g.candidate)
        assert [key.event_kind for key,ids in batch.receipts]==["payment","mission","refund_completion"]
        assert_ledger(c,g.context.user_id)


def test_final_growth_cost_is_stored_before_equal_time_refund_shortage(inside,monkeypatch):
    g=inside;g.current_payments=False
    g.candidate=g.second+timedelta(seconds=90)
    if g.mode == "required":
        saved=owner._save_analysis_session_events
        def funded(c,state,session,result):
            saved(c,state,session,result)
            if session.record["started_at"]==g.start:
                for resource,amount in (("gold",100000),("growth_material",1200)):
                    c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                        VALUES (:uid,:r,:amount,'admin_adjustment',:at)"""),dict(uid=g.context.user_id,r=resource,amount=amount,at=session.record["ended_at"]))
        monkeypatch.setattr(owner,"_save_analysis_session_events",funded)
    monkeypatch.setattr(stage,"determine_stage_attempt_count",Mock(return_value=1))
    g.run()
    expected="completed" if g.mode=="required" else "insufficient_resources"
    assert g.outcomes==[expected]
    with engine.connect() as c:
        batch=assert_owned_ids(g.seen.states[0],c,g.context.user_id,g.candidate)
        assert [key.event_kind for key,ids in batch.receipts]==["growth","refund_completion"]
        costs=[r for r in rows(c,g.context.user_id) if r["occurred_at"]==g.candidate and r["transaction_type"]=="growth_cost"]
        assert costs
        assert_ledger(c,g.context.user_id)


def test_reward_and_repeat_stamina_precede_equal_time_refund(inside,monkeypatch):
    g=inside;g.current_payments=False;g.outcome="win"
    g.candidate=g.second+timedelta(seconds=90)
    original=stage.should_attempt_new_stage
    def repeat(**kw):original(**kw);return False
    monkeypatch.setattr(stage,"should_attempt_new_stage",repeat)
    g.run()
    assert g.outcomes==["completed"]
    with engine.connect() as c:
        batch=assert_owned_ids(g.seen.states[0],c,g.context.user_id,g.candidate)
        assert [key.event_kind for key,ids in batch.receipts]==["reward","stamina","refund_completion"]
        assert any(r["transaction_type"]=="stage_cost" and r["amount_delta"]<0 for r in rows(c,g.context.user_id) if r["occurred_at"]==g.candidate)
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize("reverse",[False,True])
def test_equal_time_partial_refunds_follow_plan_sequence_even_if_input_is_permuted(multi,monkeypatch,reverse):
    g=multi;g.mode="same-time"
    if reverse:
        execute=owner._advance_analysis_economy
        def permuted(c,state,runtime):
            runtime.pending_completions=tuple(reversed(runtime.pending_completions))
            return execute(c,state,runtime)
        monkeypatch.setattr(owner,"_advance_analysis_economy",permuted)
    g.run()
    state=g.seen.states[0]
    assert [call[1].plan_sequence for call in g.complete_calls]==[1,2]
    assert all(p.completion_succeeded for p in state.refund_plans)
    with engine.connect() as c:
        batch=assert_owned_ids(state,c,g.context.user_id,g.candidate)
        assert [key.source_order for key,ids in batch.receipts]==[1,2]
        revoke=[r for r in rows(c,g.context.user_id) if r["transaction_type"]=="refund_revoke"]
        assert sum(r["amount_delta"] for r in revoke if r["resource_type"]=="diamond")==-218
        assert sum(r["amount_delta"] for r in revoke if r["resource_type"]=="gacha_ticket")==-13
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize("future",[False,True])
def test_existing_unowned_equal_or_future_row_blocks_batch_before_any_refund(multi,monkeypatch,future):
    g=multi;g.mode="same-time"
    opened=owner._open_analysis_economic_batch
    injected=False
    def preexisting(c,runtime,*args):
        nonlocal injected
        if not injected:
            c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'stamina',1,'admin_adjustment',:at)"""),dict(uid=g.context.user_id,at=g.candidate+timedelta(microseconds=future)))
            injected=True
        return opened(c,runtime,*args)
    monkeypatch.setattr(owner,"_open_analysis_economic_batch",preexisting)
    g.run()
    assert not g.complete_calls and not any(p.completion_attempted for p in g.seen.states[0].refund_plans)
    assert g.seen.states[0].economic_runtime.same_time_batch is None


def test_unreceipted_write_during_same_time_batch_aborts_entire_owner(multi,monkeypatch):
    g=multi;g.mode="same-time"
    original=owner._record_analysis_economic_batch_receipt
    def corrupt(c,runtime,key,ids):
        c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
            VALUES (:uid,'stamina',1,'admin_adjustment',:at)"""),dict(uid=g.context.user_id,at=g.candidate))
        original(c,runtime,key,ids)
    monkeypatch.setattr(owner,"_record_analysis_economic_batch_receipt",corrupt)
    with engine.connect() as c:before=len(rows(c,g.context.user_id))
    with pytest.raises(RuntimeError,match="unowned"):g.run()
    with engine.connect() as c:
        assert len(rows(c,g.context.user_id))==before
        assert c.execute(text("SELECT count(*) FROM ops.payments WHERE user_id=:uid"),dict(uid=g.context.user_id)).scalar_one()==0
    assert g.seen.states[0].economic_runtime.phase=="failed"


def test_second_equal_time_completion_db_error_rolls_back_first_completion_and_savepoint(multi,monkeypatch):
    g=multi;g.mode="same-time"
    complete=owner.complete_refund_with_connection;calls=[]
    def fail(**kw):
        calls.append(kw["refund_id"])
        if len(calls)==2:kw["connection"].execute(text("SELECT d2_intentional_unknown_column"))
        return complete(**kw)
    monkeypatch.setattr(owner,"complete_refund_with_connection",fail)
    with pytest.raises(DBAPIError):g.run()
    assert len(calls)==2
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM ops.payments WHERE user_id=:uid"),dict(uid=g.context.user_id)).scalar_one()==0
        assert not [r for r in rows(c,g.context.user_id) if r["transaction_type"]=="refund_revoke"]


@pytest.mark.parametrize("outcome",["insufficient_resources","skipped"])
def test_equal_time_shortage_and_actual_unapproved_delivery_are_not_retried(multi,outcome):
    g=multi;g.mode="same-time";g.shortage=outcome=="insufficient_resources";g.unapproved=outcome=="skipped"
    g.run()
    state=g.seen.states[0]
    assert g.outcomes==[outcome,outcome]
    assert len(g.complete_calls)==2 and len(state.economic_runtime.position.dispatched_completion_sequences)==2
    assert all(p.completion_attempted is (outcome=="insufficient_resources") for p in state.refund_plans)
    with engine.connect() as c:
        batch=assert_owned_ids(state,c,g.context.user_id,g.candidate)
        assert batch.receipts and all(not ids for key,ids in batch.receipts)
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize("reverse",[False,True])
def test_same_time_payment_source_order_is_preserved_under_original_input_permutations(inside,monkeypatch,reverse):
    g=inside
    def times(**kw):
        began,ended,sid=kw["session_timing"]
        return [(began,sid)] if began==g.start else [(g.candidate,sid),(g.candidate,sid)]
    monkeypatch.setattr(owner,"generate_payment_times_for_session",times)
    prepare=owner.prepare_payment_records_with_connection
    def records(**kw):
        result=prepare(**kw)
        return tuple(reversed(result)) if reverse else result
    monkeypatch.setattr(owner,"prepare_payment_records_with_connection",records)
    positive_mission(g,monkeypatch,40)
    g.run()
    with engine.connect() as c:
        batch=assert_owned_ids(g.seen.states[0],c,g.context.user_id,g.candidate)
        assert [(key.event_kind,key.source_order) for key,ids in batch.receipts]==[
            ("payment",2),("payment",3),("mission",0),("refund_completion",1)]
        assert g.outcomes==["completed"]
        assert_ledger(c,g.context.user_id)


def test_db_allows_equal_request_time_but_insert_still_precedes_completion(multi,monkeypatch):
    g=multi;g.mode="same-time"
    prepare=owner.prepare_refund_request
    def equal(**kw):
        from dataclasses import replace
        return replace(prepare(**kw),requested_at=g.candidate)
    monkeypatch.setattr(owner,"prepare_refund_request",equal)
    g.run()
    assert [item[0] for item in g.trace]==["request","request","completion","completion"]
    assert all(item[1]==g.candidate for item in g.trace)
    with engine.connect() as c:
        assert_owned_ids(g.seen.states[0],c,g.context.user_id,g.candidate)
        assert_ledger(c,g.context.user_id)


def test_completed_batch_cache_is_invalid_after_the_owner_transaction_ends(multi,monkeypatch):
    g=multi;g.mode="same-time";contexts=[]
    run=owner._run_daily_analysis_sessions
    def capture(c,state,day,queue):
        contexts.append(c)
        return run(c,state,day,queue)
    monkeypatch.setattr(owner,"_run_daily_analysis_sessions",capture)
    g.run()
    state=g.seen.states[0]
    with pytest.raises(RuntimeError,match="root transaction ended"):
        owner._run_analysis_refund_gap_economy(contexts[0],state,state.refund_plans[0],
            g.start+timedelta(minutes=20),g.start+timedelta(hours=4),"same_day_sessions")


def test_first_shortage_does_not_reserve_recovery_and_second_partial_can_complete(multi,monkeypatch):
    g=multi;g.mode="same-time"
    saved=owner._save_analysis_session_events
    def limited(c,state,session,result):
        saved(c,state,session,result)
        if session.record["started_at"]==g.start:
            current=c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=g.context.user_id)).scalar_one()
            c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'diamond',:delta,'admin_adjustment',:at)"""),dict(uid=g.context.user_id,delta=100-current,at=session.record["ended_at"]))
    monkeypatch.setattr(owner,"_save_analysis_session_events",limited)
    g.run()
    assert g.outcomes==["insufficient_resources","completed"]
    state=g.seen.states[0]
    assert state.refund_plans[0].completion_succeeded is False and state.refund_plans[1].completion_succeeded is True
    with engine.connect() as c:
        batch=assert_owned_ids(state,c,g.context.user_id,g.candidate)
        assert batch.receipts[0][1]==()
        revoke=[r for r in rows(c,g.context.user_id) if r["transaction_type"]=="refund_revoke"]
        assert sum(r["amount_delta"] for r in revoke if r["resource_type"]=="diamond")==-93
        assert sum(r["amount_delta"] for r in revoke if r["resource_type"]=="gacha_ticket")==-5
        assert_ledger(c,g.context.user_id)


def test_request_insert_ids_opposite_to_logical_sequence_do_not_change_completion_priority(multi,monkeypatch):
    from dataclasses import replace
    g=multi;g.mode="same-time";g.candidate+=timedelta(minutes=2)
    prepare=owner.prepare_refund_request
    def opposite(**kw):
        return replace(prepare(**kw),requested_at=g.start+timedelta(minutes=1 if kw["refund_source"]=="additional" else 2))
    monkeypatch.setattr(owner,"prepare_refund_request",opposite)
    g.run()
    plans=g.seen.states[0].refund_plans
    assert plans[0].plan_sequence < plans[1].plan_sequence and plans[0].refund_id > plans[1].refund_id
    assert [call[1] for call in g.complete_calls]==plans
    with engine.connect() as c:assert_ledger(c,g.context.user_id)


def test_reward_input_is_not_written_before_the_battle_end_group_is_closed(inside,monkeypatch):
    g=inside;g.current_payments=False;g.outcome="win"
    g.candidate=g.second+timedelta(seconds=90)
    monkeypatch.setattr(stage,"determine_stage_attempt_count",Mock(return_value=1))
    finish=owner._finish_stage_attempt_step;observed=[]
    def closed_later(context,cursor):
        if context.session_started_at==g.second:
            c=g.seen.connections[0]
            assert c.execute(text("SELECT count(*) FROM ops.resource_transactions WHERE user_id=:uid AND occurred_at=:at"),dict(uid=g.context.user_id,at=g.candidate)).scalar_one()==0
            assert g.seen.states[0].economic_runtime.same_time_batch is None
            observed.append(True)
        return finish(context,cursor)
    monkeypatch.setattr(owner,"_finish_stage_attempt_step",closed_later)
    g.run()
    assert observed==[True] and g.outcomes==["completed"]
    with engine.connect() as c:
        batch=assert_owned_ids(g.seen.states[0],c,g.context.user_id,g.candidate)
        assert [key.event_kind for key,ids in batch.receipts]==["reward","refund_completion"]
        assert_ledger(c,g.context.user_id)


def test_prior_settlement_refund_with_a_prepared_future_battle_does_not_leak_future_attempts(inside,monkeypatch):
    g=inside;g.current_payments=False;g.outcome="win"
    g.candidate=g.second+timedelta(seconds=100)
    timing=stage.generate_stage_attempt_timing
    def delayed(**kw):
        result=timing(**kw)
        return None if result is None else (result[0]+timedelta(seconds=10),result[1]+timedelta(seconds=10))
    monkeypatch.setattr(stage,"generate_stage_attempt_timing",delayed)
    sync=owner._sync_incremental_stage_resources;proof=[]
    def settled(c,storage,at):
        assert storage.cursor.phase is stage._StageSessionPhase.PREPARED
        assert storage.cursor.pending_attempt.attempt_record["attempted_at"]>at
        assert len(storage.cursor.result.stage_attempt_records)==len(storage.records.stage_attempt_ids)==1
        proof.append(True)
        return sync(c,storage,at)
    monkeypatch.setattr(owner,"_sync_incremental_stage_resources",settled)
    g.run()
    assert proof==[True] and g.outcomes==["completed"]
    with engine.connect() as c:assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('selected_exit',[False,True])
def test_end_payment_that_settlement_requires_is_explicitly_unsupported_not_partially_refunded(inside,monkeypatch,caplog,selected_exit):
    g=inside;g.candidate=g.second+timedelta(seconds=90)
    def times(**kw):
        began,ended,sid=kw["session_timing"]
        return [(began,sid)] if began==g.start else [(g.candidate,sid),(g.candidate+timedelta(seconds=20),sid)]
    monkeypatch.setattr(owner,"generate_payment_times_for_session",times)
    if selected_exit:
        monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='session_end'))
    g.run()
    assert not g.complete_calls and "request_only_unclosed_stage_payment_boundary" in caplog.text
    assert not g.seen.states[0].refund_plans[0].completion_attempted
    assert g.seen.states[0].economic_runtime.same_time_batch is None
    with engine.connect() as c:
        if selected_exit:
            assert c.execute(text('SELECT ended_at,end_reason FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),dict(uid=g.context.user_id,at=g.second)).one()==(g.candidate,'logout')
            assert c.execute(text('SELECT count(*) FROM ops.payments WHERE user_id=:uid AND paid_at=:at'),dict(uid=g.context.user_id,at=g.candidate)).scalar_one()==1
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize("edge",["recovery","daily"])
def test_unsealed_owner_recovery_and_daily_boundaries_keep_original_precedence_and_request_only(inside,monkeypatch,edge):
    from test_analysis_period_payment_postgres import record
    g=inside
    g.second+=timedelta(days=1)
    g.candidate=g.second if edge=="recovery" else g.second+timedelta(minutes=20)
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    trace=[]
    recovery=owner.generate_and_save_daily_stamina_recovery_with_connection
    def recovered(**kw):
        result=recovery(**kw);trace.append(("recovery",kw["occurred_at"]));return result
    observer=owner._observe_saved_analysis_payment
    def paid(c,state,session,payment,payments):
        trace.append(("payment",payment.prepared.paid_at))
        return observer(c,state,session,payment,payments)
    growth=owner.generate_and_save_daily_growth_action_with_connection
    def grew(**kw):
        result=growth(**kw);trace.append(("growth",kw["occurred_at"]));return result
    gacha=owner.generate_and_save_gacha_pull_results_with_connection
    def pulled(**kw):
        result=gacha(**kw);trace.append(("gacha",kw["pulled_at"]));return result
    monkeypatch.setattr(owner,"generate_and_save_daily_stamina_recovery_with_connection",recovered)
    monkeypatch.setattr(owner,"_observe_saved_analysis_payment",paid)
    monkeypatch.setattr(owner,"generate_and_save_daily_growth_action_with_connection",grew)
    monkeypatch.setattr(owner,"generate_and_save_gacha_pull_results_with_connection",pulled)
    g.run()
    relevant=[item for item in trace if item[1].date()==g.second.date()]
    assert relevant[0]==("recovery",g.second)
    assert relevant[-2:]==[("growth",g.second+timedelta(minutes=20)),("gacha",g.second+timedelta(minutes=20))]
    assert not g.complete_calls and not g.seen.states[0].refund_plans[0].completion_attempted
    runtime=g.seen.states[0].economic_runtime
    assert runtime is None or runtime.same_time_batch is None
    with engine.connect() as c:
        assert_ledger(c,g.context.user_id)
        assert not [r for r in rows(c,g.context.user_id) if r["transaction_type"]=="refund_revoke"]
