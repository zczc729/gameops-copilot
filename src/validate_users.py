from collections import Counter
from typing import Any, Dict, Tuple

from sqlalchemy import text

from src.database import engine
from src.generation_config import (
    PLATFORM_COUNTS,
    PLAYER_TYPE_COUNTS,
    USER_COUNT,
)

EXPECTED_PAYER_COUNTS: Dict[str, int] = {
    "non_payer": 90,
    "low": 6,
    "middle": 3,
    "high": 1,
}


EXPECTED_SIGNUP_BUCKET_COUNTS: Dict[str, int] = {
    "days_1_7": 15,
    "days_8_30": 30,
    "days_31_90": 35,
    "days_91_180": 15,
    "days_181_plus": 5,
}


EXPECTED_PLAYER_PAYER_COUNTS: Dict[Tuple[str, str], int] = {
    ("light", "non_payer"): 33,
    ("light", "low"): 2,

    ("normal", "non_payer"): 35,
    ("normal", "low"): 3,
    ("normal", "middle"): 2,

    ("hardcore", "non_payer"): 12,
    ("hardcore", "low"): 1,
    ("hardcore", "middle"): 1,
    ("hardcore", "high"): 1,

    ("churn_risk", "non_payer"): 10,
}


def fetch_group_counts(
    sql: str,
) -> Dict[str, int]:
    """이름과 개수를 반환하는 집계 SQL을 실행해 딕셔너리로 변환한다.

    Args:
        sql: 각 행에 ``name``과 ``count`` 열을 반환해야 하는 SQL 문자열.

    Returns:
        ``name`` 값을 키, ``count`` 값을 인원수로 가진 딕셔너리.

    Raises:
        SQLAlchemyError: 데이터베이스 연결 또는 SQL 실행이 실패한 경우.
        KeyError: 조회 결과에 ``name`` 또는 ``count`` 열이 없는 경우.
    """
    with engine.connect() as connection:
        rows = connection.execute(text(sql)).mappings().all()

    return {
        row["name"]: row["count"]
        for row in rows
    }


def assert_equal(
    name: str,
    actual: Any,
    expected: Any,
) -> None:
    """실제값과 기대값의 일치를 검사하고 통과 결과를 출력한다.

    Args:
        name: 검증 실패·통과 메시지에 표시할 항목 이름.
        actual: 실제로 계산하거나 조회한 값.
        expected: 실제값과 비교할 기대값.

    Raises:
        AssertionError: 실제값과 기대값이 다른 경우.
    """
    if actual != expected:
        raise AssertionError(
            f"{name} 검증 실패\n"
            f"기대값: {expected}\n"
            f"실제값: {actual}"
        )

    print(f"[PASS] {name}: {actual}")


def validate_total_counts() -> None:
    """운영 사용자와 내부 프로필 수가 각각 설정 인원수인지 검증한다.

    Raises:
        AssertionError: 사용자 또는 프로필 수가 설정값과 다른 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    with engine.connect() as connection:
        user_count = connection.execute(
            text("SELECT COUNT(*) FROM ops.users")
        ).scalar_one()

        profile_count = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM simulation.user_profiles
                """
            )
        ).scalar_one()

    assert_equal(
        "사용자 수",
        user_count,
        USER_COUNT,
    )

    assert_equal(
        "사용자 프로필 수",
        profile_count,
        USER_COUNT,
    )


def validate_platform_distribution() -> None:
    """사용자 플랫폼별 인원수가 설정 분포와 같은지 검증한다.

    Raises:
        AssertionError: 실제 플랫폼 분포가 설정값과 다른 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    actual = fetch_group_counts(
        """
        SELECT
            platform AS name,
            COUNT(*)::INTEGER AS count
        FROM ops.users
        GROUP BY platform
        ORDER BY platform
        """
    )

    assert_equal(
        "플랫폼 분포",
        actual,
        PLATFORM_COUNTS,
    )


def validate_player_type_distribution() -> None:
    """내부 프로필의 플레이 성향별 인원수가 설정과 같은지 검증한다.

    Raises:
        AssertionError: 실제 플레이 성향 분포가 설정값과 다른 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    actual = fetch_group_counts(
        """
        SELECT
            player_type AS name,
            COUNT(*)::INTEGER AS count
        FROM simulation.user_profiles
        GROUP BY player_type
        ORDER BY player_type
        """
    )

    assert_equal(
        "플레이 성향 분포",
        actual,
        PLAYER_TYPE_COUNTS,
    )


def validate_payer_distribution() -> None:
    """내부 프로필의 결제 성향별 인원수가 기대 분포와 같은지 검증한다.

    Raises:
        AssertionError: 실제 결제 성향 분포가 기대값과 다른 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    actual = fetch_group_counts(
        """
        SELECT
            payer_profile AS name,
            COUNT(*)::INTEGER AS count
        FROM simulation.user_profiles
        GROUP BY payer_profile
        ORDER BY payer_profile
        """
    )

    assert_equal(
        "결제 성향 분포",
        actual,
        EXPECTED_PAYER_COUNTS,
    )


def validate_signup_distribution() -> None:
    """KST 기준 가입 경과 구간별 사용자 수가 기대 분포인지 검증한다.

    2026-09-25를 분석 기준일로 사용하며 181일 이상은 하나의 구간으로
    집계한다.

    Raises:
        AssertionError: 실제 가입 기간 분포가 기대값과 다른 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    actual = fetch_group_counts(
        """
        WITH user_age AS (
            SELECT
                DATE '2026-09-25'
                - (
                    signup_at
                    AT TIME ZONE 'Asia/Seoul'
                )::DATE AS days_since_signup
            FROM ops.users
        )
        SELECT
            CASE
                WHEN days_since_signup BETWEEN 1 AND 7
                    THEN 'days_1_7'

                WHEN days_since_signup BETWEEN 8 AND 30
                    THEN 'days_8_30'

                WHEN days_since_signup BETWEEN 31 AND 90
                    THEN 'days_31_90'

                WHEN days_since_signup BETWEEN 91 AND 180
                    THEN 'days_91_180'

                WHEN days_since_signup >= 181
                    THEN 'days_181_plus'

                ELSE 'invalid'
            END AS name,
            COUNT(*)::INTEGER AS count
        FROM user_age
        GROUP BY name
        ORDER BY name
        """
    )

    assert_equal(
        "가입 기간 분포",
        actual,
        EXPECTED_SIGNUP_BUCKET_COUNTS,
    )


def validate_one_to_one_profiles() -> None:
    """운영 사용자와 내부 프로필이 사용자 ID로 1:1 연결되는지 검증한다.

    Raises:
        AssertionError: 어느 한쪽에만 존재하는 사용자 ID가 있는 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    with engine.connect() as connection:
        mismatch_count = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM (
                    SELECT
                        COALESCE(u.user_id, p.user_id) AS user_id
                    FROM ops.users u
                    FULL OUTER JOIN simulation.user_profiles p
                      ON p.user_id = u.user_id
                    WHERE u.user_id IS NULL
                       OR p.user_id IS NULL
                ) mismatches
                """
            )
        ).scalar_one()

    assert_equal(
        "사용자와 프로필 1:1 연결 오류",
        mismatch_count,
        0,
    )


def validate_basic_state() -> None:
    """가입 시각과 계정 레벨·전투력·진행 스테이지 기본 범위를 검증한다.

    Raises:
        AssertionError: 분석 시작 이후 가입, 범위 밖 레벨·스테이지 또는
            음수 전투력을 가진 사용자가 있는 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    with engine.connect() as connection:
        invalid_count = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ops.users
                WHERE signup_at >= TIMESTAMPTZ
                    '2026-09-25 00:00:00+09'
                   OR account_level NOT BETWEEN 1 AND 100
                   OR current_power < 0
                   OR current_stage_id NOT BETWEEN 1 AND 10
                """
            )
        ).scalar_one()

    assert_equal(
        "사용자 기본 상태 오류",
        invalid_count,
        0,
    )


def validate_state_by_signup_bucket() -> None:
    """가입 경과 구간별 초기 레벨·전투력·스테이지 범위를 검증한다.

    2026-09-25를 분석 기준일로 사용해 사용자를 가입 구간으로 나눈다.

    Raises:
        AssertionError: 가입 구간에 허용된 초기 상태 범위를 벗어난 사용자가
            있는 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    with engine.connect() as connection:
        invalid_count = connection.execute(
            text(
                """
                WITH user_age AS (
                    SELECT
                        user_id,
                        account_level,
                        current_power,
                        current_stage_id,
                        DATE '2026-09-25'
                        - (
                            signup_at
                            AT TIME ZONE 'Asia/Seoul'
                        )::DATE AS days_since_signup
                    FROM ops.users
                )
                SELECT COUNT(*)
                FROM user_age
                WHERE
                    (
                        days_since_signup BETWEEN 1 AND 7
                        AND (
                            account_level NOT BETWEEN 1 AND 12
                            OR current_stage_id NOT BETWEEN 1 AND 4
                            OR current_power NOT BETWEEN 700 AND 1300
                        )
                    )
                    OR
                    (
                        days_since_signup BETWEEN 8 AND 30
                        AND (
                            account_level NOT BETWEEN 8 AND 30
                            OR current_stage_id NOT BETWEEN 3 AND 8
                            OR current_power NOT BETWEEN 1100 AND 2300
                        )
                    )
                    OR
                    (
                        days_since_signup BETWEEN 31 AND 90
                        AND (
                            account_level NOT BETWEEN 20 AND 55
                            OR current_stage_id NOT BETWEEN 5 AND 10
                            OR current_power NOT BETWEEN 1800 AND 3800
                        )
                    )
                    OR
                    (
                        days_since_signup BETWEEN 91 AND 180
                        AND (
                            account_level NOT BETWEEN 40 AND 75
                            OR current_stage_id NOT BETWEEN 8 AND 10
                            OR current_power NOT BETWEEN 3000 AND 5000
                        )
                    )
                    OR
                    (
                        days_since_signup >= 181
                        AND (
                            account_level NOT BETWEEN 60 AND 90
                            OR current_stage_id <> 10
                            OR current_power NOT BETWEEN 4500 AND 6500
                        )
                    )
                """
            )
        ).scalar_one()

    assert_equal(
        "가입 기간별 초기 상태 오류",
        invalid_count,
        0,
    )


def validate_random_seed_uniqueness() -> None:
    """모든 내부 사용자 프로필의 난수 seed가 서로 다른지 검증한다.

    Raises:
        AssertionError: 중복 난수 seed가 하나 이상 있는 경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    with engine.connect() as connection:
        duplicate_count = connection.execute(
            text(
                """
                SELECT
                    COUNT(*) - COUNT(DISTINCT random_seed)
                FROM simulation.user_profiles
                """
            )
        ).scalar_one()

    assert_equal(
        "중복 사용자 난수 시드",
        duplicate_count,
        0,
    )


def validate_player_payer_allocation() -> None:
    """플레이 성향별 결제 성향 조합 인원수가 기대 배치인지 검증한다.

    Raises:
        AssertionError: 실제 플레이·결제 성향 조합 분포가 기대값과 다른
            경우.
        SQLAlchemyError: 데이터베이스 조회가 실패한 경우.
    """
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                """
                SELECT
                    player_type,
                    payer_profile,
                    COUNT(*)::INTEGER AS count
                FROM simulation.user_profiles
                GROUP BY
                    player_type,
                    payer_profile
                ORDER BY
                    player_type,
                    payer_profile
                """
            )
        ).mappings().all()

    actual = Counter(
        {
            (
                row["player_type"],
                row["payer_profile"],
            ): row["count"]
            for row in rows
        }
    )

    expected = Counter(EXPECTED_PLAYER_PAYER_COUNTS)

    assert_equal(
        "플레이 성향별 결제자 배치",
        actual,
        expected,
    )


def main() -> None:
    """사용자 생성 결과 검증을 의존 관계가 단순한 순서로 실행한다.

    전체 사용자·프로필 수부터 확인한 뒤 각 분포, 1:1 연결, 상태 범위,
    seed 중복과 플레이·결제 조합을 검증한다. 첫 실패에서 실행이 중단된다.

    Raises:
        AssertionError: 검증 항목 중 하나라도 기대값과 다른 경우.
        SQLAlchemyError: 검증 SQL의 연결 또는 실행이 실패한 경우.
    """
    print("GameOps Copilot 사용자 분포 검증 시작")
    print()

    validate_total_counts()
    validate_platform_distribution()
    validate_player_type_distribution()
    validate_payer_distribution()
    validate_signup_distribution()
    validate_one_to_one_profiles()
    validate_basic_state()
    validate_state_by_signup_bucket()
    validate_random_seed_uniqueness()
    validate_player_payer_allocation()

    print()
    print("모든 사용자 생성 검증을 통과했습니다.")


if __name__ == "__main__":
    main()
