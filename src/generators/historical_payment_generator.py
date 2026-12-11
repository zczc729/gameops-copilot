"""신규 합성 정책: 분석 시작 전 최대 90일의 최소 성공 결제 이력.

관측 7일 결제 횟수와 구분한다. Session/경제 원장/DB/RNG 공유 상태가 없다.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from random import Random as _HistoricalRandom

from src.generators.payment_generator import (
    generate_payment_provider_reference,
    select_payment_product_id,
)

HISTORICAL_PAYMENT_COUNTS = {"non_payer": 0, "low": 1, "middle": 2, "high": 3}
HISTORICAL_DIAMOND_PRODUCT_CODES = {"DIAMOND_SMALL", "DIAMOND_MEDIUM"}


@dataclass(frozen=True)
class PlannedHistoricalPayment:
    """Session이 없는 미저장 과거 결제 및 당시 확정 상품 구성."""

    paid_at: datetime
    product_id: int
    amount_krw: int
    provider_reference: str
    grant_diamonds: int
    grant_gold: int
    grant_material: int
    grant_tickets: int


def determine_historical_payment_count(
    signup_at: datetime, analysis_start: datetime, payer_profile: str,
) -> int:
    """정확히 8×24시간 이상 경과한 유료 성향만 1/2/3건. DB/RNG 사용 없음."""
    for name, value in (("signup_at", signup_at), ("analysis_start", analysis_start)):
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise ValueError(f"{name} must be a timezone-aware datetime")
    if payer_profile not in HISTORICAL_PAYMENT_COUNTS:
        raise ValueError(f"Unsupported payer_profile: {payer_profile}")
    age = analysis_start.astimezone(timezone.utc) - signup_at.astimezone(timezone.utc)
    return HISTORICAL_PAYMENT_COUNTS[payer_profile] if age >= timedelta(days=8) else 0


def plan_historical_payments(
    *, user_id: int, signup_at: datetime, analysis_start: datetime,
    payer_profile: str, random_seed: int, products: list[dict[str, object]],
) -> list[PlannedHistoricalPayment]:
    """별도 v1 RNG로 시각과 상품을 확정한다. 입력/기존 행동 RNG를 변경하지 않는다.

    시각은 (signup_at, analysis_start)와 최근 90일의 교집합에서 마이크로초
    단위로 중복 없이 균등 추출하고 오름차순으로 저장한다. seed의 두 반복
    diamond 상품만 허용하며 기존 diamond 선택 가중치를 재사용한다.
    상품 가격/지급량은 전달된 seed catalog에서 복사한다. 상품 순서는 ID로
    정규화한다. RNG namespace는 사용자 ID와 random_seed로 분리한다.
    참조값에도 historical 접두사를 붙여 관측 결제와의 충돌을 피한다.
    """
    if type(user_id) is not int or user_id <= 0 or type(random_seed) is not int:
        raise ValueError("historical payment requires positive user_id and integer random_seed")
    count = determine_historical_payment_count(signup_at, analysis_start, payer_profile)
    if not count:
        return []
    candidates = sorted((p for p in products
                         if p["product_code"] in HISTORICAL_DIAMOND_PRODUCT_CODES
                         and p["product_type"] == "diamond"
                         and p["is_repeatable"] is True and p["is_active"] is True),
                        key=lambda p: p["product_id"])
    if not candidates:
        raise ValueError("No seeded repeatable diamond products for historical payments")
    by_id = {p["product_id"]: p for p in candidates}
    start = analysis_start.astimezone(timezone.utc)
    lower = max(signup_at.astimezone(timezone.utc) + timedelta(microseconds=1),
                start - timedelta(days=90))
    span = (start - lower) // timedelta(microseconds=1)
    rng = _HistoricalRandom(f"historical_payments_v1|{user_id}|{random_seed}")
    times = sorted(lower + timedelta(microseconds=offset)
                   for offset in rng.sample(range(span), count))
    plans = []
    for sequence, paid_at in enumerate(times, 1):
        product_id = select_payment_product_id(payer_profile, "diamond", candidates, rng)
        product = by_id[product_id]
        plans.append(PlannedHistoricalPayment(
            paid_at=paid_at, product_id=product_id, amount_krw=product["price_krw"],
            provider_reference="historical-" + generate_payment_provider_reference(user_id, paid_at, sequence),
            **{key: product[key] for key in
               ("grant_diamonds", "grant_gold", "grant_material", "grant_tickets")},
        ))
    return plans
