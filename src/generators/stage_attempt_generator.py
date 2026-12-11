import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional, Sequence

from src.generation_config import (
    ADENA_PARTY_SELECTION_PROBABILITIES,
    GROWTH_RESOURCE_COSTS,
    MAX_BREAKTHROUGH_LEVEL,
    GROWTH_ACTION_TYPE_PROBABILITIES,
    GROWTH_ACTION_POWER_INCREASE_RANGES,
)
from src.models.stage_attempt_models import (
    StagePaymentGrant,
    StageSessionGenerationResult,
)
from src.models.stage_models import StageConfig
from src.models.user_models import (
    PlayerSimulationState,
    copy_player_simulation_state,
)
from src.generators.crash_generator import (
    determine_crash_probability,
    should_generate_crash,
)

STAGE_ATTEMPT_COUNT_RANGES: dict[str, tuple[int, int]] = {
    "light": (2, 4),
    "normal": (4, 7),
    "hardcore": (8, 14),
    "churn_risk": (1, 4),
}

NEW_STAGE_ATTEMPT_PROBABILITIES: dict[str, float] = {
    "light": 0.65,
    "normal": 0.75,
    "hardcore": 0.85,
    "churn_risk": 0.55,
}

WIN_PROBABILITY_POINTS: tuple[tuple[float, float], ...] = (
    (0.70, 0.15),
    (0.85, 0.40),
    (1.00, 0.70),
    (1.20, 0.90),
)

ADENA_WIN_PROBABILITY_BONUS = 0.15
MAX_WIN_PROBABILITY = 0.95

STAGE_ATTEMPT_DURATION_RANGES_BY_POWER_RATIO: tuple[
    tuple[float, tuple[int, int]], ...
] = (
    (0.70, (140, 180)),
    (0.85, (110, 160)),
    (1.00, (90, 140)),
    (1.20, (70, 110)),
    (float("inf"), (50, 90)),
)

RETRY_DURATION_MULTIPLIER: float = 0.90

MAX_STAGE_ATTEMPT_START_DELAY_SECONDS = 30

# 패배 후 행동은 즉시 재도전, 성장 후 재도전, 이전 스테이지 반복, 세션 종료로
# 구성된다. 이 기본 분포는 실행 불가능한 행동을 제외하기 전에 사용한다.
POST_LOSS_ACTION_PROBABILITIES = {
    "light": {
        "immediate_retry": 0.20,
        "growth_retry": 0.25,
        "previous_stage_repeat": 0.20,
        "session_end": 0.35,
    },
    "normal": {
        "immediate_retry": 0.35,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.20,
        "session_end": 0.10,
    },
    "hardcore": {
        "immediate_retry": 0.50,
        "growth_retry": 0.35,
        "previous_stage_repeat": 0.12,
        "session_end": 0.03,
    },
    "churn_risk": {
        "immediate_retry": 0.15,
        "growth_retry": 0.20,
        "previous_stage_repeat": 0.15,
        "session_end": 0.50,
    },
}

# RNG 값을 누적 확률 구간에 매핑하는 고정 순서다.
POST_LOSS_ACTIONS = (
    "immediate_retry",
    "growth_retry",
    "previous_stage_repeat",
    "session_end",
)

INITIAL_STAGE_ATTEMPT_COUNT_RANGES = {
    "light": (1, 3),
    "normal": (1, 4),
    "hardcore": (1, 5),
    "churn_risk": (1, 3),
}

# 최대 최초 도전 시간(180초)보다 1초 길게 두어 연속 이력이 겹치지 않게 한다.
INITIAL_STAGE_ATTEMPT_MINIMUM_GAP_SECONDS = 181


class _StageSessionPhase(Enum):
    """Session 종료와 전투 준비·후처리 중/대기를 구분한다.

    STOPPED는 기존 종료 조건으로 반복이 끝난 상태이며 다음 전투를 다시
    생성해도 된다는 뜻이 아니다. FAILED는 정상 재개할 수 없는 오류 상태다.
    """

    READY = "ready"
    PREPARING = "preparing"
    PREPARED = "prepared"
    STARTING = "starting"
    STARTED = "started"
    RESUMING = "resuming"
    STOPPED = "stopped"
    FINALIZED = "finalized"
    FAILED = "failed"


@dataclass
class _StageSessionCursor:
    """Stage 결과 참조와 반복 제어 값을 보관하는 내부 실행 상태.

    기존 실행 값은 caller가 명시하며 result와 내부 상태/기록을 복사하거나
    중복 보관하지 않는다. 사용자별 result의 생성과 소유권은 caller 책임이다.
    생성 시 검증, RNG, DB 접근이나 실행을 수행하지 않는다. pending_attempt는
    기본 None이며 PREPARED → STARTED → RESUMING의 한 건만 소모한다.
    payments_from_timeline=True는 실제 지급 저장 결과만 메모리에 적용하는 모드다.

    earliest_attempted_at은 실제 다음 전투 시각이 아니라 시작 시각의 하한이다.
    전투 한 회 처리가 끝난 반복문 경계에서는 다음 Session 전투 순번을
    len(result.stage_attempt_records) + 1로 계산할 수 있다.
    """

    result: StageSessionGenerationResult
    target_attempt_count: int
    earliest_attempted_at: datetime
    consecutive_loss_count: int
    next_stage_id_override: Optional[int]
    payment_grant_cursor: int
    phase: _StageSessionPhase
    pending_attempt: Optional["_PreparedStageAttemptStep"] = None
    payments_from_timeline: bool = False
    last_post_loss_action: Optional[str] = None


@dataclass(frozen=True)
class _StageSessionExecutionContext:
    """Session 전체에서 고정할 입력 참조를 보관하는 내부 Context.

    Master와 Party는 기존 참조, ordered_payment_grants는 caller가 기존
    방식으로 복사·검증·안정 정렬한 목록의 참조를 전달한다. final_stage_id도
    caller가 stage_order로 결정한 값을 받는다. 추가 복사·정렬·검증은 없다.

    frozen은 필드 재할당만 막는다. 중첩 목록/dict는 caller가 실행 중 변경하지
    않아야 하며 사용자별 Party/지급 목록의 소유권도 caller 책임이다.
    rng는 사용자 owner의 같은 객체로서 참조만 고정하고 RNG 상태는 복제하지
    않는다. 생성 시 RNG나 DB를 사용하지 않는다.

    interrupted_attempt_number는 고정된 수동 중단 지정값이다. 현재 전투 순번,
    플레이어 작업 상태와 기록, 지급 cursor 등 가변 실행 상태는 보관하지 않는다.
    """

    session_id: int
    player_type: str
    session_started_at: datetime
    session_ended_at: datetime
    stage_configs_by_id: dict[int, StageConfig]
    required_exp_by_level: dict[int, int]
    party_character_ids: list[int]
    has_adena_bonus: bool
    interrupted_attempt_number: Optional[int]
    platform: Optional[str]
    game_version_id: Optional[int]
    incident_rule: Optional[dict[str, object]]
    difficulty_incident_rule: Optional[dict[str, object]]
    ordered_payment_grants: list[StagePaymentGrant]
    final_stage_id: int
    rng: random.Random


@dataclass(frozen=True)
class _PreparedStageAttemptStep:
    """한 번 추첨한 전투와 즉시 후처리에 필요한 기존 지역 값만 보관한다.

    record와 Party snapshot은 원본 참조다. 선택 ID와 이전 횟수는 record에서
    재해석하지 않으며, stage_order와 reward_inputs는 기존 master 조회 시점을
    보존한 스칼라다. reward_inputs 순서는 최초/반복 골드, 최초/반복 재료,
    경험치이며 보상 계산 자체는 승리 후처리에 남긴다. master 전체, RNG,
    플레이어 상태를 복사하지 않는다. frozen은 중첩 record를 동결하지 않는다.

    Cursor가 최대 한 건을 보관하며 같은 Context와 함께 재개한다. 별도의 RNG나
    상태 사본 없이 Cursor의 Phase가 준비·소모·실패를 관리한다.
    """

    attempt_record: dict[str, object]
    party_power_snapshot: dict[int, int]
    has_cleared_stage: bool
    crash_occurred: bool
    selected_stage_id: int
    previous_attempt_count: int
    stage_order: int
    reward_inputs: tuple[int, int, int, int, int]


def determine_stage_attempt_count(
    player_type: str,
    rng: random.Random,
) -> int:
    """플레이 성향별 범위에서 세션의 목표 전투 도전 횟수를 선택한다.

    Args:
        player_type: 도전 횟수 범위를 조회할 플레이 성향.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        설정된 최소·최대값을 모두 포함한 범위에서 선택한 도전 횟수.

    Raises:
        ValueError: 플레이 성향에 대응하는 도전 횟수 범위가 없는 경우.
    """

    if player_type not in STAGE_ATTEMPT_COUNT_RANGES:
        raise ValueError("player_type not in STAGE_ATTEMPT_COUNT_RANGES")

    min_range = STAGE_ATTEMPT_COUNT_RANGES[player_type][0]
    max_range = STAGE_ATTEMPT_COUNT_RANGES[player_type][1]

    return rng.randint(min_range, max_range)


def should_attempt_new_stage(
    player_type: str,
    rng: random.Random,
) -> bool:
    """플레이 성향별 확률로 현재 진행 스테이지 도전 여부를 정한다.

    Args:
        player_type: 신규 진행 도전 확률을 조회할 플레이 성향.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        현재 진행 스테이지를 도전하도록 선택하면 ``True``, 기클리어
        스테이지 반복을 선택하면 ``False``. 최종 스테이지 클리어 여부는
        판단하지 않으며, 세션 생성 함수가 이 추첨 뒤 일반 반복으로 전환한다.

    Raises:
        ValueError: 플레이 성향에 대응하는 확률 설정이 없는 경우.
    """

    if player_type not in NEW_STAGE_ATTEMPT_PROBABILITIES:
        raise ValueError("player_type not in NEW_STAGE_ATTEMPT_PROBABILITIES")

    return rng.random() < NEW_STAGE_ATTEMPT_PROBABILITIES[player_type]


def determine_stage_attempt_metadata(
    previous_attempt_count: int,
    retry_stamina_cost: int,
) -> tuple[bool, int, int]:
    """이전 도전 횟수로 최초·재도전 저장 메타데이터를 계산한다.

    세 번째 tuple 값은 기존 인터페이스가 반환하는 도전 횟수 기반 비용이며
    실제 소비량으로 사용하지 않는다. 실제 스태미나 소비량은 전투 결과 확정
    후 prior clear 여부와 함께 ``determine_stage_attempt_stamina_spent``에서
    계산한다.

    Args:
        previous_attempt_count: 해당 스테이지의 기존 누적 도전 횟수.
        retry_stamina_cost: 기존 인터페이스의 세 번째 값에 사용할 재도전 비용.

    Returns:
        ``(최초 도전 여부, 이번 도전 번호, 도전 횟수 기반 비용)`` 순서의
        tuple. 기존 도전이 없으면 ``(True, 1, 0)``, 있으면 ``False``와
        기존 횟수에 1을 더한 번호 및 재도전 비용을 반환한다.

    Raises:
        ValueError: 이전 도전 횟수나 재도전 스태미나 비용이 음수인 경우.
    """

    if previous_attempt_count < 0:
        raise ValueError("previous_attempt_count must be 0 or greater")

    if retry_stamina_cost < 0:
        raise ValueError("retry_stamina_cost must be 0 or greater")

    if previous_attempt_count == 0:
        return (True, 1, 0)
    else:
        return (False, previous_attempt_count + 1, retry_stamina_cost)


def determine_stage_attempt_stamina_spent(
    has_cleared_stage: bool,
    battle_result: str,
    retry_stamina_cost: int,
) -> int:
    """확정된 전투 결과와 기존 클리어 여부로 실제 소비 스태미나를 계산한다.

    한 번도 클리어하지 않은 스테이지는 도전 횟수와 관계없이 스태미나를
    소비하지 않는다. 이미 클리어한 스테이지의 재도전은
    ``retry_stamina_cost``를 소비하지만, ``interrupted`` 결과는 클리어
    여부와 관계없이 항상 소비량이 0이다. 이 함수는 전투 결과가 확정된
    이후의 소비량만 계산하며 전투 시작 가능 여부는 판단하지 않는다.

    Args:
        has_cleared_stage: 전투 전에 해당 스테이지를 이미 클리어했는지 여부.
        battle_result: 확정된 전투 결과. ``win``, ``loss``,
            ``interrupted`` 중 하나.
        retry_stamina_cost: 클리어한 스테이지를 재도전했을 때 소비할
            스태미나 비용.

    Returns:
        실제 소비된 스태미나 양. 미클리어 스테이지 또는 중단된 전투이면
        0, 그 외의 클리어 스테이지 재도전이면 ``retry_stamina_cost``.

    Raises:
        ValueError: 재도전 스태미나 비용이 음수이거나 지원하지 않는 전투
            결과가 전달된 경우.
    """

    if retry_stamina_cost < 0:
        raise ValueError("retry_stamina_cost cannot be negative")

    if battle_result not in ["win", "loss", "interrupted"]:
        raise ValueError("unsupported battle_result")

    if has_cleared_stage is False:
        return 0
    elif has_cleared_stage is True and battle_result == "interrupted":
        return 0

    return retry_stamina_cost


def can_start_stage_attempt(
    current_stamina: int,
    has_cleared_stage: bool,
    retry_stamina_cost: int,
) -> bool:
    """전투 시작 전에 현재 스태미나와 클리어 여부로 도전 가능성을 판단한다.

    한 번도 클리어하지 않은 스테이지는 스태미나를 소비하지 않으므로 현재
    스태미나와 관계없이 시작할 수 있다. 이미 클리어한 스테이지는 현재
    스태미나가 ``retry_stamina_cost`` 이상일 때만 재도전할 수 있다.

    Args:
        current_stamina: 전투 시작 전에 보유한 현재 스태미나.
        has_cleared_stage: 전투 전에 해당 스테이지를 이미 클리어했는지 여부.
        retry_stamina_cost: 클리어한 스테이지를 재도전하는 데 필요한
            스태미나 비용.

    Returns:
        현재 상태로 전투를 시작할 수 있으면 ``True``, 스태미나가 부족한
        클리어 스테이지 재도전이면 ``False``.

    Raises:
        ValueError: 현재 스태미나 또는 재도전 스태미나 비용이 음수인 경우.
    """

    if current_stamina < 0:
        raise ValueError("current_stamina cannot be negative")

    if retry_stamina_cost < 0:
        raise ValueError("retry_stamina_cost cannot be negative")

    if has_cleared_stage is False:
        return True

    return retry_stamina_cost <= current_stamina


def select_stage_id_for_attempt(
    current_stage_id: int,
    cleared_stage_ids: list[int],
    attempt_new_stage: bool,
    rng: random.Random,
) -> int:
    """현재 진행 스테이지 또는 전체 기클리어 스테이지에서 대상을 고른다.

    Args:
        current_stage_id: 현재 진행 대상으로 간주할 양의 스테이지 ID.
        cleared_stage_ids: 이미 클리어한 스테이지 ID 목록. 일반 반복은
            순서와 관계없이 전체 목록을 후보로 사용하며 원본은 변경하지 않는다.
        attempt_new_stage: ``True``이면 현재 진행 스테이지를 선택하고,
            ``False``이면 전체 기클리어 스테이지에서 한 번의 ``choice``로
            반복 대상을 선택한다. 클리어 목록이 비어 있고 현재 ID가 1이면
            난수를 소비하지 않고 현재 스테이지를 반환한다.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        이번 전투에서 도전할 스테이지 ID.

    Raises:
        ValueError: 현재 스테이지나 클리어 목록에 양수가 아닌 ID가 있거나,
            1보다 진행한 사용자가 반복할 클리어 스테이지를 전달하지 않은
            경우.
    """

    if current_stage_id <= 0:
        raise ValueError("current_stage_id must be greater than 0")

    if any(stage_id <= 0 for stage_id in cleared_stage_ids):
        raise ValueError("cleared_stage_ids must contain only positive integers")

    if attempt_new_stage:
        return current_stage_id

    if not cleared_stage_ids:
        if current_stage_id == 1:
            return current_stage_id

        raise ValueError(
            "cleared_stage_ids cannot be empty when current_stage_id is greater than 1"
        )

    return rng.choice(cleared_stage_ids)


def calculate_base_win_probability(
    user_power: int,
    recommended_power: int,
) -> float:
    """사용자 전투력 비율을 구간별 선형 보간해 기본 승률을 계산한다.

    Args:
        user_power: 전투 시작 시점의 사용자 전투력.
        recommended_power: 해당 전투에 적용할 권장 전투력.

    Returns:
        전투력 비율이 0.70 이하이면 0.15, 1.20 이상이면 0.90이며,
        그 사이에서는 설정 지점들을 선형 보간한 기본 승률.

    Raises:
        ValueError: 사용자 전투력 또는 권장 전투력이 0 이하인 경우.
    """

    if user_power <= 0:
        raise ValueError("user_power must be greater than 0")

    if recommended_power <= 0:
        raise ValueError("recommended_power must be greater than 0")

    power_ratio = user_power / recommended_power

    if power_ratio <= WIN_PROBABILITY_POINTS[0][0]:
        return WIN_PROBABILITY_POINTS[0][1]

    if power_ratio >= WIN_PROBABILITY_POINTS[-1][0]:
        return WIN_PROBABILITY_POINTS[-1][1]

    for i in range(len(WIN_PROBABILITY_POINTS) - 1):
        start_ratio, start_probability = WIN_PROBABILITY_POINTS[i]
        end_ratio, end_probability = WIN_PROBABILITY_POINTS[i + 1]

        if start_ratio <= power_ratio <= end_ratio:
            return start_probability + (
                (power_ratio - start_ratio)
                / (end_ratio - start_ratio)
                * (end_probability - start_probability)
            )


def apply_adena_win_probability_bonus(
    base_probability: float,
    has_adena: bool,
) -> float:
    """아데나 보정 적용 여부에 따라 기본 승률에 0.15를 더한다.

    Args:
        base_probability: 0.0 이상 최대 승률 0.95 이하의 기본 승률.
        has_adena: ``True``이면 아데나 승률 보정을 적용하고, ``False``이면
            기본 승률을 그대로 사용한다.

    Returns:
        보정하지 않은 기본 승률 또는 0.15를 더한 승률. 보정 결과는
        최대 승률 0.95를 넘지 않는다.

    Raises:
        ValueError: 기본 승률이 0.0 이상 0.95 이하가 아닌 경우.
    """

    if not 0.0 <= base_probability <= MAX_WIN_PROBABILITY:
        raise ValueError(
            f"base_probability must be between 0.0 and {MAX_WIN_PROBABILITY}"
        )

    if not has_adena:
        return base_probability

    adjusted_probability = base_probability + ADENA_WIN_PROBABILITY_BONUS

    if adjusted_probability > MAX_WIN_PROBABILITY:
        return MAX_WIN_PROBABILITY

    return adjusted_probability


def determine_stage_battle_result(
    win_probability: float,
    rng: random.Random,
) -> str:
    """최종 승률과 난수로 정상 전투의 승패를 결정한다.

    Args:
        win_probability: 0.0 이상 1.0 이하의 최종 승률.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        난수가 승률보다 작으면 ``"win"``, 같거나 크면 ``"loss"``.

    Raises:
        ValueError: 최종 승률이 0.0 이상 1.0 이하가 아닌 경우.
    """

    if not 0.0 <= win_probability <= 1.0:
        raise ValueError("win_probability must be between 0.0 and 1.0")

    random_value = rng.random()

    if random_value < win_probability:
        return "win"
    else:
        return "loss"


def apply_interrupted_stage_result(
    battle_result: str,
    is_interrupted: bool,
) -> str:
    """정상 승패에 전투 중단 여부를 반영한다.

    Args:
        battle_result: 중단 반영 전의 ``"win"`` 또는 ``"loss"`` 결과.
        is_interrupted: ``True``이면 정상 승패를 중단 상태로 덮어쓴다.

    Returns:
        중단되었으면 ``"interrupted"``, 그렇지 않으면 입력 승패.

    Raises:
        ValueError: 입력 전투 결과가 ``"win"``이나 ``"loss"``가 아닌 경우.
    """

    if battle_result not in ("win", "loss"):
        raise ValueError('battle_result must be "win" or "loss"')

    if is_interrupted:
        return "interrupted"

    return battle_result


def determine_stage_attempt_duration(
    user_power: int,
    recommended_power: int,
    is_first_attempt: bool,
    rng: random.Random,
) -> int:
    """전투력 비율과 최초 도전 여부로 전투 지속시간을 생성한다.

    Args:
        user_power: 전투 시작 시점의 사용자 전투력.
        recommended_power: 해당 전투에 적용할 권장 전투력.
        is_first_attempt: ``True``이면 뽑은 시간을 그대로 사용하고,
            ``False``이면 재도전 배율 0.9를 적용해 반올림한다.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        전투력 비율에 대응하는 설정 범위에서 선택한 전투 지속시간(초).

    Raises:
        ValueError: 사용자 전투력이나 권장 전투력이 0 이하이거나 계산된
            비율에 대응하는 지속시간 범위가 없는 경우.
    """

    if user_power <= 0:
        raise ValueError("user_power must be greater than 0")

    if recommended_power <= 0:
        raise ValueError("recommended_power must be greater than 0")

    power_ratio = user_power / recommended_power

    for max_power_ratio, duration_range in STAGE_ATTEMPT_DURATION_RANGES_BY_POWER_RATIO:
        min_seconds, max_seconds = duration_range

        if power_ratio <= max_power_ratio:
            duration_seconds = rng.randint(min_seconds, max_seconds)

            if not is_first_attempt:
                duration_seconds = round(duration_seconds * RETRY_DURATION_MULTIPLIER)

            return duration_seconds

    raise ValueError(
        "no stage attempt duration range matches the calculated power ratio"
    )


def generate_stage_attempt_timing(
    earliest_attempted_at: datetime,
    session_ended_at: datetime,
    duration_seconds: int,
    rng: random.Random,
) -> Optional[tuple[datetime, datetime]]:
    """남은 세션 시간 안에 전투 시작·종료 시각을 배치한다.

    Args:
        earliest_attempted_at: 전투가 시작될 수 있는 가장 이른 시각.
        session_ended_at: 전투가 끝나야 하는 세션 종료 시각.
        duration_seconds: 1 이상인 전투 지속시간(초).
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        배치할 수 있으면 ``(전투 시작 시각, 전투 종료 시각)`` tuple.
        지속시간이 남은 세션 시간보다 길면 ``None``. 시작 지연은 0초부터
        설정 상한 30초와 사용 가능한 시간 중 작은 값까지에서 선택한다.

    Raises:
        ValueError: 지속시간이 0 이하이거나 세션 종료가 가장 이른 시작
            시각보다 앞선 경우.
    """

    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be greater than 0")

    if session_ended_at < earliest_attempted_at:
        raise ValueError(
            "session_ended_at must not be earlier than earliest_attempted_at"
        )

    latest_attempted_at = session_ended_at - timedelta(seconds=duration_seconds)

    if latest_attempted_at < earliest_attempted_at:
        return None

    available_delay_seconds = int(
        (latest_attempted_at - earliest_attempted_at).total_seconds()
    )

    max_delay_seconds = min(
        MAX_STAGE_ATTEMPT_START_DELAY_SECONDS, available_delay_seconds
    )

    delay_seconds = rng.randint(0, max_delay_seconds)

    attempted_at = earliest_attempted_at + timedelta(seconds=delay_seconds)

    ended_at = attempted_at + timedelta(seconds=duration_seconds)

    return attempted_at, ended_at


def build_stage_attempt_record(
    session_id: int,
    stage_id: int,
    attempted_at: datetime,
    ended_at: datetime,
    result: str,
    user_power_snapshot: int,
    recommended_power_snapshot: int,
    is_first_attempt: bool,
    attempt_number: int,
    stamina_spent: int,
) -> dict[str, object]:
    """검증된 전투 값을 ``ops.stage_attempts`` 삽입용 레코드로 만든다.

    Args:
        session_id: 전투가 속한 양의 세션 ID.
        stage_id: 도전한 양의 스테이지 ID.
        attempted_at: 전투 시작 시각.
        ended_at: 전투 종료 또는 중단 시각.
        result: ``"win"``, ``"loss"``, ``"interrupted"`` 중 하나.
        user_power_snapshot: 전투 시작 시점의 양의 사용자 전투력.
        recommended_power_snapshot: 전투 시점의 양의 권장 전투력.
        is_first_attempt: 해당 스테이지의 최초 도전 여부.
        attempt_number: 1부터 시작하는 해당 스테이지 도전 번호.
        stamina_spent: 0 이상의 소비 스태미나.

    Returns:
        모든 인자 이름을 주요 키로 가지는 새 전투 레코드 딕셔너리.

    Raises:
        ValueError: ID, 시각 순서, 결과, 전투력, 도전 번호, 스태미나가
            허용 범위를 벗어나거나 최초·재도전 메타데이터 조합이 맞지 않는
            경우.
    """
    if session_id <= 0 or stage_id <= 0:
        raise ValueError("session_id and stage_id must be greater than 0")

    if ended_at < attempted_at:
        raise ValueError("ended_at must not be earlier than attempted_at")

    if result not in ("win", "loss", "interrupted"):
        raise ValueError("result must be one of: win, loss, interrupted")

    if user_power_snapshot <= 0 or recommended_power_snapshot <= 0:
        raise ValueError(
            "user_power_snapshot and recommended_power_snapshot "
            "must be greater than 0"
        )

    if attempt_number < 1:
        raise ValueError("attempt_number must be greater than or equal to 1")

    if stamina_spent < 0:
        raise ValueError("stamina_spent must be greater than or equal to 0")

    if is_first_attempt and attempt_number != 1:
        raise ValueError("first attempt must have attempt_number 1")

    if not is_first_attempt and attempt_number < 2:
        raise ValueError("retry attempt must have attempt_number 2 or greater")

    return {
        "session_id": session_id,
        "stage_id": stage_id,
        "attempted_at": attempted_at,
        "ended_at": ended_at,
        "result": result,
        "user_power_snapshot": user_power_snapshot,
        "recommended_power_snapshot": recommended_power_snapshot,
        "is_first_attempt": is_first_attempt,
        "attempt_number": attempt_number,
        "stamina_spent": stamina_spent,
    }


def _is_stage_difficulty_incident_target(
    stage_id: int,
    attempted_at: datetime,
    platform: Optional[str],
    game_version_id: Optional[int],
    difficulty_incident_rule: Optional[dict[str, object]],
) -> bool:
    """실제 전투 시작 시각과 기존 사건 대상 조건을 판정한다. RNG/DB 미사용.

    starts_at은 포함하고 ends_at은 제외하며 None인 종료 시각은 무기한이다.
    플랫폼/버전의 NULL 대상은 전체를 뜻한다. 사건 dict는 변경하지 않는다.
    """
    if difficulty_incident_rule is None:
        return False

    starts_at = difficulty_incident_rule["starts_at"]
    ends_at = difficulty_incident_rule["ends_at"]
    for value in (attempted_at, starts_at, ends_at):
        if value is not None and (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise ValueError("stage difficulty times must be timezone-aware datetimes")
    if starts_at is None or (ends_at is not None and ends_at <= starts_at):
        raise ValueError("stage difficulty requires a valid starts_at/ends_at interval")
    target_stage_id = difficulty_incident_rule["target_stage_id"]
    if (
        isinstance(target_stage_id, bool)
        or not isinstance(target_stage_id, int)
        or target_stage_id <= 0
    ):
        raise ValueError("stage difficulty must target a positive stage ID")
    target_platform = difficulty_incident_rule["target_platform"]
    target_version = difficulty_incident_rule["target_version_id"]
    if target_platform is not None and platform is None:
        raise ValueError(
            "platform is required for a platform-specific stage difficulty"
        )
    if target_version is not None and game_version_id is None:
        raise ValueError(
            "game_version_id is required for a version-specific stage difficulty"
        )

    return (
        stage_id == target_stage_id
        and attempted_at >= starts_at
        and (ends_at is None or attempted_at < ends_at)
        and (target_platform is None or platform == target_platform)
        and (target_version is None or game_version_id == target_version)
    )


def _resolve_stage_recommended_power(
    recommended_power: int,
    stage_id: int,
    attempted_at: datetime,
    platform: Optional[str],
    game_version_id: Optional[int],
    difficulty_incident_rule: Optional[dict[str, object]],
) -> int:
    """실제 전투 시작에 유효한 사건의 권장 전투력 배율만 적용한다. RNG/DB 미사용."""
    if difficulty_incident_rule is None:
        return recommended_power

    is_target = _is_stage_difficulty_incident_target(
        stage_id, attempted_at, platform, game_version_id, difficulty_incident_rule
    )
    parameters = difficulty_incident_rule["parameter_config"]
    if not isinstance(parameters, dict):
        raise ValueError("stage difficulty parameter_config must be a mapping")
    multiplier = parameters["recommended_power_multiplier"]
    if (
        isinstance(multiplier, bool)
        or not isinstance(multiplier, (int, float))
        or not math.isfinite(multiplier)
        or multiplier <= 0
    ):
        raise ValueError("recommended_power_multiplier must be finite and positive")

    if not is_target:
        return recommended_power
    adjusted_power = round(recommended_power * multiplier)
    if adjusted_power <= 0:
        raise ValueError("adjusted recommended power must be positive")
    return adjusted_power


def generate_stage_attempt_record(
    session_id: int,
    stage_id: int,
    earliest_attempted_at: datetime,
    session_ended_at: datetime,
    user_power: int,
    recommended_power: int,
    previous_attempt_count: int,
    has_cleared_stage: bool,
    retry_stamina_cost: int,
    has_adena_bonus: bool,
    current_stamina: int,
    is_interrupted: bool,
    rng: random.Random,
    platform: Optional[str] = None,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
    difficulty_incident_rule: Optional[dict[str, object]] = None,
) -> tuple[Optional[dict[str, object]], bool]:
    """도전 가능 여부를 확인하고 단일 스테이지 전투 레코드를 생성한다.

    전투 시작 전에는 현재 스태미나와 기존 클리어 여부로 도전 가능성만
    판단한다. 시작할 수 있으면 전달받은 ``user_power``로 전투 시간과
    승패를 생성하고, 중단 여부까지 반영해 결과를 확정한 후 실제 스태미나
    소비량을 계산한다. 미클리어 스테이지와 중단된 전투의 소비량은 0이며,
    이미 클리어한 스테이지의 완료된 재도전은 ``retry_stamina_cost``를
    소비한다. 세션의 스태미나와 사용자 전투력 상태 갱신은 담당하지 않는다.

    RNG는 전투 지속시간·시작 지연·Crash 판정·승패 순서로 소비한다.
    incident_rule=None이면 Crash 추첨을 생략한다. 수동 interrupted도 Crash
    추첨을 생략하고 기존 승패/중단 처리를 따른다. 실제 Crash면 승패 추첨 없이
    interrupted/stamina 0을 반환한다. 스태미나 부족이면 RNG를 소비하지 않고
    시간 배치가 불가능하면 Crash/승패 난수를 뽑지 않는다. DB는 사용하지 않는다.

    난이도 사건은 기존 시간/지연 추첨 뒤 실제 attempted_at으로 판정한다.
    권장 전투력 배율로 기본 승률과 recommended_power_snapshot을 계산하고,
    적 공격력 odds 보정 뒤 기존 아데나 보정/상한과 승패 추첨을 적용한다.
    전투 시간 추첨은 기존 기준 전투력을 사용하며 공격력은 스냅샷에 곱하지 않는다.

    Args:
        session_id: 전투가 속한 세션 ID.
        stage_id: 도전할 스테이지 ID.
        earliest_attempted_at: 전투가 시작될 수 있는 가장 이른 시각.
        session_ended_at: 전투가 끝나야 하는 세션 종료 시각.
        user_power: 전투 시작 시점의 사용자 전투력.
        recommended_power: 해당 전투에 적용할 권장 전투력.
        previous_attempt_count: 해당 스테이지의 기존 누적 도전 횟수.
        has_cleared_stage: 전투 전에 해당 스테이지를 이미 클리어했는지 여부.
        retry_stamina_cost: 클리어한 스테이지를 재도전하는 데 필요한
            스태미나 비용.
        has_adena_bonus: 아데나 승률 보정을 적용할지 여부.
        current_stamina: 전투 시작 전에 보유한 현재 스태미나.
        is_interrupted: 정상 승패를 중단 결과로 바꿀지 여부.
        rng: 사용자별로 공유하며 호출 순서에 따라 소비할 난수 생성기.
        platform: incident_rule이 있을 때 필요한 플랫폼. 기본값 None.
        game_version_id: incident_rule이 있을 때 필요한 Session 버전 ID. 기본값 None.
        incident_rule: DB에서 읽은 Crash 확률/대상/기간 설정. 기본값 None이면
            Crash를 생성하지 않는다. 비대상 전투에도 baseline 확률을 적용한다.
        difficulty_incident_rule: DB의 Stage 난이도 사건. None이면 기존 결과/RNG 유지.

    Returns:
        (Optional ops.stage_attempts 삽입용 dict, 실제 Crash 발생 bool).
        스태미나 부족 또는 시간 배치 불가능이면 (None, False)이며
        수동 interrupted의 bool도 False이다.

    Raises:
        ValueError: 도전 메타데이터, 전투력, 시간, 확률 또는 저장 값이
            유효하지 않은 경우.
    """

    is_first_attempt, attempt_number, _ = determine_stage_attempt_metadata(
        previous_attempt_count=previous_attempt_count,
        retry_stamina_cost=retry_stamina_cost,
    )

    # 전투 결과를 생성하기 전에 현재 상태로 시작 가능한지 확인한다.
    can_start = can_start_stage_attempt(
        current_stamina=current_stamina,
        has_cleared_stage=has_cleared_stage,
        retry_stamina_cost=retry_stamina_cost,
    )

    if not can_start:
        return None, False

    battle_duration_seconds = determine_stage_attempt_duration(
        user_power=user_power,
        recommended_power=recommended_power,
        is_first_attempt=is_first_attempt,
        rng=rng,
    )

    timing = generate_stage_attempt_timing(
        earliest_attempted_at=earliest_attempted_at,
        session_ended_at=session_ended_at,
        duration_seconds=battle_duration_seconds,
        rng=rng,
    )

    if timing is None:
        return None, False

    attempted_at, ended_at = timing

    recommended_power = _resolve_stage_recommended_power(
        recommended_power,
        stage_id,
        attempted_at,
        platform,
        game_version_id,
        difficulty_incident_rule,
    )

    crash_occurred = False

    if incident_rule is not None and any(
        x is None for x in (platform, game_version_id)
    ):
        raise ValueError(
            "platform and game_version_id are required when incident_rule is provided"
        )

    if incident_rule is not None and is_interrupted == False:
        crash_probability = determine_crash_probability(
            platform=platform,
            game_version_id=game_version_id,
            stage_id=stage_id,
            occurred_at=ended_at,
            incident_rule=incident_rule,
        )

        crash_occurred = should_generate_crash(
            crash_probability=crash_probability,
            rng=rng,
        )

    if crash_occurred:
        battle_result = "interrupted"
    else:
        base_win_probability = calculate_base_win_probability(
            user_power=user_power, recommended_power=recommended_power
        )

        if _is_stage_difficulty_incident_target(
            stage_id, attempted_at, platform, game_version_id, difficulty_incident_rule
        ):
            enemy_attack_multiplier = difficulty_incident_rule["parameter_config"][
                "enemy_attack_multiplier"
            ]
            if (
                isinstance(enemy_attack_multiplier, bool)
                or not isinstance(enemy_attack_multiplier, (int, float))
                or not math.isfinite(enemy_attack_multiplier)
                or enemy_attack_multiplier <= 0
            ):
                raise ValueError("enemy_attack_multiplier must be finite and positive")
            if enemy_attack_multiplier != 1.0:
                base_win_probability = apply_enemy_attack_win_probability_modifier(
                    base_win_probability=base_win_probability,
                    enemy_attack_multiplier=enemy_attack_multiplier,
                )

        final_win_probability = apply_adena_win_probability_bonus(
            base_probability=base_win_probability, has_adena=has_adena_bonus
        )

        battle_result = determine_stage_battle_result(
            win_probability=final_win_probability, rng=rng
        )

        battle_result = apply_interrupted_stage_result(
            battle_result=battle_result, is_interrupted=is_interrupted
        )

    # 승패 또는 중단 결과가 확정된 뒤 실제 소비량을 계산한다.
    stamina_spent = determine_stage_attempt_stamina_spent(
        has_cleared_stage=has_cleared_stage,
        battle_result=battle_result,
        retry_stamina_cost=retry_stamina_cost,
    )

    record = build_stage_attempt_record(
        session_id=session_id,
        stage_id=stage_id,
        attempted_at=attempted_at,
        ended_at=ended_at,
        result=battle_result,
        user_power_snapshot=user_power,
        recommended_power_snapshot=recommended_power,
        is_first_attempt=is_first_attempt,
        attempt_number=attempt_number,
        stamina_spent=stamina_spent,
    )

    return record, crash_occurred


def _apply_stage_payment_grants_until(
    payment_grants: list[StagePaymentGrant],
    cursor: int,
    player_state: PlayerSimulationState,
    cutoff: datetime,
    include_end: bool,
) -> int:
    """정렬된 지급의 미처리 부분만 복사 상태에 더하고 다음 cursor를 반환한다.

    cutoff 이전 지급만 누적하고 include_end일 때 정각도 포함한다. caller가 전투의
    Crash 여부를 확정한 뒤 경계를 넘겨 미래/Crash 정각 재화를 성장에 쓰지 않게 한다.
    player_state는 caller가 만든 복사본이며 원본 계획, DB, RNG는 변경하지 않는다.
    """
    while cursor < len(payment_grants):
        grant = payment_grants[cursor]
        if grant.paid_at > cutoff or (grant.paid_at == cutoff and not include_end):
            break
        player_state.current_gold += grant.gold
        player_state.current_growth_material += grant.growth_material
        cursor += 1
    return cursor


def _determine_stage_post_loss_action(
    player_type: str,
    consecutive_loss_count: int,
    failed_stage_id: int,
    player_state: PlayerSimulationState,
    stage_configs_by_id: dict[int, StageConfig],
    rng: random.Random,
    probability_adjustments: Optional[dict[str, float]] = None,
) -> tuple[str, Optional[int], set[str]]:
    """현재 패배의 행동과 이전 Stage 후보, 감당 가능한 성장 종류를 반환한다.

    caller가 Payment 지급과 연속 패배 횟수를 반영한 뒤 호출한다. 기존과 같이
    이전 Stage 후보 선택 → 성장 가용성 → 확률 보정 → 행동 선택 순서를 유지한다.
    입력 상태/master를 변경하지 않으며 재화 차감, 성장 실행, 다음 Stage 지정과
    반복 종료는 caller가 담당한다. 기존 하위 함수의 검증/예외와 RNG를 그대로 쓴다.
    """
    previous_stage_for_repeat = select_previous_stage_for_repeat(
        failed_stage_id=failed_stage_id,
        cleared_stage_ids=player_state.cleared_stage_ids,
        stage_configs_by_id=stage_configs_by_id,
        rng=rng,
    )

    available_growth_types = {
        growth_type
        for growth_type, costs in GROWTH_RESOURCE_COSTS.items()
        if player_state.current_gold >= costs["gold"]
        and player_state.current_growth_material >= costs["growth_material"]
    }

    unavailable_actions = determine_unavailable_post_loss_actions(
        previous_stage_for_repeat=previous_stage_for_repeat,
        growth_retry_available=bool(available_growth_types),
    )

    post_loss_action_probabilities = calculate_post_loss_action_probabilities(
        player_type=player_type,
        consecutive_loss_count=consecutive_loss_count,
        **({"probability_adjustments": probability_adjustments} if probability_adjustments is not None else {}),
    )

    post_loss_action_probabilities = apply_post_loss_action_availability(
        action_probabilities=post_loss_action_probabilities,
        unavailable_actions=unavailable_actions,
    )

    post_loss_action = determine_post_loss_action(
        action_probabilities=post_loss_action_probabilities,
        rng=rng,
    )
    return post_loss_action, previous_stage_for_repeat, available_growth_types


def _execute_stage_growth_retry(
    available_growth_types: set[str],
    player_state: PlayerSimulationState,
    party_character_ids: list[int],
    power_contribution_by_character_id: dict[int, int],
    attempt_record: dict[str, object],
    rng: random.Random,
) -> tuple[dict[int, int], dict[str, object]]:
    """선택된 성장 재도전을 실행하고 새 캐릭터 전투력 mapping과 기록을 반환한다.

    caller가 계산한 성장 후보로 종류 → 증가량 → 대상 순서의 기존 RNG를 사용한다.
    player_state는 caller의 복사 상태이며 비용/전투력을 직접 갱신한다. 캐릭터
    mapping은 기존 적용 함수가 새 dict를 만들고 입력 mapping과 파티는 보존한다.
    기록 추가와 다음 Stage 지정은 caller 책임이다. 별도 복사나 실패 시 복구를
    추가하지 않아 기존 검증/예외와 그 시점까지의 상태 변경 순서를 유지한다.
    """
    if not available_growth_types:
        raise RuntimeError(
            "growth_retry selected without an available growth type"
        )

    growth_type = select_growth_type(
        available_growth_types=available_growth_types,
        rng=rng,
    )
    costs = GROWTH_RESOURCE_COSTS[growth_type]
    gold_cost = costs["gold"]
    growth_material_cost = costs["growth_material"]

    player_state.current_gold -= gold_cost
    player_state.current_growth_material -= growth_material_cost

    growth_power_gain = determine_growth_power_gain(
        growth_type=growth_type,
        rng=rng,
    )

    growth_retry_character_id = select_growth_retry_character_id(
        party_character_ids=party_character_ids,
        rng=rng,
    )

    updated_power_contribution_by_character_id = (
        apply_growth_retry_to_character_power(
            power_contribution_by_character_id=(power_contribution_by_character_id),
            character_id=growth_retry_character_id,
            growth_power_gain=growth_power_gain,
        )
    )

    # 같은 스테이지의 다음 전투부터 성장된 전투력을 사용한다.
    player_state.user_power = apply_growth_retry(
        current_user_power=player_state.user_power,
        growth_power_gain=growth_power_gain,
    )

    growth_retry_record = {
        "character_id": growth_retry_character_id,
        "growth_type": growth_type,
        "power_delta": growth_power_gain,
        "gold_cost": gold_cost,
        "growth_material_cost": growth_material_cost,
        "occurred_at": attempt_record["ended_at"],
    }
    return updated_power_contribution_by_character_id, growth_retry_record


def _apply_stage_win_rewards(
    player_state: PlayerSimulationState,
    rewards: tuple[int, int, int],
    required_exp_by_level: dict[int, int],
    attempt_record: dict[str, object],
    attempt_index: int,
    stage_reward_records: list[dict[str, object]],
) -> None:
    """확정된 승리 보상을 기록하고 caller의 복사 상태에 재화와 경험치를 적용한다.

    rewards는 기존 보상 결정 함수가 반환한 (gold, growth_material, account_exp)다.
    기록 추가 → 재화 갱신 → 경험치/레벨 갱신 순서와 입력 상태/목록의 참조를
    유지한다. 별도 복사/복구나 RNG를 추가하지 않아 하위 함수 실패 전까지의
    부분 변경도 기존과 같다. 클리어 판정, 진행과 반복 제어는 caller 책임이다.
    """
    reward_gold, reward_growth_material, reward_account_exp = rewards
    stage_reward_records.append(
        {
            "attempt_index": attempt_index,
            "reward_gold": reward_gold,
            "reward_growth_material": reward_growth_material,
            "occurred_at": attempt_record["ended_at"],
        }
    )

    (
        player_state.current_gold,
        player_state.current_growth_material,
    ) = apply_stage_clear_resource_rewards(
        current_gold=player_state.current_gold,
        current_growth_material=player_state.current_growth_material,
        reward_gold=reward_gold,
        reward_growth_material=reward_growth_material,
    )

    (
        player_state.account_exp_total,
        player_state.account_level,
    ) = apply_account_exp_reward(
        current_account_exp_total=player_state.account_exp_total,
        reward_account_exp=reward_account_exp,
        required_exp_by_level=required_exp_by_level,
    )


def _create_stage_session_cursor(
    player_type: str,
    session_started_at: datetime,
    player_state: PlayerSimulationState,
    power_contribution_by_character_id: dict[int, int],
    breakthrough_level_by_character_id: dict[int, int],
    rng: random.Random,
) -> _StageSessionCursor:
    """검증된 입력으로 기존 추첨·복사 순서의 초기 작업 상태를 만든다.

    caller가 Payment 준비와 기존 입력 검증을 먼저 수행한다. 목표 횟수 추첨,
    기록 목록 생성과 캐릭터 mapping 복사, 플레이어 깊은 복사를 기존 순서로
    수행한다. Result와 Cursor는 같은 작업 객체를 보관하며 추가 복사나 검증,
    DB 접근은 없다. 반복 실행과 이후 Cursor 상태 갱신은 수행하지 않는다.
    """
    target_attempt_count = determine_stage_attempt_count(
        player_type=player_type,
        rng=rng,
    )

    stage_attempt_records: list[dict[str, object]] = []

    updated_power_contribution_by_character_id = (
        power_contribution_by_character_id.copy()
    )

    updated_breakthrough_level_by_character_id = (
        breakthrough_level_by_character_id.copy()
    )

    party_power_snapshots: list[dict[int, int]] = []
    growth_retry_records: list[dict[str, object]] = []
    stage_reward_records: list[dict[str, object]] = []

    updated_player_state = copy_player_simulation_state(player_state=player_state)

    result = StageSessionGenerationResult(
        stage_attempt_records=stage_attempt_records,
        updated_player_state=updated_player_state,
        party_power_snapshots=party_power_snapshots,
        growth_retry_records=growth_retry_records,
        updated_power_contribution_by_character_id=updated_power_contribution_by_character_id,
        updated_breakthrough_level_by_character_id=updated_breakthrough_level_by_character_id,
        stage_reward_records=stage_reward_records,
        crash_attempt_index=None,
    )
    return _StageSessionCursor(
        result=result,
        target_attempt_count=target_attempt_count,
        earliest_attempted_at=session_started_at,
        consecutive_loss_count=0,
        next_stage_id_override=None,
        payment_grant_cursor=0,
        phase=_StageSessionPhase.READY,
    )


def _prepare_stage_attempt_step(
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
) -> Optional[_PreparedStageAttemptStep]:
    """전투를 한 번 추첨해 Cursor에 보관하고 후처리 전 제어권을 돌려준다.

    PREPARED 재호출은 같은 준비 객체를 반환하며 추첨하지 않는다. READY에서만
    새 전투를 준비하고 목표 도달/생성 불가는 STOPPED다. 준비·후처리 중 재진입과
    FAILED 재사용은 거부한다. 예외는 부분 상태/RNG를 복구하지 않고 FAILED로
    전파한다. 기록/stamina/지급/보상/성장은 resume에서 원래 순서로 반영한다.

    중단 중에는 같은 Context/Cursor/RNG를 보관해야 한다. 준비 record/snapshot,
    진행 이력과 master는 변경하지 않는다. 후처리 전 재화 변경은 현재 작업 상태에
    반영할 수 있으나 이 함수가 DB·시각 정합성이나 재화 동기화를 보장하지 않는다.
    """
    if cursor.phase in (_StageSessionPhase.PREPARING, _StageSessionPhase.STARTING,
                        _StageSessionPhase.STARTED, _StageSessionPhase.RESUMING):
        raise RuntimeError("stage attempt preparation or resumption is already in progress")
    if cursor.phase is _StageSessionPhase.FAILED:
        raise RuntimeError("cannot prepare a failed stage session")
    if cursor.phase is _StageSessionPhase.PREPARED and cursor.pending_attempt is not None:
        return cursor.pending_attempt
    if cursor.pending_attempt is not None or cursor.phase is _StageSessionPhase.PREPARED:
        cursor.pending_attempt = None
        cursor.phase = _StageSessionPhase.FAILED
        raise RuntimeError("inconsistent pending stage attempt state")
    if cursor.phase in (_StageSessionPhase.STOPPED, _StageSessionPhase.FINALIZED):
        return None
    if cursor.phase is not _StageSessionPhase.READY:
        raise RuntimeError("stage attempt preparation requires a READY cursor")
    try:
        result = cursor.result
        if len(result.stage_attempt_records) >= cursor.target_attempt_count:
            cursor.phase = _StageSessionPhase.STOPPED
            return None
        cursor.phase = _StageSessionPhase.PREPARING
        session_attempt_number = len(result.stage_attempt_records) + 1

        if cursor.next_stage_id_override is not None:
            selected_stage_id = cursor.next_stage_id_override
            cursor.next_stage_id_override = None

        else:
            should_attempt_new = should_attempt_new_stage(
                player_type=context.player_type,
                rng=context.rng,
            )

            # 기존 분기 추첨은 유지하고 클리어 상태만 확인한다. 패배 후
            # override 경로는 이 전환 없이 이미 정해진 대상을 재도전한다.
            if context.final_stage_id in result.updated_player_state.cleared_stage_ids:
                should_attempt_new = False

            selected_stage_id = select_stage_id_for_attempt(
                current_stage_id=result.updated_player_state.current_stage_id,
                cleared_stage_ids=result.updated_player_state.cleared_stage_ids,
                attempt_new_stage=should_attempt_new,
                rng=context.rng,
            )

        if selected_stage_id not in context.stage_configs_by_id:
            raise ValueError("selected_stage_id must exist in stage_configs_by_id")

        stage_config = context.stage_configs_by_id[selected_stage_id]

        base_recommended_power = stage_config.base_recommended_power
        retry_stamina_cost = stage_config.retry_stamina_cost
        stage_order = stage_config.stage_order

        first_clear_gold = stage_config.first_clear_gold
        repeat_clear_gold = stage_config.repeat_clear_gold
        first_clear_material = stage_config.first_clear_material
        repeat_clear_material = stage_config.repeat_clear_material
        account_exp = stage_config.account_exp

        previous_attempt_count = result.updated_player_state.attempt_counts_by_stage_id.get(
            selected_stage_id,
            0,
        )

        is_interrupted = (
            context.interrupted_attempt_number is not None
            and session_attempt_number == context.interrupted_attempt_number
        )

        # 스태미나와 최초/반복 보상은 도전 횟수가 아니라 전투 시작 전
        # 클리어 이력을 기준으로 판단한다.
        has_cleared_stage = selected_stage_id in result.updated_player_state.cleared_stage_ids

        current_party_power_snapshot = {
            character_id: result.updated_power_contribution_by_character_id[character_id]
            for character_id in context.party_character_ids
        }

        attempt_record, crash_occurred = generate_stage_attempt_record(
            session_id=context.session_id,
            stage_id=selected_stage_id,
            earliest_attempted_at=cursor.earliest_attempted_at,
            session_ended_at=context.session_ended_at,
            user_power=result.updated_player_state.user_power,
            recommended_power=base_recommended_power,
            previous_attempt_count=previous_attempt_count,
            has_cleared_stage=has_cleared_stage,
            retry_stamina_cost=retry_stamina_cost,
            has_adena_bonus=context.has_adena_bonus,
            current_stamina=result.updated_player_state.current_stamina,
            is_interrupted=is_interrupted,
            rng=context.rng,
            platform=context.platform,
            game_version_id=context.game_version_id,
            incident_rule=context.incident_rule,
            **(
                {"difficulty_incident_rule": context.difficulty_incident_rule}
                if context.difficulty_incident_rule is not None
                else {}
            ),
        )

        if attempt_record is None:
            cursor.phase = _StageSessionPhase.STOPPED
            return None
        prepared = _PreparedStageAttemptStep(
            attempt_record=attempt_record,
            party_power_snapshot=current_party_power_snapshot,
            has_cleared_stage=has_cleared_stage,
            crash_occurred=crash_occurred,
            selected_stage_id=selected_stage_id,
            previous_attempt_count=previous_attempt_count,
            stage_order=stage_order,
            reward_inputs=(first_clear_gold, repeat_clear_gold, first_clear_material,
                           repeat_clear_material, account_exp),
        )
        cursor.pending_attempt = prepared
        cursor.phase = _StageSessionPhase.PREPARED
        return prepared
    except Exception:
        cursor.pending_attempt = None
        cursor.phase = _StageSessionPhase.FAILED
        raise


def _start_stage_attempt_step(
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
) -> None:
    """원본 Attempt/Party를 게시하고 시작 비용·횟수만 한 번 반영한다.

    interrupted는 준비된 비용 0을 사용한다. STARTED 재호출은 no-op이며 지급,
    보상, 성장 RNG는 finish까지 보류한다. earliest_attempted_at은 다음 전투
    하한이며 현재 경제 원장의 실행 시각으로 사용해서는 안 된다.
    """
    if cursor.phase is _StageSessionPhase.STARTED and cursor.pending_attempt is not None:
        return
    if cursor.phase in (_StageSessionPhase.PREPARING, _StageSessionPhase.STARTING, _StageSessionPhase.RESUMING):
        raise RuntimeError("stage attempt preparation or resumption is already in progress")
    if cursor.phase is _StageSessionPhase.FAILED:
        raise RuntimeError("cannot resume a failed stage session")
    prepared = cursor.pending_attempt
    if cursor.phase is not _StageSessionPhase.PREPARED or prepared is None:
        raise RuntimeError("stage attempt start requires a prepared attempt")
    cursor.phase = _StageSessionPhase.STARTING
    try:
        result = cursor.result
        attempt_record = prepared.attempt_record
        current_party_power_snapshot = prepared.party_power_snapshot
        has_cleared_stage = prepared.has_cleared_stage
        crash_occurred = prepared.crash_occurred
        selected_stage_id = prepared.selected_stage_id
        previous_attempt_count = prepared.previous_attempt_count
        stage_order = prepared.stage_order
        (first_clear_gold, repeat_clear_gold, first_clear_material,
         repeat_clear_material, account_exp) = prepared.reward_inputs

        result.party_power_snapshots.append(current_party_power_snapshot)

        stamina_spent = int(attempt_record["stamina_spent"])
        result.updated_player_state.current_stamina -= stamina_spent

        result.stage_attempt_records.append(attempt_record)

        if crash_occurred:
            result.crash_attempt_index = len(result.stage_attempt_records) - 1

        result.updated_player_state.attempt_counts_by_stage_id[selected_stage_id] = (
            previous_attempt_count + 1
        )

        cursor.earliest_attempted_at = attempt_record["ended_at"]
        cursor.phase = _StageSessionPhase.STARTED
    except Exception:
        cursor.pending_attempt = None
        cursor.phase = _StageSessionPhase.FAILED
        raise


def _require_stored_stage_grants_until(
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
    cutoff: datetime,
    include_end: bool,
) -> None:
    """증분 모드는 도래한 실제 지급을 반영한 뒤에만 종료 판단한다."""
    index = cursor.payment_grant_cursor
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= len(context.ordered_payment_grants):
        raise RuntimeError("invalid stored Stage payment cursor")
    if index < len(context.ordered_payment_grants):
        at = context.ordered_payment_grants[index].paid_at
        if at < cutoff or (include_end and at == cutoff):
            raise RuntimeError("due timeline payments must be stored before Stage settlement")


def _finish_stage_attempt_step(
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
    probability_adjustments: Optional[dict[str, float]] = None,
) -> None:
    """STARTED 전투의 종료 지급·보상·성장 판단만 한 번 실행한다.

    전투/Party/Crash를 재추첨하지 않는다. 원본 사건의 확률 보정은 기존 행동
    추첨에만 적용한다. 실제 지급 모드는 도래 지급 저장을
    확인하고 투영을 생략한다. 실패의 부분 변경/RNG는 복원하지 않는다.
    """
    if cursor.phase in (_StageSessionPhase.PREPARING, _StageSessionPhase.STARTING, _StageSessionPhase.RESUMING):
        raise RuntimeError("stage attempt preparation or resumption is already in progress")
    if cursor.phase is _StageSessionPhase.FAILED:
        raise RuntimeError("cannot resume a failed stage session")
    if cursor.phase in (_StageSessionPhase.READY, _StageSessionPhase.STOPPED, _StageSessionPhase.FINALIZED):
        if cursor.pending_attempt is not None:
            cursor.pending_attempt = None
            cursor.phase = _StageSessionPhase.FAILED
            raise RuntimeError("inconsistent pending stage attempt state")
        return
    if cursor.phase is _StageSessionPhase.PREPARED:
        raise RuntimeError("stage attempt finish requires a started attempt")
    prepared = cursor.pending_attempt
    if cursor.phase is not _StageSessionPhase.STARTED or prepared is None:
        cursor.pending_attempt = None
        cursor.phase = _StageSessionPhase.FAILED
        raise RuntimeError("stage attempt finish requires a started attempt")
    cursor.phase = _StageSessionPhase.RESUMING
    try:
        result = cursor.result
        attempt_record = prepared.attempt_record
        current_party_power_snapshot = prepared.party_power_snapshot
        has_cleared_stage = prepared.has_cleared_stage
        crash_occurred = prepared.crash_occurred
        selected_stage_id = prepared.selected_stage_id
        previous_attempt_count = prepared.previous_attempt_count
        stage_order = prepared.stage_order
        (first_clear_gold, repeat_clear_gold, first_clear_material,
         repeat_clear_material, account_exp) = prepared.reward_inputs

        battle_result = attempt_record["result"]

        # Crash를 먼저 확정해야 같은 시각의 취소 지급이 상태에 섞이지 않는다.
        if cursor.payments_from_timeline:
            _require_stored_stage_grants_until(context, cursor, cursor.earliest_attempted_at, not crash_occurred)
        else:
            cursor.payment_grant_cursor = _apply_stage_payment_grants_until(
                payment_grants=context.ordered_payment_grants,
                cursor=cursor.payment_grant_cursor,
                player_state=result.updated_player_state,
                cutoff=cursor.earliest_attempted_at,
                include_end=not crash_occurred,
            )

        if battle_result == "win":
            cursor.consecutive_loss_count = 0
            reward_gold, reward_growth_material, reward_account_exp = (
                determine_stage_clear_rewards(
                    has_cleared_stage=has_cleared_stage,
                    first_clear_gold=first_clear_gold,
                    repeat_clear_gold=repeat_clear_gold,
                    first_clear_material=first_clear_material,
                    repeat_clear_material=repeat_clear_material,
                    account_exp=account_exp,
                )
            )

            _apply_stage_win_rewards(
                player_state=result.updated_player_state,
                rewards=(reward_gold, reward_growth_material, reward_account_exp),
                required_exp_by_level=context.required_exp_by_level,
                attempt_record=attempt_record,
                attempt_index=len(result.stage_attempt_records) - 1,
                stage_reward_records=result.stage_reward_records,
            )

        elif battle_result == "loss":
            cursor.consecutive_loss_count += 1

            (
                post_loss_action,
                previous_stage_for_repeat,
                available_growth_types,
            ) = _determine_stage_post_loss_action(
                player_type=context.player_type,
                consecutive_loss_count=cursor.consecutive_loss_count,
                failed_stage_id=selected_stage_id,
                player_state=result.updated_player_state,
                stage_configs_by_id=context.stage_configs_by_id,
                rng=context.rng,
                **({"probability_adjustments": probability_adjustments} if probability_adjustments is not None else {}),
            )
            cursor.last_post_loss_action = post_loss_action

            if post_loss_action == "immediate_retry":
                cursor.next_stage_id_override = selected_stage_id

            elif post_loss_action == "previous_stage_repeat":
                if previous_stage_for_repeat is None:
                    raise RuntimeError(
                        "previous_stage_repeat selected without an available stage"
                    )

                cursor.next_stage_id_override = previous_stage_for_repeat

            elif post_loss_action == "session_end":
                cursor.phase = _StageSessionPhase.STOPPED
                return

            elif post_loss_action == "growth_retry":
                (
                    result.updated_power_contribution_by_character_id,
                    growth_retry_record,
                ) = _execute_stage_growth_retry(
                    available_growth_types=available_growth_types,
                    player_state=result.updated_player_state,
                    party_character_ids=context.party_character_ids,
                    power_contribution_by_character_id=result.updated_power_contribution_by_character_id,
                    attempt_record=attempt_record,
                    rng=context.rng,
                )

                result.growth_retry_records.append(growth_retry_record)

                cursor.next_stage_id_override = selected_stage_id

        if (
            battle_result == "win"
            and selected_stage_id not in result.updated_player_state.cleared_stage_ids
        ):
            result.updated_player_state.cleared_stage_ids.append(selected_stage_id)

        if (
            battle_result == "win"
            and selected_stage_id == result.updated_player_state.current_stage_id
        ):
            next_stage_order = stage_order + 1
            next_stage_id: Optional[int] = None

            for (
                candidate_stage_id,
                candidate_config,
            ) in context.stage_configs_by_id.items():
                if candidate_config.stage_order == next_stage_order:
                    next_stage_id = candidate_stage_id
                    break

            if next_stage_id is not None:
                result.updated_player_state.current_stage_id = next_stage_id

        if battle_result == "interrupted":
            cursor.phase = _StageSessionPhase.STOPPED
            return

        if len(result.stage_attempt_records) >= cursor.target_attempt_count:
            cursor.phase = _StageSessionPhase.STOPPED
    except Exception:
        cursor.phase = _StageSessionPhase.FAILED
        raise
    finally:
        cursor.pending_attempt = None
        if cursor.phase is _StageSessionPhase.RESUMING:
            cursor.phase = _StageSessionPhase.READY


def _resume_stage_attempt_step(
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
) -> None:
    """기존 재개 호출은 시작과 종료를 연속 처리하며 STARTED에서는 종료만 한다."""
    if cursor.phase in (_StageSessionPhase.PREPARING, _StageSessionPhase.STARTING, _StageSessionPhase.RESUMING):
        raise RuntimeError("stage attempt preparation or resumption is already in progress")
    if cursor.phase is _StageSessionPhase.FAILED:
        raise RuntimeError("cannot resume a failed stage session")
    if cursor.phase in (_StageSessionPhase.READY, _StageSessionPhase.STOPPED, _StageSessionPhase.FINALIZED):
        if cursor.pending_attempt is not None:
            cursor.pending_attempt = None
            cursor.phase = _StageSessionPhase.FAILED
            raise RuntimeError("inconsistent pending stage attempt state")
        return
    try:
        if cursor.phase is _StageSessionPhase.PREPARED:
            _start_stage_attempt_step(context, cursor)
        _finish_stage_attempt_step(context, cursor)
    except Exception:
        cursor.pending_attempt = None
        cursor.phase = _StageSessionPhase.FAILED
        raise


def _advance_stage_session_once(
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
) -> None:
    """준비와 재개를 연속 호출해 기존처럼 전투 한 건을 끝까지 처리한다.

    이미 준비된 전투는 재추첨하지 않고 재개한다. 기존 종료 Phase는 no-op이며
    진행 중 재진입은 거부한다. 예외의 부분 변경/RNG와 FAILED 계약은 유지한다.
    """
    if cursor.phase in (_StageSessionPhase.STOPPED, _StageSessionPhase.FINALIZED, _StageSessionPhase.FAILED):
        return
    if cursor.phase not in (_StageSessionPhase.READY, _StageSessionPhase.PREPARED, _StageSessionPhase.STARTED):
        raise RuntimeError("stage attempt preparation or resumption is already in progress")
    try:
        if cursor.phase is _StageSessionPhase.READY:
            _prepare_stage_attempt_step(context, cursor)
        if cursor.phase in (_StageSessionPhase.PREPARED, _StageSessionPhase.STARTED):
            _resume_stage_attempt_step(context, cursor)
    except Exception:
        cursor.pending_attempt = None
        cursor.phase = _StageSessionPhase.FAILED
        raise


def _finalize_stage_session(
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
    natural_ended_at: Optional[datetime] = None,
) -> StageSessionGenerationResult:
    """STOPPED인 Session의 남은 지급을 반영하고 같은 Result를 반환한다.

    natural_ended_at은 실제 마지막 패배에서 선택한 Session 종료에만 허용하며
    caller가 같은 시각의 기존 원장을 정산한 뒤 전달한다. 미래 지급은 적용하지 않는다.
    실제 Crash는 해당 전투 종료 시각 미만, 그 외 기본 경로는 원래 Session 종료 시각을
    포함한다. FINALIZED 재호출은 지급 없이 같은 결과를 반환한다. READY/FAILED
    등은 상태 변경 없이 거부하며 실패한 지급을 자동으로 재시도하지 않는다.
    지급 예외는 부분 변경과 기존 지급 cursor를 보존하고 FAILED로 표시한 뒤
    그대로 전파한다. RNG, DB, 추가 복사나 정렬은 사용하지 않는다.
    """
    if cursor.pending_attempt is not None:
        raise RuntimeError("stage session finalization cannot discard a pending attempt")
    if cursor.phase is _StageSessionPhase.FINALIZED:
        return cursor.result
    if cursor.phase is not _StageSessionPhase.STOPPED:
        raise RuntimeError("stage session finalization requires a STOPPED cursor")

    result = cursor.result
    # Stage 반복 중단은 Session 종료 단축이 아니다. 실제 Crash만 종료를 제한한다.
    try:
        payment_cutoff = (
            result.stage_attempt_records[result.crash_attempt_index]["ended_at"]
            if result.crash_attempt_index is not None
            else natural_ended_at if natural_ended_at is not None else context.session_ended_at
        )
        if natural_ended_at is not None and (result.crash_attempt_index is not None
                or not result.stage_attempt_records or cursor.last_post_loss_action != "session_end"
                or result.stage_attempt_records[-1]["result"] != "loss"
                or natural_ended_at != result.stage_attempt_records[-1]["ended_at"]
                or not context.session_started_at <= natural_ended_at <= context.session_ended_at):
            raise ValueError("natural end requires the actual final loss and selected session_end")
        if cursor.payments_from_timeline:
            _require_stored_stage_grants_until(context, cursor, payment_cutoff, result.crash_attempt_index is None)
        else:
            cursor.payment_grant_cursor = _apply_stage_payment_grants_until(
                payment_grants=context.ordered_payment_grants,
                cursor=cursor.payment_grant_cursor,
                player_state=result.updated_player_state,
                cutoff=payment_cutoff,
                include_end=result.crash_attempt_index is None,
            )
    except Exception:
        cursor.phase = _StageSessionPhase.FAILED
        raise
    cursor.phase = _StageSessionPhase.FINALIZED
    return result


def _create_stage_session_execution(
    session_id: int,
    player_type: str,
    session_started_at: datetime,
    session_ended_at: datetime,
    player_state: PlayerSimulationState,
    stage_configs_by_id: dict[int, StageConfig],
    required_exp_by_level: dict[int, int],
    party_character_ids: list[int],
    power_contribution_by_character_id: dict[int, int],
    breakthrough_level_by_character_id: dict[int, int],
    has_adena_bonus: bool,
    interrupted_attempt_number: Optional[int],
    rng: random.Random,
    platform: Optional[str] = None,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
    payment_grants: Optional[Sequence[StagePaymentGrant]] = None,
    difficulty_incident_rule: Optional[dict[str, object]] = None,
) -> tuple[_StageSessionExecutionContext, _StageSessionCursor]:
    """공개 경로의 검증·정렬·복사·RNG 순서로 실행 Context/Cursor를 만든다."""
    if session_ended_at < session_started_at:
        raise ValueError("session_ended_at must not be earlier than session_started_at")

    ordered_payment_grants = list(payment_grants or ())
    if ordered_payment_grants:
        if any(
            t.tzinfo is None or t.utcoffset() is None
            for t in (
                session_started_at,
                session_ended_at,
            )
        ):
            raise ValueError("payment grant session times must be timezone-aware")
        for grant in ordered_payment_grants:
            if (
                not isinstance(grant.paid_at, datetime)
                or grant.paid_at.tzinfo is None
                or grant.paid_at.utcoffset() is None
            ):
                raise ValueError("payment grant paid_at must be timezone-aware")
            if not session_started_at <= grant.paid_at <= session_ended_at:
                raise ValueError("payment grant falls outside session time")
            if any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in (grant.gold, grant.growth_material)
            ):
                raise ValueError("payment grant amounts must be non-negative integers")
        ordered_payment_grants.sort(key=lambda grant: grant.paid_at)
    if len(party_character_ids) != 3 or len(set(party_character_ids)) != 3:
        raise ValueError("party_character_ids must contain exactly 3 unique characters")

    if not set(party_character_ids).issubset(power_contribution_by_character_id):
        raise ValueError("power contribution is missing for party characters")

    if not set(party_character_ids).issubset(breakthrough_level_by_character_id):
        raise ValueError("breakthrough level is missing for party characters")

    if any(
        not 0 <= breakthrough_level <= MAX_BREAKTHROUGH_LEVEL
        for breakthrough_level in breakthrough_level_by_character_id.values()
    ):
        raise ValueError(
            "breakthrough level must be between 0 and " f"{MAX_BREAKTHROUGH_LEVEL}"
        )

    if player_state.current_stage_id not in stage_configs_by_id:
        raise ValueError("current_stage_id must exist in stage_configs_by_id")

    final_stage_id = max(
        stage_configs_by_id,
        key=lambda stage_id: stage_configs_by_id[stage_id].stage_order,
    )

    if player_state.current_stamina < 0:
        raise ValueError("current_stamina cannot be negative")

    if player_state.current_gold < 0:
        raise ValueError("current_gold cannot be negative")

    if player_state.current_growth_material < 0:
        raise ValueError("current_growth_material cannot be negative")

    if player_state.account_exp_total < 0:
        raise ValueError("account_exp_total cannot be negative")

    if required_exp_by_level == {}:
        raise ValueError("required_exp_by_level cannot be empty")

    expected_account_level = determine_account_level(
        account_exp_total=player_state.account_exp_total,
        required_exp_by_level=required_exp_by_level,
    )

    if expected_account_level != player_state.account_level:
        raise ValueError("account_level does not match account_exp_total")

    context = _StageSessionExecutionContext(
        session_id=session_id,
        player_type=player_type,
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=required_exp_by_level,
        party_character_ids=party_character_ids,
        has_adena_bonus=has_adena_bonus,
        interrupted_attempt_number=interrupted_attempt_number,
        platform=platform,
        game_version_id=game_version_id,
        incident_rule=incident_rule,
        difficulty_incident_rule=difficulty_incident_rule,
        ordered_payment_grants=ordered_payment_grants,
        final_stage_id=final_stage_id,
        rng=rng,
    )
    cursor = _create_stage_session_cursor(
        player_type=context.player_type,
        session_started_at=context.session_started_at,
        player_state=player_state,
        power_contribution_by_character_id=power_contribution_by_character_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        rng=context.rng,
    )
    return context, cursor


def generate_stage_attempts_for_session(
    session_id: int,
    player_type: str,
    session_started_at: datetime,
    session_ended_at: datetime,
    player_state: PlayerSimulationState,
    stage_configs_by_id: dict[int, StageConfig],
    required_exp_by_level: dict[int, int],
    party_character_ids: list[int],
    power_contribution_by_character_id: dict[int, int],
    breakthrough_level_by_character_id: dict[int, int],
    has_adena_bonus: bool,
    interrupted_attempt_number: Optional[int],
    rng: random.Random,
    platform: Optional[str] = None,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
    payment_grants: Optional[Sequence[StagePaymentGrant]] = None,
    difficulty_incident_rule: Optional[dict[str, object]] = None,
) -> StageSessionGenerationResult:
    """고정 파티로 세션의 전투를 생성하고 in-memory 상태를 갱신한다.

    입력 ``player_state``와 캐릭터별 전투력·돌파 단계 mapping은 직접
    변경하지 않는다. 각 전투가 실제 생성될 때만 고정 파티의
    현재 전투력 snapshot을 남긴다. ``growth_retry``는 파티 캐릭터
    하나와 사용자 전체 전투력에 같은 증가량을 누적하고, 패배 종료
    시각을 포함한 growth retry record를 생성한 뒤 같은 스테이지를
    재도전한다. 정규 성장 네 종류 중 현재 골드·성장 재료로 감당 가능한
    종류만 ``GROWTH_ACTION_TYPE_PROBABILITIES``의 상대 확률로 선택하고,
    ``GROWTH_ACTION_POWER_INCREASE_RANGES``로 증가량을 정한다. 비용을
    복사한 상태에서 차감하며 record의 비용 metadata를 persistence에서
    그대로 사용한다. breakthrough는 발생하지 않으며 돌파 단계는 보존한다.

    일반 반복은 전체 기클리어 스테이지에서 선택한다. 마스터에서
    ``stage_order``가 가장 큰 최종 스테이지를 이미 클리어했다면 기존
    진행/반복 추첨을 수행한 뒤 진행 선택도 일반 반복으로 전환한다.
    같은 세션에서 최종 스테이지를 처음 클리어한 뒤에도 적용한다.
    미클리어 사용자의 진행/반복 확률은 유지하며, 패배 후 즉시·성장 재도전은
    같은 스테이지를, 이전 스테이지 반복은 최근 클리어 후보 최대 3개를 사용한다.

    RNG는 도전 횟수·진행/반복 선택·단일 전투·패배 후 행동 순서로 소비하며
    단일 전투의 Crash 추첨은 승패 추첨보다 먼저다. DB/transaction은 사용하지 않는다.

    선택적인 Payment 지급은 복사·정렬한 뒤 cursor로 한 번씩 반영한다. 단일 전투의
    Crash 확정 후 정상 전투는 종료 시각까지(포함), Crash 전투는 종료 시각 전까지만
    더한다. 따라서 패배 후 성장 가능 여부에는 그 시점까지의 지급만 보인다.
    마지막 전투 뒤/전투 없음/Stage 조기 중단도 Crash가 아니면 원래 Session 종료까지
    지급을 반영한다. 지급 처리는 RNG를 쓰지 않으며 빈 계획은 기존 결과/난수를 유지한다.

    Args:
        session_id: 전투들이 속할 세션 ID.
        player_type: 도전 횟수, 진행·반복 및 패배 후 행동 확률에 사용할
            플레이 성향.
        session_started_at: 첫 전투가 시작될 수 있는 세션 시작 시각.
        session_ended_at: 모든 전투가 끝나야 하는 세션 종료 시각.
        player_state: ``current_stage_id``, ``cleared_stage_ids``,
            ``attempt_counts_by_stage_id``, ``current_stamina``, ``user_power``,
            ``current_gold``, ``current_growth_material``,
            ``account_exp_total``, ``account_level``을 담은 지속 상태. 함수는
            입력값을 직접 변경하지 않고 복사본을 갱신한다.
        stage_configs_by_id: 최종 스테이지 판정에 사용할 전체 마스터.
            스테이지 ID를 키로 하고 ``base_recommended_power``,
            ``retry_stamina_cost``, ``stage_order``,
            ``first_clear_gold``, ``repeat_clear_gold``,
            ``first_clear_material``, ``repeat_clear_material``,
            ``account_exp`` 속성을 가진 ``StageConfig``를 값으로 하는 딕셔너리.
        required_exp_by_level: ``account_level``을 키로, 해당 레벨의
            ``required_total_exp``를 값으로 갖는 계정 레벨 마스터 기준.
        party_character_ids: 세션 전체에 고정할 중복 없는 캐릭터 ID 3개.
        power_contribution_by_character_id: 세션 시작 시점의 캐릭터별
            전투력. 함수는 복사본에 growth retry를 누적한다.
        breakthrough_level_by_character_id: 세션 시작 시점의 보유 캐릭터별
            돌파 단계. 파티의 키 포함 여부와 모든 값의 0~최대 단계 범위를
            검증하고, 값이 같은 복사본을 반환한다. growth retry로 변경하지 않는다.
        has_adena_bonus: 세션에서 생성하는 모든 전투에 아데나 승률 보정을
            적용할지 여부.
        interrupted_attempt_number: 중단 결과를 적용할 세션 내 도전 순번.
            중단 도전이 없으면 ``None``.
        rng: 사용자별로 공유하며 호출 순서에 따라 소비할 난수 생성기.
        platform: incident_rule이 있을 때 필요한 플랫폼. 기본값 None.
        game_version_id: incident_rule이 있을 때 필요한 Session 버전 ID. 기본값 None.
        incident_rule: DB에서 읽은 Crash 확률/대상/기간 설정. 기본값 None이면
            Crash를 생성하지 않는다. 비대상 전투에도 baseline 확률을 적용한다.
        payment_grants: Session 범위 안의 aware 시각과 음수가 아닌 정수 gold/material
            지급 목록. 순서는 자유이며 입력을 변경하지 않는다. None/빈 목록은 기존 경로다.
        difficulty_incident_rule: 전투 시작 시각으로 판정할 권장 전투력 배율 사건 또는 None.

    Returns:
        전투 record, 승리 전투별 보상 metadata, 갱신된 사용자 상태,
        전투별 파티 전투력 snapshot, growth retry record, 최종 캐릭터별
        전투력과 입력값이 보존된 돌파 단계 mapping을 담은
        ``StageSessionGenerationResult``. 전투 record와
        snapshot은 index로 1:1 대응하고, 보상 metadata의 0-based
        ``attempt_index``는 전투 record의 실제 list index를 가리킨다.
        crash_attempt_index는 실제 Crash record의 0-based index이며 Crash가
        없거나 수동 interrupted이면 None이다. interrupted 이후 전투를 생성하지
        않으며 Crash 이전의 보상/성장 metadata는 유지한다.
        최종 gold/material 상태에는 정상 Session 종료까지 또는 실제 Crash 전까지
        유효한 Payment 지급이 포함된다. 지급 자체의 DB record는 생성하지 않는다.

    Raises:
        ValueError: 세션 시각, 플레이 성향, 스테이지 ID·설정 또는 하위 전투
            생성 입력이 유효하지 않거나, 누적 계정 경험치가 음수이거나,
            레벨 마스터가 비어 있거나, 누적 경험치와 계정 레벨이 일치하지
            않는 경우, 또는 Payment 지급의 시각/Session 범위/금액이 잘못된 경우.
        KeyError: 성장 비용 설정에 필요한 재화 키가 없는 경우.
        RuntimeError: availability 적용 결과와 선택된 패배 후 행동이 모순되는
            비정상 상태인 경우.
    """
    context, cursor = _create_stage_session_execution(
        session_id=session_id,
        player_type=player_type,
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=player_state,
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=required_exp_by_level,
        party_character_ids=party_character_ids,
        power_contribution_by_character_id=power_contribution_by_character_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        has_adena_bonus=has_adena_bonus,
        interrupted_attempt_number=interrupted_attempt_number,
        rng=rng,
        platform=platform,
        game_version_id=game_version_id,
        incident_rule=incident_rule,
        payment_grants=payment_grants,
        difficulty_incident_rule=difficulty_incident_rule,
    )
    while cursor.phase is _StageSessionPhase.READY:
        _advance_stage_session_once(context=context, cursor=cursor)

    return _finalize_stage_session(context=context, cursor=cursor)


def calculate_post_loss_action_probabilities(
    player_type: str,
    consecutive_loss_count: int,
    probability_adjustments: Optional[dict[str, float]] = None,
) -> dict[str, float]:
    """플레이 성향과 세션 내 연속 패배 횟수로 패배 후 행동 확률을 계산한다.

    플레이어 유형별 기본 확률에 연속 패배 보정과 선택적인 외부 보정값을
    적용한 뒤, 전체 확률의 합이 1.0이 되도록 정규화한다.

    Args:
        player_type: 기본 확률을 조회할 플레이 성향.
        consecutive_loss_count: 현재 세션의 연속 패배 횟수. 1 이상이어야
            하며 세션 생성자는 승리 시 이 값을 0으로 초기화한다.
        probability_adjustments: 시나리오 등 외부 규칙의 행동별 확률 보정값.
            지원 키는 ``immediate_retry``, ``growth_retry``,
            ``previous_stage_repeat``, ``session_end``이다.

    Returns:
        네 가지 패배 후 행동을 키로 갖는 정규화된 새 확률 딕셔너리.

    Raises:
        ValueError: 플레이 성향, 연속 패배 횟수, 보정 키·결과 확률 또는
            전체 확률의 합이 유효하지 않은 경우.
    """
    if player_type not in POST_LOSS_ACTION_PROBABILITIES:
        raise ValueError("unsupported player_type")

    if consecutive_loss_count < 1:
        raise ValueError("consecutive_loss_count must be at least 1")

    base_probability = POST_LOSS_ACTION_PROBABILITIES[player_type].copy()

    # 연속 패배가 누적되면 세션 종료 쪽으로 분포를 이동시킨다.
    if consecutive_loss_count >= 2:
        base_probability["session_end"] += 0.10
        base_probability["immediate_retry"] -= 0.05
        base_probability["previous_stage_repeat"] -= 0.05

        if consecutive_loss_count >= 3:
            base_probability["session_end"] += 0.15

    if probability_adjustments is not None:
        for key in probability_adjustments:
            if key not in base_probability:
                raise ValueError("unsupported post-loss action")

            base_probability[key] += probability_adjustments[key]

    if any(value < 0 for value in base_probability.values()):
        raise ValueError("post-loss action probability cannot be negative")

    total_probability = sum(base_probability.values())

    if total_probability <= 0:
        raise ValueError("total post-loss action probability must be greater than 0")

    return {
        "session_end": (base_probability["session_end"] / total_probability),
        "immediate_retry": (base_probability["immediate_retry"] / total_probability),
        "previous_stage_repeat": (
            base_probability["previous_stage_repeat"] / total_probability
        ),
        "growth_retry": (base_probability["growth_retry"] / total_probability),
    }


def determine_post_loss_action(
    action_probabilities: dict[str, float],
    rng: random.Random,
) -> str:
    """패배 후 행동 확률 분포에서 고정된 행동 하나를 선택한다.

    Args:
        action_probabilities: 모든 ``POST_LOSS_ACTIONS``를 키로 갖는 확률.
            각 확률은 0 이상이고 전체 합은 1.0이어야 한다.
        rng: 재현 가능한 합성 데이터 생성을 위해 주입한 난수 생성기.

    Returns:
        ``immediate_retry``, ``growth_retry``, ``previous_stage_repeat``,
        ``session_end`` 중 선택된 행동.

    Raises:
        ValueError: 행동 키 구성, 개별 확률 또는 전체 확률의 합이 유효하지
            않은 경우.
    """
    if set(action_probabilities.keys()) != set(POST_LOSS_ACTIONS):
        raise ValueError("invalid post-loss action probabilities")

    if any(value < 0 for value in action_probabilities.values()):
        raise ValueError("post-loss action probability cannot be negative")

    total_probability = sum(action_probabilities.values())

    if not math.isclose(total_probability, 1.0):
        raise ValueError("total post-loss action probability must equal 1.0")

    random_probability = rng.random()
    cumulative_probability = 0.0

    # 고정된 행동 순서로 누적 확률 구간을 적용한다.
    for action in POST_LOSS_ACTIONS:
        cumulative_probability += action_probabilities[action]

        if random_probability < cumulative_probability:
            return action

    # 부동소수점 연산 오차로 마지막 경계를 넘긴 경우를 보정한다.
    return POST_LOSS_ACTIONS[-1]


def apply_post_loss_action_availability(
    action_probabilities: dict[str, float],
    unavailable_actions: set[str],
) -> dict[str, float]:
    """실행 불가능한 패배 후 행동의 확률을 0으로 만들고 재정규화한다.

    Args:
        action_probabilities: 모든 ``POST_LOSS_ACTIONS``를 키로 갖는 확률.
            각 확률은 0 이상이고 전체 합은 1.0이어야 한다.
        unavailable_actions: 현재 상태에서 실행할 수 없는 행동 집합.

    Returns:
        실행 불가능한 행동은 0이고 나머지 행동 간 상대 확률은 유지되며
        전체 합은 1.0인 새 딕셔너리.

    Raises:
        ValueError: 행동 키 구성, 실행 불가능 행동, 확률 또는 실행 가능한
            행동의 존재 여부가 유효하지 않은 경우.
    """
    if set(action_probabilities.keys()) != set(POST_LOSS_ACTIONS):
        raise ValueError("invalid post-loss action probabilities")

    if not unavailable_actions.issubset(set(POST_LOSS_ACTIONS)):
        raise ValueError("unsupported unavailable post-loss action")

    if any(value < 0 for value in action_probabilities.values()):
        raise ValueError("post-loss action probability cannot be negative")

    total_probability = sum(action_probabilities.values())

    if not math.isclose(total_probability, 1.0):
        raise ValueError("total post-loss action probability must equal 1.0")

    updated_action_probabilities = action_probabilities.copy()

    for action in unavailable_actions:
        updated_action_probabilities[action] = 0.0

    available_total_probability = sum(updated_action_probabilities.values())

    if available_total_probability == 0:
        raise ValueError("at least one post-loss action must be available")

    for action in updated_action_probabilities:
        updated_action_probabilities[action] /= available_total_probability

    return updated_action_probabilities


def select_previous_stage_for_repeat(
    failed_stage_id: int,
    cleared_stage_ids: list[int],
    stage_configs_by_id: dict[int, StageConfig],
    rng: random.Random,
) -> Optional[int]:
    """패배 스테이지보다 이전인 클리어 스테이지에서 반복 대상을 선택한다.

    스테이지 ID 숫자가 아니라 ``stage_order``로 이전 여부와 최근 순서를
    판단하며, 가장 최근인 클리어 후보 최대 3개에서 무작위로 고른다.
    전체 기클리어 목록을 사용하는 일반 반복과 달리 패배 후 행동 전용이다.

    Args:
        failed_stage_id: 직전에 패배한 스테이지 ID.
        cleared_stage_ids: 사용자가 이미 클리어한 스테이지 ID 목록.
        stage_configs_by_id: 스테이지 ID별 ``StageConfig`` mapping.
            각 설정의 ``stage_order``로 진행 순서를 비교한다.
        rng: 재현 가능한 합성 데이터 생성을 위해 주입한 난수 생성기.

    Returns:
        선택된 반복 대상 스테이지 ID. 유효한 이전 클리어 후보가 없으면
        ``None``.

    Raises:
        ValueError: 패배 스테이지나 클리어 목록의 ID가 스테이지 설정에 없는
            경우.
    """
    if failed_stage_id not in stage_configs_by_id:
        raise ValueError("failed_stage_id not found in stage configs")

    if any(stage_id not in stage_configs_by_id for stage_id in cleared_stage_ids):
        raise ValueError("cleared_stage_id not found in stage configs")

    failed_stage_order = stage_configs_by_id[failed_stage_id].stage_order

    candidate_stage_ids = [
        stage_id
        for stage_id in cleared_stage_ids
        if (
            stage_id != failed_stage_id
            and stage_configs_by_id[stage_id].stage_order < failed_stage_order
        )
    ]

    # ID가 진행 순서를 보장하지 않으므로 이전 여부와 최근 후보를
    # stage_order로 판단한다.
    candidate_stage_ids.sort(
        key=lambda stage_id: (stage_configs_by_id[stage_id].stage_order),
        reverse=True,
    )

    candidate_stage_ids = candidate_stage_ids[:3]

    if not candidate_stage_ids:
        return None

    return rng.choice(candidate_stage_ids)


def determine_unavailable_post_loss_actions(
    previous_stage_for_repeat: Optional[int],
    growth_retry_available: bool,
) -> set[str]:
    """이전 스테이지·성장 재도전 가용성으로 실행 불가능 행동을 결정한다.

    Args:
        previous_stage_for_repeat: 선택된 이전 스테이지 반복 대상 ID. 후보가
            없으면 ``None``이며 ``previous_stage_repeat``를 비활성화한다.
        growth_retry_available: 성장 후 재도전을 실행할 수 있는지 여부.

    Returns:
        ``previous_stage_repeat``와 ``growth_retry`` 중 현재 실행할 수 없는
        행동의 집합.
    """
    unavailable_actions: set[str] = set()

    if previous_stage_for_repeat is None:
        unavailable_actions.add("previous_stage_repeat")

    if not growth_retry_available:
        unavailable_actions.add("growth_retry")

    return unavailable_actions


def select_growth_type(
    rng: random.Random,
    available_growth_types: Optional[set[str]] = None,
) -> str:
    """실행 가능한 성장 종류 사이의 상대 확률을 유지해 선택한다.

    후보는 ``GROWTH_ACTION_TYPE_PROBABILITIES``의 정규 성장 네 종류이며
    breakthrough는 항상 제외한다. ``available_growth_types``가 있으면
    그 집합과 정규 후보의 교집합만 사용한다.
    남은 종류를 설정 순서대로 재정규화해 전달받은 RNG의 난수 하나로 선택한다.
    후보가 없으면 RNG를 소비하기 전에 ``ValueError``를 발생시킨다.

    Args:
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.
        available_growth_types: 허용할 정규 성장 종류 집합. None이면 정규 종류 전체.

    Returns:
        실행 가능한 정규 성장 종류 중 선택된 코드.

    Raises:
        ValueError: 선택할 수 있는 정규 성장 종류가 없는 경우.
    """
    available_growth_type_probabilities = [
        (growth_type, probability)
        for growth_type, probability in GROWTH_ACTION_TYPE_PROBABILITIES.items()
        if (available_growth_types is None or growth_type in available_growth_types)
    ]

    if not available_growth_type_probabilities:
        raise ValueError("at least one growth type must be available")

    random_probability = rng.random()
    cumulative_probability = 0.0
    total_probability = sum(
        probability for _, probability in available_growth_type_probabilities
    )

    for growth_type, probability in available_growth_type_probabilities:
        cumulative_probability += probability / total_probability

        if random_probability < cumulative_probability:
            return growth_type

    # 부동소수점 연산 오차로 마지막 경계를 넘긴 경우를 보정한다.
    return available_growth_type_probabilities[-1][0]


def determine_growth_power_gain(
    growth_type: str,
    rng: random.Random,
) -> int:
    """성장 종류별 범위에서 한 번의 성장 재도전 전투력 증가량을 정한다.

    ``GROWTH_ACTION_POWER_INCREASE_RANGES``의 정규 성장 범위를 사용한다.
    이 함수는 증가량만 선택하며 현재 사용자 전투력을 변경하거나 합산하지
    않는다. 선택된 값은 ``apply_growth_retry``가 세션 내부 전투력에
    반영한다.

    Args:
        growth_type: 전투력 성장 범위를 조회할 구체적인 성장 종류.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        성장 종류별 최소·최대값을 모두 포함한 범위에서 선택한 전투력
        증가량.

    Raises:
        ValueError: breakthrough 등 성장 종류에 대응하는 정규 성장 범위가
            없는 경우. RNG 소비 전에 거부한다.
    """

    if growth_type not in GROWTH_ACTION_POWER_INCREASE_RANGES:
        raise ValueError(f"unsupported growth_type: {growth_type}")

    min_growth, max_growth = GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type]

    growth_power_gain = rng.randint(min_growth, max_growth)

    return growth_power_gain


def apply_growth_retry(
    current_user_power: int,
    growth_power_gain: int,
) -> int:
    """성장량을 현재 사용자 전투력에 더해 갱신된 전투력을 반환한다.

    입력값 자체를 변경하지 않는 계산 함수다. 세션 생성자는 반환값을
    ``updated_player_state.user_power``에 저장하고 같은 스테이지의 다음
    도전에 사용한다.

    Args:
        current_user_power: 성장 적용 전의 0 이상인 사용자 전투력.
        growth_power_gain: 이번 ``growth_retry``로 얻은 0 이상의 전투력
            증가량.

    Returns:
        현재 사용자 전투력과 성장량을 합산한 갱신 전투력.

    Raises:
        ValueError: 현재 사용자 전투력 또는 성장량이 음수인 경우.
    """

    if current_user_power < 0:
        raise ValueError("current_user_power cannot be negative")

    if growth_power_gain < 0:
        raise ValueError("growth_power_gain cannot be negative")

    return current_user_power + growth_power_gain


def determine_stage_clear_rewards(
    has_cleared_stage: bool,
    first_clear_gold: int,
    repeat_clear_gold: int,
    first_clear_material: int,
    repeat_clear_material: int,
    account_exp: int,
) -> tuple[int, int, int]:
    """전투 시작 전 클리어 이력에 따라 스테이지 클리어 보상을 결정한다.

    이력이 없으면 최초 클리어 골드·성장 재료를, 이력이 있으면 반복
    클리어 골드·성장 재료를 선택한다. 계정 경험치는 두 경우 모두 반환한다.

    Args:
        has_cleared_stage: 전투 시작 전에 해당 스테이지를 클리어한 이력이
            있으면 ``True``.
        first_clear_gold: 최초 클리어 골드 보상.
        repeat_clear_gold: 반복 클리어 골드 보상.
        first_clear_material: 최초 클리어 성장 재료 보상.
        repeat_clear_material: 반복 클리어 성장 재료 보상.
        account_exp: 클리어 시 지급 대상으로 결정할 계정 경험치.

    Returns:
        클리어 이력에 맞는 ``(gold, growth_material, account_exp)`` 보상.

    Raises:
        ValueError: 보상 값 중 하나라도 음수인 경우.
    """

    if any(
        value < 0
        for value in (
            first_clear_gold,
            repeat_clear_gold,
            first_clear_material,
            repeat_clear_material,
            account_exp,
        )
    ):
        raise ValueError("stage clear reward values cannot be negative")

    if has_cleared_stage is False:
        return first_clear_gold, first_clear_material, account_exp

    return repeat_clear_gold, repeat_clear_material, account_exp


def apply_stage_clear_resource_rewards(
    current_gold: int,
    current_growth_material: int,
    reward_gold: int,
    reward_growth_material: int,
) -> tuple[int, int]:
    """골드와 성장 재료 보상을 현재 자원에 더한 새 상태를 반환한다.

    입력 자원 값은 변경하지 않는다.

    Args:
        current_gold: 보상 적용 전 현재 골드.
        current_growth_material: 보상 적용 전 현재 성장 재료.
        reward_gold: 이번 클리어의 골드 보상.
        reward_growth_material: 이번 클리어의 성장 재료 보상.

    Returns:
        보상을 누적한 ``(updated_gold, updated_growth_material)``.

    Raises:
        ValueError: 현재 자원 또는 보상 값 중 하나라도 음수인 경우.
    """

    if any(
        value < 0
        for value in (
            current_gold,
            current_growth_material,
            reward_gold,
            reward_growth_material,
        )
    ):
        raise ValueError("stage clear resource values cannot be negative")

    updated_gold = current_gold + reward_gold
    updated_growth_material = current_growth_material + reward_growth_material

    return updated_gold, updated_growth_material


def determine_account_level(
    account_exp_total: int,
    required_exp_by_level: dict[int, int],
) -> int:
    """누적 계정 경험치로 도달 가능한 가장 높은 계정 레벨을 반환한다.

    ``required_exp_by_level``은 계정 레벨을 키로, 해당 레벨의 필요 누적
    경험치를 값으로 갖는 마스터 데이터이며 딕셔너리 순서에 의존하지 않는다.

    Args:
        account_exp_total: 현재 누적 계정 경험치.
        required_exp_by_level: 레벨별 필요 누적 경험치 마스터 데이터.

    Returns:
        현재 누적 경험치로 도달 가능한 가장 높은 계정 레벨.

    Raises:
        ValueError: 누적 경험치가 음수이거나 마스터 데이터가 비어 있거나,
            현재 경험치로 만족하는 레벨이 없는 경우.
    """

    if account_exp_total < 0:
        raise ValueError("account_exp_total cannot be negative")

    if not required_exp_by_level:
        raise ValueError("required_exp_by_level cannot be empty")

    matching_levels = []

    for level, exp in required_exp_by_level.items():
        if exp <= account_exp_total:
            matching_levels.append(level)

    if not matching_levels:
        raise ValueError("no account level matches account_exp_total")

    return max(matching_levels)


def apply_account_exp_reward(
    current_account_exp_total: int,
    reward_account_exp: int,
    required_exp_by_level: dict[int, int],
) -> tuple[int, int]:
    """계정 경험치 보상을 누적하고 갱신된 경험치와 레벨을 반환한다.

    Args:
        current_account_exp_total: 보상 적용 전 누적 계정 경험치.
        reward_account_exp: 이번에 적용할 계정 경험치 보상.
        required_exp_by_level: 레벨별 필요 누적 경험치 마스터 데이터.

    Returns:
        ``(updated_account_exp_total, updated_account_level)`` 순서의 tuple.

    Raises:
        ValueError: 현재 경험치나 보상이 음수이거나, 갱신된 경험치에 대응하는
            계정 레벨을 결정할 수 없는 경우.
    """

    if current_account_exp_total < 0:
        raise ValueError("current_account_exp_total cannot be negative")

    if reward_account_exp < 0:
        raise ValueError("reward_account_exp cannot be negative")

    updated_account_exp_total = current_account_exp_total + reward_account_exp

    updated_account_level = determine_account_level(
        account_exp_total=updated_account_exp_total,
        required_exp_by_level=required_exp_by_level,
    )

    return (updated_account_exp_total, updated_account_level)


def determine_initial_cleared_stage_ids(
    current_stage_id: int,
    is_current_stage_cleared: bool,
    stage_configs_by_id: dict[int, StageConfig],
) -> list[int]:
    """분석 시작 전에 클리어한 스테이지 ID를 진행 순서대로 반환한다.

    Args:
        current_stage_id: 분석 시작 시점의 현재 스테이지 ID.
        is_current_stage_cleared: 현재 스테이지까지 클리어했으면 ``True``.
        stage_configs_by_id: 스테이지 ID별 설정.

    Returns:
        ``stage_order``가 현재보다 낮은 스테이지 ID 목록. 현재 스테이지를
        클리어했다면 현재 스테이지도 포함한다.

    Raises:
        ValueError: 현재 스테이지 ID가 설정에 없는 경우.
    """

    if current_stage_id not in stage_configs_by_id:
        raise ValueError("current_stage_id must exist in stage_configs_by_id")

    current_stage_order = stage_configs_by_id[current_stage_id].stage_order

    if is_current_stage_cleared:
        cleared_stage_ids = [
            stage_id
            for stage_id, stage_config in stage_configs_by_id.items()
            if stage_config.stage_order <= current_stage_order
        ]
    else:
        cleared_stage_ids = [
            stage_id
            for stage_id, stage_config in stage_configs_by_id.items()
            if stage_config.stage_order < current_stage_order
        ]

    cleared_stage_ids.sort(
        key=lambda stage_id: stage_configs_by_id[stage_id].stage_order
    )

    return cleared_stage_ids


def determine_initial_stage_attempt_count(
    player_type: str,
    rng: random.Random,
) -> int:
    """플레이 성향별 범위에서 과거 스테이지 도전 횟수를 선택한다.

    Args:
        player_type: 도전 횟수 범위를 조회할 플레이 성향.
        rng: 재현 가능한 초기 이력 생성을 위해 주입한 난수 생성기.

    Returns:
        설정된 최소·최대값을 포함한 범위의 도전 횟수.

    Raises:
        ValueError: 지원하지 않는 플레이 성향인 경우.
    """

    if player_type not in INITIAL_STAGE_ATTEMPT_COUNT_RANGES:
        raise ValueError("unsupported player_type")

    min_attempts, max_attempts = INITIAL_STAGE_ATTEMPT_COUNT_RANGES[player_type]

    return rng.randint(min_attempts, max_attempts)


def determine_initial_stage_attempt_results(
    attempt_count: int,
    rng: random.Random,
) -> list[str]:
    """클리어로 끝나는 과거 스테이지 도전 결과를 생성한다.

    Args:
        attempt_count: 생성할 도전 결과 수.
        rng: 재현 가능한 초기 이력 생성을 위해 주입한 난수 생성기.

    Returns:
        마지막 값이 ``"win"``이고 그 이전 값은 ``"loss"`` 또는
        ``"interrupted"``인 결과 목록.

    Raises:
        ValueError: 도전 횟수가 0 이하인 경우.
    """

    if attempt_count <= 0:
        raise ValueError("attempt_count must be positive")

    attempt_results = []

    for _ in range(attempt_count - 1):
        attempt_results.append(
            rng.choices(
                population=["loss", "interrupted"],
                weights=[0.9, 0.1],
                k=1,
            )[0]
        )

    attempt_results.append("win")

    return attempt_results


def generate_initial_stage_clear_times(
    signup_at: datetime,
    analysis_start: datetime,
    cleared_stage_count: int,
    rng: random.Random,
) -> list[datetime]:
    """가입 후 분석 시작 전 구간에 과거 스테이지 클리어 시각을 배치한다.

    각 스테이지가 최대 도전 횟수를 수용할 수 있도록 클리어 시각 사이에
    필요한 구간을 확보한다.

    Args:
        signup_at: 과거 이력을 생성할 수 있는 최초 시각.
        analysis_start: 초기 상태 분석이 시작되는 시각.
        cleared_stage_count: 생성할 클리어 시각 수.
        rng: 재현 가능한 초기 이력 생성을 위해 주입한 난수 생성기.

    Returns:
        중복 없이 오름차순으로 정렬된 클리어 시각 목록.

    Raises:
        ValueError: 분석 시작 시각이 가입 시각보다 늦지 않거나, 클리어 수가
            음수이거나, 요청한 이력을 배치할 시간 구간이 부족한 경우.
    """

    if analysis_start <= signup_at:
        raise ValueError("analysis_start must be later than signup_at")

    if cleared_stage_count < 0:
        raise ValueError("cleared_stage_count cannot be negative")

    if cleared_stage_count == 0:
        return []

    total_seconds = int((analysis_start - signup_at).total_seconds())

    max_attempt_count = max(
        max_attempts for _, max_attempts in INITIAL_STAGE_ATTEMPT_COUNT_RANGES.values()
    )

    minimum_stage_window_seconds = (
        INITIAL_STAGE_ATTEMPT_MINIMUM_GAP_SECONDS * max_attempt_count
    )

    candidate_offsets = list(
        range(
            minimum_stage_window_seconds,
            total_seconds,
            minimum_stage_window_seconds,
        )
    )

    if len(candidate_offsets) < cleared_stage_count:
        raise ValueError("not enough time range for cleared stages")

    offsets = rng.sample(
        candidate_offsets,
        k=cleared_stage_count,
    )

    cleared_times = [signup_at + timedelta(seconds=offset) for offset in offsets]

    cleared_times.sort()

    return cleared_times


def generate_initial_stage_attempt_end_times(
    period_start: datetime,
    clear_time: datetime,
    attempt_count: int,
    rng: random.Random,
) -> list[datetime]:
    """한 스테이지의 과거 도전 종료 시각을 클리어 시각까지 배치한다.

    Args:
        period_start: 해당 스테이지 이력이 시작될 수 있는 최초 시각.
        clear_time: 마지막 승리 도전이 끝나는 클리어 시각.
        attempt_count: 생성할 도전 종료 시각 수.
        rng: 재현 가능한 초기 이력 생성을 위해 주입한 난수 생성기.

    Returns:
        중복 없이 오름차순으로 정렬되고 마지막 값이 ``clear_time``인 종료
        시각 목록.

    Raises:
        ValueError: 클리어 시각이 구간 시작보다 늦지 않거나, 도전 횟수가
            0 이하이거나, 요청한 도전을 배치할 시간 구간이 부족한 경우.
    """

    if clear_time <= period_start:
        raise ValueError("clear_time must be later than period_start")

    if attempt_count <= 0:
        raise ValueError("attempt_count must be positive")

    total_seconds = int((clear_time - period_start).total_seconds())

    if total_seconds < INITIAL_STAGE_ATTEMPT_MINIMUM_GAP_SECONDS:
        raise ValueError("not enough time range for stage attempts")

    if attempt_count == 1:
        return [clear_time]

    required_attempt_count = attempt_count - 1

    candidate_offsets = list(
        range(
            INITIAL_STAGE_ATTEMPT_MINIMUM_GAP_SECONDS,
            total_seconds - INITIAL_STAGE_ATTEMPT_MINIMUM_GAP_SECONDS + 1,
            INITIAL_STAGE_ATTEMPT_MINIMUM_GAP_SECONDS,
        )
    )

    if len(candidate_offsets) < required_attempt_count:
        raise ValueError("not enough time range for stage attempts")

    offsets = rng.sample(
        candidate_offsets,
        k=required_attempt_count,
    )

    attempt_end_times = [period_start + timedelta(seconds=offset) for offset in offsets]

    attempt_end_times.sort()
    attempt_end_times.append(clear_time)

    return attempt_end_times


def generate_initial_stage_attempt_start_times(
    period_start: datetime,
    attempt_end_times: list[datetime],
    user_power: int,
    recommended_power: int,
    rng: random.Random,
) -> list[datetime]:
    """과거 도전 종료 시각과 전투 지속시간으로 시작 시각을 계산한다.

    Args:
        period_start: 첫 도전이 시작될 수 있는 최초 시각.
        attempt_end_times: 시간순으로 배치된 각 도전 종료 시각.
        user_power: 과거 도전에 기록할 사용자 전투력.
        recommended_power: 해당 스테이지의 권장 전투력.
        rng: 재현 가능한 전투 지속시간 생성을 위해 주입한 난수 생성기.

    Returns:
        각 종료 시각에 대응하는 도전 시작 시각 목록.

    Raises:
        ValueError: 종료 시각 목록이 비었거나, 생성된 첫 도전이 구간 시작보다
            이르거나, 도전끼리 겹치거나, 전투력 입력이 유효하지 않은 경우.
    """

    if not attempt_end_times:
        raise ValueError("attempt_end_times cannot be empty")

    attempt_start_times = []

    for index, end_time in enumerate(attempt_end_times):
        duration = determine_stage_attempt_duration(
            user_power=user_power,
            recommended_power=recommended_power,
            is_first_attempt=(index == 0),
            rng=rng,
        )

        attempt_start_times.append(end_time - timedelta(seconds=duration))

    if attempt_start_times[0] < period_start:
        raise ValueError("stage attempt starts before period_start")

    for index in range(1, len(attempt_end_times)):
        if attempt_start_times[index] < attempt_end_times[index - 1]:
            raise ValueError("stage attempts cannot overlap")

    return attempt_start_times


def generate_initial_stage_attempt_history(
    stage_id: int,
    period_start: datetime,
    clear_time: datetime,
    player_type: str,
    user_power: int,
    stage_config: StageConfig,
    rng: random.Random,
) -> list[dict[str, object]]:
    """분석 시작 전 한 스테이지의 최초 클리어 도전 이력을 생성한다.

    Args:
        stage_id: 이력을 생성할 스테이지 ID.
        period_start: 해당 스테이지 이력이 시작될 수 있는 최초 시각.
        clear_time: 마지막 승리 도전이 끝나는 클리어 시각.
        player_type: 과거 도전 횟수 범위를 결정할 플레이 성향.
        user_power: 과거 도전에 기록할 사용자 전투력.
        stage_config: 해당 스테이지 설정.
        rng: 재현 가능한 초기 이력 생성을 위해 주입한 난수 생성기.

    Returns:
        도전 번호가 1부터 증가하고 마지막 결과가 클리어 승리인 레코드 목록.
        각 레코드는 도전 시점의 ``user_power_snapshot``,
        ``recommended_power_snapshot``과 historical bootstrap에서 소비하지
        않은 ``stamina_spent=0``을 포함한다.

    Raises:
        ValueError: 하위 생성 입력이 유효하지 않거나 생성 결과의 길이, 마지막
            결과 또는 마지막 종료 시각이 초기 클리어 규칙과 맞지 않는 경우.
    """

    attempt_count = determine_initial_stage_attempt_count(
        player_type=player_type,
        rng=rng,
    )

    attempt_results = determine_initial_stage_attempt_results(
        attempt_count=attempt_count,
        rng=rng,
    )

    attempt_end_times = generate_initial_stage_attempt_end_times(
        period_start=period_start,
        clear_time=clear_time,
        attempt_count=attempt_count,
        rng=rng,
    )

    attempt_start_times = generate_initial_stage_attempt_start_times(
        period_start=period_start,
        attempt_end_times=attempt_end_times,
        user_power=user_power,
        recommended_power=stage_config.base_recommended_power,
        rng=rng,
    )

    if (
        len(attempt_results) != attempt_count
        or len(attempt_end_times) != attempt_count
        or len(attempt_start_times) != attempt_count
    ):
        raise ValueError("stage attempt history length mismatch")

    if attempt_results[-1] != "win":
        raise ValueError("last stage attempt result must be win")

    if attempt_end_times[-1] != clear_time:
        raise ValueError("last stage attempt end time must match clear_time")

    history = []

    for index in range(attempt_count):
        history.append(
            {
                "stage_id": stage_id,
                "attempt_number": index + 1,
                "is_first_attempt": index == 0,
                "result": attempt_results[index],
                "attempted_at": attempt_start_times[index],
                "ended_at": attempt_end_times[index],
                "user_power_snapshot": user_power,
                "recommended_power_snapshot": stage_config.base_recommended_power,
                "stamina_spent": 0,
            }
        )

    return history


def generate_initial_stage_attempt_histories(
    current_stage_id: int,
    signup_at: datetime,
    analysis_start: datetime,
    player_type: str,
    user_power: int,
    stage_configs_by_id: dict[int, StageConfig],
    is_current_stage_cleared: bool,
    rng: random.Random,
) -> list[dict[str, object]]:
    """분석 시작 시점의 진행 상태를 뒷받침하는 전체 과거 이력을 생성한다.

    클리어한 스테이지를 ``stage_order`` 순서로 처리하며, 각 스테이지
    이력은 이전 스테이지 클리어 이후 구간에 배치한다.

    Args:
        current_stage_id: 분석 시작 시점의 현재 스테이지 ID.
        signup_at: 과거 이력을 생성할 수 있는 최초 시각.
        analysis_start: 초기 상태 분석이 시작되는 시각.
        player_type: 과거 도전 횟수 범위를 결정할 플레이 성향.
        user_power: 분석 시작 시점의 현재 사용자 전투력.
        stage_configs_by_id: 스테이지 ID별 설정.
        is_current_stage_cleared: ``True``이면 현재 스테이지의 클리어
            이력까지 생성한다.
        rng: 재현 가능한 초기 이력 생성을 위해 주입한 난수 생성기.

    Returns:
        클리어한 스테이지의 ``stage_order`` 순서로 이어진 과거 도전 레코드
        목록. 클리어한 스테이지가 없으면 빈 목록.

    Raises:
        ValueError: 현재 스테이지나 시각·플레이 성향·전투력 입력이 유효하지
            않거나 요청한 이력을 가입 후 분석 시작 전 구간에 배치할 수 없는
            경우.
    """

    cleared_stage_ids = determine_initial_cleared_stage_ids(
        current_stage_id=current_stage_id,
        stage_configs_by_id=stage_configs_by_id,
        is_current_stage_cleared=is_current_stage_cleared,
    )

    if not cleared_stage_ids:
        return []

    histories: list[dict[str, object]] = []

    clear_times = generate_initial_stage_clear_times(
        signup_at=signup_at,
        analysis_start=analysis_start,
        cleared_stage_count=len(cleared_stage_ids),
        rng=rng,
    )

    for index, stage_id in enumerate(cleared_stage_ids):
        stage_config = stage_configs_by_id[stage_id]

        if index == 0:
            period_start = signup_at
        else:
            period_start = clear_times[index - 1]

        clear_time = clear_times[index]

        historical_user_power = determine_initial_stage_user_power(
            current_user_power=user_power,
            stage_config=stage_config,
            rng=rng,
        )

        stage_history = generate_initial_stage_attempt_history(
            stage_id=stage_id,
            period_start=period_start,
            clear_time=clear_time,
            player_type=player_type,
            user_power=historical_user_power,
            stage_config=stage_config,
            rng=rng,
        )

        histories.extend(stage_history)

    return histories


def determine_initial_stage_user_power(
    current_user_power: int,
    stage_config: StageConfig,
    rng: random.Random,
) -> int:
    """현재 전투력을 넘지 않는 과거 스테이지 전투력을 생성한다.

    Args:
        current_user_power: 분석 시작 시점의 현재 사용자 전투력.
        stage_config: 과거 전투력을 생성할 스테이지 설정.
        rng: 재현 가능한 초기 이력 생성을 위해 주입한 난수 생성기.

    Returns:
        현재 전투력을 상한으로 하는 권장 전투력의 90~115% 범위 값. 현재
        전투력이 범위 하한보다 낮으면 현재 전투력을 반환한다.

    Raises:
        ValueError: 현재 전투력이나 스테이지 권장 전투력이 0 이하인 경우.
    """

    if current_user_power <= 0:
        raise ValueError("current_user_power must be positive")

    if stage_config.base_recommended_power <= 0:
        raise ValueError("base_recommended_power must be positive")

    min_power = int(stage_config.base_recommended_power * 0.9)
    max_power = int(stage_config.base_recommended_power * 1.15)

    upper_power = min(max_power, current_user_power)
    lower_power = min(min_power, upper_power)

    return rng.randint(lower_power, upper_power)


def select_stage_party_character_ids(
    owned_character_ids: list[int],
    selected_at: datetime,
    acquired_at_by_id: dict[int, datetime],
    rng: random.Random,
) -> list[int]:
    """선택 시점까지 획득한 보유 캐릭터로 3인 파티를 만든다.

    Args:
        owned_character_ids: 사용자가 보유한 캐릭터 ID 목록.
        selected_at: 파티 구성 가능 여부를 판정할 시각.
        acquired_at_by_id: 보유 캐릭터 ID별 획득 시각 lookup.
        rng: 파티 선택에 사용할 난수 생성기.

    Returns:
        ``selected_at`` 이전 또는 같은 시각에 획득한 캐릭터 중
        중복 없이 선택한 ID 3개.

    Raises:
        ValueError: 보유 캐릭터의 획득 시각이 누락되었거나,
            선택 시점에 eligible한 unique 캐릭터가 3명 미만인 경우.
    """
    eligible_character_ids = determine_eligible_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=selected_at,
        acquired_at_by_character_id=acquired_at_by_id,
    )

    return rng.sample(eligible_character_ids, k=3)


def determine_initial_stage_party_power_snapshots(
    party_character_ids: list[int],
    user_power_snapshot: int,
) -> dict[int, int]:
    """과거 스테이지 3인 파티의 캐릭터별 전투력을 결정한다.

    Args:
        party_character_ids: 중복 없는 세 캐릭터 ID. 입력 순서를
            유지하고 변경하지 않는다.
        user_power_snapshot: 세 캐릭터에게 분배할 도전 시점의 사용자
            전투력.

    Returns:
        파티 순서대로 구성된 캐릭터 ID별 전투력 snapshot.
        기본 몫을 균등 배분하고 나머지는 앞 슬롯부터 1씩 더한다.

    Raises:
        ValueError: 파티가 서로 다른 3명으로 구성되지 않았거나,
            사용자 전투력이 0 이하인 경우.
    """
    if len(party_character_ids) != 3 or len(set(party_character_ids)) != 3:
        raise ValueError("party_character_ids must contain exactly 3 unique characters")

    if user_power_snapshot <= 0:
        raise ValueError("user_power_snapshot must be greater than 0")

    power_snapshot_by_id = {}

    for character_id in party_character_ids:
        power_snapshot_by_id[character_id] = user_power_snapshot // 3

    remainder = user_power_snapshot % 3

    if remainder != 0:
        for index in range(remainder):
            power_snapshot_by_id[party_character_ids[index]] += 1

    return power_snapshot_by_id


def build_stage_party_member_records(
    stage_attempt_id: int,
    party_character_ids: list[int],
    user_character_id_by_character_id: dict[int, int],
    power_snapshot_by_character_id: dict[int, int],
) -> list[dict[str, object]]:
    """한 도전의 파티 순서에 맞는 보유 캐릭터 레코드 3개를 만든다.

    Args:
        stage_attempt_id: 세 레코드가 연결될 저장된 도전 ID.
        party_character_ids: 슬롯 순서대로 정렬된 중복 없는 캐릭터 ID 3개.
        user_character_id_by_character_id: 캐릭터 ID별 저장된 보유 캐릭터 ID.
        power_snapshot_by_character_id: 캐릭터 ID별 도전 시점 전투력.

    Returns:
        슬롯 1~3 순서의 ``stage_party_members`` 삽입용 레코드 목록.

    Raises:
        ValueError: 파티 구성이 유효하지 않거나 보유 캐릭터 ID 또는
            전투력 스냅샷이 누락된 경우.
    """

    if (
        len(party_character_ids) != len(set(party_character_ids))
        or len(party_character_ids) != 3
    ):
        raise ValueError("party_character_ids must contain exactly 3 unique characters")

    if not set(party_character_ids).issubset(user_character_id_by_character_id):
        raise ValueError("user_character_id is missing for party characters")

    if not set(party_character_ids).issubset(power_snapshot_by_character_id):
        raise ValueError("power snapshot is missing for party characters")

    party_member_records = []

    for i in range(len(party_character_ids)):
        character_id = party_character_ids[i]
        party_member_records.append(
            {
                "stage_attempt_id": stage_attempt_id,
                "slot_number": i + 1,
                "user_character_id": user_character_id_by_character_id[character_id],
                "character_power_snapshot": power_snapshot_by_character_id[
                    character_id
                ],
            }
        )

    return party_member_records


def select_initial_party_character_ids(
    owned_character_ids: list[int],
    rng: random.Random,
) -> list[int]:
    """초기 보유 캐릭터 중 중복 없는 3명을 선택한다.

    Args:
        owned_character_ids: 후보 캐릭터 ID 목록. 입력은 변경하지 않는다.
        rng: 후보가 3명을 넘을 때 사용할 난수 생성기.

    Returns:
        서로 다른 캐릭터 ID 3개. 고유 후보가 정확히 3명이면 첫 등장
        순서를 유지한다.

    Raises:
        ValueError: 고유 후보가 3명 미만인 경우.
    """

    unique_character_ids = list(dict.fromkeys(owned_character_ids))

    if len(unique_character_ids) < 3:
        raise ValueError(
            "owned_character_ids must contain at least 3 unique characters"
        )

    if len(unique_character_ids) == 3:
        return unique_character_ids

    return rng.sample(unique_character_ids, k=3)


def generate_initial_stage_party_member_records(
    stage_attempt_ids: list[int],
    stage_attempt_histories: list[dict[str, object]],
    owned_character_ids: list[int],
    acquired_at_by_id: dict[int, datetime],
    user_character_id_by_character_id: dict[int, int],
    rng: random.Random,
) -> list[dict[str, object]]:
    """도전별 과거 시점 3인 파티를 하나의 레코드 목록으로 생성한다.

    도전 ID와 이력을 입력 위치로 연결하고, 각 ``attempted_at``까지
    획득한 캐릭터만 후보로 사용한다. 캐릭터별 전투력의 합은 해당 이력의
    ``user_power_snapshot``과 같다.

    Args:
        stage_attempt_ids: 이력과 같은 순서로 저장된 도전 ID 목록.
        stage_attempt_histories: 시작 시각과 전투력 스냅샷을 가진 이력 목록.
        owned_character_ids: 보유 캐릭터 ID 목록.
        acquired_at_by_id: 캐릭터 ID별 획득 시각.
        user_character_id_by_character_id: 캐릭터 ID별 저장된 보유 캐릭터 ID.
        rng: 파티 선택에 사용할 난수 생성기.

    Returns:
        도전 순서와 슬롯 순서대로 펼친 파티 구성원 레코드 목록. 입력
        도전이 없으면 빈 목록.

    Raises:
        ValueError: 도전 ID와 이력의 수가 다르거나 파티 후보·매핑·전투력
            스냅샷이 유효하지 않은 경우.
        KeyError: 이력에 시작 시각이나 사용자 전투력 스냅샷이 없는 경우.
        TypeError: 획득 시각과 도전 시각을 비교할 수 없는 경우.
    """

    if len(stage_attempt_ids) != len(stage_attempt_histories):
        raise ValueError(
            "stage_attempt_ids and stage_attempt_histories must have the same length"
        )

    all_party_member_records = []

    for stage_attempt_id, history in zip(stage_attempt_ids, stage_attempt_histories):
        party_character_ids = select_stage_party_character_ids(
            owned_character_ids=owned_character_ids,
            selected_at=history["attempted_at"],
            acquired_at_by_id=acquired_at_by_id,
            rng=rng,
        )

        power_snapshot_by_character_id = determine_initial_stage_party_power_snapshots(
            party_character_ids=party_character_ids,
            user_power_snapshot=history["user_power_snapshot"],
        )

        party_member_records = build_stage_party_member_records(
            stage_attempt_id=stage_attempt_id,
            party_character_ids=party_character_ids,
            user_character_id_by_character_id=user_character_id_by_character_id,
            power_snapshot_by_character_id=power_snapshot_by_character_id,
        )

        all_party_member_records.extend(party_member_records)

    return all_party_member_records


def generate_stage_session_party(
    player_type: str,
    owned_character_ids: list[int],
    session_started_at: datetime,
    acquired_at_by_character_id: dict[int, datetime],
    power_contribution_by_character_id: dict[int, int],
    adena_character_id: int,
    rng: random.Random,
) -> tuple[
    list[int],
    dict[int, int],
    bool,
]:
    """플레이 성향별 ADENA 편성 확률로 세션의 고정 파티를 생성한다.

    세션 시작 시점까지 획득한 캐릭터만 후보로 사용한다. ADENA가 후보에
    없으면 일반 3인 파티를 선택하고, ADENA 외 후보가 2명뿐이면 ADENA를
    반드시 포함한다. 일반 후보가 3명 이상이면 플레이 성향별 확률로
    ADENA 포함 여부를 결정한다. 선택된 파티의 실제 ``power_contribution``만
    snapshot으로 복사하며 최종 슬롯 순서는 무작위로 섞는다.

    Args:
        player_type: ADENA 편성 확률을 조회할 플레이 성향.
        owned_character_ids: 사용자가 보유한 캐릭터 ID 목록.
        session_started_at: 파티를 고정할 세션 시작 시각.
        acquired_at_by_character_id: 보유 캐릭터 ID별 획득 시각.
        power_contribution_by_character_id: 캐릭터 ID별 현재 전투력 기여도.
        adena_character_id: ADENA 캐릭터 ID.
        rng: 파티 편성과 순서 결정에 사용할 난수 생성기.

    Returns:
        파티 캐릭터 ID, 선택된 캐릭터별 전투력 snapshot,
        ADENA 포함 여부 순서의 tuple.

    Raises:
        ValueError: 지원하지 않는 플레이 성향이거나, eligible한 보유
            캐릭터가 3명 미만이거나, 획득 시각 또는 선택된 캐릭터의
            전투력이 누락된 경우.
    """

    eligible_character_ids = determine_eligible_stage_party_character_ids(
        owned_character_ids=owned_character_ids,
        selected_at=session_started_at,
        acquired_at_by_character_id=acquired_at_by_character_id,
    )

    if player_type not in ADENA_PARTY_SELECTION_PROBABILITIES:
        raise ValueError(f"unsupported player_type: {player_type}")

    is_adena_eligible = adena_character_id in eligible_character_ids

    if not is_adena_eligible:
        party_character_ids = rng.sample(eligible_character_ids, k=3)
    else:
        eligible_character_ids_without_adena = [
            character_id
            for character_id in eligible_character_ids
            if character_id != adena_character_id
        ]

        if len(eligible_character_ids_without_adena) == 2:
            party_character_ids = [
                adena_character_id,
                *eligible_character_ids_without_adena,
            ]
        else:
            is_adena_in_party = (
                rng.random() < ADENA_PARTY_SELECTION_PROBABILITIES[player_type]
            )

            if is_adena_in_party:
                party_character_ids = [
                    adena_character_id,
                    *rng.sample(eligible_character_ids_without_adena, k=2),
                ]
            else:
                party_character_ids = rng.sample(
                    eligible_character_ids_without_adena,
                    k=3,
                )

    if not set(party_character_ids).issubset(power_contribution_by_character_id):
        raise ValueError("power contribution is missing for party characters")

    power_snapshot_by_character_id = {
        party_character_id: power_contribution_by_character_id[party_character_id]
        for party_character_id in party_character_ids
    }

    has_adena_bonus = adena_character_id in party_character_ids

    rng.shuffle(party_character_ids)

    return party_character_ids, power_snapshot_by_character_id, has_adena_bonus


def select_growth_retry_character_id(
    party_character_ids: list[int],
    rng: random.Random,
    eligible_character_ids: Optional[list[int]] = None,
) -> int:
    """중복 없는 3인 파티에서 growth retry 대상을 선택한다.

    ``eligible_character_ids``가 있으면 해당 파티 내 후보로 선택을 제한한다.
    현재 Stage 정규 성장 경로는 전체 파티를 전달하며 돌파 단계로 대상을
    제한하지 않는다. 입력 목록을 변경하지 않고 외부 RNG의 ``choice()``를
    한 번 소비한다. 잘못된 파티·후보 목록은 RNG 소비 전에 ``ValueError``로 거부한다.

    Args:
        party_character_ids: 슬롯 순서에 대응하는 파티 캐릭터 마스터 ID 목록.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.
        eligible_character_ids: 파티 내 선택 후보. None이면 전체 파티를 사용한다.

    Returns:
        선택된 파티 캐릭터 마스터 ID.

    Raises:
        ValueError: 3인 unique 파티가 아니거나 후보가 비었거나 파티와 불일치하는 경우.
    """
    if len(party_character_ids) != 3 or len(set(party_character_ids)) != 3:
        raise ValueError("party_character_ids must contain exactly 3 unique characters")

    if eligible_character_ids is None:
        candidate_character_ids = party_character_ids
    else:
        if not eligible_character_ids:
            raise ValueError("eligible_character_ids must not be empty")

        if len(set(eligible_character_ids)) != len(eligible_character_ids) or not set(
            eligible_character_ids
        ).issubset(party_character_ids):
            raise ValueError(
                "eligible_character_ids must contain unique party characters"
            )

        candidate_character_ids = eligible_character_ids

    return rng.choice(candidate_character_ids)


def apply_growth_retry_to_character_power(
    power_contribution_by_character_id: dict[int, int],
    character_id: int,
    growth_power_gain: int,
) -> dict[int, int]:
    """입력을 변경하지 않고 대상 캐릭터의 전투력을 증가시킨다.

    Args:
        power_contribution_by_character_id: 캐릭터 ID별 현재 전투력 기여도.
        character_id: 대상 캐릭터의 마스터 ID.
        growth_power_gain: 대상 캐릭터에 더할 양의 전투력 증가량.

    Returns:
        대상 기여도를 증가시킨 새 dict. 입력 mapping은 보존한다.

    Raises:
        ValueError: 대상 ID가 mapping에 없거나 증가량이 양수가 아닌 경우.
    """
    if character_id not in power_contribution_by_character_id:
        raise ValueError("character_id is missing from power contribution mapping")

    if growth_power_gain <= 0:
        raise ValueError("growth_power_gain must be greater than 0")

    updated_power_contribution_by_character_id = (
        power_contribution_by_character_id.copy()
    )

    updated_power_contribution_by_character_id[character_id] += growth_power_gain

    return updated_power_contribution_by_character_id


def determine_eligible_stage_party_character_ids(
    owned_character_ids: list[int],
    selected_at: datetime,
    acquired_at_by_character_id: dict[int, datetime],
) -> list[int]:
    """선택 시점까지 획득한 unique 보유 캐릭터 ID를 반환한다.

    Args:
        owned_character_ids: 사용자가 보유한 캐릭터 ID 목록.
        selected_at: 파티 후보 자격을 판정할 시각.
        acquired_at_by_character_id: 보유 캐릭터 ID별 획득 시각.

    Returns:
        ``selected_at`` 이전 또는 같은 시각에 획득한 캐릭터 ID 목록.
        입력의 첫 등장 순서를 유지하며 중복 ID는 제거한다.

    Raises:
        ValueError: 보유 캐릭터의 획득 시각이 누락되었거나 eligible한
            unique 캐릭터가 3명 미만인 경우.
    """
    if not set(owned_character_ids).issubset(acquired_at_by_character_id):
        raise ValueError("acquired_at is missing for owned characters")

    unique_owned_character_ids = list(dict.fromkeys(owned_character_ids))
    eligible_character_ids = [
        character_id
        for character_id in unique_owned_character_ids
        if acquired_at_by_character_id[character_id] <= selected_at
    ]

    if len(eligible_character_ids) < 3:
        raise ValueError(
            "at least 3 eligible characters are required for a stage party"
        )

    return eligible_character_ids


def apply_enemy_attack_win_probability_modifier(
    base_win_probability: float,
    enemy_attack_multiplier: float,
) -> float:
    if not 0 <= base_win_probability <= 1:
        raise ValueError("base_win_probability must be between 0 and 1")

    if enemy_attack_multiplier <= 0:
        raise ValueError("enemy_attack_multiplier must be greater than 0")

    modified_win_probability = base_win_probability / (
        base_win_probability + enemy_attack_multiplier * (1 - base_win_probability)
    )

    return modified_win_probability
