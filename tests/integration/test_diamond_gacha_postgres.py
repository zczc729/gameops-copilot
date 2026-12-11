"""Real diamond costs, balances, candidates, daily eligibility and external rollback."""
from dataclasses import replace
from datetime import datetime, timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.models.payment_models import PreparedPaymentRecord
from src.repositories.master_data_repository import fetch_character_configs_by_id
from src.services import diamond_gacha_service as service, gacha_service
from src.services.payment_service import save_prepared_payment_with_connection
from test_gacha_fixed_pickup_postgres import snapshot, set_levels, RecordedRandom, trace

AT = datetime(2026, 9, 30, 10, 30, tzinfo=GAME_TIMEZONE)


@pytest.fixture
def diamond(postgres_sample):
    uid, other = postgres_sample
    with engine.begin() as c:
        sid = c.execute(text('''INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
            VALUES(:uid,3,'ios',:a,:b,'logout') RETURNING session_id'''), dict(uid=uid, a=AT-timedelta(minutes=30), b=AT)).scalar_one()
        c.execute(text('''INSERT INTO simulation.user_profiles(user_id,player_type,payer_profile,
            login_probability,failure_sensitivity,crash_sensitivity,random_seed)
            VALUES(:uid,'normal','low',.82,.5,.5,42)'''), dict(uid=uid))
    g = SimpleNamespace(uid=uid, other=other, sid=sid, chars=fetch_character_configs_by_id(), decisions={})
    g.run = lambda c, at=AT, rng=None: service.generate_and_save_diamond_gacha_pull_with_connection(
        c, uid, sid, at, 'standard', g.chars, rng or RecordedRandom())
    g.daily = lambda c, at=AT: service.decide_and_save_daily_diamond_gacha_with_connection(
        c, uid, sid, at, 'standard', 'normal', 42, g.chars, g.decisions)
    try: yield g
    finally:
        with engine.begin() as c:
            c.execute(text('DELETE FROM ops.refunds WHERE payment_id IN(SELECT payment_id FROM ops.payments WHERE user_id=:uid)'),dict(uid=uid))
            c.execute(text('DELETE FROM ops.payments WHERE user_id=:uid'),dict(uid=uid))
            c.execute(text('DELETE FROM simulation.user_profiles WHERE user_id=:uid'),dict(uid=uid))


def fund(c, g, amount=100, at=AT-timedelta(minutes=30)):
    c.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES(:uid,'diamond',:n,'initial_balance',:at)"),dict(uid=g.uid,n=amount,at=at))


def balance(c, g):
    return c.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=g.uid)).scalar_one_or_none() or 0


@pytest.mark.parametrize('mode',['normal','common_exhausted','pickup_excluded'])
def test_direct_diamond_pull_preserves_fixed_pickup_cost_and_trigger(diamond, mode):
    g=diamond
    with engine.begin() as c:
        fund(c,g)
        # Include all original master characters in this controlled candidate set.
        c.execute(text('''INSERT INTO ops.user_characters(user_id,character_id,acquired_at,acquisition_source,breakthrough_level,power_contribution)
            SELECT :uid,ch.character_id,ch.released_at,'historical',0,300 FROM ops.characters ch
            WHERE NOT EXISTS(SELECT 1 FROM ops.user_characters u WHERE u.user_id=:uid AND u.character_id=ch.character_id)'''),dict(uid=g.uid))
        set_levels(c,g.uid,mode); rng=RecordedRandom(); tx=c.get_transaction()
        with trace(c) as (sql,controls): gid=g.run(c,rng=rng)
        assert c.get_transaction() is tx and not controls
        pull=c.execute(text('SELECT cost_resource_type,cost_amount,pulled_at FROM ops.gacha_pulls WHERE gacha_pull_id=:id'),dict(id=gid)).one()
        assert pull==('diamond',100,AT) and balance(c,g)==0
        cost=c.execute(text("SELECT resource_type,amount_delta,balance_after,occurred_at,session_id FROM ops.resource_transactions WHERE reference_type='gacha_pull' AND reference_id=:id"),dict(id=gid)).one()
        assert cost==('diamond',-100,0,AT,g.sid)
        groups,weights=rng.groups[0]
        if mode=='pickup_excluded': assert 'pickup_5' not in groups
        else: assert weights[groups.index('pickup_5')]/sum(weights)==.03
        assert c.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='gacha_ticket'"),dict(uid=g.uid)).scalar_one()==10


def test_new_character_uses_existing_diamond_acquisition_source(diamond, monkeypatch):
    g=diamond
    monkeypatch.setattr('src.generators.gacha_generator.select_gacha_character_id',lambda **kw:8)
    with engine.begin() as c:
        fund(c,g); gid=g.run(c)
        assert c.execute(text('SELECT acquisition_source,acquired_at,breakthrough_level FROM ops.user_characters WHERE user_id=:uid AND character_id=8'),dict(uid=g.uid)).one()==('diamond_gacha',AT,0)
        assert c.execute(text('SELECT is_duplicate FROM ops.gacha_pulls WHERE gacha_pull_id=:id'),dict(id=gid)).scalar_one() is False


@pytest.mark.parametrize('amount',[0,1,99])
def test_insufficient_funds_rejected_before_results_or_any_write(diamond, amount):
    g=diamond
    with engine.begin() as c:
        if amount: fund(c,g,amount)
        before=snapshot(c,g.uid); rng=RecordedRandom()
        with trace(c) as (sql,controls):
            with pytest.raises(ValueError,match='insufficient'):g.run(c,rng=rng)
        assert snapshot(c,g.uid)==before and not rng.groups and not controls
        assert not any(s.lstrip().startswith(('INSERT','UPDATE','DELETE')) for s in sql)


@pytest.mark.parametrize('mode',['all_exhausted','adena_only'])
def test_unavailable_explicit_execution_keeps_valueerror_and_no_writes(diamond, mode):
    g=diamond
    with engine.begin() as c:
        fund(c,g)
        # Existing 1/2/3 owned; all other candidates must also be explicitly exhausted.
        c.execute(text('''INSERT INTO ops.user_characters(user_id,character_id,acquired_at,acquisition_source,breakthrough_level,power_contribution)
            SELECT :uid,ch.character_id,ch.released_at,'historical',0,300 FROM ops.characters ch
            WHERE NOT EXISTS(SELECT 1 FROM ops.user_characters u WHERE u.user_id=:uid AND u.character_id=ch.character_id)'''),dict(uid=g.uid))
        set_levels(c,g.uid,mode); before=snapshot(c,g.uid)
        with pytest.raises(ValueError):g.run(c)
        assert snapshot(c,g.uid)==before and not g.decisions


@pytest.mark.parametrize('invalid',['naive','before','after','foreign','crash','future-ledger','future-character'])
def test_actual_session_time_and_future_state_are_validated_before_spend(diamond, invalid):
    g=diamond; at=AT
    with engine.begin() as c:
        fund(c,g)
        if invalid=='naive':at=AT.replace(tzinfo=None)
        if invalid=='before':at=AT-timedelta(hours=1)
        if invalid=='after':at=AT+timedelta(seconds=1)
        if invalid=='foreign':g.sid=c.execute(text('SELECT session_id FROM ops.sessions WHERE user_id=:uid'),dict(uid=g.other)).scalar_one()
        if invalid=='crash':c.execute(text("UPDATE ops.sessions SET end_reason='crash' WHERE session_id=:id"),dict(id=g.sid))
        if invalid=='future-ledger':fund(c,g,1,AT+timedelta(seconds=1))
        if invalid=='future-character':c.execute(text('UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid'),dict(uid=g.uid,at=AT+timedelta(seconds=1)))
        before=snapshot(c,g.uid)
        with pytest.raises(ValueError):service.generate_and_save_diamond_gacha_pull_with_connection(c,g.uid,g.sid,at,'standard',g.chars,RecordedRandom())
        assert snapshot(c,g.uid)==before


@pytest.mark.parametrize('selected',[False,True])
def test_daily_first_eligible_trial_is_cached_even_with_remaining_tickets(diamond, monkeypatch, selected):
    g=diamond; trial=Mock(return_value=selected); monkeypatch.setattr(service,'should_use_diamond_gacha',trial)
    with engine.begin() as c:
        assert g.daily(c) is None and not trial.called and not g.decisions
        fund(c,g,200); first=g.daily(c); before=snapshot(c,g.uid)
        assert first.selected is selected and first.probability==.30
        assert g.daily(c) is first and snapshot(c,g.uid)==before
        assert trial.call_count==1 and balance(c,g)==(100 if selected else 200)
        assert c.execute(text('SELECT count(*) FROM ops.gacha_pulls WHERE user_id=:uid'),dict(uid=g.uid)).scalar_one()==int(selected)


def test_no_candidate_does_not_consume_trial_and_later_release_can_qualify(diamond, monkeypatch):
    g=diamond; trial=Mock(return_value=False); monkeypatch.setattr(service,'should_use_diamond_gacha',trial)
    with engine.begin() as c:
        fund(c,g)
        future={k:replace(ch,released_at=AT+timedelta(seconds=1)) for k,ch in g.chars.items()}
        g.chars=future
        assert g.daily(c) is None and not g.decisions and not trial.called
        g.chars=fetch_character_configs_by_id()
        assert g.daily(c).selected is False and trial.call_count==1


def test_real_payment_is_not_spendable_before_grant_and_later_can_qualify(diamond, monkeypatch):
    g=diamond; trial=Mock(return_value=True); monkeypatch.setattr(service,'should_use_diamond_gacha',trial)
    with engine.begin() as c:
        assert g.daily(c,AT-timedelta(minutes=2)) is None and not trial.called
        payment=PreparedPaymentRecord(g.uid,g.sid,AT-timedelta(minutes=1),1,3,1200,
            f'diamond-contract-{g.uid}',120,0,0,0)
        pid=save_prepared_payment_with_connection(c,payment)
        decision=g.daily(c)
        assert decision.selected and decision.balance_before==120 and balance(c,g)==20
        assert c.execute(text('SELECT paid_at FROM ops.payments WHERE payment_id=:id'),dict(id=pid)).scalar_one()<decision.occurred_at
        with pytest.raises(ValueError,match='future'):g.run(c,AT-timedelta(minutes=2))


@pytest.mark.parametrize('failure',['cost','after-cost','candidates'])
def test_any_failure_rolls_back_outer_funding_pull_acquisition_and_growth(diamond, monkeypatch, failure):
    g=diamond
    with engine.connect() as c:before=snapshot(c,g.uid)
    if failure=='cost':
        def fail(**kw):kw['connection'].execute(text('SELECT diamond_cost_injected_failure'))
        monkeypatch.setattr(gacha_service,'insert_gacha_cost_resource_transaction',fail)
    expected=DBAPIError if failure in ('cost','after-cost') else ValueError
    with pytest.raises(expected):
        with engine.begin() as c:
            fund(c,g)
            if failure=='candidates':
                original=service.generate_gacha_pull_results
                def unavailable(**kw):raise ValueError('no candidates')
                monkeypatch.setattr(service,'generate_gacha_pull_results',unavailable)
            g.run(c)
            if failure=='after-cost':c.execute(text('SELECT diamond_after_cost_injected_failure'))
    with engine.connect() as c:assert snapshot(c,g.uid)==before


def test_next_day_has_one_new_trial_after_previous_negative(diamond, monkeypatch):
    g=diamond; trial=Mock(side_effect=[False,True]); monkeypatch.setattr(service,'should_use_diamond_gacha',trial)
    with engine.begin() as c:
        fund(c,g)
        assert g.daily(c).selected is False
        later=AT+timedelta(days=1)
        sid=c.execute(text('''INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
            VALUES(:uid,3,'ios',:a,:b,'logout') RETURNING session_id'''),dict(uid=g.uid,a=later-timedelta(minutes=30),b=later)).scalar_one()
        decision=service.decide_and_save_daily_diamond_gacha_with_connection(c,g.uid,sid,later,'standard','normal',42,g.chars,g.decisions)
        assert decision.selected and trial.call_count==2 and len(g.decisions)==2 and balance(c,g)==0


def test_ticket_first_can_exhaust_last_ordinary_candidate_without_a_diamond_trial(diamond, monkeypatch):
    g=diamond; trial=Mock(return_value=True); monkeypatch.setattr(service,'should_use_diamond_gacha',trial)
    monkeypatch.setattr(gacha_service,'determine_gacha_pull_count',Mock(return_value=1))
    monkeypatch.setattr('src.generators.gacha_generator.select_gacha_character_id',lambda **kw:1)
    with engine.begin() as c:
        fund(c,g)
        c.execute(text('''INSERT INTO ops.user_characters(user_id,character_id,acquired_at,acquisition_source,breakthrough_level,power_contribution)
            SELECT :uid,ch.character_id,ch.released_at,'historical',0,300 FROM ops.characters ch
            WHERE NOT EXISTS(SELECT 1 FROM ops.user_characters u WHERE u.user_id=:uid AND u.character_id=ch.character_id)'''),dict(uid=g.uid))
        set_levels(c,g.uid,'mid_sequence')
        gacha_service.generate_and_save_gacha_pull_results_with_connection(c,g.uid,g.sid,AT,'standard','normal',g.chars,RecordedRandom())
        assert g.daily(c) is None and not trial.called and not g.decisions and balance(c,g)==100
        assert c.execute(text('SELECT cost_resource_type FROM ops.gacha_pulls WHERE user_id=:uid'),dict(uid=g.uid)).scalar_one()=='gacha_ticket'


@pytest.mark.parametrize('order',['spend-before-refund','restore-before-refund','refund-before-spend'])
def test_actual_payment_refund_respects_spent_balance_and_original_completion_boundary(diamond, monkeypatch, order):
    from src.models.refund_models import PreparedRefundRequest
    from src.models.analysis_refund_models import PlannedAnalysisRefund
    from src.services import data_generation_service as owner
    from src.services.refund_service import save_prepared_refund_request_with_connection
    g=diamond;trial=Mock(return_value=True);monkeypatch.setattr(service,'should_use_diamond_gacha',trial)
    with engine.begin() as c:
        payment=PreparedPaymentRecord(g.uid,g.sid,AT-timedelta(minutes=2),1,3,1200,f'diamond-refund-{g.uid}',120,0,0,0)
        pid=save_prepared_payment_with_connection(c,payment)
        if order!='refund-before-spend':g.run(c,AT-timedelta(minutes=1))
        request=PreparedRefundRequest(g.uid,pid,'payment_error','payment_error',1200,AT-timedelta(seconds=1),'approved',AT)
        rid=save_prepared_refund_request_with_connection(c,request)
        plan=PlannedAnalysisRefund(request,1,rid,is_required=True)
        state=owner._AnalysisPeriodState(refund_plans=[plan],required_payment_id=pid,required_refund_id=rid)
        context=SimpleNamespace(connection=c,user_profile=SimpleNamespace(user_id=g.uid),required_refund_source='payment_error')
        if order=='restore-before-refund':
            save_prepared_payment_with_connection(c,replace(payment,paid_at=AT,payment_sequence=2,provider_reference=f'diamond-restore-{g.uid}'))
        outcome=owner._complete_analysis_refund_if_due(context,state,plan,AT)
        assert outcome.value==('insufficient_resources' if order=='spend-before-refund' else 'completed')
        row=c.execute(text('SELECT status,completed_at,requested_at FROM ops.refunds WHERE refund_id=:id'),dict(id=rid)).one()
        assert row==('approved' if order=='spend-before-refund' else 'completed',None if order=='spend-before-refund' else AT,request.requested_at)
        assert balance(c,g)==(0 if order=='refund-before-spend' else 20)
        if order=='refund-before-spend':assert g.daily(c) is None and not trial.called
        revokes=c.execute(text("SELECT count(*) FROM ops.resource_transactions WHERE user_id=:uid AND transaction_type='refund_revoke'"),dict(uid=g.uid)).scalar_one()
        assert revokes==int(order!='spend-before-refund')
