import random
from datetime import date, datetime, time, timedelta

from src.generation_config import (
    DAILY_MISSION_COMPLETION_PROBABILITIES,
    GROWTH_ACTION_WEIGHTS,
    GROWTH_RESOURCE_COSTS,
    INITIAL_GROWTH_RESERVE_COUNT_RANGE,
    INITIAL_REPEAT_REWARD_BUFFER_RANGE,
    INITIAL_STAMINA_BALANCE_RANGES,
    MAX_STAMINA,
)
from src.models.stage_models import StageConfig


def generate_initial_resource_balances(
    current_stage_id: int,
    player_type: str,
    stage_configs_by_id: dict[int, StageConfig],
    rng: random.Random,
) -> dict[str, int]:
    """한 사용자의 분석 시작 시점 재화 잔액을 생성한다.

    골드와 성장 재료는 정규 성장 행동 reserve와 현재 스테이지 반복 보상
    buffer를 합산하고, 스태미나는 플레이 성향별 범위에서 20 단위로 고른다.

    Args:
        current_stage_id: 반복 보상 기준으로 사용할 현재 스테이지 ID.
        player_type: 초기 스태미나 범위를 결정할 플레이 성향.
        stage_configs_by_id: 스테이지 ID별 마스터 데이터.
        rng: 모든 무작위 선택에 사용할 외부 난수 생성기.

    Returns:
        ``stamina``, ``gold``, ``growth_material``, ``gacha_ticket``의
        초기 잔액. ``gacha_ticket``은 RNG 소비 없이 항상 1이다.

    Raises:
        KeyError: 플레이 성향, 현재 스테이지 또는 성장 설정이 없는 경우.
    """
    stamina_values = []
    min_stamina, max_stamina = INITIAL_STAMINA_BALANCE_RANGES[player_type]

    for stamina in range(min_stamina, max_stamina + 20, 20):
        stamina_values.append(stamina)

    stamina = rng.choice(stamina_values)

    stage_config = stage_configs_by_id[current_stage_id]

    growth_reserve_count = rng.randint(
        INITIAL_GROWTH_RESERVE_COUNT_RANGE[0],
        INITIAL_GROWTH_RESERVE_COUNT_RANGE[1],
    )

    growth_types = rng.choices(
        population=list(GROWTH_ACTION_WEIGHTS.keys()),
        weights=list(GROWTH_ACTION_WEIGHTS.values()),
        k=growth_reserve_count,
    )

    resource_costs = {
        "gold": 0,
        "growth_material": 0,
    }

    for growth_type in growth_types:
        resource_costs["gold"] += GROWTH_RESOURCE_COSTS[growth_type]["gold"]
        resource_costs["growth_material"] += GROWTH_RESOURCE_COSTS[growth_type][
            "growth_material"
        ]

    repeat_reward_buffer_count = rng.randint(
        INITIAL_REPEAT_REWARD_BUFFER_RANGE[0],
        INITIAL_REPEAT_REWARD_BUFFER_RANGE[1],
    )

    reward_buffer = {
        "gold": stage_config.repeat_clear_gold * repeat_reward_buffer_count,
        "growth_material": stage_config.repeat_clear_material * repeat_reward_buffer_count,
    }

    resource_balances = {
        resource_type: resource_costs[resource_type]
        + reward_buffer[resource_type]
        for resource_type in resource_costs
    }

    resource_balances["stamina"] = stamina
    resource_balances["gacha_ticket"] = 1

    return resource_balances


def should_complete_daily_mission(
    player_type: str,
    rng: random.Random,
) -> bool:
    """플레이 성향별 확률로 일일 미션 완료 여부를 결정한다.

    전달받은 RNG에서 난수 하나를 소비한다. 로그인 여부나 세션 유무는
    이 함수에서 검사하지 않는다.

    Args:
        player_type: 규칙에 사용할 플레이 성향.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        이번 일일 미션을 완료할지 여부.

    Raises:
        ValueError: 지원하지 않는 ``player_type``인 경우.
    """
    if player_type not in DAILY_MISSION_COMPLETION_PROBABILITIES:
        raise ValueError(
            f"unsupported player type for daily mission completion: {player_type}"
        )

    probability = DAILY_MISSION_COMPLETION_PROBABILITIES[player_type]

    return rng.random() < probability


def determine_daily_mission_gacha_ticket_reward(
    player_type: str,
    rng: random.Random,
) -> int:
    """일일 미션 완료 여부를 소환권 보상 1 또는 0으로 변환한다.

    ``should_complete_daily_mission()``에 같은 RNG를 전달해 완료 여부를
    한 번 판정한다. 그 판정 외에는 RNG를 추가로 소비하지 않는다.

    Args:
        player_type: 규칙에 사용할 플레이 성향.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        미션 완료이면 소환권 1, 미완료이면 0.

    Raises:
        ValueError: 지원하지 않는 플레이 성향인 경우.
    """
    return int(
        should_complete_daily_mission(
            player_type=player_type,
            rng=rng,
        )
    )


def generate_daily_mission_completed_at(
    mission_date: date,
    session_time_ranges: list[tuple[datetime, datetime]],
    rng: random.Random,
) -> datetime:
    """미션 날짜와 겹치는 세션 구간 안에서 완료 시각을 생성한다.

    첫 세션 시작 시각의 timezone으로 미션 날짜의 자정과 다음 자정을 만들고,
    다음 자정은 exclusive 경계로 사용한다. 날짜 경계를 넘는 세션은 교집합으로
    clipping한 뒤 후보 구간과 구간 안의 초 단위 offset을 선택한다.

    Args:
        mission_date: 완료 시각을 생성할 일일 미션 날짜.
        session_time_ranges: 후보 ``(started_at, ended_at)`` 구간 목록.
        rng: 후보 구간과 초 단위 offset을 선택할 난수 생성기.

    Returns:
        선택한 세션과 미션 날짜 구간에 모두 포함되는 완료 시각.

    Raises:
        ValueError: 입력이 비었거나 미션 날짜와 겹치는 구간이 없거나,
            선택한 후보 구간이 1초 미만인 경우.
        TypeError: 전달된 datetime끼리 비교할 수 없는 경우.
    """
    if not session_time_ranges:
        raise ValueError("session_time_ranges must not be empty")

    tzinfo = session_time_ranges[0][0].tzinfo

    mission_start_date = datetime.combine(mission_date, time.min, tzinfo=tzinfo)
    mission_end_date = mission_start_date + timedelta(days=1)

    candidate_session_time_ranges = []

    for started_at, ended_at in session_time_ranges:
        candidate_started_at = max(started_at, mission_start_date)
        candidate_ended_at = min(ended_at, mission_end_date)

        if candidate_started_at < candidate_ended_at:
            candidate_session_time_ranges.append(
                (candidate_started_at, candidate_ended_at)
            )

    if not candidate_session_time_ranges:
        raise ValueError("no session time range overlaps mission_date")

    started_at, ended_at = rng.choice(candidate_session_time_ranges)

    random_at = started_at + timedelta(
        seconds=rng.randint(0, int((ended_at - started_at).total_seconds()) - 1)
    )

    return random_at


def determine_daily_stamina_recovery_amount(
    current_stamina: int,
) -> int:
    """최초 일일 접속의 회복량을 최대 20, 총 잔액 240 이하로 계산한다.

    최대치이면 0을 반환한다. 현재 잔액이 허용 범위를 벗어나면
    ``ValueError``로 거부하며 RNG를 소비하지 않는다.

    Args:
        current_stamina: 0~MAX_STAMINA 범위의 현재 스태미나.

    Returns:
        최대 20이며 총 잔액 240을 넘지 않는 회복량. 최대 잔액이면 0.

    Raises:
        ValueError: 현재 스태미나가 0~MAX_STAMINA 범위를 벗어난 경우.
    """
    if not (0 <= current_stamina <= MAX_STAMINA):
        raise ValueError(
            f"current_stamina must be between 0 and {MAX_STAMINA}"
        )

    return min(20, MAX_STAMINA - current_stamina)
