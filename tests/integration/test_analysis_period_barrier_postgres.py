"""E1 actual owner EOF: Q-inclusive economics precedes outside continuation."""
from dataclasses import replace
from datetime import datetime, time, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context, record, assert_ledger, canonical_state
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_reconnection_closed_days_postgres import reconnect_owner
from test_analysis_c1_refunds_postgres import multi


def bounds(g):
    h = datetime.combine(g.context.arguments['end_date']+timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    return h-timedelta(microseconds=1), h


def assert_committed_prefix(g):
    state = g.seen.states[0]
    assert state.period_barrier.phase == 'passed'
    assert not state.pending_reconnections
    with engine.connect() as c:
        ledger = rows(c, g.context.user_id)
        revoke = [r for r in ledger if r['transaction_type']=='refund_revoke']
        assert revoke and all(r['occurred_at']==g.candidate for r in revoke)
        first, last = revoke[0]['resource_transaction_id'], revoke[-1]['resource_transaction_id']
        assert all(r['occurred_at']<=g.candidate for r in ledger if r['resource_transaction_id']<first)
        assert all(r['occurred_at']>=g.candidate for r in ledger if r['resource_transaction_id']>last)
        assert_ledger(c,g.context.user_id)
    return state


@pytest.mark.parametrize('offset', [0, 1])
def test_owner_crossing_fixed_battle_drains_q_before_future_reward_and_growth(inside, offset):
    g=inside
    q,h=bounds(g)
    g.start=h-timedelta(days=1)+timedelta(hours=10)
    g.second=h-timedelta(seconds=40)
    g.candidate=q-timedelta(microseconds=offset)
    g.requested=g.candidate-timedelta(hours=1)
    g.current_payments=False;g.outcome='win'
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    g.run()
    assert g.outcomes==['completed']
    state=assert_committed_prefix(g)
    assert state.period_barrier.generated_through==g.context.arguments['end_date']
    assert state.period_barrier.mission_versions=={day:p.mission_revision for day,p in state.event_plans.items()}
    assert g.steps and all(step.attempt_record==recorded and step.party_power_snapshot==party for step,recorded,party in g.steps)
    with engine.connect() as c:
        future=c.execute(text("SELECT count(*) FROM ops.resource_transactions WHERE user_id=:uid AND occurred_at>=:h"),dict(uid=g.context.user_id,h=h)).scalar_one()
        assert future>0
        assert all(day<=g.context.arguments['end_date'] for day, in c.execute(text('SELECT mission_date FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)))


def test_owner_outside_candidate_is_not_delivered_even_inside_crossing_session(inside):
    g=inside;q,h=bounds(g)
    g.second=h-timedelta(seconds=40);g.candidate=h;g.current_payments=False
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    g.run()
    assert not g.complete_calls
    state=g.seen.states[0]
    assert state.period_barrier.phase=='passed'
    assert all(not p.completion_attempted and p.completion_succeeded is None for p in state.refund_plans)
    assert not state.economic_runtime.position.dispatched_completion_sequences
    with engine.connect() as c:
        assert saved_refund(c,g.context.user_id)['status']=='approved'
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('inside',['required'],indirect=True)
def test_owner_resolved_final_crash_completes_before_outside_reconnect_insert_recovery(reconnect_owner):
    g=reconnect_owner;q,h=bounds(g)
    g.second=h-timedelta(minutes=2);g.candidate=q
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    # The next reconnect is outside the observation window, not a new normal day.
    g.run()
    assert g.outcomes==['completed']
    assert g.reconnect_start>=h
    assert g.trace.index(('complete',q))<g.trace.index(('insert',g.reconnect_start))<g.trace.index(('recovery',g.reconnect_start))
    state=assert_committed_prefix(g)
    assert state.pending_crash_effects is None and state.last_resolved_crash_at is not None
    assert g.stage_balances
    if g.mode=='additional':
        assert g.stage_balances[0]['gold']==g.stage_balances[0]['growth_material']==0


@pytest.mark.parametrize('offset', [1, 2])
def test_owner_quiet_last_dates_are_closed_without_inventing_session(gap_owner, offset):
    g=gap_owner;q,h=bounds(g)
    g.start=h-timedelta(days=offset+1)+timedelta(hours=10)
    g.requested=g.start+timedelta(minutes=1)
    g.rows[:]=[record(g.context,g.start,20)]
    g.candidate=q
    owner.generate_and_save_user_analysis_period(**g.context.arguments,required_refund_source='balance_complaint')
    assert g.outcomes==['completed']
    state=assert_committed_prefix(g)
    assert len(state.actual_session_timings)==1
    assert state.period_barrier.drained_through==g.context.arguments['end_date']


@pytest.mark.parametrize('outside', ['H','later'])
def test_owner_c1_mixed_period_candidates_retains_outside_approval(multi, outside):
    g=multi;q,h=bounds(g)
    g.rows[:]=[record(g.context,g.start,20)]
    g.mode='region';g.completion_times=[q, h if outside=='H' else h+timedelta(minutes=30)]
    g.run()
    state=g.seen.states[0]
    assert state.refund_plans[0].completion_succeeded is True
    assert not state.refund_plans[1].completion_attempted
    assert state.refund_plans[1].completion_succeeded is None
    assert state.economic_runtime.position.dispatched_completion_sequences=={1}
    with engine.connect() as c:
        assert [status for status, in c.execute(text('SELECT r.status FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid ORDER BY refund_id'),dict(uid=g.context.user_id))]==['completed','approved']
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('issue', ['mission','revision','future-ledger','database'])
def test_owner_barrier_failure_rolls_back_entire_user_before_outside_reconnect(reconnect_owner,monkeypatch,issue):
    g=reconnect_owner;q,h=bounds(g)
    g.second=h-timedelta(minutes=2);g.candidate=q
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    original=owner._pass_analysis_period_barrier
    def barrier(c,state,active=None):
        if active is None and state.period_barrier.phase=='open':
            daily=state.event_plans[c.end_date]
            if issue=='mission':
                daily.mission_reward_ticket=1;daily.mission_completed_at=q;daily.mission_session=state.last_completed_session
            elif issue=='future-ledger':
                c.connection.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES (:uid,'gold',1,'admin_adjustment',:h)"),dict(uid=g.context.user_id,h=h))
            elif issue=='database': c.connection.execute(text('SELECT e1_missing_column'))
            elif issue=='revision':
                checked=owner._check_analysis_period_ledger_frontier
                def changed(ctx):
                    result=checked(ctx);daily.mission_revision+=1;return result
                monkeypatch.setattr(owner,'_check_analysis_period_ledger_frontier',changed)
        return original(c,state,active)
    monkeypatch.setattr(owner,'_pass_analysis_period_barrier',barrier)
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises((RuntimeError,DBAPIError)):g.run()
    with engine.connect() as c:assert canonical_state(c,g.context.user_id)==before
    assert not any(kind=='insert' and at>=h for kind,at in g.trace)


@pytest.mark.parametrize('inside',['required'],indirect=True)
def test_owner_q_payment_then_q_refund_is_one_owned_d2_group(inside,monkeypatch):
    g=inside;q,h=bounds(g)
    g.start=h-timedelta(days=1)+timedelta(hours=10)
    g.second=h-timedelta(seconds=40);g.candidate=q;g.requested=q-timedelta(hours=1)
    g.outcome='win'
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:
        [(g.start,kw['session_timing'][2])] if kw['session_timing'][0]==g.start else [(q,kw['session_timing'][2])])
    g.run()
    state=assert_committed_prefix(g)
    assert g.outcomes==['completed']
    batch=state.economic_runtime.same_time_batch
    assert batch.finished and batch.occurred_at==q
    assert [key.event_kind for key,ids in batch.receipts]==['payment','refund_completion']
    with engine.connect() as c:
        actual=c.execute(text('SELECT resource_transaction_id,transaction_type FROM ops.resource_transactions WHERE user_id=:uid AND occurred_at=:q ORDER BY resource_transaction_id'),dict(uid=g.context.user_id,q=q)).all()
        assert [i for i,kind in actual]==[i for key,ids in batch.receipts for i in ids]
        assert actual[0][1]=='payment_grant' and actual[-1][1]=='refund_revoke'


@pytest.mark.parametrize('inside',['required'],indirect=True)
@pytest.mark.parametrize('outcome',['insufficient_resources','skipped'])
def test_owner_eof_retains_insufficient_and_actual_unapproved_contracts(reconnect_owner,monkeypatch,outcome):
    g=reconnect_owner;q,h=bounds(g)
    g.second=h-timedelta(minutes=2);g.candidate=q
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    save=owner.save_prepared_refund_request_with_connection
    def request_saved(**kw):
        rid=save(**kw)
        if outcome=='skipped':
            kw['connection'].execute(text("UPDATE ops.refunds SET status='requested' WHERE refund_id=:rid"),dict(rid=rid))
        else:
            balance=kw['connection'].execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=g.context.user_id)).scalar_one()
            if balance:
                kw['connection'].execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES (:uid,'diamond',:amount,'admin_adjustment',:at)"),dict(uid=g.context.user_id,amount=-balance,at=g.requested))
        return rid
    monkeypatch.setattr(owner,'save_prepared_refund_request_with_connection',request_saved)
    g.run()
    state=g.seen.states[0];plan=state.refund_plans[0]
    assert g.outcomes==[outcome] and state.period_barrier.phase=='passed'
    assert state.economic_runtime.position.dispatched_completion_sequences=={plan.plan_sequence}
    assert plan.completion_attempted==(outcome=='insufficient_resources')
    assert plan.completion_succeeded==(False if outcome=='insufficient_resources' else None)
    with engine.connect() as c:
        assert saved_refund(c,g.context.user_id)['status']==('approved' if outcome=='insufficient_resources' else 'requested')
        assert not [r for r in rows(c,g.context.user_id) if r['transaction_type']=='refund_revoke']
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('inside',['required'],indirect=True)
def test_failure_inside_crossing_q_completion_invalidates_barrier_and_rolls_back(inside,monkeypatch):
    from src.services import refund_service
    g=inside;q,h=bounds(g)
    g.start=h-timedelta(days=1)+timedelta(hours=10)
    g.second=h-timedelta(seconds=40);g.candidate=q;g.requested=q-timedelta(hours=1)
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    revoke=refund_service.insert_refund_revoke_transactions_with_connection
    def failed(**kw):
        revoke(**kw)
        kw['connection'].execute(text('SELECT 1/0'))
    monkeypatch.setattr(refund_service,'insert_refund_revoke_transactions_with_connection',failed)
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises(DBAPIError):g.run()
    state=g.seen.states[0]
    assert state.period_barrier.phase=='failed' and state.economic_runtime.phase=='failed'
    with engine.connect() as c:assert canonical_state(c,g.context.user_id)==before


def test_real_c1_gold_material_revoke_precedes_outside_stage_preparation(gap_owner,monkeypatch):
    from src.generators import refund_generator, stage_attempt_generator as stage
    from src.services import payment_service, stage_attempt_service
    from test_analysis_mission_crash_economy_postgres import crash_once
    from test_analysis_session_refund_economy_postgres import FixedDraw
    g=gap_owner;q,h=bounds(g)
    g.start=h-timedelta(days=1)+timedelta(hours=10)
    second=h-timedelta(minutes=2)
    g.requested=q-timedelta(hours=1);g.candidate=q
    g.rows[:]=[record(g.context,g.start,1),record(g.context,second,20)]
    monkeypatch.setattr(owner,'determine_period_payment_budget',Mock(return_value=1))
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:
        [(g.start,kw['session_timing'][2])] if kw['session_timing'][0]==g.start else [])
    monkeypatch.setattr(owner,'should_generate_additional_refund',lambda profile,rng:True)
    select=payment_service.select_payment_product_type
    def starter(**kw):
        result=select(**kw)
        return 'starter_pack' if 'starter_pack' in kw['available_product_types'] else result
    monkeypatch.setattr(payment_service,'select_payment_product_type',starter)
    def request(**kw):
        prepared=refund_generator.prepare_refund_request(**kw)
        return replace(prepared,amount_krw=kw['context'].amount_krw,requested_at=g.requested,
                       review_status='approved',completion_candidate_at=q)
    monkeypatch.setattr(owner,'prepare_refund_request',request)
    duration,timing=stage.determine_stage_attempt_duration,stage.generate_stage_attempt_timing
    monkeypatch.setattr(stage,'determine_stage_attempt_duration',lambda **kw:duration(**{**kw,'rng':FixedDraw(kw['rng'],True)}))
    monkeypatch.setattr(stage,'generate_stage_attempt_timing',lambda **kw:timing(**{**kw,'rng':FixedDraw(kw['rng'],False)}))
    crash_once(monkeypatch,1)
    monkeypatch.setattr(owner,'generate_reconnection_started_at',lambda crashed_at,rng:crashed_at+timedelta(minutes=10))
    saved=owner._save_analysis_session_events
    def fund(c,state,session,result):
        saved(c,state,session,result)
        if session.record['started_at']!=g.start:return
        payment=g.seen.results[-1].payments[0]
        assert payment.prepared.grant_gold>0 and payment.prepared.grant_material>0
        for resource,desired in [('gold',payment.prepared.grant_gold),('growth_material',payment.prepared.grant_material)]:
            balance=c.connection.execute(text('SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type=:r'),dict(uid=g.context.user_id,r=resource)).scalar_one()
            if balance!=desired:
                c.connection.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES (:uid,:r,:delta,'admin_adjustment',:at)"),dict(uid=g.context.user_id,r=resource,delta=desired-balance,at=session.record['ended_at']))
    monkeypatch.setattr(owner,'_save_analysis_session_events',fund)
    fetched=stage_attempt_service.fetch_player_simulation_state
    outside=[]
    def player(**kw):
        result=fetched(**kw)
        if g.seen.states[0].period_barrier.phase=='passed':
            outside.append((result.current_gold,result.current_growth_material))
        return result
    monkeypatch.setattr(stage_attempt_service,'fetch_player_simulation_state',player)
    owner.generate_and_save_user_analysis_period(**g.context.arguments)
    assert g.outcomes==['completed'] and outside and outside[0]==(0,0)
    state=assert_committed_prefix(g)
    assert state.refund_plans[0].payment_sequence==1
    with engine.connect() as c:
        revokes=[r for r in rows(c,g.context.user_id) if r['transaction_type']=='refund_revoke']
        plan=state.refund_plans[0]
        grants=dict(c.execute(text("SELECT resource_type,amount_delta FROM ops.resource_transactions WHERE user_id=:uid AND transaction_type='payment_grant' AND reference_id=:pid"),dict(uid=g.context.user_id,pid=plan.prepared_request.payment_id)).all())
        assert {'gold','growth_material'}.issubset(grants)
        assert {r['resource_type']:-r['amount_delta'] for r in revokes}==grants
        assert all(r['balance_after']==0 for r in revokes if r['resource_type'] in {'gold','growth_material'})


@pytest.mark.parametrize('inside',['required'],indirect=True)
@pytest.mark.parametrize('offset',[0,1])
def test_last_date_mission_input_is_saved_at_q_or_before_without_outside_calendar(inside,monkeypatch,offset):
    from src.generators import resource_generator
    g=inside;q,h=bounds(g)
    g.start=h-timedelta(days=1)+timedelta(hours=10)
    g.second=h-timedelta(seconds=40);g.candidate=q;g.requested=q-timedelta(hours=1)
    g.current_payments=False;g.outcome='win'
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    reward,timer=resource_generator.determine_daily_mission_gacha_ticket_reward,resource_generator.generate_daily_mission_completed_at
    draws=[]
    def participate(**kw):reward(**kw);return 1
    def when(**kw):
        timer(**kw)
        at=q-timedelta(microseconds=offset)
        assert any(a<=at<b for a,b in kw['session_time_ranges'])
        draws.append(at)
        return at
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',participate)
    monkeypatch.setattr(owner,'generate_daily_mission_completed_at',when)
    g.run()
    state=assert_committed_prefix(g)
    assert draws==[q-timedelta(microseconds=offset)]
    assert state.event_plans[q.date()].mission_saved
    with engine.connect() as c:
        missions=c.execute(text('SELECT mission_date,completed_at FROM ops.daily_mission_events WHERE user_id=:uid ORDER BY completed_at'),dict(uid=g.context.user_id)).all()
        assert missions==[(q.date(),draws[0])]
        at_q=[r for r in rows(c,g.context.user_id) if r['occurred_at']==q]
        assert at_q[-1]['transaction_type']=='refund_revoke'
        if offset==0:assert at_q[0]['transaction_type']=='daily_mission_reward'


@pytest.mark.parametrize('inside',['required'],indirect=True)
def test_final_outside_reconnection_cannot_reopen_sealed_period_mission_inputs(reconnect_owner,monkeypatch):
    g=reconnect_owner;q,h=bounds(g)
    g.second=h-timedelta(minutes=2);g.candidate=q
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    daily=owner._run_daily_analysis_sessions
    def changed(c,state,day,queue):
        result=daily(c,state,day,queue)
        if day>c.end_date:
            assert state.period_barrier.phase=='passed'
            state.event_plans[c.end_date].mission_revision+=1
        return result
    monkeypatch.setattr(owner,'_run_daily_analysis_sessions',changed)
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises(RuntimeError,match='sealed Mission inputs changed'):g.run()
    assert g.seen.states[0].period_barrier.phase=='failed'
    with engine.connect() as c:assert canonical_state(c,g.context.user_id)==before
