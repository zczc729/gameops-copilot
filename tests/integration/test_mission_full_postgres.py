from datetime import timedelta
from unittest.mock import Mock
import pytest
from sqlalchemy import text
from src.database import engine
from src.generators.mission_generator import MissionDecision
from src.services import data_generation_service as owner
from src.services.daily_mission_service import save_completed_daily_mission
from src.repositories.daily_mission_repository import insert_started_daily_mission
from test_analysis_period_payment_postgres import context,assert_ledger
from test_analysis_period_payment_postgres import canonical_state
from test_analysis_refund_gap_completion_postgres import gap_owner,rows
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_mission_crash_economy_postgres import positive_mission
from test_analysis_reconnection_closed_days_postgres import reconnect_owner


@pytest.mark.parametrize('case', ['valid', 'wrong_id', 'abandoned', 'paid', 'wrong_day'])
def test_deferred_timeline_accepts_only_its_exact_unpaid_started_mission(postgres_sample, case):
    from datetime import datetime
    from src.generation_config import GAME_TIMEZONE
    from src.repositories.analysis_session_timeline_repository import validate_timeline_storage
    uid = postgres_sample[0]
    at = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    with engine.connect() as c:
        tx = c.begin()
        try:
            sid = c.execute(text("""
                INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
                VALUES (:uid,1,'ios',:at,:at,'logout') RETURNING session_id
            """), dict(uid=uid, at=at)).scalar_one()
            mid = insert_started_daily_mission(c, uid, at.date())
            if case == 'abandoned':
                c.execute(text("UPDATE ops.daily_mission_events SET status='abandoned' WHERE daily_mission_event_id=:mid"), dict(mid=mid))
            elif case == 'paid':
                c.execute(text("UPDATE ops.daily_mission_events SET reward_gold=1000 WHERE daily_mission_event_id=:mid"), dict(mid=mid))
            ids = {(at + timedelta(days=int(case == 'wrong_day'))).date(): mid + int(case == 'wrong_id')}
            if case == 'valid':
                validate_timeline_storage(c, uid, sid, [], [at.date()], ids)
            else:
                with pytest.raises(ValueError, match='Mission'):
                    validate_timeline_storage(c, uid, sid, [], [at.date()], ids)
        finally:
            tx.rollback()


@pytest.mark.parametrize('outcome,bonus', [('started',(0,0,0)),('abandoned',(0,0,0)),('completed',(1000,0,0)),('completed',(0,10,0)),('completed',(0,0,50))])
def test_real_owner_all_states_and_rewards(context,monkeypatch,outcome,bonus):
    context.arguments['mission_policy_enabled']=True
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET current_stage_id=1 WHERE user_id=:uid'),dict(uid=context.user_id))
    choose=Mock(return_value=MissionDecision(outcome,*bonus))
    monkeypatch.setattr(owner,'plan_mission_decision',choose)
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    owner.generate_and_save_user_analysis_period(**context.arguments)
    with engine.connect() as c:
        rows=c.execute(text('SELECT * FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=context.user_id)).mappings().all()
        assert rows and len(rows)==choose.call_count
        # A planned completion can remain started when a selected natural exit
        # cancels its future time. Only actual completed rows receive rewards.
        assert all(r['status'] in (outcome, 'started') for r in rows)
        if outcome=='completed':
            assert any(r['status']=='completed' for r in rows)
        for r in rows:
            assert (r['reward_gold'],r['reward_material'],r['account_exp'])==(bonus if r['status']=='completed' else (0,0,0))
            assert r['reward_ticket']==int(r['status']=='completed')
            assert (r['completed_at'] is not None)==(r['status']=='completed')
        assert_ledger(c,context.user_id)
        total,level=c.execute(text('SELECT account_exp_total,account_level FROM ops.users WHERE user_id=:uid'),dict(uid=context.user_id)).one()
        assert level==c.execute(text('SELECT MAX(account_level) FROM ops.account_levels WHERE required_total_exp<=:total'),dict(total=total)).scalar_one()
        stage_exp=c.execute(text("SELECT coalesce(sum(st.account_exp),0) FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) JOIN ops.stages st USING(stage_id) WHERE s.user_id=:uid AND a.result='win'"),dict(uid=context.user_id)).scalar_one()
        assert total==stage_exp+sum(r['account_exp'] for r in rows)

@pytest.mark.parametrize('initial',[0,75])
def test_completion_replay_does_not_pay_or_add_exp_twice(postgres_sample,initial):
    uid=postgres_sample[0]
    with engine.connect() as c:
        tx=c.begin()
        try:
            c.execute(text('UPDATE ops.users SET account_exp_total=:xp WHERE user_id=:uid'),dict(xp=initial,uid=uid))
            at=c.execute(text('SELECT max(started_at) FROM ops.sessions WHERE user_id=:uid'),dict(uid=uid)).scalar_one()+timedelta(seconds=1)
            mid=insert_started_daily_mission(c,uid,at.date())
            kwargs=dict(connection=c,user_id=uid,mission_date=at.date(),completed_at=at,reward_ticket=1,account_exp=50,daily_mission_event_id=mid)
            first=save_completed_daily_mission(**kwargs)
            before=c.execute(text('SELECT account_exp_total FROM ops.users WHERE user_id=:uid'),dict(uid=uid)).scalar_one()
            assert save_completed_daily_mission(**kwargs)==first
            assert c.execute(text('SELECT account_exp_total FROM ops.users WHERE user_id=:uid'),dict(uid=uid)).scalar_one()==before==initial+50
            assert c.execute(text('SELECT account_level FROM ops.users WHERE user_id=:uid'),dict(uid=uid)).scalar_one()==(2 if initial else 1)
            assert c.execute(text("SELECT count(*) FROM ops.resource_transactions WHERE reference_type='daily_mission_event' AND reference_id=:id"),dict(id=mid)).scalar_one()==1
        finally: tx.rollback()


@pytest.mark.parametrize('inside',['required'],indirect=True)
@pytest.mark.parametrize('offset',[39,40,41,90])
@pytest.mark.parametrize('bonus',[(1000,0,0),(0,10,0),(0,0,50)])
def test_full_mission_before_equal_after_refund_and_battle_end(inside,monkeypatch,offset,bonus):
    g=inside
    g.context.arguments['mission_policy_enabled']=True
    choose=Mock(return_value=MissionDecision('completed',*bonus))
    monkeypatch.setattr(owner,'plan_mission_decision',choose)
    positive_mission(g,monkeypatch,offset)
    g.run()
    with engine.connect() as c:
        mission=c.execute(text('SELECT * FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).mappings().one()
        assert mission['status']=='completed' and mission['completed_at']==g.second+timedelta(seconds=offset)
        ledger=rows(c,g.context.user_id)
        grants=[r for r in ledger if r['transaction_type']=='daily_mission_reward']
        revoke=[r for r in ledger if r['transaction_type']=='refund_revoke']
        assert len(grants)==(1 if bonus[2] else 2)
        assert all(r['occurred_at']==mission['completed_at'] for r in grants)
        assert revoke
        assert (max(r['resource_transaction_id'] for r in grants)<min(r['resource_transaction_id'] for r in revoke))==(offset<=40)
        assert choose.call_count==1
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('inside',['required'],indirect=True)
@pytest.mark.parametrize('bonus',[(1000,0,0),(0,0,50)])
def test_q_inclusive_full_mission_and_refund_before_future_battle_end(inside,monkeypatch,bonus):
    from datetime import datetime,time
    from src.generation_config import GAME_TIMEZONE
    from test_analysis_period_payment_postgres import record
    g=inside
    g.context.arguments['mission_policy_enabled']=True
    h=datetime.combine(g.context.arguments['end_date']+timedelta(days=1),time.min,tzinfo=GAME_TIMEZONE)
    q=h-timedelta(microseconds=1)
    g.second=h-timedelta(seconds=40);g.candidate=q;g.current_payments=False;g.outcome='win'
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',*bonus)))
    positive_mission(g,monkeypatch,(q-g.second).total_seconds())
    from src.generators.resource_generator import generate_daily_mission_completed_at
    def at_q(**kwargs):
        sampled=generate_daily_mission_completed_at(**kwargs)
        if kwargs['mission_date']==g.context.arguments['end_date']:
            assert any(a<=q<b for a,b in kwargs['session_time_ranges'])
            return q
        return sampled
    monkeypatch.setattr(owner,'generate_daily_mission_completed_at',at_q)
    g.run()
    with engine.connect() as c:
        row=c.execute(text('SELECT completed_at,status FROM ops.daily_mission_events WHERE user_id=:uid AND mission_date=:day'),dict(uid=g.context.user_id,day=g.context.arguments['end_date'])).one()
        assert row==(q,'completed')
        assert c.execute(text('SELECT count(*) FROM ops.daily_mission_events WHERE user_id=:uid AND mission_date>:day'),dict(uid=g.context.user_id,day=g.context.arguments['end_date'])).scalar_one()==0
        assert g.seen.states[0].period_barrier.phase=='passed'
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('seed',[7,1729])
def test_zero_bonus_control_preserves_stage_payment_rng_and_old_reference(context,monkeypatch,seed):
    from contextlib import contextmanager
    from types import SimpleNamespace
    import random
    from dataclasses import replace
    actual_random=random.Random
    streams=[];observations=[]
    def factory(value):
        rng=actual_random(value);streams.append(rng);return rng
    @contextmanager
    def rollback_owner():
        with engine.connect() as c:
            tx=c.begin()
            try:
                yield c
                c.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                observations.append(canonical_state(c,context.user_id))
            finally: tx.rollback()
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET current_stage_id=1 WHERE user_id=:uid'),dict(uid=context.user_id))
    monkeypatch.setattr(owner,'engine',SimpleNamespace(begin=rollback_owner))
    monkeypatch.setattr(owner.random,'Random',factory)
    # Explicit economic-zero control, not a Production reward or Batch calibration.
    monkeypatch.setattr(owner,'plan_mission_decision',lambda *args:MissionDecision('completed'))
    # Compare the original Mission-only control under its original Session
    # schedule. New natural exits have separate real owner/RNG coverage.
    monkeypatch.setattr(owner,'_settle_analysis_natural_end',lambda *args:None)
    arguments={**context.arguments,'user_profile':replace(context.arguments['user_profile'],random_seed=seed)}
    for mode in (False,True):
        owner.generate_and_save_user_analysis_period(**{**arguments,'mission_policy_enabled':mode})
    assert observations[0]==observations[1]
    assert streams[0].getstate()==streams[1].getstate()


@pytest.mark.parametrize('inside',['additional'],indirect=True)
@pytest.mark.parametrize('offset',[39,40,41])
@pytest.mark.parametrize('bonus',[(1000,0,0),(0,10,0)])
def test_refund_reads_actual_gold_material_before_equal_and_after_mission(inside,monkeypatch,offset,bonus):
    g=inside;g.current_payments=False
    g.context.arguments['mission_policy_enabled']=True
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',*bonus)))
    positive_mission(g,monkeypatch,offset)
    complete=owner._complete_analysis_refund_if_due
    wallets=[]
    def observe(c,state,plan,at):
        wallets.append(dict(c.connection.execute(text("SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"),dict(uid=g.context.user_id)).all()))
        return complete(c,state,plan,at)
    monkeypatch.setattr(owner,'_complete_analysis_refund_if_due',observe)
    g.run()
    assert len(wallets)==1
    assert wallets[0]['gold']==100000+(bonus[0] if offset<=40 else 0)
    assert wallets[0]['growth_material']==1200+(bonus[1] if offset<=40 else 0)
    with engine.connect() as c: assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('inside',['required'],indirect=True)
def test_same_time_gold_mission_enables_growth_before_d2_refund(inside,monkeypatch):
    g=inside;g.current_payments=False
    g.context.arguments['mission_policy_enabled']=True
    g.candidate=g.second+timedelta(seconds=90)
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',reward_gold=1000)))
    positive_mission(g,monkeypatch,90)
    save=owner._save_analysis_session_events
    def funded(c,state,session,result):
        save(c,state,session,result)
        if session.record['started_at']==g.start:
            c.connection.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES (:uid,'growth_material',30,'admin_adjustment',:at)"),dict(uid=g.context.user_id,at=session.record['ended_at']))
    monkeypatch.setattr(owner,'_save_analysis_session_events',funded)
    g.run()
    with engine.connect() as c:
        ledger=rows(c,g.context.user_id)
        relevant=[r for r in ledger if r['occurred_at']==g.candidate]
        kinds=[r['transaction_type'] for r in relevant]
        assert 'daily_mission_reward' in kinds and 'growth_cost' in kinds and 'refund_revoke' in kinds
        assert max(r['resource_transaction_id'] for r in relevant if r['transaction_type']=='daily_mission_reward')<min(r['resource_transaction_id'] for r in relevant if r['transaction_type']=='growth_cost')
        assert max(r['resource_transaction_id'] for r in relevant if r['transaction_type']=='growth_cost')<min(r['resource_transaction_id'] for r in relevant if r['transaction_type']=='refund_revoke')
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('bonus',[(1000,0,0),(0,0,50)])
def test_real_owner_one_character_defers_stage_and_completes_its_started_mission(context,monkeypatch,bonus):
    context.arguments['mission_policy_enabled']=True
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET current_stage_id=1 WHERE user_id=:uid'),dict(uid=context.user_id))
        c.execute(text('DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id<>1'),dict(uid=context.user_id))
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',*bonus)))
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    owner.generate_and_save_user_analysis_period(**context.arguments)
    with engine.connect() as c:
        missions=c.execute(text("SELECT status,reward_ticket FROM ops.daily_mission_events WHERE user_id=:uid"),dict(uid=context.user_id)).all()
        assert missions and all(status=='completed' and ticket==1 for status,ticket in missions)
        assert_ledger(c,context.user_id)


def test_nonparticipant_has_no_mission_or_outcome_draw(context,monkeypatch):
    context.arguments['mission_policy_enabled']=True
    choose=Mock(side_effect=AssertionError('nonparticipant must not draw an outcome'))
    monkeypatch.setattr(owner,'plan_mission_decision',choose)
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=0))
    owner.generate_and_save_user_analysis_period(**context.arguments)
    choose.assert_not_called()
    with engine.connect() as c:
        assert c.execute(text('SELECT count(*) FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=context.user_id)).scalar_one()==0


@pytest.mark.parametrize('bonus',[(1000,0,0),(0,0,50)])
def test_real_db_failure_after_bonus_rolls_back_the_entire_owner(context,monkeypatch,bonus):
    from sqlalchemy.exc import DBAPIError
    from src.services import daily_mission_service
    context.arguments['mission_policy_enabled']=True
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET current_stage_id=1 WHERE user_id=:uid'),dict(uid=context.user_id))
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',*bonus)))
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    def fail(**kwargs): kwargs['connection'].execute(text('SELECT mission_injected_missing_column'))
    monkeypatch.setattr(daily_mission_service,'insert_daily_mission_gacha_ticket_reward_transaction',fail)
    with engine.connect() as c: before=canonical_state(c,context.user_id)
    with pytest.raises(DBAPIError): owner.generate_and_save_user_analysis_period(**context.arguments)
    with engine.connect() as c: assert canonical_state(c,context.user_id)==before


@pytest.mark.parametrize('inside',['required'],indirect=True)
@pytest.mark.parametrize('outcome',['completed','abandoned'])
def test_crash_without_reconnect_never_implies_completion_or_abandonment(reconnect_owner,monkeypatch,outcome):
    from test_analysis_mission_crash_economy_postgres import crash_once
    g=reconnect_owner
    g.context.arguments['mission_policy_enabled']=True
    # Keep the funding Session below A2's one-second activity threshold so no
    # Mission can already abandon at its earlier natural exit.
    g.rows[0]['ended_at']=g.start+timedelta(microseconds=500000)
    choose=Mock(return_value=MissionDecision(outcome,reward_gold=1000 if outcome=='completed' else 0))
    monkeypatch.setattr(owner,'plan_mission_decision',choose)
    complete=owner._complete_analysis_refund_if_due
    positive_mission(g,monkeypatch,600)
    monkeypatch.setattr(owner,'_complete_analysis_refund_if_due',complete)
    crash_once(monkeypatch,1,'stop_playing_same_day')
    g.run()
    with engine.connect() as c:
        result=c.execute(text('SELECT status,reward_ticket,reward_gold FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).all()
        assert result==[('started',0,0)] and choose.call_count==1


@pytest.mark.parametrize('inside',['required'],indirect=True)
def test_actual_reconnect_replans_completion_without_redrawing_outcome_or_bonus(reconnect_owner,monkeypatch):
    g=reconnect_owner
    g.context.arguments['mission_policy_enabled']=True
    choose=Mock(return_value=MissionDecision('completed',reward_material=10))
    monkeypatch.setattr(owner,'plan_mission_decision',choose)
    complete=owner._complete_analysis_refund_if_due
    positive_mission(g,monkeypatch,600)
    monkeypatch.setattr(owner,'_complete_analysis_refund_if_due',complete)
    g.run()
    with engine.connect() as c:
        at,status,material=c.execute(text('SELECT completed_at,status,reward_material FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).one()
        crash=c.execute(text('SELECT max(occurred_at) FROM ops.crash_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()
        assert status=='completed' and material==10 and at>crash
        assert choose.call_count==1 and len(g.mission_draws)==2
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('inside',['required'],indirect=True)
def test_full_policy_crash_reconnect_retains_choice_and_e1(reconnect_owner,monkeypatch):
    from datetime import datetime,time
    from src.generation_config import GAME_TIMEZONE
    from test_analysis_period_payment_postgres import record
    g=reconnect_owner
    g.context.arguments['mission_policy_enabled']=True
    choose=Mock(return_value=MissionDecision('started'))
    monkeypatch.setattr(owner,'plan_mission_decision',choose)
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    h=datetime.combine(g.context.arguments['end_date']+timedelta(days=1),time.min,tzinfo=GAME_TIMEZONE)
    g.second=h-timedelta(minutes=2);g.candidate=h-timedelta(microseconds=1)
    g.rows[:]=[record(g.context,g.start,1),record(g.context,g.second,20)]
    g.run()
    with engine.connect() as c:
        missions=c.execute(text('SELECT mission_date,status,reward_ticket FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).all()
        assert missions and all(status=='started' and reward==0 for day,status,reward in missions)
        assert max(day for day,status,reward in missions)<=g.context.arguments['end_date']
        assert len(missions)==choose.call_count
        assert not c.execute(text("SELECT EXISTS(SELECT 1 FROM ops.resource_transactions WHERE user_id=:uid AND transaction_type='daily_mission_reward')"),dict(uid=g.context.user_id)).scalar_one()
        assert_ledger(c,g.context.user_id)
