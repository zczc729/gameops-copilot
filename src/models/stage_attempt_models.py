from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from src.models.user_models import PlayerSimulationState


@dataclass(frozen=True)
class StagePaymentGrant:
    """Stage 계산에 필요한 미저장 Payment 지급 정보만 전달하는 불변 값.

    gold와 growth_material은 음수가 아닌 정수다. Generator가 Session 범위와
    aware 시각을 검증하고 실제 Crash 경계에 맞춰 반영한다. 상품 추첨/저장이나
    결제 성공을 뜻하지 않으며 diamond와 gacha_ticket은 Stage에서 사용하지 않는다.
    """

    paid_at: datetime
    gold: int
    growth_material: int


@dataclass
class StageSessionGenerationResult:
    """세션의 Stage 결과와 최종 in-memory 상태, 실제 Crash index를 담는다.

    crash_attempt_index의 기본값은 None이며 수동 interrupted에도 None이다.
    실제 Crash면 stage_attempt_records의 마지막 record를 가리키는 0-based
    index다. party snapshot은 도전 record와 같은 index를 사용한다.
    """

    stage_attempt_records: list[dict[str, object]]
    updated_player_state: PlayerSimulationState
    party_power_snapshots: list[dict[int, int]]
    growth_retry_records: list[dict[str, object]]
    updated_power_contribution_by_character_id: dict[int, int]
    updated_breakthrough_level_by_character_id: dict[int, int]
    stage_reward_records: list[dict[str, object]] = field(default_factory=list)
    crash_attempt_index: Optional[int] = None


@dataclass(frozen=True)
class PreparedStageSession:
    """미저장 Stage 결과와 기존 저장 helper에 필요한 파티/보유 ID mapping.

    생성과 저장의 경계를 전달하기 위한 값이다. DB 상태를 갱신하거나 RNG를
    보관하지 않는다. user_id/session_id는 정수 context이며 save가 일치를 검증한다.
    result는 StageSessionGenerationResult, party_character_ids는 정수 ID 목록,
    user_character_id_by_character_id는 캐릭터 ID → 보유 캐릭터 ID mapping이다.
    frozen은 필드 재대입만 막는다. 내부 result와 목록/mapping은 mutable한
    기존 생성 결과 참조이며 생성자에서 별도 검증·복사를 수행하지 않는다.
    """

    user_id: int
    session_id: int
    result: StageSessionGenerationResult
    party_character_ids: list[int]
    user_character_id_by_character_id: dict[int, int]


@dataclass(frozen=True)
class SavedStageSessionRecords:
    """기록 저장 결과와 그 ID에 대응하는 준비 데이터를 함께 전달한다.

    stage_attempt_ids[index]는 prepared.result.stage_attempt_records[index]의
    저장 ID이며 reward의 attempt_index도 같은 목록을 가리킨다. crash_event_id는
    실제 Crash만 가지며 재화/성장/진행 저장이나 commit 완료를 뜻하지 않는다.
    prepared와 ID 목록은 기존 참조를 유지한다. frozen은 필드 재대입만 막으므로
    같은 외부 transaction에서 다음 단계를 마칠 때까지 내부 데이터를 변경하면 안 된다.
    Connection/RNG를 보관하지 않으며 중복 실행 방지 토큰도 아니다.
    """

    prepared: PreparedStageSession
    stage_attempt_ids: list[int]
    crash_event_id: Optional[int]
