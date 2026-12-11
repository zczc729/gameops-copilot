"""환불 요청·심사·완료 시각·재화 회수량을 계산하는 순수 함수.

시각은 상위 생성 과정에서 GAME_TIMEZONE(Asia/Seoul)으로 통일해 전달한다.
"""

import random
from datetime import datetime, time, timedelta
from typing import Optional, Dict

from src.generation_config import (
    REFUND_ADDITIONAL_PROBABILITIES,
    REFUND_REASON_MAP,
    REFUND_FULL_REQUEST_PROBABILITIES,
    REFUND_PARTIAL_REQUEST_PERCENTS,
    REFUND_REVIEW_PENDING_PROBABILITY,
    REFUND_APPROVAL_PROBABILITIES,
    REFUND_COMPLETION_PROBABILITY,
    REFUND_COMPLETION_DELAY_HOURS_RANGE,
)


from src.models.refund_models import (
    RefundPaymentContext,
    PreparedRefundRequest,
)


def should_generate_additional_refund(
    payer_profile: str,
    rng: random.Random,
) -> bool:
    """low/middle/high의 추가 환불을 각각 1%/3%/5% 확률로 판정한다.

    유효한 성향은 전달된 rng.random()을 정확히 한 번 호출한다.

    Args:
        payer_profile: 합성 사용자 프로필의 결제 성향.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        추가 환불 요청을 생성할지 여부.

    Raises:
        ValueError: 지원하지 않는 성향(non_payer 포함)인 경우. RNG 소비 없이 거부한다.
    """
    if payer_profile not in REFUND_ADDITIONAL_PROBABILITIES:
        raise ValueError(
            f"Unsupported payer_profile for additional refund: {payer_profile}"
        )

    probability = REFUND_ADDITIONAL_PROBABILITIES[payer_profile]

    return rng.random() < probability


def determine_refund_reason(refund_source: str) -> str:
    """환불 발생 경로를 DB에 저장할 사유로 변환한다.

    REFUND_REASON_MAP을 사용하며 additional은 purchase_regret으로 변환한다.

    Args:
        refund_source: 생성 경로 payment_error, balance_complaint 또는 additional.

    Returns:
        payment_error, balance_complaint 또는 purchase_regret.

    Raises:
        ValueError: 지원하지 않는 발생 경로인 경우.
    """
    if refund_source not in REFUND_REASON_MAP:
        raise ValueError(f"Unsupported refund_source: {refund_source}")

    return REFUND_REASON_MAP[refund_source]


def is_eligible_refund_payment(
    payment_status: str,
    product_type: str,
    product_code: str,
    payer_profile: str,
    refund_source: str,
) -> bool:
    """원 결제가 환불 요청의 대상인지 판정한다.

    성공 결제만 허용하며 non_payer는 제외한다. payment_error는 다이아 상품,
    balance_complaint는 middle/high의 ADENA_GACHA_PACK, additional은
    low/middle/high의 모든 상품을 허용한다. RNG와 DB는 사용하지 않는다.

    Args:
        payment_status: 원 결제의 처리 상태.
        product_type: 원 결제 상품의 유형.
        product_code: 원 결제 상품의 코드.
        payer_profile: 합성 사용자 프로필의 결제 성향.
        refund_source: 생성 경로 payment_error, balance_complaint 또는 additional.

    Returns:
        해당 경로의 환불 대상이면 True, non_payer 또는 부적격 결제이면 False.

    Raises:
        ValueError: 지원하지 않는 발생 경로 또는 결제 성향인 경우.
    """
    if refund_source not in REFUND_REASON_MAP:
        raise ValueError(f"Unsupported refund_source: {refund_source}")

    if payer_profile == "non_payer":
        return False

    if payer_profile not in ["low", "middle", "high"]:
        raise ValueError(f"Unsupported payer_profile: {payer_profile}")

    if payment_status != "succeeded":
        return False

    if refund_source == "payment_error" and product_type == "diamond":
        return True
    elif (
        refund_source == "balance_complaint"
        and product_code == "ADENA_GACHA_PACK"
        and (payer_profile in ("middle", "high"))
    ):
        return True
    elif refund_source == "additional":
        return True

    return False


def generate_refund_requested_at(
    paid_at: datetime,
    latest_requested_at: datetime,
    rng: random.Random,
) -> datetime:
    """결제 시각부터 요청 상한 사이의 환불 요청 시각을 생성한다.

    소수 초를 보존하며 rng.uniform(0, total_seconds)을 한 번 호출한다.
    두 시각이 같아도 RNG를 소비한다. timezone 통일과 분석 종료 상한 전달은 호출자 책임이다.

    Args:
        paid_at: 원 결제 시각.
        latest_requested_at: 환불 요청의 마지막 허용 시각.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        paid_at 이상 latest_requested_at 이하의 요청 시각.

    Raises:
        ValueError: 상한이 결제보다 이른 경우. RNG 소비 없이 거부한다.
    """
    if latest_requested_at < paid_at:
        raise ValueError("latest_requested_at must not be earlier than paid_at")

    time_duration = (latest_requested_at - paid_at).total_seconds()

    return paid_at + timedelta(seconds=(rng.uniform(0, time_duration)))


def determine_latest_refund_requested_at(
    paid_at: datetime,
    refund_source: str,
    latest_allowed_at: datetime,
) -> datetime:
    """환불 요청이 가능한 마지막 시각을 결정한다.

    payment_error는 결제 다음 날의 마지막 마이크로초와 전달 상한 중 이른 시각,
    balance_complaint/additional은 전달 상한을 사용한다. 상위 과정에서
    GAME_TIMEZONE으로 통일한 datetime을 전달하며 RNG는 사용하지 않는다.

    Args:
        paid_at: 원 결제 시각.
        refund_source: 생성 경로 payment_error, balance_complaint 또는 additional.
        latest_allowed_at: 호출자가 전달하는 분석 기간 내 마지막 허용 시각.

    Returns:
        경로별 마감과 전달 상한을 적용한 마지막 요청 가능 시각.

    Raises:
        ValueError: 지원하지 않는 경로이거나 상한이 결제보다 이른 경우.
        OverflowError: 9999-12-31 결제에서 분기 전 다음 날 계산이 범위를 넘는 경우. 기존 제한이다.
    """
    if refund_source not in REFUND_REASON_MAP:
        raise ValueError(f"Unsupported refund_source: {refund_source}")

    if latest_allowed_at < paid_at:
        raise ValueError("latest_allowed_at must not be earlier than paid_at")

    payment_error_deadline = datetime.combine(
        paid_at.date() + timedelta(days=1),
        time.max,
        tzinfo=paid_at.tzinfo,
    )

    if refund_source == "payment_error":
        return min(payment_error_deadline, latest_allowed_at)

    return latest_allowed_at


def calculate_remaining_refundable_amount(
    payment_amount_krw: int,
    reserved_refund_amount_krw: int,
) -> int:
    """기존 예약 환불액을 제외한 잔여 환불 한도를 계산한다.

    requested/approved/completed의 금액 집계와 rejected 제외는 호출자 책임이다.
    DB 조회나 상태 변경은 수행하지 않는다.

    Args:
        payment_amount_krw: 원 결제 금액(양의 정수 원).
        reserved_refund_amount_krw: requested/approved/completed로 한도를 예약한 누적 환불액. 집계는
            호출자 책임이다.

    Returns:
        원 결제 금액에서 예약액을 뺀 정수 원 금액. 한도가 소진됐으면 0.

    Raises:
        ValueError: 원 결제액이 양수가 아니거나 예약액이 음수 또는 원 결제액 초과인 경우.
    """
    if payment_amount_krw <= 0:
        raise ValueError("payment_amount_krw must be positive")

    if reserved_refund_amount_krw < 0:
        raise ValueError("reserved_refund_amount_krw must not be negative")

    if payment_amount_krw < reserved_refund_amount_krw:
        raise ValueError("reserved_refund_amount_krw exceeds payment_amount_krw")

    return payment_amount_krw - reserved_refund_amount_krw


def calculate_refund_requested_amount(
    remaining_refundable_amount_krw: int,
    refund_percent: int,
) -> int:
    """잔여 한도와 정수 백분율로 환불 요청 금액을 계산한다.

    잔여 한도에 비율을 곱한 뒤 // 100으로 버리며, 계산값이 1원 미만이면
    양수 금액 제약을 위해 1원을 반환한다. 원 결제액이 아닌 잔여 한도가 기준이다.

    Args:
        remaining_refundable_amount_krw: 이미 예약된 금액을 제외한 양의 잔여 환불 한도(원).
        refund_percent: 요청 금액에 적용할 1~100 범위의 정수 백분율.

    Returns:
        소수 원을 버리고 최소 1원을 보장한 정수 요청 금액.

    Raises:
        ValueError: 잔여 한도가 양수가 아니거나 백분율이 1~100 범위 밖인 경우.
    """
    if remaining_refundable_amount_krw <= 0:
        raise ValueError("remaining_refundable_amount_krw must be positive")

    if not 1 <= refund_percent <= 100:
        raise ValueError("refund_percent must be between 1 and 100")

    amount = (remaining_refundable_amount_krw * refund_percent) // 100

    if amount < 1:
        return 1

    return int(amount)


def select_refund_percent(
    refund_source: str,
    rng: random.Random,
) -> int:
    """발생 경로에 따라 전액 또는 부분 환불 요청 비율을 선택한다.

    payment_error는 RNG 소비 없이 100을 반환한다. 나머지 경로는 random()
    한 번으로 전액 70%를 판정하고 부분 환불일 때만 choice() 한 번으로
    25/50/75 중 하나를 같은 확률로 선택한다.

    Args:
        refund_source: 생성 경로 payment_error, balance_complaint 또는 additional.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        전액이면 100, 부분 환불이면 25/50/75 중 하나.

    Raises:
        ValueError: 지원하지 않는 발생 경로인 경우. RNG 소비 없이 거부한다.
    """
    if refund_source not in REFUND_FULL_REQUEST_PROBABILITIES:
        raise ValueError(f"Unsupported refund_source: {refund_source}")

    refund_probability = REFUND_FULL_REQUEST_PROBABILITIES[refund_source]

    if refund_probability == 1.0:
        return 100

    if rng.random() < refund_probability:
        return 100

    return rng.choice(REFUND_PARTIAL_REQUEST_PERCENTS)


def determine_refund_review_status(
    refund_source: str,
    rng: random.Random,
) -> str:
    """심사 대기 또는 승인·거절 상태를 결정한다.

    첫 random() 값이 0.15 미만이면 requested다. 나머지 요청에만 두 번째
    random()을 사용해 payment_error 90%, balance_complaint 20%,
    additional 50%의 조건부 승인 확률을 적용한다.

    Args:
        refund_source: 생성 경로 payment_error, balance_complaint 또는 additional.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        requested, approved 또는 rejected. 완료 여부는 판정하지 않는다.

    Raises:
        ValueError: 지원하지 않는 발생 경로인 경우. RNG 소비 없이 거부한다.
    """
    if refund_source not in REFUND_APPROVAL_PROBABILITIES:
        raise ValueError(f"Unsupported refund_source: {refund_source}")

    approval_probability = REFUND_APPROVAL_PROBABILITIES[refund_source]

    if rng.random() < REFUND_REVIEW_PENDING_PROBABILITY:
        return "requested"

    if rng.random() < approval_probability:
        return "approved"
    else:
        return "rejected"


def should_complete_refund(
    review_status: str,
    rng: random.Random,
) -> bool:
    """승인된 환불에 대해 완료 처리 시도 여부를 판정한다.

    requested/rejected는 RNG를 소비하지 않고 False다. approved에만
    random() 한 번으로 90% 확률을 적용한다. 시각·잔액 검사는 하지 않는다.

    Args:
        review_status: 심사 결과 requested, approved 또는 rejected.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        완료 처리를 시도할지 여부. True가 DB 완료나 재화 회수를 뜻하지 않는다.

    Raises:
        ValueError: requested/approved/rejected 외 상태인 경우. completed도 입력 대상이 아니다.
    """
    if review_status not in ["requested", "approved", "rejected"]:
        raise ValueError(f"Unsupported review_status: {review_status}")

    if review_status != "approved":
        return False

    return rng.random() < REFUND_COMPLETION_PROBABILITY


def generate_refund_completed_at(
    requested_at: datetime,
    latest_allowed_at: datetime,
    rng: random.Random,
) -> Optional[datetime]:
    """요청 후 1~72시간 지연을 추첨해 기간 내 완료 시각을 생성한다.

    rng.uniform(3600, 259200)을 한 번 호출하며 소수 초를 보존한다.
    남은 기간이 짧아도 추첨 구간을 줄이거나 재추첨하지 않는다.
    None 반환 시 approved를 유지하는 책임은 상위 흐름에 있다.

    Args:
        requested_at: 환불 요청 시각.
        latest_allowed_at: 호출자가 전달하는 분석 기간 내 마지막 허용 시각.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        완료 예정 시각이 상한 이하이면 해당 datetime, 상한을 넘으면 None.
        분석 종료 시각과 같은 완료 시각은 허용한다.

    Raises:
        ValueError: 상한이 요청 시각보다 이른 경우. RNG 소비 없이 거부한다.
    """
    if latest_allowed_at < requested_at:
        raise ValueError("latest_allowed_at must not be earlier than requested_at")

    min_time, max_time = REFUND_COMPLETION_DELAY_HOURS_RANGE

    random_seconds = rng.uniform(min_time * 3600, max_time * 3600)

    estimated_complete_time = requested_at + timedelta(seconds=random_seconds)

    if estimated_complete_time <= latest_allowed_at:
        return estimated_complete_time


def calculate_refund_revoke_amount(
    granted_amount: int,
    payment_amount_krw: int,
    cumulative_completed_refund_amount_krw: int,
    already_revoked_amount: int,
) -> int:
    """누적 완료 환불액에 비례해 이번에 추가 회수할 재화 수량을 계산한다.

    누적 목표는 granted_amount * cumulative_completed_refund_amount_krw
    // payment_amount_krw이며, 기존 회수량을 빼 중복 회수를 방지한다.
    재화별 정수 단위 미만은 버리고 원 지급량을 넘지 않는다. 상태/잔액 검사와
    실제 회수는 수행하지 않으며 completed 상태에서만 호출하는 책임은 상위 흐름에 있다.

    Args:
        granted_amount: 원 결제로 지급한 해당 재화의 음수가 아닌 정수 수량.
        payment_amount_krw: 원 결제 금액(양의 정수 원).
        cumulative_completed_refund_amount_krw: 이번 완료분을 포함한 동일 결제의 누적 완료 환불액(원).
        already_revoked_amount: 동일 결제·재화에서 이미 회수한 누적 정수 수량.

    Returns:
        이번에 추가로 회수할 음수가 아닌 정수 수량. 목표량을 이미 회수했다면 0.

    Raises:
        ValueError: 지급량/기존 회수량이 음수이거나 결제액이 양수가 아니거나,
        누적 완료 환불액이 결제액을 넘거나 기존 회수량이 지급량/누적 목표를 넘는 경우.
    """
    if granted_amount < 0:
        raise ValueError("granted_amount must not be negative")

    if payment_amount_krw <= 0:
        raise ValueError("payment_amount_krw must be positive")

    if (
        cumulative_completed_refund_amount_krw < 0
        or payment_amount_krw < cumulative_completed_refund_amount_krw
    ):
        raise ValueError(
            "cumulative_completed_refund_amount_krw must be between 0 and payment_amount_krw"
        )

    if already_revoked_amount < 0 or granted_amount < already_revoked_amount:
        raise ValueError("already_revoked_amount must be between 0 and granted_amount")

    target_revoke_amount = (
        granted_amount * cumulative_completed_refund_amount_krw // payment_amount_krw
    )

    if target_revoke_amount < already_revoked_amount:
        raise ValueError("already_revoked_amount exceeds target_revoke_amount")

    return target_revoke_amount - already_revoked_amount


def select_required_refund_target_user_ids(
    user_payer_profiles: list[tuple[int, str]],
    rng: random.Random,
) -> tuple[int, int]:
    payment_error_user_list = [
        user_id
        for user_id, payer_profile in user_payer_profiles
        if payer_profile in {"low", "middle", "high"}
    ]

    balance_complaint_user_list = [
        user_id
        for user_id, payer_profile in user_payer_profiles
        if payer_profile in {"middle", "high"}
    ]

    payment_error_user_list = sorted(set(payment_error_user_list))
    balance_complaint_user_list = sorted(set(balance_complaint_user_list))

    if len(balance_complaint_user_list) < 1 or len(payment_error_user_list) < 2:
        raise ValueError("Insufficient eligible users for required refunds")

    balance_complaint_user_id = rng.choice(balance_complaint_user_list)

    payment_error_user_list.remove(balance_complaint_user_id)

    payment_error_user_id = rng.choice(payment_error_user_list)

    return (payment_error_user_id, balance_complaint_user_id)


def select_required_refund_payment_id(
    payment_candidates: list[tuple[int, str, str, str]],
    payer_profile: str,
    refund_source: str,
    rng: random.Random,
) -> int:
    if refund_source not in {"payment_error", "balance_complaint"}:
        raise ValueError(f"Unsupported required refund_source: {refund_source}")

    payment_id_list = []

    for payment_id, payment_status, product_type, product_code in payment_candidates:
        eligible_status = is_eligible_refund_payment(
            payment_status=payment_status,
            product_type=product_type,
            product_code=product_code,
            payer_profile=payer_profile,
            refund_source=refund_source,
        )

        if eligible_status:
            payment_id_list.append(payment_id)

    payment_id_list = sorted(set(payment_id_list))

    if not payment_id_list:
        raise ValueError(f"No eligible payment for required refund: {refund_source}")

    return rng.choice(payment_id_list)


def prepare_refund_request(
    context: RefundPaymentContext,
    refund_source: str,
    request_limit: datetime,
    completion_limit: datetime,
    rng: random.Random,
) -> PreparedRefundRequest:
    # 결제 상태, 상품, 결제 성향, 환불 경로를 검사한다.
    # 반환값: 환불 대상 적격 여부 (bool)
    is_eligible_refund = is_eligible_refund_payment(
        payment_status=context.payment_status,
        product_type=context.product_type,
        product_code=context.product_code,
        payer_profile=context.payer_profile,
        refund_source=refund_source,
    )

    if not is_eligible_refund:
        raise ValueError(f"Payment is not eligible for refund_source: {refund_source}")

    # 결제 원금에서 기존 예약 환불액을 제외한다.
    # 반환값: 남은 환불 가능 금액 (int)
    remaining_refundable_amount = calculate_remaining_refundable_amount(
        payment_amount_krw=context.amount_krw,
        reserved_refund_amount_krw=context.reserved_refund_amount_krw,
    )

    if remaining_refundable_amount <= 0:
        raise ValueError(
            f"No refundable amount remains for payment_id: {context.payment_id}"
        )

    # 결제 시각, 환불 경로, 요청 상한으로 최종 요청 가능 시각을 결정한다.
    # 반환값: 마지막 환불 요청 가능 시각 (datetime)
    latest_refund_requested_at = determine_latest_refund_requested_at(
        paid_at=context.paid_at,
        refund_source=refund_source,
        latest_allowed_at=request_limit,
    )

    # 결제 시각부터 최종 요청 가능 시각 사이에서 요청 시각을 추첨한다.
    # 반환값: 실제 환불 요청 시각 (datetime)
    requested_at = generate_refund_requested_at(
        paid_at=context.paid_at,
        latest_requested_at=latest_refund_requested_at,
        rng=rng,
    )

    # 환불 경로에 따라 전액 또는 부분 환불 비율을 선택한다.
    # 반환값: 환불 비율 (int)
    refund_percent = select_refund_percent(
        refund_source=refund_source,
        rng=rng,
    )

    # 남은 환불 가능 금액과 비율로 실제 요청 금액을 계산한다.
    # 반환값: 환불 요청 금액 (int)
    refund_requested_amount = calculate_refund_requested_amount(
        remaining_refundable_amount_krw=remaining_refundable_amount,
        refund_percent=refund_percent,
    )

    # 환불 발생 경로를 DB 저장용 환불 사유로 변환한다.
    # 반환값: 환불 사유 (str)
    refund_reason = determine_refund_reason(
        refund_source=refund_source,
    )

    # 환불 경로에 따른 심사 결과를 결정한다.
    # 반환값: requested / approved / rejected (str)
    refund_review_status = determine_refund_review_status(
        refund_source=refund_source,
        rng=rng,
    )

    # 기본적으로 완료 예정 시각은 없다.
    completion_candidate_at = None

    if refund_review_status == "approved":
        # 승인된 환불을 실제 완료할지 추첨한다.
        # 반환값: 완료 시도 여부 (bool)
        should_complete = should_complete_refund(
            review_status=refund_review_status,
            rng=rng,
        )

        if should_complete:
            # 실제 요청 시각 이후의 완료 후보 시각을 생성한다.
            # 반환값: 완료 후보 시각 또는 None (Optional[datetime])
            completion_candidate_at = generate_refund_completed_at(
                requested_at=requested_at,
                latest_allowed_at=completion_limit,
                rng=rng,
            )

    # 환불 요청 및 심사·완료 계획을 하나의 객체로 반환한다.
    return PreparedRefundRequest(
        user_id=context.user_id,
        payment_id=context.payment_id,
        refund_source=refund_source,
        reason=refund_reason,
        amount_krw=refund_requested_amount,
        requested_at=requested_at,
        review_status=refund_review_status,
        completion_candidate_at=completion_candidate_at,
    )


def calculate_refund_revoke_resources(
    context: RefundPaymentContext,
    refund_amount_krw: int,
) -> Dict[str, int]:

    if refund_amount_krw <= 0:
        raise ValueError(f"Invalid refund amount: {refund_amount_krw}")

    if context.amount_krw <= 0:
        raise ValueError(f"Invalid payment amount: {context.amount_krw}")

    if context.amount_krw < context.completed_refund_amount_krw + refund_amount_krw:
        raise ValueError(
            f"Cumulative refund amount exceeds payment amount: "
            f"payment={context.amount_krw}, "
            f"completed={context.completed_refund_amount_krw}, "
            f"requested={refund_amount_krw}"
        )

    if context.completed_refund_amount_krw < 0:
        raise ValueError(
            f"Invalid completed refund amount: "
            f"{context.completed_refund_amount_krw}"
        )

    result = {}

    for key, value in context.granted_resources.items():
        target_cumulative_recovery_amount = (
            value * (context.completed_refund_amount_krw + refund_amount_krw)
        ) // context.amount_krw

        revoke_amount = (
            target_cumulative_recovery_amount - context.revoked_resources.get(key, 0)
        )

        if revoke_amount < 0:
            raise ValueError(
                f"Already revoked resources exceed target: "
                f"resource={key}, "
                f"target={target_cumulative_recovery_amount}, "
                f"already_revoked={context.revoked_resources.get(key, 0)}"
            )

        if 0 < revoke_amount:
            result[key] = revoke_amount

    return result
