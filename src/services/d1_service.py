"""실제 가입일 경험으로 D1을 한 번 판정하는 외부 transaction participant."""
from src.generators.d1_generator import (
    D1_BASE_PROBABILITIES, D1LoginDecision, calculate_d1_probability, d1_date,
)
from src.generators.session_generator import should_login
from src.repositories.d1_repository import fetch_d1_first_day_experience


def decide_d1_login_with_connection(
    connection, user_id, signup_at, player_type, rng, ordinary_base,
    crash_probability, incident_penalties, forced_no_login=False,
) -> D1LoginDecision:
    """기존 should_login의 RNG1회를 사용한다. 강제0은 RNG를 소비하지 않는다.

    사용자·날짜 중복 방지는 owner State/새 bootstrap 호출 범위의 책임이다.
    자체 transaction·commit·rollback은 없으며 조회/생성 예외는 그대로 전파한다.
    """
    facts = fetch_d1_first_day_experience(connection, user_id, signup_at)
    probability, positive, negative, forced = calculate_d1_probability(
        player_type, facts, ordinary_base, crash_probability, incident_penalties,
        forced_no_login,
    )
    returned = False if forced else should_login(probability, rng)
    return D1LoginDecision(
        user_id, d1_date(signup_at), player_type,
        D1_BASE_PROBABILITIES[player_type],
        probability, positive, negative, facts, returned, forced,
    )
