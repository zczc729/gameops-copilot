from dataclasses import dataclass
from enum import Enum
from typing import Optional

from src.models.refund_models import PreparedRefundRequest


class AnalysisRefundCompletionOutcome(Enum):
    """한 완료 후보의 실행 결과. 실제 DB 오류는 결과로 변환하지 않는다."""

    SKIPPED = "skipped"
    COMPLETED = "completed"
    INSUFFICIENT_RESOURCES = "insufficient_resources"


@dataclass
class PlannedAnalysisRefund:
    """사용자 owner가 유지하는 환불 요청 원본과 실행 상태.

    plan_sequence는 caller가 사용자별로 부여하는 1부터 시작하는 고유 순번이다.
    생성 후 유지하며, 요청/완료 시각과 payment_id는 prepared_request에서 읽는다.
    순번은 이벤트 종류 사이의 동시각 우선순위나 재시도 정책을 정하지 않는다.

    refund_id는 실제 요청 저장 성공 후 caller가 연결한다. is_required만으로는
    저장 성공이 아니며, ID와 완료 결과도 외부 transaction의 commit 전 잠정 상태다.
    completion_succeeded는 미시도 시 None, 완료 성공 시 True, 시도했지만 완료하지
    못한 경우 False다. 실패 사유나 재시도 여부는 이 모델이 결정하지 않는다.
    payment_sequence는 실제 지급 원본 순번이고 request_ordinal은 같은 경로의
    원본 요청 순번이다. source와 함께 C1 논리적 원본을 식별하며 DB ID/시간 순위를
    대신하지 않는다. None은 기존 수동 등록 caller와 호환하기 위한 기본값이다.
    DB/RNG를 사용하거나 실행 상태를 자동으로 변경하지 않는 가변 보관 모델이다.
    """

    prepared_request: PreparedRefundRequest
    plan_sequence: int
    refund_id: Optional[int] = None
    is_required: bool = False
    completion_attempted: bool = False
    completion_succeeded: Optional[bool] = None
    payment_sequence: Optional[int] = None
    request_ordinal: int = 1
