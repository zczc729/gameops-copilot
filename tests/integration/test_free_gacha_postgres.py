"""Real free results: zero wallets/costs, old growth triggers and daily eligibility."""
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from src.database import engine
from src.services import free_gacha_service as service, gacha_service
from test_diamond_gacha_postgres import diamond, AT
from test_gacha_fixed_pickup_postgres import snapshot, set_levels, RecordedRandom, trace


@pytest.fixture
def free_case(diamond):
    g=diamond;g.free_decisions={}
    g.free=lambda c,at=AT,rng=None:service.generate_and_save_free_gacha_pull_with_connection(
        c,g.uid,g.sid,at,'standard',g.chars,rng or RecordedRandom())
    g.daily_free=lambda c,at=AT,profile='normal':service.decide_and_save_daily_free_gacha_with_connection(
        c,g.uid,g.sid,at,'standard',profile,42,g.chars,g.free_decisions)
    return g


def wallets(c,g):
    return c.execute(text('SELECT resource_type,balance,updated_at FROM ops.user_resources WHERE user_id=:uid ORDER BY 1'),dict(uid=g.uid)).all()


def ledger(c,g):
    return c.execute(text('SELECT to_jsonb(r)::text FROM ops.resource_transactions r WHERE user_id=:uid ORDER BY resource_transaction_id'),dict(uid=g.uid)).scalars().all()


def own_all(c,g):
    c.execute(text('''INSERT INTO ops.user_characters(user_id,character_id,acquired_at,acquisition_source,breakthrough_level,power_contribution)
        SELECT :uid,ch.character_id,ch.released_at,'historical',0,300 FROM ops.characters ch
        WHERE NOT EXISTS(SELECT 1 FROM ops.user_characters u WHERE u.user_id=:uid AND u.character_id=ch.character_id)'''),dict(uid=g.uid))


@pytest.mark.parametrize('mode',['normal','common_exhausted','pickup_excluded'])
def test_free_zero_cost_keeps_all_wallets_ledger_and_fixed_pickup(free_case,monkeypatch,mode):
    g=free_case;cost=Mock(side_effect=AssertionError('free must not write any cost'))
    monkeypatch.setattr(gacha_service,'insert_gacha_cost_resource_transaction',cost)
    with engine.begin() as c:
        own_all(c,g);set_levels(c,g.uid,mode)
        before_wallet,before_ledger=wallets(c,g),ledger(c,g);rng=RecordedRandom();tx=c.get_transaction()
        with trace(c) as (sql,controls):gid=g.free(c,rng=rng)
        assert c.get_transaction() is tx and not controls and not cost.called
        assert wallets(c,g)==before_wallet and ledger(c,g)==before_ledger
        assert c.execute(text('SELECT cost_resource_type,cost_amount,pulled_at,session_id FROM ops.gacha_pulls WHERE gacha_pull_id=:id'),dict(id=gid)).one()==('free',0,AT,g.sid)
        assert not any('INSERT INTO ops.resource_transactions' in s for s in sql)
        groups,weights=rng.groups[0]
        if mode=='pickup_excluded':assert 'pickup_5' not in groups
        else:assert weights[groups.index('pickup_5')]/sum(weights)==.03


def test_new_free_character_uses_source_and_existing_duplicate_trigger(free_case,monkeypatch):
    g=free_case
    select=Mock(side_effect=[8,8]);monkeypatch.setattr('src.generators.gacha_generator.select_gacha_character_id',select)
    with engine.begin() as c:
        w,l=wallets(c,g),ledger(c,g)
        first=g.free(c)
        row=c.execute(text('SELECT acquisition_source,acquired_at,breakthrough_level,power_contribution FROM ops.user_characters WHERE user_id=:uid AND character_id=8'),dict(uid=g.uid)).one()
        assert row.acquisition_source=='free_gacha' and row.acquired_at==AT and row.breakthrough_level==0
        power=c.execute(text('SELECT current_power FROM ops.users WHERE user_id=:uid'),dict(uid=g.uid)).scalar_one()
        second=g.free(c)
        growth=c.execute(text("SELECT power_delta,occurred_at,growth_type FROM ops.growth_events WHERE user_id=:uid"),dict(uid=g.uid)).one()
        assert growth.occurred_at==AT and growth.growth_type=='breakthrough'
        assert c.execute(text('SELECT breakthrough_level,power_contribution FROM ops.user_characters WHERE user_id=:uid AND character_id=8'),dict(uid=g.uid)).one()==(1,row.power_contribution+growth.power_delta)
        assert c.execute(text('SELECT current_power FROM ops.users WHERE user_id=:uid'),dict(uid=g.uid)).scalar_one()==power+growth.power_delta
        assert c.execute(text('SELECT is_duplicate FROM ops.gacha_pulls WHERE gacha_pull_id IN(:a,:b) ORDER BY gacha_pull_id'),dict(a=first,b=second)).scalars().all()==[False,True]
        assert wallets(c,g)==w and ledger(c,g)==l


@pytest.mark.parametrize('profile,p',[('light',.20),('normal',.35),('hardcore',.50),('churn_risk',.10)])
def test_zero_ticket_and_diamond_balances_still_qualify_for_each_profile(free_case,monkeypatch,profile,p):
    g=free_case;trial=Mock(return_value=True);monkeypatch.setattr(service,'should_use_free_gacha',trial)
    with engine.begin() as c:
        c.execute(text("UPDATE simulation.user_profiles SET player_type=:p,payer_profile='non_payer' WHERE user_id=:uid"),dict(uid=g.uid,p=profile))
        c.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES(:uid,'gacha_ticket',-10,'admin_adjustment',:at)"),dict(uid=g.uid,at=AT-timedelta(minutes=30)))
        w,l=wallets(c,g),ledger(c,g)
        result=g.daily_free(c,profile=profile)
        assert result.selected and result.probability==p and trial.call_count==1
        assert wallets(c,g)==w and ledger(c,g)==l


@pytest.mark.parametrize('selected',[False,True])
def test_daily_positive_and_negative_are_cached_without_second_trial(free_case,monkeypatch,selected):
    g=free_case;trial=Mock(return_value=selected);monkeypatch.setattr(service,'should_use_free_gacha',trial)
    with engine.begin() as c:
        first=g.daily_free(c);before=snapshot(c,g.uid)
        assert first.selected is selected and g.daily_free(c) is first
        assert trial.call_count==1 and snapshot(c,g.uid)==before
        assert c.execute(text('SELECT count(*) FROM ops.gacha_pulls WHERE user_id=:uid'),dict(uid=g.uid)).scalar_one()==int(selected)
        with pytest.raises(ValueError,match='another user'):
            service.decide_and_save_daily_free_gacha_with_connection(c,g.other,g.sid,AT,'standard','normal',42,g.chars,g.free_decisions)


@pytest.mark.parametrize('mode',['all_exhausted','adena_only'])
def test_unavailable_explicit_summon_raises_and_daily_opportunity_remains_untried(free_case,monkeypatch,mode):
    g=free_case;trial=Mock(return_value=True);monkeypatch.setattr(service,'should_use_free_gacha',trial)
    with engine.begin() as c:
        own_all(c,g);set_levels(c,g.uid,mode);before=snapshot(c,g.uid)
        with pytest.raises(ValueError):g.free(c)
        assert g.daily_free(c) is None and not g.free_decisions and not trial.called
        assert snapshot(c,g.uid)==before


def test_later_same_date_release_supplies_first_eligible_trial(free_case,monkeypatch):
    g=free_case;trial=Mock(return_value=False);monkeypatch.setattr(service,'should_use_free_gacha',trial)
    g.chars={k:replace(ch,released_at=AT-timedelta(seconds=30)) for k,ch in g.chars.items()}
    with engine.begin() as c:
        assert g.daily_free(c,AT-timedelta(minutes=1)) is None and not trial.called and not g.free_decisions
        result=g.daily_free(c)
        assert result.selected is False and trial.call_count==1 and result.occurred_at==AT


def test_next_kst_date_gets_one_new_trial(free_case,monkeypatch):
    g=free_case;trial=Mock(side_effect=[False,True]);monkeypatch.setattr(service,'should_use_free_gacha',trial)
    with engine.begin() as c:
        assert not g.daily_free(c).selected
        at=AT+timedelta(days=1)
        g.sid=c.execute(text('''INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
            VALUES(:uid,3,'ios',:a,:b,'logout') RETURNING session_id'''),dict(uid=g.uid,a=at-timedelta(minutes=30),b=at)).scalar_one()
        assert g.daily_free(c,at).selected and trial.call_count==2 and len(g.free_decisions)==2


@pytest.mark.parametrize('invalid',['naive','before','after','foreign-session','foreign-user','crash','future-ledger','future-character'])
def test_real_owner_session_and_prefix_are_validated_before_trial(free_case,monkeypatch,invalid):
    g=free_case;at=AT;uid=g.uid;trial=Mock(return_value=True);monkeypatch.setattr(service,'should_use_free_gacha',trial)
    with engine.begin() as c:
        if invalid=='naive':at=AT.replace(tzinfo=None)
        if invalid=='before':at=AT-timedelta(hours=1)
        if invalid=='after':at=AT+timedelta(seconds=1)
        if invalid=='foreign-session':g.sid=c.execute(text('SELECT session_id FROM ops.sessions WHERE user_id=:uid'),dict(uid=g.other)).scalar_one()
        if invalid=='foreign-user':uid=g.other
        if invalid=='crash':c.execute(text("UPDATE ops.sessions SET end_reason='crash' WHERE session_id=:id"),dict(id=g.sid))
        if invalid=='future-ledger':c.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES(:uid,'gold',1,'admin_adjustment',:at)"),dict(uid=g.uid,at=AT+timedelta(seconds=1)))
        if invalid=='future-character':c.execute(text('UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid'),dict(uid=g.uid,at=AT+timedelta(seconds=1)))
        before=snapshot(c,g.uid)
        with pytest.raises(ValueError):service.decide_and_save_daily_free_gacha_with_connection(c,uid,g.sid,at,'standard','normal',42,g.chars,g.free_decisions)
        assert not trial.called and not g.free_decisions and snapshot(c,g.uid)==before


@pytest.mark.parametrize('failure',['acquisition','growth','after-store','candidates'])
def test_outer_transaction_rolls_back_partial_pull_character_growth_and_prior_work(free_case,monkeypatch,failure):
    g=free_case
    with engine.connect() as c:before=snapshot(c,g.uid)
    if failure in ('acquisition','growth'):
        monkeypatch.setattr('src.generators.gacha_generator.select_gacha_character_id',lambda **kw:8 if failure=='acquisition' else 1)
        def fail(**kw):kw['connection'].execute(text('SELECT free_gacha_injected_store_failure'))
        monkeypatch.setattr(gacha_service,'insert_gacha_user_character' if failure=='acquisition' else 'insert_gacha_breakthrough_growth_event',fail)
    expected=ValueError if failure=='candidates' else DBAPIError
    with pytest.raises(expected):
        with engine.begin() as c:
            c.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES(:uid,'gold',1,'admin_adjustment',:at)"),dict(uid=g.uid,at=AT-timedelta(seconds=1)))
            if failure=='candidates':own_all(c,g);set_levels(c,g.uid,'all_exhausted')
            g.free(c)
            if failure=='after-store':c.execute(text('SELECT free_gacha_injected_after_store_failure'))
    with engine.connect() as c:assert snapshot(c,g.uid)==before


def test_existing_refund_can_complete_then_zero_balance_free_summon_without_new_ledger(free_case,monkeypatch):
    from types import SimpleNamespace
    from src.models.payment_models import PreparedPaymentRecord
    from src.models.refund_models import PreparedRefundRequest
    from src.models.analysis_refund_models import PlannedAnalysisRefund
    from src.services import data_generation_service as owner
    from src.services.payment_service import save_prepared_payment_with_connection
    from src.services.refund_service import save_prepared_refund_request_with_connection
    g=free_case;monkeypatch.setattr(service,'should_use_free_gacha',Mock(return_value=True))
    with engine.begin() as c:
        payment=PreparedPaymentRecord(g.uid,g.sid,AT-timedelta(minutes=2),1,3,1200,f'free-refund-{g.uid}',120,0,0,0)
        pid=save_prepared_payment_with_connection(c,payment)
        request=PreparedRefundRequest(g.uid,pid,'payment_error','payment_error',1200,AT-timedelta(seconds=1),'approved',AT)
        rid=save_prepared_refund_request_with_connection(c,request)
        plan=PlannedAnalysisRefund(request,1,rid,is_required=True)
        state=owner._AnalysisPeriodState(refund_plans=[plan],required_payment_id=pid,required_refund_id=rid)
        ctx=SimpleNamespace(connection=c,user_profile=SimpleNamespace(user_id=g.uid),required_refund_source='payment_error')
        assert owner._complete_analysis_refund_if_due(ctx,state,plan,AT).value=='completed'
        before_wallet,before_ledger=wallets(c,g),ledger(c,g)
        assert dict((r.resource_type,r.balance) for r in before_wallet)['diamond']==0
        result=g.daily_free(c)
        assert result.selected and result.occurred_at==AT
        assert wallets(c,g)==before_wallet and ledger(c,g)==before_ledger
        assert c.execute(text('SELECT status,completed_at FROM ops.refunds WHERE refund_id=:id'),dict(id=rid)).one()==('completed',AT)
