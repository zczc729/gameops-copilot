from datetime import datetime,timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.generators.mission_generator import MissionDecision
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context,record,fixed_sessions,assert_ledger,canonical_state
from test_analysis_refund_gap_completion_postgres import gap_owner
from test_analysis_session_refund_economy_postgres import inside


@pytest.fixture
def episode(context,monkeypatch):
    context.arguments['mission_policy_enabled']=True
    at=datetime(2026,9,27,10,tzinfo=GAME_TIMEZONE)
    sessions=[record(context,at,30)]
    fixed_sessions(context,monkeypatch,sessions)
    context.arguments.update(start_date=at.date()-timedelta(days=2),end_date=at.date()+timedelta(days=4))
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET current_stage_id=4 WHERE user_id=:uid'),dict(uid=context.user_id))
    monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=4))
    monkeypatch.setattr(stage,'should_attempt_new_stage',Mock(return_value=True))
    monkeypatch.setattr(stage,'determine_stage_attempt_count',Mock(return_value=3))
    monkeypatch.setattr(stage,'should_generate_crash',Mock(return_value=False))
    monkeypatch.setattr(stage,'determine_stage_battle_result',Mock(return_value='loss'))
    duration,timing=stage.determine_stage_attempt_duration,stage.generate_stage_attempt_timing
    fixed=SimpleNamespace(randint=lambda low,high:low)
    monkeypatch.setattr(stage,'determine_stage_attempt_duration',Mock(return_value=60))
    monkeypatch.setattr(stage,'generate_stage_attempt_timing',lambda **kw:timing(**{**kw,'rng':fixed}))
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(side_effect=['immediate_retry','immediate_retry','session_end']))
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=0))
    monkeypatch.setattr(owner,'generate_and_save_daily_growth_action_with_connection',Mock(return_value=None))
    monkeypatch.setattr(owner,'generate_and_save_gacha_pull_results_with_connection',Mock(return_value=None))
    cs=Mock(return_value=True)
    monkeypatch.setattr(owner,'should_generate_incident_a_cs',cs)
    seen=[]
    observe=owner._observe_analysis_incident_a
    def watch(*args):
        value=observe(*args);seen.append((args[1],value));return value
    monkeypatch.setattr(owner,'_observe_analysis_incident_a',watch)
    return SimpleNamespace(context=context,at=at,sessions=sessions,cs=cs,seen=seen,
                           run=lambda:owner.generate_and_save_user_analysis_period(**context.arguments))


@pytest.mark.parametrize('positive',[True,False])
def test_actual_second_affected_loss_checks_cs_once_and_shortens_only_at_selected_exit(episode,positive):
    g=episode;g.cs.return_value=positive
    g.run()
    assert g.cs.call_count==1
    with engine.connect() as c:
        uid=g.context.user_id
        attempts=c.execute(text('SELECT a.* FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid ORDER BY a.ended_at'),dict(uid=uid)).mappings().all()
        assert len(attempts)==3
        ended=c.execute(text('SELECT ended_at FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),dict(uid=uid,at=g.at)).scalar_one()
        assert ended==attempts[-1]['ended_at']<g.at+timedelta(minutes=30)
        tickets=c.execute(text('SELECT * FROM ops.cs_tickets WHERE user_id=:uid'),dict(uid=uid)).mappings().all()
        assert len(tickets)==int(positive)
        if positive:
            assert tickets[0]['category']=='difficulty' and tickets[0]['created_at']==attempts[1]['ended_at']
            assert tickets[0]['related_stage_id']==4 and tickets[0]['related_crash_event_id'] is None
        state=g.seen[-1][0]
        assert state.difficulty_day_penalties[g.at.date()]=={'incident_a':8,'three_losses':7}
        assert_ledger(c,uid)


@pytest.mark.parametrize('offset',[180,181])
def test_terminal_mission_at_t_is_paid_and_future_mission_stays_started(episode,monkeypatch,offset):
    g=episode
    # Three fixed minimum battles are 60 seconds each; the terminal loss is T.
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',reward_gold=1000)))
    monkeypatch.setattr(owner,'generate_daily_mission_completed_at',lambda **kw:g.at+timedelta(seconds=offset))
    g.run()
    with engine.connect() as c:
        row=c.execute(text('SELECT status,reward_gold,completed_at FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).one()
        if offset==180:
            assert row==('completed',1000,g.at+timedelta(seconds=180))
        else:
            assert row==('started',0,None)
        assert_ledger(c,g.context.user_id)


def test_cs_insert_failure_rolls_back_owner(episode,monkeypatch):
    from sqlalchemy.exc import DBAPIError
    def fail(*args):args[0].execute(text('SELECT incident_a_injected_missing_column'))
    monkeypatch.setattr(owner,'save_incident_a_difficulty_cs',fail)
    with engine.connect() as c:before=canonical_state(c,episode.context.user_id)
    with pytest.raises(DBAPIError):episode.run()
    with engine.connect() as c:assert canonical_state(c,episode.context.user_id)==before


@pytest.mark.parametrize('control',['before','other_stage','win'])
def test_unaffected_records_skip_incident_cs_but_apply_general_selected_exit(episode,monkeypatch,control):
    g=episode
    if control=='before':
        g.at-=timedelta(days=1);g.sessions[:]=[record(g.context,g.at)]
    if control=='other_stage':monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=3))
    if control=='win':monkeypatch.setattr(stage,'determine_stage_battle_result',Mock(return_value='win'))
    g.run()
    assert not g.cs.called and not g.seen[-1][0].difficulty_day_penalties
    with engine.connect() as c:
        assert c.execute(text('SELECT ended_at FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),dict(uid=g.context.user_id,at=g.at)).scalar_one()==g.at+timedelta(minutes=30 if control=='win' else 3)


@pytest.mark.parametrize('separate_days',[False,True])
def test_threshold_accumulates_across_sessions_and_dates_without_redrawing(episode,monkeypatch,separate_days):
    g=episode
    g.sessions[:]=[record(g.context,g.at+(timedelta(days=i) if separate_days else timedelta(hours=i))) for i in range(3)]
    monkeypatch.setattr(stage,'determine_stage_attempt_count',Mock(return_value=1))
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='immediate_retry'))
    g.run()
    assert g.cs.call_count==1
    with engine.connect() as c:
        created=c.execute(text("SELECT created_at FROM ops.cs_tickets WHERE user_id=:uid AND category='difficulty'"),dict(uid=g.context.user_id)).scalar_one()
        assert created==g.sessions[1]['started_at']+timedelta(seconds=60)
    state=g.seen[-1][0]
    assert all(p['incident_a']==8 and 'three_losses' not in p for p in state.difficulty_day_penalties.values())
    if separate_days:
        assert g.seen[-1][1]['long_stay']  # 실제 9/27 및 9/29 기록으로만 2일 확인.


def test_nonconsecutive_affected_losses_still_reach_cs_threshold(episode,monkeypatch):
    g=episode
    monkeypatch.setattr(stage,'determine_stage_battle_result',Mock(side_effect=['loss','win','loss']))
    g.run()
    assert g.cs.call_count==1 and g.seen[-1][1]['affected_losses']==2


def test_duplicate_cs_storage_is_idempotent_and_rejects_third_loss(episode):
    from src.repositories.incident_a_repository import save_incident_a_difficulty_cs
    g=episode;g.run()
    with engine.begin() as c:
        rule=owner.fetch_crash_incident_rule(c,'stage_1_4_difficulty_spike')
        attempts=c.execute(text('SELECT a.stage_attempt_id,a.ended_at FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid ORDER BY a.ended_at'),dict(uid=g.context.user_id)).all()
        existing=c.execute(text('SELECT cs_ticket_id FROM ops.cs_tickets WHERE user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()
        assert save_incident_a_difficulty_cs(c,g.context.user_id,attempts[1][0],rule,attempts[1][1])==existing
        with pytest.raises(ValueError,match='second incident'):
            save_incident_a_difficulty_cs(c,g.context.user_id,attempts[2][0],rule,attempts[2][1])


def test_daily_long_stay_growth_bonus_only_after_observed_fifth_loss(episode,monkeypatch):
    g=episode
    g.sessions[:]=[record(g.context,g.at+timedelta(hours=i)) for i in range(2)]
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='immediate_retry'))
    refresh=owner._refresh_daily_event_plan
    def last_growth(c,state,day,sessions,*args,**kwargs):
        refresh(c,state,day,sessions,*args,**kwargs)
        if day==g.at.date() and len(sessions)==2 and sessions[0].session_id is None:
            state.event_plans[day].growth_session=sessions[-1]
    monkeypatch.setattr(owner,'_refresh_daily_event_plan',last_growth)
    growth=Mock(return_value=None)
    monkeypatch.setattr(owner,'generate_and_save_daily_growth_action_with_connection',growth)
    g.run()
    assert g.seen[3][1]['long_stay'] is False and g.seen[4][1]['long_stay'] is True
    assert growth.call_count==1 and growth.call_args.kwargs['is_long_stay'] is True
    assert g.seen[-1][0].difficulty_day_penalties[g.at.date()]=={'incident_a':8,'three_losses':7,'long_stay':8}


def test_failure_after_terminal_payment_and_session_update_rolls_back_everything(episode,monkeypatch):
    from sqlalchemy.exc import DBAPIError
    g=episode
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',account_exp=50)))
    monkeypatch.setattr(owner,'generate_daily_mission_completed_at',lambda **kw:g.at+timedelta(seconds=180))
    def fail(connection,*args,**kwargs):connection.execute(text('SELECT incident_a_missing_after_session_close'))
    monkeypatch.setattr(owner,'_close_incremental_stage_records',fail)
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises(DBAPIError):g.run()
    with engine.connect() as c:
        assert canonical_state(c,g.context.user_id)==before
        assert c.execute(text('SELECT count(*) FROM ops.cs_tickets WHERE user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()==0


def test_midnight_exit_never_creates_next_date_participation_from_zero_activity(episode,monkeypatch):
    g=episode;g.at=g.at.replace(hour=23,minute=57)
    g.sessions[:]=[record(g.context,g.at,30)]
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('started')))
    g.run()
    with engine.connect() as c:
        assert c.execute(text('SELECT mission_date,status FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).all()==[(g.at.date(),'started')]
        end=c.execute(text('SELECT ended_at FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),dict(uid=g.context.user_id,at=g.at)).scalar_one()
        assert end==g.at+timedelta(seconds=180) and end.hour==end.minute==end.second==0


@pytest.mark.parametrize('profile,probability,streak_penalty',[
    ('light',.05,12),('normal',.08,7),('hardcore',.10,3),('churn_risk',.12,20)])
def test_real_owner_uses_profile_cs_and_extra_churn_penalties(episode,profile,probability,streak_penalty):
    from dataclasses import replace
    g=episode
    g.context.arguments['user_profile']=replace(g.context.arguments['user_profile'],player_type=profile)
    with engine.begin() as c:c.execute(text('UPDATE simulation.user_profiles SET player_type=:p WHERE user_id=:uid'),dict(p=profile,uid=g.context.user_id))
    g.run()
    assert g.cs.call_count==1 and g.cs.call_args.args[-1]==probability
    assert g.seen[-1][0].difficulty_day_penalties[g.at.date()]=={
        'incident_a':18 if profile=='churn_risk' else 8,'three_losses':streak_penalty}


@pytest.mark.parametrize('seed',[7,1729])
def test_unaffected_owner_preserves_database_and_main_rng_exactly(episode,monkeypatch,seed):
    from contextlib import contextmanager
    from dataclasses import replace
    import random
    g=episode
    monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=3))
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='immediate_retry'))
    g.context.arguments['user_profile']=replace(g.context.arguments['user_profile'],random_seed=seed)
    snapshots=[];streams=[];actual_random=random.Random
    @contextmanager
    def rollback_owner():
        with engine.connect() as c:
            tx=c.begin()
            try:
                yield c
                c.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                snapshots.append(canonical_state(c,g.context.user_id))
            finally:tx.rollback()
    def rng(value):
        stream=actual_random(value);streams.append(stream);return stream
    monkeypatch.setattr(owner,'engine',SimpleNamespace(begin=rollback_owner))
    monkeypatch.setattr(owner.random,'Random',rng)
    g.run()
    monkeypatch.setattr(owner,'_observe_analysis_incident_a',lambda *args:None)
    g.run()
    assert snapshots[0]==snapshots[1] and streams[0].getstate()==streams[1].getstate()
    assert not g.cs.called


def test_terminal_payment_is_preserved_and_future_payment_is_cancelled(episode,monkeypatch):
    from src.services import payment_service
    from test_analysis_period_payment_postgres import set_payer
    g=episode;set_payer(g.context,'high')
    monkeypatch.setattr(owner,'determine_period_payment_budget',Mock(return_value=3))
    monkeypatch.setattr(owner,'should_generate_additional_refund',lambda *args:False)
    monkeypatch.setattr(payment_service,'select_payment_product_type',lambda **kwargs:'diamond')
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:
        [(g.at+timedelta(seconds=s),kw['session_timing'][2]) for s in (0,180,181)])
    results=[];finalize=owner._finalize_analysis_timeline
    def capture(**kwargs):
        value=finalize(**kwargs);results.append(value);return value
    monkeypatch.setattr(owner,'_finalize_analysis_timeline',capture)
    g.run()
    with engine.connect() as c:
        assert c.execute(text('SELECT paid_at FROM ops.payments WHERE user_id=:uid ORDER BY paid_at'),dict(uid=g.context.user_id)).scalars().all()==[g.at,g.at+timedelta(seconds=180)]
        assert [p.paid_at for p in results[0].cancelled_payments]==[g.at+timedelta(seconds=181)]
        assert_ledger(c,g.context.user_id)


def test_selected_exit_at_original_end_preserves_already_due_daily_actions(episode):
    g=episode
    g.sessions[:]=[record(g.context,g.at,3)]  # 원래 종료와 실제 세 번째 패배 T가 같다.
    g.run()
    assert owner.generate_and_save_daily_growth_action_with_connection.call_count==1
    assert owner.generate_and_save_gacha_pull_results_with_connection.call_count==1


@pytest.mark.parametrize('second', [0,1])
def test_e1_exit_at_last_valid_second_or_beyond_barrier_keeps_period_missions(episode,monkeypatch,second):
    from datetime import time
    g=episode
    h=datetime.combine(g.context.arguments['end_date']+timedelta(days=1),time.min,tzinfo=GAME_TIMEZONE)
    g.at=h-timedelta(seconds=181-second);g.sessions[:]=[record(g.context,g.at,30)]
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('started')))
    g.run()
    with engine.connect() as c:
        missions=c.execute(text('SELECT mission_date,status FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).all()
        assert missions==[(g.at.date(),'started')]
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('inside',['required','additional'],indirect=True)
@pytest.mark.parametrize('affected',[True,False],ids=['incident-a','general'])
@pytest.mark.parametrize('bonus',[(1000,0,0),(0,10,0),(0,0,50)])
@pytest.mark.parametrize('offset',[60,61])
def test_natural_exit_d2_refund_preserves_equal_mission_and_cancels_future(inside,monkeypatch,bonus,offset,affected):
    from src.repositories.incident_repository import fetch_crash_incident_rule
    from test_analysis_mission_crash_economy_postgres import positive_mission
    g=inside;g.context.arguments['mission_policy_enabled']=True;g.current_payments=False
    g.second=g.candidate-timedelta(seconds=60)
    g.rows[1]=record(g.context,g.second,20)
    with engine.begin() as c:c.execute(text('UPDATE ops.users SET current_stage_id=4 WHERE user_id=:uid'),dict(uid=g.context.user_id))
    def rules(c,code):
        rule=fetch_crash_incident_rule(c,code)
        return rule if code=='stage_1_4_difficulty_spike' else {**rule,'starts_at':datetime(2027,1,1,tzinfo=GAME_TIMEZONE)}
    monkeypatch.setattr(owner,'fetch_crash_incident_rule',rules)
    monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=4 if affected else 3))
    # The funding Session remains below a full battle; the second has one 60s battle.
    duration=stage.determine_stage_attempt_duration
    monkeypatch.setattr(stage,'determine_stage_attempt_duration',lambda **kw:60 if kw['user_power'] else duration(**kw))
    g.rows[0]['ended_at']=g.start+timedelta(seconds=30)
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='session_end'))
    monkeypatch.setattr(owner,'plan_mission_decision',Mock(return_value=MissionDecision('completed',*bonus)))
    complete=owner._complete_analysis_refund_if_due
    positive_mission(g,monkeypatch,offset)
    monkeypatch.setattr(owner,'_complete_analysis_refund_if_due',complete)
    g.run()
    with engine.connect() as c:
        end=c.execute(text('SELECT ended_at FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),dict(uid=g.context.user_id,at=g.second)).scalar_one()
        assert end==g.candidate
        mission=c.execute(text('SELECT status,completed_at,reward_gold,reward_material,account_exp FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=g.context.user_id)).one()
        assert mission==(('completed',end,*bonus) if offset==60 else ('started',None,0,0,0))
        runtime=g.seen.states[0].economic_runtime
        assert g.outcomes==['completed'], (runtime.blocked_completion_sequences,runtime.wait_reason)
        assert_ledger(c,g.context.user_id)
