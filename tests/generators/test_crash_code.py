"""Crash code follows the original probability branch without extra draws."""
from copy import deepcopy
from datetime import datetime, timedelta
import random
import pytest
from src.generation_config import GAME_TIMEZONE
from src.generators.crash_generator import determine_crash_code, determine_crash_probability

START = datetime(2026, 9, 26, 10, tzinfo=GAME_TIMEZONE)
END = datetime(2026, 9, 28, 18, tzinfo=GAME_TIMEZONE)
EPSILON = timedelta(microseconds=1)

@pytest.fixture
def rule():
    return dict(starts_at=START, ends_at=END, target_platform='ios', target_version_id=2,
                target_stage_id=3, parameter_config=dict(baseline_crash_probability=.01,
                incident_crash_probability=.18, crash_code='IOS_STAGE_1_3_EFFECT_PIPELINE'))

@pytest.mark.parametrize('platform,version,stage,at,probability,code', [
    ('ios', 2, 3, START, .18, 'IOS_STAGE_1_3_EFFECT_PIPELINE'),
    ('ios', 2, 3, END-EPSILON, .18, 'IOS_STAGE_1_3_EFFECT_PIPELINE'),
    ('ios', 2, 3, START-EPSILON, .01, 'BASELINE_CRASH'),
    ('ios', 2, 3, END, .01, 'BASELINE_CRASH'),
    ('ios', 2, 3, END+EPSILON, .01, 'BASELINE_CRASH'),
    ('android', 4, 3, START, .01, 'BASELINE_CRASH'),
    ('android', 2, 3, START, .01, 'BASELINE_CRASH'),
    ('ios', 1, 3, START, .01, 'BASELINE_CRASH'),
    ('ios', 3, 3, START, .01, 'BASELINE_CRASH'),
    ('ios', 2, 4, START, .01, 'BASELINE_CRASH'),
])
def test_code_and_probability_share_branch(rule, platform, version, stage, at, probability, code):
    before_rule, before_rng = deepcopy(rule), random.getstate()
    args = (platform, version, stage, at, rule)
    assert determine_crash_probability(*args) == probability
    assert determine_crash_code(*args) == code
    assert rule == before_rule and random.getstate() == before_rng

@pytest.mark.parametrize('baseline,incident', [(.01, .01), (.18, .01)])
@pytest.mark.parametrize('version,expected', [(2, 'IOS_STAGE_1_3_EFFECT_PIPELINE'), (3, 'BASELINE_CRASH')])
def test_code_uses_branch_not_probability_value(rule, baseline, incident, version, expected):
    rule['parameter_config'].update(baseline_crash_probability=baseline, incident_crash_probability=incident)
    assert determine_crash_code('ios', version, 3, START, rule) == expected

def test_incident_code_remains_configured(rule):
    rule['parameter_config']['crash_code'] = 'CONFIGURED_INCIDENT'
    assert determine_crash_code('ios', 2, 3, START, rule) == 'CONFIGURED_INCIDENT'
    assert determine_crash_code('android', 4, 3, START, rule) == 'BASELINE_CRASH'
