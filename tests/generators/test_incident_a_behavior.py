from datetime import datetime
from unittest.mock import Mock

import pytest

from src.generators import incident_a_generator as incident
from src.generators.stage_attempt_generator import calculate_post_loss_action_probabilities
from src.generators.growth_action_generator import should_generate_daily_growth_action


@pytest.fixture
def rule():
    return dict(parameter_config=dict(session_end_bonus_pp=10,growth_retry_bonus_pp=5,
        immediate_retry_penalty_pp=5,next_day_login_penalty_pp=8,
        churn_risk_extra_session_end_pp=10,churn_risk_extra_login_penalty_pp=10,
        long_stay_failure_count=5,long_stay_days=2,
        cs_ticket_probability=dict(light=.05,normal=.08,hardcore=.10,churn_risk=.12)))


@pytest.mark.parametrize('profile', ['light','normal','hardcore','churn_risk'])
@pytest.mark.parametrize('streak', [1,2,3,5])
@pytest.mark.parametrize('long_stay', [False,True])
def test_original_adjustments_sum_before_existing_normalization(rule,profile,streak,long_stay):
    from src.generators.stage_attempt_generator import POST_LOSS_ACTION_PROBABILITIES
    adjustments=incident.incident_a_action_adjustments(rule,profile,long_stay)
    assert adjustments['growth_retry']==.05  # 장기 체류 +.10을 섞지 않는다.
    raw=POST_LOSS_ACTION_PROBABILITIES[profile].copy()
    if streak>=2:
        raw['session_end']+=.10;raw['immediate_retry']-=.05;raw['previous_stage_repeat']-=.05
    if streak>=3:raw['session_end']+=.15
    for action,value in adjustments.items():raw[action]+=value
    result=calculate_post_loss_action_probabilities(profile,streak,adjustments)
    assert result==pytest.approx({key:value/sum(raw.values()) for key,value in raw.items()})
    assert sum(result.values())==pytest.approx(1)


@pytest.mark.parametrize('profile', ['light','normal','hardcore','churn_risk'])
def test_daily_distinct_conditions_and_crash_max_combine_once(rule,profile):
    conditions={}
    for streak in (1,2,3,4,5):
        conditions.update(incident.incident_a_login_penalties(rule,profile,streak,True))
    extra=10 if profile=='churn_risk' else 0
    total=8+extra+incident.THREE_LOSS_LOGIN_PENALTY_PP[profile]+8+extra
    assert sum(conditions.values())==total
    assert incident.combine_incident_a_login_probability(.82,.70,conditions)==pytest.approx(max(.05,.70-total/100))
    assert incident.combine_incident_a_login_probability(.82,0,conditions)==0


@pytest.mark.parametrize('base,crash,penalties,expected',[(.50,.38,{'a':100},.05),(1.,1.,{'a':0},.98),(.60,.55,{},.55)])
def test_probability_bounds_and_unaffected_branch(base,crash,penalties,expected):
    assert incident.combine_incident_a_login_probability(base,crash,penalties)==pytest.approx(expected)


def test_long_stay_bonus_changes_only_existing_daily_draw():
    rng=Mock(random=Mock(return_value=.40))
    assert not should_generate_daily_growth_action('light',False,rng)
    assert should_generate_daily_growth_action('light',False,rng,is_long_stay=True)
    assert rng.random.call_count==2


@pytest.mark.parametrize('profile', ['light','normal','hardcore','churn_risk'])
def test_original_cs_probability_and_separate_seed_stream(rule,profile,monkeypatch):
    probability=rule['parameter_config']['cs_ticket_probability'][profile]
    rng=Mock(random=Mock(return_value=probability))
    monkeypatch.setattr(incident,'_IncidentRandom',lambda seed:rng)
    assert not incident.should_generate_incident_a_cs(42,'stage_1_4_difficulty_spike',probability)
    rng.random.return_value=probability-1e-9
    assert incident.should_generate_incident_a_cs(42,'stage_1_4_difficulty_spike',probability)
