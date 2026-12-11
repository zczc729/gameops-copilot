"""Actual completed Stage prefixes and the real general-login owner boundary."""
from dataclasses import replace
from datetime import datetime,timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage,session_generator as sessions
from src.repositories.general_login_repository import fetch_previous_day_login_experience as facts
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context,record,canonical_state,assert_ledger
from test_incident_a_behavior_postgres import episode


def at(day,hour=13):
    return datetime(2026,9,day,hour,tzinfo=GAME_TIMEZONE)


def save_session(c,g,start,outcomes,stage_id=4,spacing=60):
    row = record(g,start,max(1,(spacing*len(outcomes)+60)//60))
    sid = c.execute(text('''INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
        VALUES(:user_id,:game_version_id,:platform,:started_at,:ended_at,:end_reason) RETURNING session_id'''),row).scalar_one()
    ids=[]
    for index,result in enumerate(outcomes):
        begin=start+timedelta(seconds=index*spacing)
        n = c.execute(text('''SELECT count(*)+1 FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid AND a.stage_id=:stage'''),dict(uid=g.user_id,stage=stage_id)).scalar_one()
        cost = c.execute(text('''SELECT CASE WHEN :result='interrupted' OR NOT EXISTS(
            SELECT 1 FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid AND a.stage_id=:stage AND a.result='win' AND a.ended_at<=:at)
            THEN 0 ELSE retry_stamina_cost END FROM ops.stages WHERE stage_id=:stage'''),
            dict(uid=g.user_id,stage=stage_id,result=result,at=begin)).scalar_one()
        aid = c.execute(text('''INSERT INTO ops.stage_attempts(session_id,stage_id,attempted_at,ended_at,result,
            user_power_snapshot,recommended_power_snapshot,is_first_attempt,attempt_number,stamina_spent)
            VALUES(:sid,:stage,:at,:end,:result,900,900,:first,:n,:cost) RETURNING stage_attempt_id'''),
            dict(sid=sid,stage=stage_id,at=begin,end=begin+timedelta(seconds=30),result=result,first=n==1,n=n,cost=cost)).scalar_one()
        c.execute(text('''INSERT INTO ops.stage_party_members(stage_attempt_id,slot_number,user_character_id,
            character_power_snapshot) SELECT :aid,row_number() OVER(ORDER BY user_character_id),user_character_id,300
            FROM ops.user_characters WHERE user_id=:uid'''),dict(aid=aid,uid=g.user_id))
        ids.append(aid)
    return ids


@pytest.mark.parametrize('outcomes,expected', [(['loss','loss','loss'],3),
    (['loss','loss','win','loss'],2),(['loss','loss','interrupted','loss'],2)])
def test_real_session_streak_resets_on_win_or_interruption(context,outcomes,expected):
    with engine.begin() as c:
        save_session(c,context,at(21),outcomes)
        f=facts(c,context.user_id,at(22).date())
        assert f['max_loss_streak']==expected
        assert bool(f['three_loss_experiences']) is (expected>=3)


def test_session_boundary_resets_and_later_or_other_user_rows_cannot_qualify(context):
    with engine.begin() as c:
        save_session(c,context,at(21),['loss','loss'])
        save_session(c,context,at(21,18),['loss'])
        save_session(c,context,at(22),['loss']*3)
        other=type('Owner',(),dict(user_id=context.other_id,arguments=context.arguments))()
        save_session(c,other,at(21),['loss']*5)
        f=facts(c,context.user_id,at(22).date())
        assert f['max_loss_streak']==2 and f['losses']==3 and not f['long_stay']


def test_same_session_carries_earlier_losses_across_midnight_but_qualification_has_actual_date(context):
    with engine.begin() as c:
        save_session(c,context,at(20,23).replace(minute=58),['loss']*3)
        before=facts(c,context.user_id,at(21).date())
        after=facts(c,context.user_id,at(22).date())
        assert before['max_loss_streak']==2 and not before['three_loss_experiences']
        assert after['max_loss_streak']==3 and len(after['three_loss_experiences'])==1


def test_long_stay_five_loss_experience_survives_same_day_clear_then_resets(context):
    with engine.begin() as c:
        first=save_session(c,context,at(21),['loss']*5+['win'])
        f=facts(c,context.user_id,at(22).date())
        assert f['long_stay'] and f['long_stay_experiences'][0]['stage_attempt_id']==first[4]
        save_session(c,context,at(22),['loss'])
        f=facts(c,context.user_id,at(23).date())
        assert not f['long_stay'] and f['losses']==1
        save_session(c,context,at(23),['loss']*4)
        assert facts(c,context.user_id,at(24).date())['long_stay']


@pytest.mark.parametrize('day,expected',[(22,False),(23,True)])
def test_long_stay_actual_known_uncleared_dates_and_no_activity_day(context,day,expected):
    with engine.begin() as c:
        save_session(c,context,at(21),['loss'])
        # The user's much older signup/current stage does not backdate residence.
        empty=facts(c,context.user_id,at(23).date())
        assert empty['attempts']==0 and not empty['long_stay']
        save_session(c,context,at(day,18),['loss'])
        assert facts(c,context.user_id,at(day+1).date())['long_stay'] is expected


def test_multiple_stages_and_clear_on_first_yesterday_attempt_use_prefix_only(context):
    with engine.begin() as c:
        save_session(c,context,at(21),['loss'],stage_id=3)
        save_session(c,context,at(21,18),['loss'],stage_id=4)
        save_session(c,context,at(23),['win'],stage_id=3)
        save_session(c,context,at(23,18),['loss'],stage_id=4)
        f=facts(c,context.user_id,at(24).date())
        assert {e['stage_id'] for e in f['long_stay_experiences']}=={3,4}
        save_session(c,context,at(24),['win'],stage_id=4)
        assert len(facts(c,context.user_id,at(24).date())['long_stay_experiences'])==2


@pytest.fixture
def controlled_owner(context,monkeypatch):
    g=context
    with engine.begin() as c:c.execute(text('UPDATE ops.users SET current_stage_id=1 WHERE user_id=:uid'),dict(uid=g.user_id))
    g.arguments.update(start_date=at(25).date(),end_date=at(27).date(),mission_policy_enabled=True)
    monkeypatch.setattr(sessions,'determine_session_count',Mock(return_value=1))
    def timing(day,profile,rng,**kw):
        start=datetime.combine(day,datetime.min.time(),tzinfo=GAME_TIMEZONE)+timedelta(hours=13)
        return start,start+timedelta(minutes=30),30
    monkeypatch.setattr(sessions,'generate_session_timing',timing)
    monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=1))
    monkeypatch.setattr(stage,'determine_stage_attempt_count',Mock(return_value=3))
    monkeypatch.setattr(stage,'determine_stage_attempt_duration',Mock(return_value=60))
    monkeypatch.setattr(stage,'should_generate_crash',Mock(return_value=False))
    monkeypatch.setattr(stage,'determine_stage_battle_result',Mock(return_value='loss'))
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='immediate_retry'))
    monkeypatch.setattr(owner,'generate_and_save_daily_growth_action_with_connection',Mock(return_value=None))
    monkeypatch.setattr(owner,'generate_and_save_gacha_pull_results_with_connection',Mock(return_value=None))
    g.decisions=[]
    generate=owner._generate_daily_analysis_sessions
    def watch(ctx,state,day,reconnections):
        records=generate(ctx,state,day,reconnections)
        if day in state.general_login_decisions:g.decisions.append(state.general_login_decisions[day])
        after=ctx.rng.getstate()
        assert generate(ctx,state,day,reconnections)==records
        assert ctx.rng.getstate()==after
        return records
    monkeypatch.setattr(owner,'_generate_daily_analysis_sessions',watch)
    return g


@pytest.mark.parametrize('profile,base,penalty',[('light',.60,12),('normal',.82,7),('hardcore',.96,3),('churn_risk',.50,20)])
def test_real_owner_uses_previous_day_once_and_negative_date_can_return_next_day(controlled_owner,monkeypatch,profile,base,penalty):
    g=controlled_owner
    g.arguments['user_profile']=replace(g.arguments['user_profile'],player_type=profile,login_probability=base)
    with engine.begin() as c:c.execute(text('UPDATE simulation.user_profiles SET player_type=:p,login_probability=:b WHERE user_id=:uid'),dict(p=profile,b=base,uid=g.user_id))
    outcomes=iter([True,False,True]);draws=[]
    def login(p,rng):
        draws.append(p);rng.random();return next(outcomes)
    monkeypatch.setattr(sessions,'should_login',login)
    owner.generate_and_save_user_analysis_period(**g.arguments)
    assert draws==pytest.approx([base,base-penalty/100,base])
    assert [d.is_login for d in g.decisions]==[True,False,True]
    assert g.decisions[1].facts['losses']==3 and g.decisions[1].general_penalties['long_stay']==0
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM ops.sessions WHERE user_id=:uid AND (started_at AT TIME ZONE 'Asia/Seoul')::date='2026-09-26'"),dict(uid=g.user_id)).scalar_one()==0
        assert_ledger(c,g.user_id)


def test_real_owner_crash_skip_overrides_general_five_percent_floor(controlled_owner,monkeypatch):
    g=controlled_owner;draws=[]
    monkeypatch.setattr(sessions,'should_login',lambda p,rng:draws.append(p) or rng.random()<1)
    monkeypatch.setattr(stage,'should_generate_crash',Mock(side_effect=[True]+[False]*100))
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='skip_next_day'))
    owner.generate_and_save_user_analysis_period(**g.arguments)
    assert len(draws)==2 and [d.is_login for d in g.decisions]==[True,False,True]
    assert g.decisions[1].probability==g.decisions[1].crash_probability==0
    with engine.connect() as c:assert_ledger(c,g.user_id)


def test_general_query_error_rolls_back_the_whole_user_after_actual_prior_day_writes(controlled_owner,monkeypatch):
    g=controlled_owner
    monkeypatch.setattr(sessions,'should_login',lambda p,rng:rng.random()<1)
    prepare=owner.prepare_general_login_decision_with_connection
    def fail(*args):
        if args[2]==at(26).date():
            assert args[0].execute(text('SELECT count(*) FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid'),dict(uid=g.user_id)).scalar_one()==3
            raise RuntimeError('general lookup failure')
        return prepare(*args)
    monkeypatch.setattr(owner,'prepare_general_login_decision_with_connection',fail)
    with engine.connect() as c:before=canonical_state(c,g.user_id)
    with pytest.raises(RuntimeError,match='general lookup failure'):owner.generate_and_save_user_analysis_period(**g.arguments)
    with engine.connect() as c:assert canonical_state(c,g.user_id)==before


def test_actual_a_and_general_three_losses_are_the_same_cause(episode):
    g=episode;g.run()
    state=g.seen[-1][0]
    d=state.general_login_decisions[g.at.date()+timedelta(days=1)]
    assert d.general_penalties['three_losses']==d.incident_penalties['three_losses']==7
    assert d.combined_penalties['three_losses']==7 and d.combined_penalties['incident_a']==8
    assert d.probability==pytest.approx(.67)


@pytest.mark.parametrize('clear_after',[False,True])
def test_real_owner_long_stay_remains_one_penalty_even_after_a_later_clear(controlled_owner,monkeypatch,clear_after):
    g=controlled_owner;g.arguments['end_date']=at(26).date()
    monkeypatch.setattr(stage,'determine_stage_attempt_count',Mock(return_value=6 if clear_after else 5))
    if clear_after:monkeypatch.setattr(stage,'determine_stage_battle_result',Mock(side_effect=['loss']*5+['win']))
    outcomes=iter([True,False])
    monkeypatch.setattr(sessions,'should_login',lambda p,rng:rng.random()>=0 and next(outcomes))
    owner.generate_and_save_user_analysis_period(**g.arguments)
    d=g.decisions[1]
    assert d.facts['losses']==5 and d.facts['long_stay']
    assert d.general_penalties==dict(three_losses=7,long_stay=8)
    assert d.probability==pytest.approx(.67)
    with engine.connect() as c:assert_ledger(c,g.user_id)


@pytest.mark.parametrize('profile,base,losses,expected',[('normal',.82,3,.63),('churn_risk',.50,5,.05)])
def test_actual_crash_max_adds_once_to_general_causes_and_keeps_floor(controlled_owner,monkeypatch,profile,base,losses,expected):
    g=controlled_owner
    g.arguments['user_profile']=replace(g.arguments['user_profile'],player_type=profile,login_probability=base)
    with engine.begin() as c:c.execute(text('UPDATE simulation.user_profiles SET player_type=:p,login_probability=:b WHERE user_id=:uid'),dict(p=profile,b=base,uid=g.user_id))
    monkeypatch.setattr(stage,'determine_stage_attempt_count',Mock(return_value=losses+1))
    monkeypatch.setattr(stage,'should_generate_crash',Mock(side_effect=[False]*losses+[True]+[False]*100))
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='stop_playing_same_day'))
    outcomes=iter([True,False,True]);draws=[]
    def draw(p,rng):draws.append(p);rng.random();return next(outcomes)
    monkeypatch.setattr(sessions,'should_login',draw)
    owner.generate_and_save_user_analysis_period(**g.arguments)
    assert draws==pytest.approx([base,expected,base])
    d=g.decisions[1]
    assert d.facts['losses']==losses and d.crash_probability==pytest.approx(base-.12)
    assert d.combined_penalties['three_losses']==(20 if profile=='churn_risk' else 7)
    with engine.connect() as c:assert_ledger(c,g.user_id)


def test_actual_general_policy_reproduces_owner_data_and_rng_without_rewriting_rows(controlled_owner,monkeypatch):
    from contextlib import contextmanager
    from random import Random
    from types import SimpleNamespace
    g=controlled_owner
    g.arguments['user_profile']=replace(g.arguments['user_profile'],random_seed=7)
    snapshots=[];rngs=[]
    @contextmanager
    def run():
        with engine.connect() as c:
            transaction=c.begin()
            try:
                yield c
                c.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                snapshots.append(canonical_state(c,g.user_id))
            finally:
                transaction.rollback()
    def factory(seed):
        rng=Random(seed);rngs.append(rng);return rng
    monkeypatch.setattr(owner,'engine',SimpleNamespace(begin=run))
    monkeypatch.setattr(owner,'random',SimpleNamespace(Random=factory))
    for _ in range(2):owner.generate_and_save_user_analysis_period(**g.arguments)
    assert snapshots[0]==snapshots[1] and rngs[0].getstate()==rngs[1].getstate()
    assert len(g.decisions)==6
    assert [(d.probability,d.is_login,d.combined_penalties) for d in g.decisions[:3]]==[
        (d.probability,d.is_login,d.combined_penalties) for d in g.decisions[3:]]
