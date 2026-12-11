"""Actual owner order, daily cache, settled input, cutoffs and user rollback."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, time, timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.services import data_generation_service as owner, free_gacha_service as free, gacha_service, payment_service
from test_analysis_period_payment_postgres import context, record, assert_ledger, canonical_state, set_payer
from test_incident_a_behavior_postgres import episode
from test_general_session_end_postgres import general
from test_diamond_gacha_owner_postgres import scene, fund, pulls


@pytest.fixture
def free_scene(scene,monkeypatch):
    g=scene;g.free_trial=Mock(return_value=True);g.seen_free=[]
    monkeypatch.setattr(free,'should_use_free_gacha',g.free_trial)
    attempt=owner._try_analysis_free_gacha
    def trying(c,state,session):
        rng=c.rng.getstate();connection=c.connection
        before=connection.execute(text('SELECT resource_type,balance,updated_at FROM ops.user_resources WHERE user_id=:uid ORDER BY 1'),dict(uid=c.user_profile.user_id)).all()
        n=connection.execute(text('SELECT count(*) FROM ops.resource_transactions WHERE user_id=:uid'),dict(uid=c.user_profile.user_id)).scalar_one()
        runtime=state.economic_runtime
        if runtime is not None and runtime.active_session is session:
            assert runtime.input_closed and runtime.timeline_cursor.phase.value=='finalized'
            assert runtime.same_time_batch is None or runtime.same_time_batch.finished
        value=attempt(c,state,session)
        assert c.rng.getstate()==rng
        assert connection.execute(text('SELECT resource_type,balance,updated_at FROM ops.user_resources WHERE user_id=:uid ORDER BY 1'),dict(uid=c.user_profile.user_id)).all()==before
        assert connection.execute(text('SELECT count(*) FROM ops.resource_transactions WHERE user_id=:uid'),dict(uid=c.user_profile.user_id)).scalar_one()==n
        g.seen_free.append((session,value,state))
        return value
    monkeypatch.setattr(owner,'_try_analysis_free_gacha',trying)
    return g


def real_ticket_first(g,monkeypatch):
    monkeypatch.setattr(owner,'generate_and_save_gacha_pull_results_with_connection',gacha_service.generate_and_save_gacha_pull_results_with_connection)
    monkeypatch.setattr(gacha_service,'determine_gacha_pull_count',Mock(return_value=1))
    refresh=owner._refresh_daily_event_plan
    def first(c,state,day,sessions,*args,**kw):
        refresh(c,state,day,sessions,*args,**kw)
        if day==g.at.date() and not state.event_plans[day].gacha_processed and sessions:
            state.event_plans[day].gacha_session=sessions[0]
    monkeypatch.setattr(owner,'_refresh_daily_event_plan',first)


@pytest.mark.parametrize('selected',[False,True])
def test_real_owner_ticket_diamond_free_order_and_once_per_day(free_scene,monkeypatch,selected):
    g=free_scene;fund(g);g.free_trial.return_value=selected;real_ticket_first(g,monkeypatch)
    g.run()
    assert g.free_trial.call_count==g.trial.call_count==1
    with engine.connect() as c:
        rows=pulls(c,g)
        assert [r['cost_resource_type'] for r in rows]==(['gacha_ticket','diamond','free'] if selected else ['gacha_ticket','diamond'])
        assert all(r['session_id']==rows[0]['session_id'] and r['pulled_at']==g.at+timedelta(minutes=30) for r in rows)
        assert c.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=g.context.user_id)).scalar_one()==200
        assert_ledger(c,g.context.user_id)
    state=g.seen_free[-1][2]
    assert len(state.free_gacha_decisions)==len(state.diamond_gacha_decisions)==1


def test_unfunded_owner_still_generates_free_after_no_ticket_or_diamond(free_scene):
    g=free_scene;g.run()
    assert g.free_trial.call_count==1 and not g.trial.called
    with engine.connect() as c:
        row,=pulls(c,g)
        assert row['cost_resource_type']=='free' and row['cost_amount']==0
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('prior',['ticket','diamond'])
def test_prior_actual_summon_exhaustion_is_seen_before_free_trial(free_scene,monkeypatch,prior):
    g=free_scene
    with engine.begin() as c:
        c.execute(text('''INSERT INTO ops.user_characters(user_id,character_id,acquired_at,acquisition_source,breakthrough_level,power_contribution)
            SELECT :uid,ch.character_id,ch.released_at,'historical',0,300 FROM ops.characters ch
            WHERE NOT EXISTS(SELECT 1 FROM ops.user_characters u WHERE u.user_id=:uid AND u.character_id=ch.character_id)'''),dict(uid=g.context.user_id))
        c.execute(text('UPDATE ops.user_characters SET breakthrough_level=CASE WHEN character_id=1 THEN 5 WHEN character_id=8 THEN 0 ELSE 6 END WHERE user_id=:uid'),dict(uid=g.context.user_id))
    monkeypatch.setattr('src.generators.gacha_generator.select_gacha_character_id',lambda **kw:1)
    if prior=='ticket':real_ticket_first(g,monkeypatch)
    else:fund(g,100)
    g.run()
    assert not g.free_trial.called and not g.seen_free[-1][2].free_gacha_decisions
    with engine.connect() as c:
        rows=pulls(c,g)
        assert len(rows)==1 and rows[0]['cost_resource_type']==('gacha_ticket' if prior=='ticket' else 'diamond')
        assert c.execute(text('SELECT breakthrough_level FROM ops.user_characters WHERE user_id=:uid AND character_id=1'),dict(uid=g.context.user_id)).scalar_one()==6
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('affected',[False,True])
def test_early_exit_cancels_future_free_and_later_same_date_can_first_trial(free_scene,monkeypatch,affected):
    g=free_scene
    monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=4 if affected else 3))
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(side_effect=['session_end','immediate_retry','immediate_retry','immediate_retry']))
    g.run()
    assert g.free_trial.call_count==1 and g.seen_free[0][1] is None
    with engine.connect() as c:
        row,=pulls(c,g)
        assert row['pulled_at']==g.later+timedelta(minutes=30)
        assert c.execute(text('SELECT ended_at FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),dict(uid=g.context.user_id,at=g.at)).scalar_one()==g.at+timedelta(seconds=60)
        assert_ledger(c,g.context.user_id)


def test_original_end_equal_actual_loss_t_keeps_free_opportunity(free_scene,monkeypatch):
    g=free_scene;g.sessions[:]=[record(g.context,g.at,3)]
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(side_effect=['immediate_retry','immediate_retry','session_end']))
    g.run()
    with engine.connect() as c:
        row,=pulls(c,g)
        assert row['cost_resource_type']=='free' and row['pulled_at']==g.at+timedelta(minutes=3)
        assert_ledger(c,g.context.user_id)


def test_crash_never_trials_free_from_cancelled_future_opportunity(free_scene,monkeypatch):
    g=free_scene
    monkeypatch.setattr(stage,'should_generate_crash',Mock(return_value=True))
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='stop_playing_same_day'))
    g.run()
    assert not g.free_trial.called
    with engine.connect() as c:assert not pulls(c,g)


@pytest.mark.parametrize('boundary',['midnight','after-midnight','e1-before','e1-at'])
def test_actual_date_activity_and_e1_preserve_existing_boundaries(free_scene,boundary):
    g=free_scene
    if boundary.startswith('e1'):
        h=datetime.combine(g.context.arguments['end_date']+timedelta(days=1),time.min,tzinfo=GAME_TIMEZONE)
        g.at=h-timedelta(seconds=181 if boundary=='e1-before' else 180)
    else:g.at=g.at.replace(hour=23,minute=57)
    g.sessions[:]=[record(g.context,g.at,4 if boundary=='after-midnight' else 3)]
    g.run()
    expected=boundary in ('after-midnight','e1-before')
    assert g.free_trial.call_count==int(expected)
    with engine.connect() as c:
        rows=pulls(c,g);assert len(rows)==int(expected)
        if rows:assert rows[0]['pulled_at']==g.at+timedelta(minutes=4 if boundary=='after-midnight' else 3)
        assert_ledger(c,g.context.user_id)


def test_free_store_failure_rolls_back_actual_payment_and_prior_paid_pulls(free_scene,monkeypatch):
    g=free_scene;set_payer(g.context,'low');real_ticket_first(g,monkeypatch)
    monkeypatch.setattr(owner,'determine_period_payment_budget',Mock(return_value=1))
    monkeypatch.setattr(owner,'should_generate_additional_refund',lambda *args:False)
    monkeypatch.setattr(payment_service,'select_payment_product_type',lambda **kw:'diamond')
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:
        [(kw['session_timing'][1],kw['session_timing'][2])] if kw['session_timing'][0]==g.at else [])
    save=free.save_gacha_pull_results
    def failure(**kw):
        value=save(**kw)
        kw['connection'].execute(text('SELECT free_owner_injected_failure_after_paid_and_free'))
        return value
    monkeypatch.setattr(free,'save_gacha_pull_results',failure)
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises(DBAPIError):g.run()
    with engine.connect() as c:
        assert canonical_state(c,g.context.user_id)==before and not pulls(c,g)
        assert c.execute(text('SELECT count(*) FROM ops.payments WHERE user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()==0


def test_unfinalized_existing_economy_failure_prevents_free_and_rolls_back(free_scene,monkeypatch):
    g=free_scene
    def failure(**kw):raise RuntimeError('existing input not finalized')
    monkeypatch.setattr(owner,'_finalize_analysis_timeline',failure)
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises(RuntimeError,match='not finalized'):g.run()
    assert not g.free_trial.called
    with engine.connect() as c:assert canonical_state(c,g.context.user_id)==before


@pytest.mark.parametrize('seed',[7,1729])
def test_real_enabled_free_owner_data_and_main_rng_reproduce(context,monkeypatch,seed):
    actual_random=random.Random;streams=[];snapshots=[]
    def factory(value):
        rng=actual_random(value);streams.append(rng);return rng
    @contextmanager
    def rollback_owner():
        with engine.connect() as c:
            tx=c.begin()
            try:
                yield c;c.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                data=canonical_state(c,context.user_id)
                data['cost_modes']=c.execute(text('SELECT cost_resource_type,cost_amount,result_character_id,is_duplicate,pulled_at FROM ops.gacha_pulls WHERE user_id=:uid ORDER BY pulled_at,gacha_pull_id'),dict(uid=context.user_id)).all()
                snapshots.append(data);assert_ledger(c,context.user_id)
            finally:tx.rollback()
    monkeypatch.setattr(owner,'engine',SimpleNamespace(begin=rollback_owner))
    monkeypatch.setattr(owner.random,'Random',factory)
    args={**context.arguments,'mission_policy_enabled':True,'user_profile':replace(context.arguments['user_profile'],random_seed=seed)}
    for _ in range(2):owner.generate_and_save_user_analysis_period(**args)
    assert snapshots[0]==snapshots[1] and streams[0].getstate()==streams[1].getstate()
    assert any(r[0]=='free' for r in snapshots[0]['cost_modes'])
