from datetime import date, datetime
from unittest.mock import Mock
import random

import pytest
from src.generators import diamond_gacha_generator as policy
from src.generation_config import DIAMOND_GACHA_COST, DIAMOND_GACHA_PROBABILITIES

DAY = date(2026, 9, 30)


@pytest.mark.parametrize('profile,p', [('light', .15), ('normal', .30), ('hardcore', .45), ('churn_risk', .10)])
@pytest.mark.parametrize('edge', ['below', 'equal', 'above'])
def test_approved_probability_uses_exactly_one_dedicated_draw(monkeypatch, profile, p, edge):
    draw = p + {'below': -1e-9, 'equal': 0, 'above': 1e-9}[edge]
    rng = Mock(); rng.random.return_value = draw
    stream = Mock(return_value=rng)
    monkeypatch.setattr(policy, 'diamond_gacha_rng', stream)
    assert policy.should_use_diamond_gacha(profile, 42, DAY) == (edge == 'below')
    stream.assert_called_once_with(42, DAY, 'decision')
    rng.random.assert_called_once_with()
    assert DIAMOND_GACHA_PROBABILITIES[profile] == p and DIAMOND_GACHA_COST == 100


@pytest.mark.parametrize('seed', [0, 42, 1729])
def test_stream_is_repeatable_separate_from_day_namespace_and_main_rng(seed):
    main = random.Random(seed); before = main.getstate()
    a = [policy.diamond_gacha_rng(seed, DAY, key).random() for key in ('decision', 'pull')]
    assert a == [policy.diamond_gacha_rng(seed, DAY, key).random() for key in ('decision', 'pull')]
    assert a[0] != a[1]
    assert a[0] != policy.diamond_gacha_rng(seed, date(2026, 10, 1), 'decision').random()
    assert main.getstate() == before


@pytest.mark.parametrize('seed,day', [(True, DAY), (1.5, DAY), (42, datetime(2026, 9, 30)), (42, '2026-09-30')])
def test_invalid_seed_or_day_is_rejected(seed, day):
    with pytest.raises(ValueError): policy.diamond_gacha_rng(seed, day, 'decision')


def test_unknown_profile_does_not_create_or_consume_stream(monkeypatch):
    stream = Mock(); monkeypatch.setattr(policy, 'diamond_gacha_rng', stream)
    with pytest.raises(ValueError): policy.should_use_diamond_gacha('other', 42, DAY)
    assert not stream.called
