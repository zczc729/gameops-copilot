from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class PreparedPaymentRecord:
    """상품과 지급량이 확정된 미저장 결제. 성공 결제나 지급 완료를 뜻하지 않는다.

    모든 필드는 불변 값이며 Connection/RNG나 가변 상품 dict를 보관하지 않는다.
    grant_material은 growth_material, grant_tickets는 gacha_ticket 지급량이다.
    정상 종료 정각까지 저장할 수 있고 Crash 정각·이후 record는 취소한다.
    살아남은 record만 그대로 저장하며 모델 생성 자체는 상품 예약의 DB 저장이 아니다.
    payment_sequence는 성공 횟수와 별개인 예약 순번으로 취소 후에도 재사용하지 않는다.
    """

    user_id: int
    session_id: int
    paid_at: datetime
    payment_sequence: int
    product_id: int
    amount_krw: int
    provider_reference: str
    grant_diamonds: int
    grant_gold: int
    grant_material: int
    grant_tickets: int
