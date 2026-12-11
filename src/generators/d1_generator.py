"""신규 D1에만 적용하는 원본20절과 2026-11-02 확정 결합 정책."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from src.generation_config import GAME_TIMEZONE

D1_BASE_PROBABILITIES = {
    'light': .62, 'normal': .82, 'hardcore': .95, 'churn_risk': .48,
}


@dataclass(frozen=True)
class D1LoginDecision:
    user_id: int
    day: date
    player_type: str
    base_probability: float
    probability: float
    positive_pp: dict
    negative_pp: dict
    facts: dict
    is_login: bool
    forced_no_login: bool


def d1_date(signup_at: datetime) -> date:
    """가입 timestamp를 KST 달력 날짜로 바꿔 가입 다음 날을 반환한다."""
    if (not isinstance(signup_at, datetime) or signup_at.tzinfo is None
            or signup_at.utcoffset() is None):
        raise ValueError('signup_at must be timezone-aware')
    return signup_at.astimezone(GAME_TIMEZONE).date() + timedelta(days=1)


def calculate_d1_probability(
    player_type, facts, ordinary_base, crash_probability, incident_penalties,
    forced_no_login=False,
):
    """실제 첫날 조건별1회, 동일 원인 max·다른 원인 합산, 강제0 우선이다.

    정규 성장 누적 증가율10%는 첫 정규 Growth의 power_before를 분모로 쓴다.
    사건 A의 성향별 장기 체류/3연패 값은 이미 합쳐진 해당 원인의 감점이다.
    """
    base = D1_BASE_PROBABILITIES[player_type]
    substantial_growth = (facts['regular_growth_before'] > 0
                          and facts['regular_growth_delta'] * 10 >= facts['regular_growth_before'])
    positive = dict(
        stage_clear=3 if facts['new_stage_clear'] else 0,
        growth=3 if substantial_growth else 0,
        general_five=5 if facts['general_five'] else 0,
        adena=8 if facts['adena'] else 0,
        payment=2 if facts['successful_payment'] else 0,
    )
    streak = facts['max_loss_streak']
    common_crash = (0 if forced_no_login else
                    max(0, round((ordinary_base - crash_probability) * 100, 10)))
    negative = dict(
        loss=2 if facts['losses'] else 0,
        two_losses=5 if streak >= 2 else 0,
        three_losses=max(10 if streak >= 3 else 0, incident_penalties.get('three_losses', 0)),
        long_stay=max(8 if facts['long_stay'] else 0, incident_penalties.get('long_stay', 0)),
        crash=max((10 if facts['crashes'] else 0)
                  + (10 if facts['unreconnected_crashes'] else 0), common_crash),
        incident_a=incident_penalties.get('incident_a', 0),
    )
    adjusted = base + (sum(positive.values()) - sum(negative.values())) / 100
    probability = 0.0 if forced_no_login else max(.10, min(.98, adjusted))
    return probability, positive, negative, forced_no_login
