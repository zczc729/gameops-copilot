"""General next-day login: original rules 9/14.1/21 and approved 5-4C-7-9 scope."""
from dataclasses import dataclass
from datetime import date
from typing import Optional

from src.generators.incident_a_generator import (
    THREE_LOSS_LOGIN_PENALTY_PP, combine_incident_a_login_probability,
)


@dataclass(frozen=True)
class GeneralLoginDecision:
    user_id: int
    day: date
    player_type: str
    base_probability: float
    crash_probability: float
    probability: float
    general_penalties: dict
    incident_penalties: dict
    combined_penalties: dict
    facts: dict
    is_login: Optional[bool] = None


def calculate_general_login_probability(player_type, base_probability, crash_probability,
                                        facts, incident_penalties):
    """No RNG: same-cause max, distinct causes add, Crash zero precedes 5~98%.

    A single loss and two losses have no general login penalty in rule14.1.
    D1 positives, loss stages, Crash10/20 and its limits do not enter this path.
    """
    general = dict(
        three_losses=THREE_LOSS_LOGIN_PENALTY_PP[player_type]
            if facts['max_loss_streak'] >= 3 else 0,
        long_stay=(18 if player_type == 'churn_risk' else 8) if facts['long_stay'] else 0,
    )
    combined = dict(
        three_losses=max(general['three_losses'], incident_penalties.get('three_losses', 0)),
        long_stay=max(general['long_stay'], incident_penalties.get('long_stay', 0)),
        incident_a=incident_penalties.get('incident_a', 0),
    )
    probability = combine_incident_a_login_probability(
        base_probability, crash_probability, combined,
    )
    return probability, general, combined
