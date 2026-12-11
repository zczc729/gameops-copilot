"""Approved free-summon policy with independent daily decision/result streams."""
from datetime import date, datetime
import hashlib
from random import Random as _FreeRandom

from src.generation_config import FREE_GACHA_PROBABILITIES
from src.generators.gacha_generator import (
    determine_gacha_candidate_character_ids, determine_gacha_group_weights,
)


def free_gacha_rng(random_seed: int, day: date, namespace: str):
    if isinstance(random_seed, bool) or not isinstance(random_seed, int):
        raise ValueError('free gacha random_seed must be an integer')
    if not isinstance(day, date) or isinstance(day, datetime):
        raise ValueError('free gacha day must be a date')
    key = f'free_gacha_v1|{namespace}|{random_seed}|{day.isoformat()}'
    return _FreeRandom(int.from_bytes(hashlib.sha256(key.encode()).digest(), 'big'))


def should_use_free_gacha(player_type: str, random_seed: int, day: date) -> bool:
    if player_type not in FREE_GACHA_PROBABILITIES:
        raise ValueError('unsupported free gacha player_type')
    return free_gacha_rng(random_seed, day, 'decision').random() < FREE_GACHA_PROBABILITIES[player_type]


def has_free_gacha_candidates(characters_by_id, levels, at) -> bool:
    """No trial for empty/Adena-only candidates; actual execution keeps ValueError.

    Reuse the existing release/max-breakthrough and fixed-pickup validation.
    Master/config errors other than unavailable groups still propagate.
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
