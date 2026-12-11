"""New 20% policy is separate from original gacha/party/combat probabilities."""
import random
from copy import deepcopy
from datetime import datetime,timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from contextlib import ExitStack

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators import cs_generator as gen
from src.services import data_generation_service as owner


@pytest.fixture
def case():
    at=datetime(2026,9,26,10,tzinfo=GAME_TIMEZONE)
    rule=dict(incident_code='adena_balance_issue',starts_at=at,ends_at=None,
        target_stage_id=None,target_platform=None,target_version_id=None,parameter_config={'character_id':8})
    attempt=dict(stage_id=1,attempted_at=at,ended_at=at+timedelta(minutes=1),result='win')
    return SimpleNamespace(rule=rule,at=at,attempt=attempt)


@pytest.mark.parametrize('outcome',['win','loss','interrupted'])
def test_only_normal_party_battles_qualify(case,outcome):
    case.attempt['result']=outcome
    assert gen.is_incident_c_cs_experience(case.attempt,[1,2,8],'ios',1,case.rule) is (outcome!='interrupted')


@pytest.mark.parametrize('control',['before','end','party','stage','platform','version','incident'])
def test_incident_scope_and_actual_party_controls(case,control):
    c=case;party=[1,2,8]
    if control=='before':c.attempt['attempted_at']-=timedelta(microseconds=1)
    if control=='end':c.rule['ends_at']=c.at
    if control=='party':party=[1,2,3]
    if control=='stage':c.rule['target_stage_id']=2
    if control=='platform':c.rule['target_platform']='android'
    if control=='version':c.rule['target_version_id']=2
    if control=='incident':c.rule['incident_code']='another_incident'
    assert not gen.is_incident_c_cs_experience(c.attempt,party,'ios',1,c.rule)


@pytest.mark.parametrize('draw,expected',[(0,True),(.199999,True),(.20,False),(.99999,False)])
def test_20_percent_boundary_uses_only_dedicated_rng(monkeypatch,draw,expected):
    rng=Mock();rng.random.return_value=draw
    factory=Mock(return_value=rng);monkeypatch.setattr(gen,'_BalanceCSRandom',factory)
    state=random.getstate()
    assert gen.should_generate_incident_c_cs(42) is expected
    rng.random.assert_called_once_with();factory.assert_called_once()
    assert random.getstate()==state and gen.INCIDENT_C_GENERAL_CS_PROBABILITY==.20


def test_deterministic_rng_repeats_without_global_rng_changes():
    state=random.getstate()
    assert gen.should_generate_incident_c_cs(42)==gen.should_generate_incident_c_cs(42)
    assert random.getstate()==state


def test_record_uses_actual_stage_time_and_no_payment_or_hidden_cause(case):
    record=gen.generate_incident_c_cs_ticket_record(42,1,case.attempt['ended_at'],'아데나')
    assert record['created_at']==case.attempt['ended_at'] and record['related_stage_id']==1
    assert record['category']=='balance' and record['status']=='open'
    assert record['related_payment_id'] is record['related_crash_event_id'] is None
    assert '아데나' in record['content'] and 'adena_balance_issue' not in record['content']
    assert '환불' not in record['content'] and '20%' not in record['content']


@pytest.mark.parametrize('uid,stage,naive,name',[(True,1,False,'아데나'),(1,0,False,'아데나'),
    (1,1,True,'아데나'),(1,1,False,' ')])
def test_record_rejects_invalid_cause_inputs(case,uid,stage,naive,name):
    at=case.attempt['ended_at'].replace(tzinfo=None) if naive else case.attempt['ended_at']
    with pytest.raises(ValueError):gen.generate_incident_c_cs_ticket_record(uid,stage,at,name)


@pytest.mark.parametrize('positive',[True,False])
def test_owner_once_including_negative_and_never_excludes_future_required_user(case,monkeypatch,positive):
    c=case
    context=SimpleNamespace(balance_incident_rule=c.rule,start_date=c.at.date(),end_date=c.at.date(),
        required_refund_source='balance_complaint',user_profile=SimpleNamespace(user_id=42,random_seed=42))
    state=owner._AnalysisPeriodState()
    records=SimpleNamespace(prepared=SimpleNamespace(result=SimpleNamespace(stage_attempt_records=[c.attempt]),
        party_character_ids=[1,2,8]),stage_attempt_ids=[101])
    service=Mock(return_value=701 if positive else None)
    monkeypatch.setattr(owner,'generate_and_save_incident_c_cs_ticket_with_connection',service)
    context.connection=object()
    session=SimpleNamespace(record=dict(platform='ios',game_version_id=1))
    for _ in range(3):owner._observe_analysis_incident_c(context,state,session,records,0)
    service.assert_called_once_with(connection=context.connection,user_id=42,stage_attempt_id=101,
        occurred_at=c.attempt['ended_at'],random_seed=42)
    assert state.balance_cs_checked and state.balance_cs_ticket_id==(701 if positive else None)


def test_batch_observation_preserves_original_returns_and_rng(case):
    from scripts.verify_analysis_batch import observe_incident_c
    from src.generators import gacha_generator as gacha,stage_attempt_generator as stage
    from src.services import stage_attempt_service as storage
    chars={c:SimpleNamespace(rarity=r,is_pickup=p,character_code=code) for c,r,p,code in
        [(1,3,False,'A'),(2,4,False,'B'),(3,5,False,'C'),(8,5,True,'ADENA')]}
    def run():
        rng=random.Random(42)
        pull=gacha.select_gacha_character_id(list(chars),chars,rng)
        party=storage.generate_stage_session_party(player_type='normal',owned_character_ids=list(chars),
            session_started_at=case.at,acquired_at_by_character_id={c:case.at for c in chars},
            power_contribution_by_character_id={c:300 for c in chars},adena_character_id=8,rng=rng)
        return pull,party,stage.apply_adena_win_probability_bonus(.85,True),rng.getstate()
    before=run();result={}
    with ExitStack() as cleanup:
        observe_incident_c(cleanup,result)
        assert run()==before
        assert result['incident_c_execution']['gacha']['0.03']['draws']==1
        assert result['incident_c_execution']['bonus']['adena']['errors']==0
    assert run()==before
