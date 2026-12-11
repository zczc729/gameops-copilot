from datetime import date
import random
from unittest.mock import Mock
import pytest
from src.generators import mission_generator as mission

@pytest.mark.parametrize('profile,weights', list(mission.MISSION_OUTCOME_WEIGHTS.items()))
@pytest.mark.parametrize('region', ['complete','abandon','started'])
def test_approved_conditional_thresholds(monkeypatch,profile,weights,region):
    c,a,_=weights
    draw={'complete':c-1e-9,'abandon':c,'started':c+a}[region]
    streams=iter([Mock(random=Mock(return_value=draw)),Mock(random=Mock(return_value=.5))])
    monkeypatch.setattr(mission,'_MissionRandom',lambda seed:next(streams))
    result=mission.plan_mission_decision(profile,42,date(2026,9,25))
    assert result.outcome=={'complete':'completed','abandon':'abandoned','started':'started'}[region]
    if region!='complete': assert (result.reward_gold,result.reward_material,result.account_exp)==(0,0,0)

@pytest.mark.parametrize('draw,expected',[(0,(1000,0,0)),(.45-1e-9,(1000,0,0)),(.45,(0,10,0)),(.8-1e-9,(0,10,0)),(.8,(0,0,50)),(.999,(0,0,50))])
def test_exactly_one_approved_bonus(monkeypatch,draw,expected):
    streams=iter([Mock(random=Mock(return_value=0)),Mock(random=Mock(return_value=draw))])
    monkeypatch.setattr(mission,'_MissionRandom',lambda seed:next(streams))
    result=mission.plan_mission_decision('normal',42,date(2026,9,25))
    assert (result.reward_gold,result.reward_material,result.account_exp)==expected

def test_replay_is_independent_of_global_and_owner_rng():
    before=random.getstate()
    owner=random.Random(42);owner_before=owner.getstate()
    a=mission.plan_mission_decision('light',1729,date(2026,9,25))
    assert a==mission.plan_mission_decision('light',1729,date(2026,9,25))
    assert random.getstate()==before and owner.getstate()==owner_before
