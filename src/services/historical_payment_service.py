"""Bootstrap의 외부 사용자 transaction에 최소 과거 결제만 추가한다."""
from datetime import datetime

from sqlalchemy.engine import Connection

from src.generators.historical_payment_generator import (
    determine_historical_payment_count,
    plan_historical_payments,
)
from src.generators.payment_generator import generate_payment_record
from src.models.user_models import GeneratedUser
from src.repositories.historical_payment_repository import insert_historical_payment_with_snapshot
from src.repositories.payment_repository import PAYMENT_GRANT_RESOURCE_TYPES, fetch_active_payment_products


def generate_and_save_historical_payments_with_connection(
    connection: Connection, user: GeneratedUser, analysis_start: datetime,
) -> list[int]:
    """seed 상품을 조회하고 15A 저장 경로로 과거 성공 결제 0~3건을 저장한다.

    SELECT ops.products; INSERT ops.payments/historical_payment_grant_snapshots만
    수행한다. 현재 지갑/원장/Session/Refund/payer_profile을 변경하지 않는다.
    기존 행동 RNG를 받거나 소비하지 않는다. 비대상은 상품 조회도 하지 않는다.

    같은 입력의 새 Bootstrap에서 날짜·상품·지급량·참조값이 재현된다. 재실행을
    자동 skip/upsert하지 않으며 중복 provider_reference는 기존 UNIQUE로 거부한다.
    15A의 개별 SAVEPOINT는 유지하고, 중간 실패는 그대로 전파해 Bootstrap의
    외부 transaction이 앞선 결제·Stage·Party·초기 재화까지 모두 rollback한다.
    별도 Connection, 외부 commit/rollback 또는 성공 이력 재구성은 하지 않는다.
    """
    if not determine_historical_payment_count(user.signup_at, analysis_start, user.payer_profile):
        return []
    plans = plan_historical_payments(
        user_id=user.user_id, signup_at=user.signup_at, analysis_start=analysis_start,
        payer_profile=user.payer_profile, random_seed=user.random_seed,
        products=fetch_active_payment_products(connection),
    )
    payment_ids = []
    for plan in plans:
        record = generate_payment_record(
            user_id=user.user_id, product_id=plan.product_id, amount_krw=plan.amount_krw,
            paid_at=plan.paid_at, provider_reference=plan.provider_reference,
        )
        payment_ids.append(insert_historical_payment_with_snapshot(
            connection, record, {key: getattr(plan, key) for key in PAYMENT_GRANT_RESOURCE_TYPES},
            analysis_start_at=analysis_start,
        ))
    return payment_ids
