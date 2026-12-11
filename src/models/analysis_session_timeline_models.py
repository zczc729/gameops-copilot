from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from src.models.payment_models import PreparedPaymentRecord
from src.models.stage_attempt_models import SavedStageSessionRecords


@dataclass(frozen=True)
class PlannedMissionCompletion:
    """owner가 이미 결정한 완료 미션. 완료 여부/시각을 다시 추첨하지 않는다.

    날짜·보상·실제 Session 시간 범위는 원장에서 검사한다. 모델 생성은 저장이 아니다.
    """

    user_id: int
    mission_date: date
    completed_at: datetime
    reward_ticket: int
    reward_gold: int = 0
    reward_material: int = 0
    account_exp: int = 0
    daily_mission_event_id: Optional[int] = None


@dataclass(frozen=True)
class SavedTimelinePayment:
    """재추첨 없이 저장한 원본 결제와 실제 Payment ID. commit은 caller 책임이다."""

    prepared: PreparedPaymentRecord
    payment_id: int


@dataclass(frozen=True)
class SavedTimelineMission:
    """원본 완료 계획과 실제 Mission/지급 거래 ID. commit 완료를 뜻하지 않는다."""

    planned: PlannedMissionCompletion
    daily_mission_event_id: int
    resource_transaction_id: int


@dataclass(frozen=True)
class AnalysisSessionTimelineResult:
    """같은 외부 transaction의 저장 결과. 반환은 commit 완료를 뜻하지 않는다.

    payments만 owner의 성공 집계 대상이다. 취소분은 원래 모델/순번을 보존한다.
    stage_records 내부의 기존 가변 준비 결과와 ID 목록은 변경하지 않아야 한다.
    """

    stage_records: SavedStageSessionRecords
    payments: tuple[SavedTimelinePayment, ...]
    missions: tuple[SavedTimelineMission, ...]
    cancelled_payments: tuple[PreparedPaymentRecord, ...]
