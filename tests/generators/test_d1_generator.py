"""Original D1 values and explicitly approved daily aggregation/combination."""
from datetime import datetime, timedelta, timezone
from random import Random
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators.d1_generator import calculate_d1_probability, d1_date
from src.generators.session_generator import generate_daily_session_timings
from src.services import d1_service


def facts(**changes):
    return dict(new_stage_clear=False, regular_growth_before=0, regular_growth_delta=0,
                general_five=False, adena=False, successful_payment=False, losses=0,
                max_loss_streak=0, long_stay=False, crashes=0,
                unreconnected_crashes=0, **{}) | changes


@pytest.mark.parametrize('profile,base', [('light', .62), ('normal', .82),
                                         ('hardcore', .95), ('churn_risk', .48)])
def test_original_bases_are_not_the_statistical_target(profile, base):
    p, positive, negative, forced = calculate_d1_probability(profile, facts(), .5, .5, {})
    assert p == base and not any(positive.values()) and not any(negative.values())
    assert not forced


@pytest.mark.parametrize('delta,expected', [(99, 0), (100, 3), (101, 3)])
def test_growth_threshold_uses_first_regular_growth_denominator(delta, expected):
    _, positive, _, _ = calculate_d1_probability('light', facts(
        regular_growth_before=1000, regular_growth_delta=delta), .7, .7, {})
    assert positive['growth'] == expected


@pytest.mark.parametrize('streak,expected', [(0, 0), (1, 2), (2, 7), (3, 17), (9, 17)])
def test_loss_stages_apply_once_even_after_repeated_qualifications(streak, expected):
    p, _, negative, _ = calculate_d1_probability('normal', facts(
        losses=streak * 3, max_loss_streak=streak), .82, .82, {})
    assert sum(negative.values()) == expected
    assert p == pytest.approx(.82 - expected / 100)


@pytest.mark.parametrize('a_three,a_stay,expected', [(3, 8, 25), (12, 8, 27), (20, 18, 45)])
def test_same_cause_uses_maximum_while_loss_stages_and_exposure_add(a_three, a_stay, expected):
    _, _, negative, _ = calculate_d1_probability('normal', facts(
        losses=10, max_loss_streak=5, long_stay=True), .82, .82,
        dict(three_losses=a_three, long_stay=a_stay, incident_a=2))
    assert sum(negative.values()) == expected + 2


@pytest.mark.parametrize('reconnect,common,expected', [(True, .05, 10), (True, .12, 12),
                                                     (False, .12, 20)])
def test_crash_nested_additional_penalty_not_added_again(reconnect, common, expected):
    _, _, negative, _ = calculate_d1_probability('normal', facts(
        crashes=2, unreconnected_crashes=0 if reconnect else 1), .82, .82-common, {})
    assert negative['crash'] == expected


def test_positive_conditions_once_and_d1_only_limits():
    p, positive, _, _ = calculate_d1_probability('hardcore', facts(new_stage_clear=True,
        regular_growth_before=1000, regular_growth_delta=300, general_five=True,
        adena=True, successful_payment=True), .9, .9, {})
    assert positive == dict(stage_clear=3, growth=3, general_five=5, adena=8, payment=2)
    assert p == .98
    p, _, _, _ = calculate_d1_probability('churn_risk', facts(losses=5,
        max_loss_streak=5, long_stay=True, crashes=1, unreconnected_crashes=1), .5, .5,
        dict(three_losses=20, long_stay=18, incident_a=20))
    assert p == .1


@pytest.mark.parametrize('forced', [False, True])
def test_service_one_draw_or_forced_zero_without_transaction_control(monkeypatch, forced):
    connection = Mock()
    monkeypatch.setattr(d1_service, 'fetch_d1_first_day_experience', Mock(return_value=facts()))
    rng = Random(42); expected = Random(42)
    decision = d1_service.decide_d1_login_with_connection(connection, 1,
        datetime(2026, 9, 24, 12, tzinfo=GAME_TIMEZONE), 'normal', rng, .82,
        0 if forced else .82, {}, forced)
    if not forced:
        assert decision.is_login == (expected.random() < .82)
    else:
        assert not decision.is_login and decision.probability == 0
    assert rng.getstate() == expected.getstate() and not connection.mock_calls


@pytest.mark.parametrize('returned', [False, True])
def test_known_session_decision_never_draws_login_again(monkeypatch, returned):
    import src.generators.session_generator as module
    draw = Mock(side_effect=AssertionError('duplicate login draw'))
    monkeypatch.setattr(module, 'should_login', draw)
    result = generate_daily_session_timings(datetime(2026, 9, 25).date(), 'normal',
        .82, Random(42), [], calendar_day_only=True, login_decision=returned)
    assert bool(result) is returned
    draw.assert_not_called()


def test_signup_date_is_kst_and_requires_timezone():
    at = datetime(2026, 9, 24, 16, tzinfo=timezone.utc)
    assert d1_date(at).isoformat() == '2026-09-26'
    with pytest.raises(ValueError):
        d1_date(at.replace(tzinfo=None))
