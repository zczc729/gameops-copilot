"""Approved daily diamond policy; no draws from the user's existing behavior RNG."""
from datetime import date, datetime
import hashlib
from random import Random as _DiamondRandom

from src.generation_config import DIAMOND_GACHA_PROBABILITIES
from src.generators.gacha_generator import (
    determine_gacha_candidate_character_ids, determine_gacha_group_weights,
)


def diamond_gacha_rng(random_seed: int, day: date, namespace: str):
    if isinstance(random_seed, bool) or not isinstance(random_seed, int):
        raise ValueError('diamond random_seed must be an integer')
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ValueError('diamond day must be a date')
    key = f'diamond_gacha_v1|{namespace}|{random_seed}|{day.isoformat()}'
    return _DiamondRandom(int.from_bytes(hashlib.sha256(key.encode()).digest(), 'big'))


def should_use_diamond_gacha(player_type: str, random_seed: int, day: date) -> bool:
    if player_type not in DIAMOND_GACHA_PROBABILITIES:
        raise ValueError('unsupported diamond gacha player_type')
    return diamond_gacha_rng(random_seed, day, 'decision').random() < DIAMOND_GACHA_PROBABILITIES[player_type]


def has_diamond_gacha_candidates(characters_by_id, levels, at) -> bool:
    """The existing no-candidate/Adena-only failures are ineligible before a trial.

    An actual summon still calls the unchanged generator and propagates its
    ValueError. Unknown groups/master errors are not converted into absence.
    """
    candidates = determine_gacha_candidate_character_ids(characters_by_id, levels, at)
    groups = list(dict.fromkeys(
        f'pickup_{characters_by_id[c].rarity}' if characters_by_id[c].is_pickup
        else f'rarity_{characters_by_id[c].rarity}' for c in candidates))
    try:
        determine_gacha_group_weights(groups)
    except ValueError:
        return False
    return True
