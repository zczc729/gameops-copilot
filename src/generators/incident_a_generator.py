"""사건 A 후속 행동. 수치는 scenario seed 및 행동 규칙 14/21/23절이다."""
import hashlib
import math
from random import Random as _IncidentRandom


THREE_LOSS_LOGIN_PENALTY_PP = {
    "light": 12, "normal": 7, "hardcore": 3, "churn_risk": 20,
}


def validate_incident_a_behavior(rule):
    """실제 사용되는 원본 행동 설정을 검증한다. 기본 확률을 만들어 넣지 않는다."""
    parameters = rule["parameter_config"]
    for key in ("session_end_bonus_pp", "growth_retry_bonus_pp", "immediate_retry_penalty_pp",
                "next_day_login_penalty_pp", "churn_risk_extra_session_end_pp",
                "churn_risk_extra_login_penalty_pp", "long_stay_failure_count", "long_stay_days"):
        value = parameters[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError("invalid incident A parameter: " + key)
    for profile in THREE_LOSS_LOGIN_PENALTY_PP:
        value = parameters["cs_ticket_probability"][profile]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError("invalid incident A CS probability")


def incident_a_action_adjustments(rule, player_type, long_stay=False):
    """기존 연패 보정과 합산한 뒤 기존 정규화·가용성 판정을 사용한다."""
    if player_type not in THREE_LOSS_LOGIN_PENALTY_PP:
        raise ValueError("unsupported player_type")
    parameters = rule["parameter_config"]
    return {
        "session_end": (parameters["session_end_bonus_pp"]
                        + (parameters["churn_risk_extra_session_end_pp"] if player_type == "churn_risk" else 0)
                        + (5 if long_stay else 0)) / 100,
        "growth_retry": parameters["growth_retry_bonus_pp"] / 100,
        "immediate_retry": -parameters["immediate_retry_penalty_pp"] / 100,
    }


def incident_a_login_penalties(rule, player_type, consecutive_losses, long_stay):
    """조건별 일일 한 번 저장할 감점값을 반환한다. 동일 조건을 누적하지 않는다."""
    p = rule["parameter_config"]
    penalties = {"incident_a": p["next_day_login_penalty_pp"]
                 + (p["churn_risk_extra_login_penalty_pp"] if player_type == "churn_risk" else 0)}
    if consecutive_losses >= 3:
        penalties["three_losses"] = THREE_LOSS_LOGIN_PENALTY_PP[player_type]
    if long_stay:
        penalties["long_stay"] = 8 + (10 if player_type == "churn_risk" else 0)
    return penalties


def combine_incident_a_login_probability(base_probability, crash_probability, penalties):
    """Crash 일별 최대 감점과 서로 다른 조건의 감점을 합산한다. 강제 0이 우선이다."""
    if crash_probability == 0:
        return 0.0
    if not penalties:
        return crash_probability
    crash_penalty = max(0.0, base_probability - crash_probability)
    return min(.98, max(.05, base_probability - crash_penalty - sum(penalties.values()) / 100))


def should_generate_incident_a_cs(random_seed, incident_code, probability):
    """CS 판정은 별도 결정 스트림을 써서 전투 RNG를 소비하지 않는다."""
    key = f"difficulty_cs_v1|{random_seed}|{incident_code}"
    rng = _IncidentRandom(int.from_bytes(hashlib.sha256(key.encode()).digest(), "big"))
    return rng.random() < probability
