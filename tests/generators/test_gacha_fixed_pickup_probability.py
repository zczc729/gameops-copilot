"""Fixed 3% at every eligible draw, with unchanged normal-case RNG calls."""
from datetime import datetime
from fractions import Fraction
from itertools import combinations,permutations
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE,GACHA_GROUP_WEIGHTS
from src.generators import gacha_generator as gen
from src.models.character_models import CharacterConfig

ORDINARY=['rarity_3','rarity_4','rarity_5']
SUBSETS=[list(c) for n in range(1,4) for c in combinations(ORDINARY,n)]


@pytest.mark.parametrize('ordinary',SUBSETS)
def test_every_surviving_ordinary_subset_keeps_exact_three_percent(ordinary):
    groups=ordinary+['pickup_5'];weights=gen.determine_gacha_group_weights(groups)
    total=sum(weights)
    assert Fraction(weights[-1],total)==Fraction(3,100)
    assert sum(Fraction(w,total) for w in weights[:-1])==Fraction(97,100)
    for i,group in enumerate(ordinary):
        assert Fraction(weights[i],weights[0])==Fraction(GACHA_GROUP_WEIGHTS[group],GACHA_GROUP_WEIGHTS[ordinary[0]])


@pytest.mark.parametrize('ordinary',SUBSETS)
def test_excluded_pickup_preserves_original_ordinary_weights(ordinary):
    assert gen.determine_gacha_group_weights(ordinary)==[GACHA_GROUP_WEIGHTS[g] for g in ordinary]


def test_common_group_exhaustion_is_three_percent_instead_of_three_over_35():
    weights=gen.determine_gacha_group_weights(['rarity_4','rarity_5','pickup_5'])
    assert weights==[2619,485,96]
    assert [Fraction(w,sum(weights)) for w in weights]==[Fraction(2619,3200),Fraction(485,3200),Fraction(3,100)]


@pytest.fixture
def chars():
    at=datetime(2026,9,26,10,tzinfo=GAME_TIMEZONE)
    return {cid:CharacterConfig(cid,'ADENA' if cid==8 else f'C{cid}',f'C{cid}',rarity,'attack',at,cid==8,True)
            for cid,rarity in [(1,3),(2,4),(3,5),(8,5)]}


@pytest.mark.parametrize('order',list(permutations([1,2,3,8]))+list(permutations([1,2,3])))
def test_unexhausted_and_pre_pickup_results_and_rng_states_match_original_contract(chars,order):
    # Reference is the pre-change public contract: group weights, followed by a
    # uniform choice inside that group. No fixture or generated row is replaced.
    rng=random.Random(42);original=random.Random(42)
    members={}
    for cid in order:
        c=chars[cid];group=f'pickup_{c.rarity}' if c.is_pickup else f'rarity_{c.rarity}'
        members.setdefault(group,[]).append(cid)
    groups=list(members)
    for _ in range(30):
        group=original.choices(groups,weights=[GACHA_GROUP_WEIGHTS[g] for g in groups],k=1)[0]
        expected=original.choice(members[group])
        assert gen.select_gacha_character_id(list(order),chars,rng)==expected
        assert rng.getstate()==original.getstate()


@pytest.mark.parametrize('draw,expected',[(.969999,False),(.97,True),(.999999,True)])
@pytest.mark.parametrize('candidates',[[1,2,3,8],[2,3,8],[3,8]])
def test_actual_group_selection_boundary_and_one_group_one_character_call(chars,draw,expected,candidates):
    class FixedDraw:
        def __init__(self):self.calls=[]
        def random(self):return draw
        def choices(self,population,weights,k):
            self.calls.append('group')
            return random.Random.choices(self,population,weights=weights,k=k)
        def choice(self,population):self.calls.append('character');return population[0]
    rng=FixedDraw()
    assert (gen.select_gacha_character_id(candidates,chars,rng)==8) is expected
    assert rng.calls==['group','character']


@pytest.mark.parametrize('candidates',[[],[8]])
def test_empty_or_only_pickup_fails_before_any_rng(chars,candidates):
    rng=Mock(spec=random.Random)
    with pytest.raises(ValueError):gen.select_gacha_character_id(candidates,chars,rng)
    assert rng.mock_calls==[]


def test_release_and_max_breakthrough_still_filter_actual_candidates(chars):
    at=chars[8].released_at
    assert 8 not in gen.determine_gacha_candidate_character_ids(chars,{},at.replace(day=25))
    assert 8 in gen.determine_gacha_candidate_character_ids(chars,{8:5},at)
    assert 8 not in gen.determine_gacha_candidate_character_ids(chars,{8:6},at)


def test_probability_helper_never_consumes_global_rng():
    state=random.getstate()
    for ordinary in SUBSETS:gen.determine_gacha_group_weights(ordinary+['pickup_5'])
    assert random.getstate()==state
