from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Optional


@dataclass(frozen=True)
class RefundPaymentContext:
    """환불 계산에 필요한 결제, 지급 및 기존 환불 정보를 보관한다."""

    user_id: int
    payment_id: int
    product_id: int
    amount_krw: int
    paid_at: datetime

    payment_status: str
    product_type: str
    product_code: str
    payer_profile: str

    granted_resources: Mapping[str, int]
    reserved_refund_amount_krw: int
    completed_refund_amount_krw: int
    revoked_resources: Mapping[str, int]

@dataclass(frozen=True)
class PreparedRefundRequest:
    user_id: int
    payment_id: int
    refund_source: str
    reason: str
    amount_krw: int
    requested_at: datetime
    review_status: str
    completion_candidate_at: Optional[datetime]