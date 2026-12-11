"""Approved Mission policy; independent deterministic streams, no owner RNG draws."""
from dataclasses import dataclass
from datetime import date
import hashlib
from random import Random as _MissionRandom

MISSION_OUTCOME_WEIGHTS = {
    'light': (.85, .10, .05), 'normal': (.92, .05, .03),
    'hardcore': (.97, .02, .01), 'churn_risk': (.70, .20, .10),
}


@dataclass(frozen=True)
class MissionDecision:
    outcome: str
    reward_gold: int = 0
    reward_material: int = 0
    account_exp: int = 0


def plan_mission_decision(player_type: str, random_seed: int, mission_date: date) -> MissionDecision:
    """Draw outcome once and, for completion, one bonus using separate seed namespaces.

    User random_seed + KST date identify a Mission independently of generated IDs.
    Replanning retains this object and never calls this function again.
    """
    if player_type not in MISSION_OUTCOME_WEIGHTS:
        raise ValueError('unsupported Mission player_type')
    def stream(namespace):
        key = f'mission_v1|{namespace}|{random_seed}|{mission_date.isoformat()}'
        return _MissionRandom(int.from_bytes(hashlib.sha256(key.encode()).digest(), 'big'))
    complete, abandon, _ = MISSION_OUTCOME_WEIGHTS[player_type]
    draw = stream('outcome').random()
    if draw >= complete:
        return MissionDecision('abandoned' if draw < complete+abandon else 'started')
    bonus = stream('bonus').random()
    return MissionDecision('completed', reward_gold=1000 if bonus < .45 else 0,
                           reward_material=10 if .45 <= bonus < .80 else 0,
                           account_exp=50 if bonus >= .80 else 0)
