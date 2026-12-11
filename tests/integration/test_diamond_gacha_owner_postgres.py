"""The actual user owner: daily opportunities, ticket order, cutoffs and rollback."""
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.services import data_generation_service as owner, diamond_gacha_service as diamond, gacha_service, payment_service
from test_analysis_period_payment_postgres import context, record, fixed_sessions, assert_ledger, canonical_state, set_payer
from test_incident_a_behavior_postgres import episode
from test_general_session_end_postgres import general


@pytest.fixture
def scene(general, monkeypatch):
    # These existing tests isolate paid summon behavior. Free-owner tests
    # explicitly enable/override this independent participant in their fixture.
    from src.services import free_gacha_service
    monkeypatch.setattr(free_gacha_service, 'should_use_free_gacha', lambda *args: False)
    g=general
    g.later=g.at+timedelta(hours=2)
    g.sessions[:]=[record(g.context,g.at,30),record(g.context,g.later,30)]
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='immediate_retry'))
    g.trial=Mock(return_value=True)
    monkeypatch.setattr(diamond,'should_use_diamond_gacha',g.trial)
    g.seen_diamond=[]
    attempt=owner._try_analysis_diamond_gacha
    def attempting(c,state,session):
        before=c.rng.getstate()
        result=attempt(c,state,session)
        assert c.rng.getstate()==before  # Includes the diamond result draws.
        g.seen_diamond.append((session, result, state))
        return result
    monkeypatch.setattr(owner,'_try_analysis_diamond_gacha',attempting)
    return g


def fund(g, amount=300):
    with engine.begin() as c:
        c.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES(:uid,'diamond',:n,'initial_balance',:at)"),dict(uid=g.context.user_id,n=amount,at=g.at-timedelta(minutes=1)))


def pulls(c,g):
    return c.execute(text('SELECT * FROM ops.gacha_pulls WHERE user_id=:uid ORDER BY gacha_pull_id'),dict(uid=g.context.user_id)).mappings().all()


@pytest.mark.parametrize('selected',[False,True])
def test_actual_owner_trials_once_and_preserves_main_rng_and_ticket_first(scene, monkeypatch, selected):
    g=scene;fund(g);g.trial.return_value=selected
    monkeypatch.setattr(owner,'generate_and_save_gacha_pull_results_with_connection',gacha_service.generate_and_save_gacha_pull_results_with_connection)
    monkeypatch.setattr(gacha_service,'determine_gacha_pull_count',Mock(return_value=1))
    refresh=owner._refresh_daily_event_plan
    def first(c,state,day,sessions,*args,**kw):
        refresh(c,state,day,sessions,*args,**kw)
        if day==g.at.date() and not state.event_plans[day].gacha_processed and sessions:
            state.event_plans[day].gacha_session=sessions[0]
    monkeypatch.setattr(owner,'_refresh_daily_event_plan',first)
    g.run()
    assert g.trial.call_count==1
    with engine.connect() as c:
        rows=pulls(c,g)
        assert [r['cost_resource_type'] for r in rows]==(['gacha_ticket','diamond'] if selected else ['gacha_ticket'])
        assert rows[0]['pulled_at']==g.at+timedelta(minutes=30)
        if selected:assert rows[1]['session_id']==rows[0]['session_id'] and rows[1]['pulled_at']==rows[0]['pulled_at']
        assert_ledger(c,g.context.user_id)
        assert c.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=g.context.user_id)).scalar_one()==(200 if selected else 300)
    assert len(g.seen_diamond[-1][2].diamond_gacha_decisions)==1


def test_initially_unfunded_owner_qualifies_after_real_payment_at_later_session_end(scene, monkeypatch):
    g=scene;set_payer(g.context,'low')
    monkeypatch.setattr(owner,'determine_period_payment_budget',Mock(return_value=1))
    monkeypatch.setattr(owner,'should_generate_additional_refund',lambda *args:False)
    monkeypatch.setattr(payment_service,'select_payment_product_type',lambda **kw:'diamond')
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:
        [(kw['session_timing'][1],kw['session_timing'][2])] if kw['session_timing'][0]==g.later else [])
    g.run()
    assert g.trial.call_count==1 and g.seen_diamond[0][1] is None
    with engine.connect() as c:
        row,=pulls(c,g)
        assert row['cost_resource_type']=='diamond' and row['pulled_at']==g.later+timedelta(minutes=30)
        assert c.execute(text('SELECT paid_at FROM ops.payments WHERE user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()==row['pulled_at']
        assert c.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=g.context.user_id)).scalar_one()==20
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('affected',[False,True])
def test_selected_early_exit_cancels_future_opportunity_and_later_session_can_trial(scene, monkeypatch, affected):
    g=scene;fund(g)
    monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=4 if affected else 3))
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(side_effect=['session_end','immediate_retry','immediate_retry','immediate_retry']))
    g.run()
    assert g.trial.call_count==1 and g.seen_diamond[0][1] is None
    with engine.connect() as c:
        row,=pulls(c,g)
        assert row['pulled_at']==g.later+timedelta(minutes=30)
        assert c.execute(text('SELECT ended_at FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),dict(uid=g.context.user_id,at=g.at)).scalar_one()==g.at+timedelta(seconds=60)
        assert_ledger(c,g.context.user_id)


def test_equal_original_end_keeps_eligible_diamond_opportunity(scene, monkeypatch):
    g=scene;fund(g);g.sessions[:]=[record(g.context,g.at,3)]
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(side_effect=['immediate_retry','immediate_retry','session_end']))
    g.run()
    with engine.connect() as c:
        row,=pulls(c,g)
        assert row['pulled_at']==g.at+timedelta(minutes=3)
        assert_ledger(c,g.context.user_id)


def test_crash_does_not_trial_or_spend_from_cancelled_opportunity(scene, monkeypatch):
    g=scene;fund(g)
    monkeypatch.setattr(stage,'should_generate_crash',Mock(return_value=True))
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='stop_playing_same_day'))
    g.run()
    assert not g.trial.called
    with engine.connect() as c:assert not pulls(c,g)


@pytest.mark.parametrize('boundary',['midnight','after-midnight','e1'])
def test_actual_date_activity_and_e1_control_the_execution_opportunity(scene, monkeypatch, boundary):
    g=scene
    if boundary=='e1':
        horizon=datetime.combine(g.context.arguments['end_date']+timedelta(days=1),time.min,tzinfo=GAME_TIMEZONE)
        g.at=horizon-timedelta(minutes=3)
    else:g.at=g.at.replace(hour=23,minute=57)
    g.sessions[:]=[record(g.context,g.at,4 if boundary=='after-midnight' else 3)]
    fund(g);g.run()
    assert g.trial.call_count==int(boundary=='after-midnight')
    with engine.connect() as c:
        rows=pulls(c,g)
        assert len(rows)==int(boundary=='after-midnight')
        if rows:assert rows[0]['pulled_at'].astimezone(GAME_TIMEZONE).date()==g.at.date()+timedelta(days=1)
        assert_ledger(c,g.context.user_id)


def test_diamond_failure_rolls_back_entire_owner_not_just_the_new_pull(scene, monkeypatch):
    g=scene;fund(g)
    save=diamond.save_gacha_pull_results
    def failure(**kwargs):
        value=save(**kwargs)
        kwargs['connection'].execute(text('SELECT injected_diamond_owner_failure_after_cost'))
        return value
    monkeypatch.setattr(diamond,'save_gacha_pull_results',failure)
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises(DBAPIError):g.run()
    with engine.connect() as c:
        assert canonical_state(c,g.context.user_id)==before and not pulls(c,g)
