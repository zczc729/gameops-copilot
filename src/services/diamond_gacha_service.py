"""One real diamond summon through the existing generator, persistence and ledger."""
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from src.generation_config import DIAMOND_GACHA_COST, DIAMOND_GACHA_PROBABILITIES, GAME_TIMEZONE
from src.generators.diamond_gacha_generator import (
    diamond_gacha_rng, has_diamond_gacha_candidates, should_use_diamond_gacha,
)
from src.generators.gacha_generator import generate_gacha_pull_results
from src.repositories.diamond_gacha_repository import fetch_diamond_gacha_context_for_update
from src.repositories.user_character_repository import fetch_user_character_state
from src.services.gacha_service import save_gacha_pull_results


@dataclass(frozen=True)
class DiamondGachaDecision:
    user_id: int
    day: date
    player_type: str
    session_id: int
    occurred_at: datetime
    probability: float
    selected: bool
    balance_before: int
    gacha_pull_id: Optional[int] = None


def _save_diamond_pull(connection, user_id, session_id, at, banner_code, characters_by_id, rng, power, character_state):
    levels, contributions, ids, _ = character_state
    # Preserve the original candidate validation, fixed 3% selector, acquisition
    # and breakthrough logic. Validate the whole (one-pull) result before writes.
    results, _ = generate_gacha_pull_results(characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=levels, power_contribution_by_character_id=contributions,
        current_user_power=power, pulled_at=at, pull_count=1, rng=rng)
    saved = save_gacha_pull_results(connection=connection, user_id=user_id, session_id=session_id,
        pulled_at=at, banner_code=banner_code, cost_resource_type='diamond', cost_amount=DIAMOND_GACHA_COST,
        acquisition_source='diamond_gacha', pull_results=results, user_character_id_by_character_id=ids)
    return saved[0]


def generate_and_save_diamond_gacha_pull_with_connection(connection, user_id, session_id, at,
        banner_code, characters_by_id, rng):
    """Explicit execution: insufficient funds or unavailable candidates raise before writes.

    No commit, savepoint, timestamp correction, retry or swallowed exception.
    The enclosing user transaction must roll back on any persistence failure.
    """
    power, balance = fetch_diamond_gacha_context_for_update(connection, user_id, session_id, at)
    if balance < DIAMOND_GACHA_COST:
        raise ValueError('insufficient diamond balance')
    state = fetch_user_character_state(connection, user_id)
    return _save_diamond_pull(connection,user_id,session_id,at,banner_code,characters_by_id,rng,power,state)


def decide_and_save_daily_diamond_gacha_with_connection(connection, user_id, session_id, at,
        banner_code, player_type, random_seed, characters_by_id, decisions):
    """At the first eligible opportunity only; owner caches positives AND negatives.

    Ineligible funds/candidates do not consume a trial or populate the cache.
    Decision and pull have separate deterministic namespaces, neither uses the
    user's existing behavior RNG. Discard this cache with owner state on rollback.
    """
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError('diamond gacha time must be aware')
    if player_type not in DIAMOND_GACHA_PROBABILITIES:
        raise ValueError('unsupported diamond gacha player_type')
    day = at.astimezone(GAME_TIMEZONE).date()
    if day in decisions:
        cached = decisions[day]
        if cached.user_id != user_id:
            raise ValueError('diamond decision cache belongs to another user')
        return cached
    power, balance = fetch_diamond_gacha_context_for_update(connection,user_id,session_id,at)
    if balance < DIAMOND_GACHA_COST:
        return None
    state = fetch_user_character_state(connection, user_id)
    if not has_diamond_gacha_candidates(characters_by_id, state[0], at):
        return None
    selected = should_use_diamond_gacha(player_type,random_seed,day)
    pull_id = (_save_diamond_pull(connection,user_id,session_id,at,banner_code,characters_by_id,
               diamond_gacha_rng(random_seed,day,'pull'),power,state) if selected else None)
    decision = DiamondGachaDecision(user_id,day,player_type,session_id,at,
        DIAMOND_GACHA_PROBABILITIES[player_type],selected,balance,pull_id)
    decisions[day] = decision
    return decision
