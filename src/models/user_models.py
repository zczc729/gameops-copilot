import copy
from dataclasses import dataclass
from datetime import datetime


@dataclass
class PlayerSimulationState:
    """세션 간에 이어지는 플레이어 진행·자원 상태를 보관한다.

    현재 진행 스테이지와 클리어·도전 이력, 스태미나, 전투력, 골드, 성장
    재료, 누적 계정 경험치와 계정 레벨을 함께 전달한다. 세션 내부에서만
    사용하는 연속 패배 횟수, 다음 도전 대상, 전투 시작 시각과 같은 임시
    흐름 상태는 포함하지 않는다.
    """

    current_stage_id: int
    cleared_stage_ids: list[int]
    attempt_counts_by_stage_id: dict[int, int]
    current_stamina: int
    user_power: int
    current_gold: int
    current_growth_material: int
    account_exp_total: int
    account_level: int


def copy_player_simulation_state(
    player_state: PlayerSimulationState,
) -> PlayerSimulationState:
    """플레이어 상태와 내부 mutable 필드를 깊은 복사한다.

    Args:
        player_state: 복사할 세션 간 플레이어 지속 상태.

    Returns:
        목록과 딕셔너리를 포함해 원본과 독립적으로 갱신할 수 있는 새로운
        ``PlayerSimulationState``.
    """

    return copy.deepcopy(player_state)


@dataclass(frozen=True)
class GeneratedUser:
    """운영 사용자와 내부 행동 프로필에 저장할 합성 사용자 데이터다."""

    user_id: int
    signup_at: datetime
    platform: str
    account_level: int
    account_exp_total: int
    current_power: int
    current_stage_id: int
    player_type: str
    payer_profile: str
    login_probability: float
    failure_sensitivity: float
    crash_sensitivity: float
    random_seed: int
