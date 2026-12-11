from datetime import date, datetime
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators.general_login_generator import calculate_general_login_probability
from src.services import general_login_service as service


BASES = dict(light=.60, normal=.82, hardcore=.96, churn_risk=.50)
THREE = dict(light=12, normal=7, hardcore=3, churn_risk=20)


@pytest.mark.parametrize('profile', BASES)
@pytest.mark.parametrize('streak', [0,1,2,3,8])
def test_original_general_bases_and_only_three_loss_penalty(profile, streak):
    base = BASES[profile]
    facts = dict(losses=10,max_loss_streak=streak,long_stay=False,
                 new_stage_clear=True,general_five=True,adena=True,successful_payment=True)
    p, general, combined = calculate_general_login_probability(profile,base,base,facts,{})
    expected = THREE[profile] if streak >= 3 else 0
    assert general == dict(three_losses=expected,long_stay=0)
    assert p == pytest.approx(base-expected/100)
    assert combined['incident_a'] == 0


@pytest.mark.parametrize('profile', BASES)
def test_long_stay_original_extra_churn_penalty_once(profile):
    facts = dict(max_loss_streak=3,long_stay=True)
    base = BASES[profile]
    p, general, _ = calculate_general_login_probability(profile,base,base,facts,{})
    long = 18 if profile == 'churn_risk' else 8
    assert general['long_stay'] == long
    assert p == pytest.approx(max(.05,base-(long+THREE[profile])/100))


@pytest.mark.parametrize('a_three,a_stay,expected', [(7,8,15),(20,18,38),(1,1,15)])
def test_same_cause_max_and_independent_a_and_crash_add(a_three,a_stay,expected):
    facts = dict(max_loss_streak=8,long_stay=True)
    penalties = dict(three_losses=a_three,long_stay=a_stay,incident_a=8)
    before = penalties.copy()
    p, _, combined = calculate_general_login_probability('normal',.82,.70,facts,penalties)
    assert combined['three_losses']+combined['long_stay'] == expected
    assert p == pytest.approx(max(.05,.82-(12+expected+8)/100))
    assert penalties == before


@pytest.mark.parametrize('base,crash,expected', [(1,1,.98),(.01,.01,.05),(.82,0,0)])
def test_general_limits_and_crash_zero_priority(base,crash,expected):
    facts = dict(max_loss_streak=0,long_stay=False)
    p, _, _ = calculate_general_login_probability('normal',base,crash,facts,{})
    assert p == expected


def test_service_reads_only_and_does_not_draw_or_control_transaction(monkeypatch):
    facts = dict(signup_at=datetime(2026,9,1,tzinfo=GAME_TIMEZONE),
                 max_loss_streak=3,long_stay=False)
    fetch = Mock(return_value=facts)
    monkeypatch.setattr(service,'fetch_previous_day_login_experience',fetch)
    c = Mock()
    d = service.prepare_general_login_decision_with_connection(c,1,date(2026,9,26),
        'normal',.82,.82,{})
    assert d.probability == pytest.approx(.75) and d.is_login is None
    assert c.mock_calls == []
    fetch.assert_called_once_with(c,1,date(2026,9,26))


def test_service_rejects_d1_instead_of_reusing_general_rules(monkeypatch):
    monkeypatch.setattr(service,'fetch_previous_day_login_experience',Mock(return_value=dict(
        signup_at=datetime(2026,9,25,tzinfo=GAME_TIMEZONE))))
    with pytest.raises(ValueError,match='D1-only'):
        service.prepare_general_login_decision_with_connection(Mock(),1,date(2026,9,26),'normal',.82,.82,{})
