"""One free summon through the existing selector and acquisition/breakthrough path."""
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from src.generation_config import FREE_GACHA_PROBABILITIES, GAME_TIMEZONE
from src.generators.free_gacha_generator import (
    free_gacha_rng, has_free_gacha_candidates, should_use_free_gacha,
)
from src.generators.gacha_generator import generate_gacha_pull_results
from src.repositories.free_gacha_repository import fetch_free_gacha_context_for_update
from src.repositories.user_character_repository import fetch_user_character_state
from src.services.gacha_service import save_gacha_pull_results


@dataclass(frozen=True)
class FreeGachaDecision:
    user_id: int
    day: date
    player_type: str
    session_id: int
    occurred_at: datetime
    probability: float
    selected: bool
    gacha_pull_id: Optional[int] = None


def _save_free_pull(connection, user_id, session_id, at, banner_code, characters_by_id, rng, power, state):
    levels, contributions, ids, _ = state
    # Validate the entire one-pull result before its first INSERT. The existing
    # free/0 branch never calls the cost repository, including for duplicates.
    results, _ = generate_gacha_pull_results(characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=levels, power_contribution_by_character_id=contributions,
        current_user_power=power, pulled_at=at, pull_count=1, rng=rng)
    saved = save_gacha_pull_results(connection=connection, user_id=user_id, session_id=session_id,
        pulled_at=at, banner_code=banner_code, cost_resource_type='free', cost_amount=0,
        acquisition_source='free_gacha', pull_results=results, user_character_id_by_character_id=ids)
    return saved[0]


def generate_and_save_free_gacha_pull_with_connection(connection, user_id, session_id, at,
        banner_code, characters_by_id, rng):
    """Execute explicitly; unavailable candidates keep the original ValueError.

    No new transaction, savepoint, commit, resource cost, retry or time correction.
    Any persistence failure propagates for the enclosing user transaction rollback.
    """
    power = fetch_free_gacha_context_for_update(connection,user_id,session_id,at)
    state = fetch_user_character_state(connection,user_id)
    return _save_free_pull(connection,user_id,session_id,at,banner_code,characters_by_id,rng,power,state)


def decide_and_save_daily_free_gacha_with_connection(connection, user_id, session_id, at,
        banner_code, player_type, random_seed, characters_by_id, decisions):
    """First eligible KST-date trial only; owner caches positives AND negatives.

    No ticket/diamond balance or payer/signup/level restrictions. Ineligible
    candidates leave the day's trial unused. Discard cache with owner on rollback.
    """
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError('free gacha time must be aware')
    if player_type not in FREE_GACHA_PROBABILITIES:
        raise ValueError('unsupported free gacha player_type')
    day = at.astimezone(GAME_TIMEZONE).date()
    if day in decisions:
        cached = decisions[day]
        if cached.user_id != user_id:
            raise ValueError('free gacha decision cache belongs to another user')
        return cached
    power = fetch_free_gacha_context_for_update(connection,user_id,session_id,at)
    state = fetch_user_character_state(connection,user_id)
    if not has_free_gacha_candidates(characters_by_id,state[0],at):
        return None
    selected = should_use_free_gacha(player_type,random_seed,day)
    gid = (_save_free_pull(connection,user_id,session_id,at,banner_code,characters_by_id,
           free_gacha_rng(random_seed,day,'pull'),power,state) if selected else None)
    decision = FreeGachaDecision(user_id,day,player_type,session_id,at,
        FREE_GACHA_PROBABILITIES[player_type],selected,gid)
    decisions[day] = decision
    return decision
