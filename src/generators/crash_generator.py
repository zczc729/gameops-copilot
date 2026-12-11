import random
from datetime import datetime, timedelta
from typing import cast

from src.generation_config import (
    POST_CRASH_BEHAVIORS,
)


BASELINE_CRASH_CODE = "BASELINE_CRASH"


def _uses_incident_crash_probability(
    platform: str,
    game_version_id: int,
    stage_id: int,
    occurred_at: datetime,
    incident_rule: dict[str, object],
) -> bool:
    """기존 단일 Crash 추첨의 incident 분기를 판정한다. RNG/DB를 사용하지 않는다."""
    starts_at = cast(datetime, incident_rule["starts_at"])
    ends_at = cast(datetime, incident_rule["ends_at"])
    return starts_at <= occurred_at < ends_at and (
        platform == incident_rule["target_platform"]
        and game_version_id == incident_rule["target_version_id"]
        and stage_id == incident_rule["target_stage_id"]
    )


def determine_crash_code(
    platform: str,
    game_version_id: int,
    stage_id: int,
    occurred_at: datetime,
    incident_rule: dict[str, object],
) -> str:
    """실제 전투 종료 입력으로 원래 Crash 확률 분기를 재현해 저장 코드를 반환한다.

    probability와 동일한 predicate를 사용하며 확률 숫자의 크기로 원인을 추론하지
    않는다. 사건 시작 포함/종료 제외·플랫폼·Session 버전·Stage가 모두 일치하는
    incident 분기는 seed의 crash_code, 나머지 baseline 분기는 BASELINE_CRASH다.
    실제 Crash가 확인된 저장 경로에서 호출하며 추가 추첨이나 DB 변경은 없다.
    """
    if _uses_incident_crash_probability(
        platform, game_version_id, stage_id, occurred_at, incident_rule,
    ):
        parameters = cast(dict[str, object], incident_rule["parameter_config"])
        return cast(str, parameters["crash_code"])
    return BASELINE_CRASH_CODE


def determine_crash_probability(
    platform: str,
    game_version_id: int,
    stage_id: int,
    occurred_at: datetime,
    incident_rule: dict[str, object],
) -> float:
    """사건의 대상·기간에 맞는 전투는 incident 확률, 그 외에는 baseline을 반환한다.

    platform/game_version_id/stage_id와 occurred_at(전투 종료 시각)을 설정과
    비교한다. 기간은 starts_at 포함, ends_at 제외다. 확률은 parameter_config에서
    읽으며 RNG/DB를 사용하지 않는다. 필요한 키 누락은 KeyError로 전파한다.

    Args:
        platform: 전투가 발생한 사용자 플랫폼.
        game_version_id: 전투에 적용된 게임 버전 ID.
        stage_id: 전투가 발생한 스테이지 ID.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.
        incident_rule: 대상·기간·parameter_config를 포함한 사건 설정.

    Returns:
        대상·기간 일치 시 사건 확률, 그 외에는 baseline 확률.

    Raises:
        KeyError: 사건 설정 또는 parameter_config에 필요한 키가 없는 경우.
    """
    parameter_config = cast(
        dict[str, object],
        incident_rule["parameter_config"],
    )

    baseline_probability = float(parameter_config["baseline_crash_probability"])

    incident_probability = float(parameter_config["incident_crash_probability"])

    if _uses_incident_crash_probability(
        platform, game_version_id, stage_id, occurred_at, incident_rule,
    ):
        return incident_probability
    return baseline_probability


def should_generate_crash(
    crash_probability: float,
    rng: random.Random,
) -> bool:
    """0~1 crash_probability로 rng.random() 한 번을 소비해 실제 Crash 여부를 반환한다.

    확률 범위를 벗어나면 RNG를 소비하지 않고 ValueError를 발생시킨다.

    Args:
        crash_probability: 0~1 범위의 강제 종료 발생 확률.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        이번 전투에 실제 Crash를 생성할지 여부.

    Raises:
        ValueError: 확률이 0~1 범위를 벗어난 경우. RNG 소비 전에 거부한다.
    """
    if not (0.0 <= crash_probability <= 1.0):
        raise ValueError("crash_probability must be between 0 and 1")

    return rng.random() < crash_probability


def select_post_crash_behavior(
    behavior_probabilities: dict[str, float],
    rng: random.Random,
) -> str:
    """behavior_probabilities의 입력 순서/가중치로 후속 행동 하나를 반환한다.

    rng.choices(k=1)를 한 번 호출한다. 빈 설정, 음수 가중치 또는 합계가 1이
    아니면 ValueError를 발생시킨다. DB 설정의 표준 키 순서 보장은 호출자 책임이다.

    Args:
        behavior_probabilities: 입력 순서대로 사용할 후속 행동별 가중치.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        입력 가중치로 선택된 후속 행동 코드.

    Raises:
        ValueError: 설정이 비었거나 음수 가중치가 있거나 합계가 1이 아닌 경우.
    """
    if not behavior_probabilities:
        raise ValueError("behavior_probabilities must not be empty")

    if not all(0 <= value for value in behavior_probabilities.values()):
        raise ValueError("behavior probabilities must be non-negative")

    if sum(behavior_probabilities.values()) != 1:
        raise ValueError("behavior probabilities must sum to 1")

    return rng.choices(
        population=list(behavior_probabilities.keys()),
        weights=list(behavior_probabilities.values()),
        k=1,
    )[0]


def generate_reconnection_started_at(
    crashed_at: datetime,
    rng: random.Random,
) -> datetime:
    """crashed_at 이후 1~600초의 시작 시각을 rng.randint 한 번으로 반환한다.

    일반 로그인 확률을 추첨하지 않으며 기간 밖/자정 경계 제한은 호출자가 처리한다.

    Args:
        crashed_at: 실제 강제 종료 시각.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        강제 종료보다 1~600초 늦은 재접속 시작 시각.
    """
    return crashed_at + timedelta(seconds=rng.randint(1, 600))


def determine_post_crash_next_day_login_probability(
    base_login_probability: float,
    post_crash_behavior: str,
    next_day_login_penalty_pp: dict[str, int],
) -> float:
    """설정된 행동별 감점으로 Crash 다음 날 로그인 확률을 계산한다.

    reconnect/stop은 next_day_login_penalty_pp의 %p를 기본 확률에서 한 번
    빼고 0으로 clamp한다. skip_next_day는 0이다. 같은 날짜 여러 Crash의
    최솟값 적용과 보정 날짜 관리는 호출자 책임이다. RNG/DB는 사용하지 않는다.
    기본 확률 범위 또는 행동이 잘못되면 ValueError, 감점 키 누락은 KeyError다.

    Args:
        base_login_probability: 감점 전 기본 로그인 확률.
        post_crash_behavior: 선택된 강제 종료 후속 행동 코드.
        next_day_login_penalty_pp: 재접속/당일 종료 행동별 로그인 감점(%p).

    Returns:
        행동별 감점을 적용한 로그인 확률. skip_next_day이면 0.

    Raises:
        ValueError: 기본 확률 범위 또는 행동 코드가 잘못된 경우.
        KeyError: 해당 행동에 필요한 감점 키가 없는 경우.
    """
    if not 0.0 <= base_login_probability <= 1.0:
        raise ValueError("base_login_probability must be between 0 and 1")

    if post_crash_behavior not in POST_CRASH_BEHAVIORS:
        raise ValueError(f"unsupported post_crash_behavior: {post_crash_behavior}")

    if post_crash_behavior == "skip_next_day":
        return 0.0

    if post_crash_behavior == "reconnect_within_10_minutes":
        return max(
            0.0,
            base_login_probability - (next_day_login_penalty_pp["reconnected"] / 100),
        )

    if post_crash_behavior == "stop_playing_same_day":
        return max(
            0.0,
            base_login_probability
            - (next_day_login_penalty_pp["stopped_same_day"] / 100),
        )


def should_generate_crash_cs_ticket(
    cs_ticket_probability: float,
    rng: random.Random,
) -> bool:
    """CS 확률로 rng.random() 한 번을 소비해 문의 생성 여부를 판정한다.

    확률은 0~1을 허용하며 범위 밖이면 RNG 소비 전에 ValueError로 거부한다.
    최초 Crash에서만 호출하고 음성 판정도 재추첨하지 않는 책임은 owner에 있다.

    Args:
        cs_ticket_probability: 0~1 범위의 Crash CS 생성 확률.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        Crash CS 문의를 생성할지 여부.

    Raises:
        ValueError: CS 생성 확률이 0~1 범위를 벗어난 경우.
    """
    if not 0.0 <= cs_ticket_probability <= 1.0:
        raise ValueError(
            f"cs_ticket_probability must be between 0.0 and 1.0: "
            f"{cs_ticket_probability}"
        )

    return rng.random() < cs_ticket_probability
