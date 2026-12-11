from datetime import date, datetime
from unittest.mock import Mock
import random

import pytest
from src.generators import free_gacha_generator as policy
from src.generators.diamond_gacha_generator import diamond_gacha_rng
from src.generation_config import FREE_GACHA_PROBABILITIES, GACHA_TICKET_USE_PROBABILITIES

DAY = date(2026, 9, 30)


@pytest.mark.parametrize('profile,p',[('light',.20),('normal',.35),('hardcore',.50),('churn_risk',.10)])
@pytest.mark.parametrize('edge',['below','equal','above'])
def test_exact_approved_probability_one_free_draw(monkeypatch,profile,p,edge):
    rng=Mock();rng.random.return_value=p+{'below':-1e-9,'equal':0,'above':1e-9}[edge]
    stream=Mock(return_value=rng);monkeypatch.setattr(policy,'free_gacha_rng',stream)
    assert policy.should_use_free_gacha(profile,42,DAY)==(edge=='below')
    stream.assert_called_once_with(42,DAY,'decision');rng.random.assert_called_once_with()
    assert FREE_GACHA_PROBABILITIES[profile]==p and p!=GACHA_TICKET_USE_PROBABILITIES[profile]


@pytest.mark.parametrize('seed',[0,42,1729])
def test_streams_repeat_without_sharing_diamond_or_main_rng(seed):
    main=random.Random(seed);before=main.getstate()
    values=[policy.free_gacha_rng(seed,DAY,k).random() for k in ('decision','pull')]
    assert values==[policy.free_gacha_rng(seed,DAY,k).random() for k in ('decision','pull')]
    assert values[0]!=values[1] and values[0]!=diamond_gacha_rng(seed,DAY,'decision').random()
    assert values[0]!=policy.free_gacha_rng(seed,date(2026,10,1),'decision').random()
    assert main.getstate()==before


@pytest.mark.parametrize('seed,day',[(True,DAY),(1.5,DAY),(42,datetime(2026,9,30)),(42,'2026-09-30')])
def test_bad_seed_or_day_rejected(seed,day):
    with pytest.raises(ValueError):policy.free_gacha_rng(seed,day,'decision')


def test_bad_profile_does_not_draw(monkeypatch):
    stream=Mock();monkeypatch.setattr(policy,'free_gacha_rng',stream)
    with pytest.raises(ValueError):policy.should_use_free_gacha('other',42,DAY)
    assert not stream.called
