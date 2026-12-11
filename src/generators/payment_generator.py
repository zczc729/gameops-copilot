import random
from datetime import date, datetime, timedelta
from math import isfinite
from typing import Optional, cast

from src.generation_config import (
    GAME_TIMEZONE,
    PAYMENT_COUNT_RANGES_7_DAYS,
    PAYMENT_DIAMOND_PRODUCT_WEIGHTS,
    PAYMENT_PRODUCT_AVAILABLE_FROM,
    PAYMENT_PRODUCT_TYPE_WEIGHTS,
)


def determine_seven_day_payment_count(
    payer_profile: str,
    rng: random.Random,
) -> int:
    """결제 성향별 설정 범위에서 7일 결제 횟수를 결정한다.

    ``non_payer``는 RNG를 소비하지 않고 0을 반환한다. 나머지 성향은
    ``PAYMENT_COUNT_RANGES_7_DAYS``의 양 끝값을 포함해 randint 한 번으로
    선택한다. 실제 결제 날짜 배치나 저장은 수행하지 않는다.

    Args:
        payer_profile: 내부 프로필의 목표 결제 성향.
        rng: 결제 횟수 선택에 사용할 외부 난수 생성기.

    Returns:
        7일 목표 결제 횟수. 온라인 owner는 실제 성공 횟수의 상한으로 사용하며
        무접속·미발생·Crash 취소에 따른 목표 미달을 허용한다.

    Raises:
        ValueError: 설정에 없는 결제 성향인 경우. RNG 소비 전에 거부한다.
    """
    if payer_profile not in PAYMENT_COUNT_RANGES_7_DAYS:
        raise ValueError(f"Unsupported payer_profile: {payer_profile}")

    if payer_profile == "non_payer":
        return 0

    min_count, max_count = PAYMENT_COUNT_RANGES_7_DAYS[payer_profile]

    return rng.randint(min_count, max_count)


def determine_period_payment_budget(
    payer_profile: str,
    day_count: int,
    rng: random.Random,
) -> int:
    """전체 분석 기간에 비례하는 성공 결제 횟수 상한을 반환한다.

    day_count는 bool을 제외한 양의 정수이며 RNG 소비 전에 검증한다.
    기존 7일 추첨값 q를 한 번 구하고, 7일이면 그대로 반환해 RNG 호출과
    상태를 보존한다. 그 외에는 q * day_count / 7의 정수부를 유지하고
    소수부의 확률로 1을 더한다. 소수부가 있을 때만 random() 한 번을
    추가 소비한다. non_payer는 모든 유효 기간에서 RNG 없이 0이다.

    실제 구매 횟수를 보장하지 않으며 입력·설정 변경이나 DB 접근은 없다.
    잘못된 기간 또는 미지원 결제 성향은 ValueError로 거부한다.
    """
    if type(day_count) is not int or day_count <= 0:
        raise ValueError("day_count must be a positive integer")

    weekly_count = determine_seven_day_payment_count(payer_profile, rng)
    if day_count == 7:
        return weekly_count

    budget, remainder = divmod(weekly_count * day_count, 7)
    if remainder and rng.random() < remainder / 7:
        budget += 1
    return budget


def select_payment_product_type(
    payer_profile: str,
    available_product_types: set[str],
    rng: random.Random,
) -> str:
    """사용 가능한 상품 유형만 남겨 결제 성향별 상대 가중치로 선택한다.

    후보 순서는 ``PAYMENT_PRODUCT_TYPE_WEIGHTS``의 설정 순서를 유지한다.
    전달받은 set의 순회 순서는 사용하지 않으며 rng.choices(k=1)를 한 번
    호출한다. 실제 상품 ID 선택이나 DB 조회·저장은 수행하지 않는다.

    Args:
        payer_profile: 상품 유형 가중치가 설정된 low/middle/high 성향.
        available_product_types: 호출자가 준비한 사용 가능한 상품 유형 집합.
        rng: 상품 유형 선택에 사용할 외부 난수 생성기.

    Returns:
        사용 가능한 설정 후보 중 선택된 상품 유형.

    Raises:
        ValueError: non_payer 등 가중치가 없는 성향이거나 사용 가능한
            설정 후보가 없는 경우. RNG 소비 전에 거부한다.
    """
    if payer_profile not in PAYMENT_PRODUCT_TYPE_WEIGHTS:
        raise ValueError(f"Unsupported payer_profile: {payer_profile}")

    product_type_weights = PAYMENT_PRODUCT_TYPE_WEIGHTS[payer_profile]

    filtered_product_type_weights = {
        key: value
        for key, value in product_type_weights.items()
        if key in available_product_types
    }

    if not filtered_product_type_weights:
        raise ValueError(
            f"No available payment product types for payer_profile: {payer_profile}"
        )

    return rng.choices(
        population=list(filtered_product_type_weights.keys()),
        weights=list(filtered_product_type_weights.values()),
        k=1,
    )[0]


def select_payment_product_id(
    payer_profile: str,
    product_type: str,
    available_products: list[dict[str, object]],
    rng: random.Random,
) -> int:
    """선택된 상품 유형에서 결제 성향에 맞는 실제 상품 ID를 반환한다.

    diamond는 입력 상품 순서를 유지하면서 설정에 양의 가중치가 있는
    product_code만 남겨 rng.choices(k=1)로 선택한다. 그 외 유형은 후보가
    정확히 하나일 때 RNG를 소비하지 않고 반환한다. 입력을 변경하지 않는다.

    Args:
        payer_profile: 다이아 상품 가중치가 설정된 low/middle/high 성향.
        product_type: 앞서 선택된 상품 유형.
        available_products: 호출자가 준비한 구매 가능한 상품 목록.
        rng: 다이아 상품 선택에 사용할 외부 난수 생성기.

    Returns:
        선택된 상품의 product_id.

    Raises:
        ValueError: 지원하지 않는 성향, 빈 유형 후보, 구매 가능한 다이아
            후보 없음 또는 다이아 외 유형의 후보가 하나가 아닌 경우.
    """
    if payer_profile not in PAYMENT_DIAMOND_PRODUCT_WEIGHTS:
        raise ValueError(f"Unsupported payer_profile: {payer_profile}")

    filtered_products = [
        product
        for product in available_products
        if product["product_type"] == product_type
    ]

    if not filtered_products:
        raise ValueError(f"No available products for product_type: {product_type}")

    if product_type == "diamond":
        product_weights = PAYMENT_DIAMOND_PRODUCT_WEIGHTS[payer_profile]

        eligible_products = [
            product
            for product in filtered_products
            if product_weights.get(cast(str, product["product_code"]), 0.0) > 0
        ]

        if not eligible_products:
            raise ValueError(
                f"No eligible diamond products for payer_profile: {payer_profile}"
            )

        eligible_weights = [
            product_weights[cast(str, product["product_code"])]
            for product in eligible_products
        ]

        selected_product = rng.choices(
            population=eligible_products,
            weights=eligible_weights,
            k=1,
        )[0]

    else:
        if len(filtered_products) != 1:
            raise ValueError(
                f"Expected exactly one available product for product_type: {product_type}"
            )

        selected_product = filtered_products[0]

    return cast(int, selected_product["product_id"])


def filter_available_payment_products(
    active_products: list[dict[str, object]],
    purchased_product_ids: set[int],
) -> list[dict[str, object]]:
    """이미 구매한 반복 구매 불가 상품을 제외한 새 목록을 반환한다.

    활성 여부는 호출자가 미리 필터링한다. 구매 이력에 없는 상품 또는
    is_repeatable이 True인 상품만 입력 순서대로 남긴다. 입력 목록·집합과
    상품 dict를 변경하지 않으며 반환 목록은 원본 상품 dict를 참조한다.

    Args:
        active_products: 활성 상품 목록.
        purchased_product_ids: 이미 구매한 상품 ID 집합.

    Returns:
        현재 구매 가능한 상품 목록. 후보가 없으면 빈 목록.
    """
    filtered_products = [
        product
        for product in active_products
        if (
            product["product_id"] not in purchased_product_ids
            or product["is_repeatable"] is True
        )
    ]

    return filtered_products


def generate_payment_record(
    user_id: int,
    product_id: int,
    amount_krw: int,
    paid_at: datetime,
    provider_reference: str,
) -> dict[str, object]:
    """입력을 검증해 succeeded 상태의 결제 INSERT용 record를 생성한다.

    DB 조회·저장이나 재화 지급, RNG 사용은 수행하지 않는다. 시각과 provider_reference는
    변환하거나 공백을 제거하지 않고 전달받은 값 그대로 반환한다.

    Args:
        user_id: 결제 사용자의 양의 ID.
        product_id: 구매 상품의 양의 ID.
        amount_krw: 양의 원화 결제 금액.
        paid_at: timezone-aware 결제 시각.
        provider_reference: 공백만으로 이루어지지 않은 100자 이하 결제 참조값.

    Returns:
        ops.payments 삽입용 dict. status는 succeeded로 고정한다.

    Raises:
        ValueError: ID·금액이 양수가 아니거나 결제 참조값 또는 시각이
            위 조건을 만족하지 않는 경우.
    """
    if user_id <= 0 or product_id <= 0:
        raise ValueError("user_id and product_id must be positive")

    if amount_krw <= 0:
        raise ValueError("amount_krw must be positive")

    if not provider_reference.strip() or 100 < len(provider_reference):
        raise ValueError(
            "provider_reference must be non-empty and at most 100 characters"
        )

    if paid_at.tzinfo is None or paid_at.utcoffset() is None:
        raise ValueError("paid_at must be a timezone-aware datetime")

    record = {
        "user_id": user_id,
        "product_id": product_id,
        "paid_at": paid_at,
        "amount_krw": amount_krw,
        "status": "succeeded",
        "provider_reference": provider_reference,
    }

    return record


def generate_payment_time_in_session(
    session_start: datetime,
    session_end: datetime,
    rng: random.Random,
) -> datetime:
    """Session 시작 이후 경과 초를 균등 선택해 결제 시각을 반환한다.

    rng.uniform(0, session_duration)을 한 번 호출한다. 시작 경계를 포함하고
    종료 경계도 반환될 수 있다. 입력의 timezone-aware 여부를 별도로
    검증하지 않으므로 record 생성에 필요한 시각 조건은 호출자가 준비한다.

    Args:
        session_start: 비교·차이 계산이 가능한 Session 시작 시각.
        session_end: 시작보다 늦은 Session 종료 시각.
        rng: 경과 초 선택에 사용할 외부 난수 생성기.

    Returns:
        시작 시각에 선택한 경과 초를 더한 datetime.

    Raises:
        ValueError: 종료가 시작과 같거나 더 이른 경우. RNG 소비 전에 거부한다.
    """
    if session_end <= session_start:
        raise ValueError("session_end must be later than session_start")

    session_duration = (session_end - session_start).total_seconds()

    random_seconds = rng.uniform(0, session_duration)

    return session_start + timedelta(seconds=random_seconds)


def select_payment_session(
    session_timings: list[tuple[datetime, datetime, int]],
    rng: random.Random,
) -> tuple[datetime, datetime, int]:
    """후보 Session 하나를 균등 선택해 원본 timing tuple을 반환한다.

    후보를 제거하지 않으므로 여러 번 호출하면 같은 Session이 다시 선택될
    수 있다. 날짜·범위·소유권 필터링과 timing 검증은 호출자 책임이다.

    Args:
        session_timings: (시작 시각, 종료 시각, session_id) 후보 목록.
        rng: Session 선택에 사용할 외부 난수 생성기.

    Returns:
        rng.choice로 선택한 원본 tuple.

    Raises:
        ValueError: 후보 목록이 비어 있는 경우. RNG 소비 전에 거부한다.
    """
    if not session_timings:
        raise ValueError("session_timings must not be empty")

    return rng.choice(session_timings)


def generate_payment_times_for_period(
    payment_count: int,
    session_timings: list[tuple[datetime, datetime, int]],
    rng: random.Random,
) -> list[tuple[datetime, int]]:
    """결제 횟수만큼 Session과 시각을 선택해 시각순 계획을 반환한다.

    Args:
        payment_count: 호출자가 결정한 음수가 아닌 결제 횟수.
        session_timings: (시작 datetime, 종료 datetime, 정수 Session ID) 목록.
            범위의 비교 가능성 및 실제 DB 소유권은 호출자 책임이다.
        rng: 각 결제에 choice → uniform 순서로 사용할 외부 RNG.

    Returns:
        (결제 datetime, 정수 Session ID) 목록. 같은 Session을 반복 선택할 수
        있으며 같은 시각의 항목은 생성 순서를 유지한다. 0회면 DB·RNG 없이 [].

    Raises:
        ValueError: 음수 횟수, 양수 횟수의 빈 후보 또는 선택된 Session의
            종료가 시작 이하인 경우. 잘못된 범위는 Session 선택 후 검증한다.
        TypeError: naive/aware 혼용 등 시각 비교·계산이 불가능한 경우.
    """
    if payment_count < 0:
        raise ValueError("payment_count must be non-negative")

    if payment_count == 0:
        return []

    if not session_timings:
        raise ValueError(
            "session_timings must not be empty when payment_count is positive"
        )

    payment_times = []

    for _ in range(payment_count):
        payment_session = select_payment_session(
            session_timings=session_timings,
            rng=rng,
        )

        payment_time_in_session = generate_payment_time_in_session(
            session_start=payment_session[0],
            session_end=payment_session[1],
            rng=rng,
        )

        payment_times.append((payment_time_in_session, payment_session[2]))

    payment_times.sort(key=lambda item: item[0])

    return payment_times


def _validate_session_payment_policy(
    payer_profile: str,
    remaining_payment_count: Optional[int],
    payment_probability: float,
    payment_count_weights: dict[int, float],
) -> tuple[list[int], list[float]]:
    """외부에서 전달한 Session 정책을 RNG 없이 검증하고 횟수 오름차순으로 정리한다."""
    if not isinstance(payer_profile, str) or payer_profile not in PAYMENT_COUNT_RANGES_7_DAYS:
        raise ValueError(f"Unsupported payer_profile: {payer_profile}")
    if remaining_payment_count is not None and (
        type(remaining_payment_count) is not int or remaining_payment_count < 0
    ):
        raise ValueError("remaining_payment_count must be None or a non-negative integer")
    if (
        isinstance(payment_probability, bool)
        or not isinstance(payment_probability, (int, float))
        or not 0 <= payment_probability <= 1
    ):
        raise ValueError("payment_probability must be finite and between 0 and 1")
    if not isinstance(payment_count_weights, dict) or not payment_count_weights:
        raise ValueError("payment_count_weights must be a non-empty dict")
    if any(type(count) is not int or count <= 0 for count in payment_count_weights):
        raise ValueError("payment count candidates must be positive integers")
    counts = sorted(payment_count_weights)
    weights = []
    for count in counts:
        weight = payment_count_weights[count]
        try:
            valid = (
                not isinstance(weight, bool)
                and isinstance(weight, (int, float))
                and isfinite(weight)
                and weight >= 0
            )
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("payment count weights must be finite and non-negative")
        weights.append(float(weight))
    if not isfinite(sum(weights)) or sum(weights) <= 0:
        raise ValueError("payment count weights must have a positive finite sum")
    return counts, weights


def _validate_payment_session_timing(
    session_timing: tuple[datetime, datetime, Optional[int]],
) -> None:
    """현재 Session의 aware 시간과 양의 ID/미저장 None을 검증한다. DB는 읽지 않는다."""
    if not isinstance(session_timing, tuple) or len(session_timing) != 3:
        raise ValueError("session_timing must be a (start, end, session_id) tuple")
    started_at, ended_at, session_id = session_timing
    if any(
        not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None
        for value in (started_at, ended_at)
    ):
        raise ValueError("session times must be timezone-aware datetimes")
    if ended_at <= started_at:
        raise ValueError("session end must be later than session start")
    if session_id is not None and (type(session_id) is not int or session_id <= 0):
        raise ValueError("session_id must be None or a positive integer")


def determine_session_payment_count(
    payer_profile: str,
    remaining_payment_count: Optional[int],
    payment_probability: float,
    payment_count_weights: dict[int, float],
    rng: random.Random,
) -> int:
    """온라인 Session 한 번의 잠정 횟수를 외부 확률·조건부 분포로 결정한다.

    Args:
        payer_profile: player_type과 구분되는 non_payer/low/middle/high 성향.
        remaining_payment_count: 목표 - 실제 성공 횟수. None은 기간 정책 미정.
        payment_probability: 해당 Session의 결제 판정 확률. 운영 기본값은 없다.
        payment_count_weights: 결제 판정 성공 시 양의 횟수별 상대 가중치.
            키 오름차순으로 추첨하고 min(추첨값, 잔여 횟수)로 제한한다.
        rng: caller와 공유할 RNG. 주간 목표를 다시 추첨하지 않는다.

    Returns:
        0 이상 잔여 횟수 이하의 잠정 횟수. 모든 입력 검증 후 non_payer,
        잔여 None/0 또는 확률 0이면 RNG 없이 0. 그 외 random() 한 번,
        판정 성공 시 choices(k=1) 한 번을 소비한다. 확률 1도 판정 RNG를 쓴다.

    Raises:
        ValueError: 지원하지 않는 성향, 잘못된 잔여 횟수/확률/분포.
            RNG 소비 전에 거부한다. 입력/state/DB는 변경하지 않는다.
    """
    counts, weights = _validate_session_payment_policy(
        payer_profile, remaining_payment_count, payment_probability, payment_count_weights,
    )
    if payer_profile == "non_payer" or remaining_payment_count in (None, 0) or payment_probability == 0:
        return 0
    if rng.random() >= payment_probability:
        return 0
    selected_count = rng.choices(population=counts, weights=weights, k=1)[0]
    return min(cast(int, remaining_payment_count), selected_count)


def generate_payment_times_for_session(
    payer_profile: str,
    remaining_payment_count: Optional[int],
    session_timing: tuple[datetime, datetime, Optional[int]],
    analysis_start_date: date,
    analysis_end_date: date,
    payment_probability: float,
    payment_count_weights: dict[int, float],
    rng: random.Random,
) -> list[tuple[datetime, int]]:
    """현재 저장된 Session 하나에만 시각순 잠정 결제 계획을 만든다.

    Args:
        payer_profile: 결제 성향. 확률/분포는 caller가 성향별로 제공한다.
        remaining_payment_count: 확정된 잔여 목표 또는 정책 미정 None.
        session_timing: (시작, 예정 종료, 양의 실제 Session ID). ID None은 미저장.
            실제 INSERT/소유권 여부는 pure Generator가 확인할 수 없어 caller 책임이다.
        analysis_start_date: 첫 KST 날짜(포함).
        analysis_end_date: 마지막 KST 날짜(포함). 90일 횟수 환산은 수행하지 않는다.
        payment_probability: 미확정 운영 수치를 대신할 명시적 외부 확률.
        payment_count_weights: 양의 횟수별 명시적 조건부 상대 가중치.
        rng: 기존 사용자 RNG. 새 RNG를 만들거나 되감지 않는다.

    Returns:
        (paid_at, session_id) 목록. 모든 입력 검증 후 미저장/기간 밖 시작은
        RNG 없이 []. 나머지는 횟수 판정 후 기존 uniform helper를 횟수만큼
        호출하며 시작/예정 종료를 포함한다. 마지막 날 자정을 넘는 시각은
        재추첨 없이 제외한다. 같은 시각은 생성 순서를 유지한다.
        계획/취소는 실제 성공 횟수를 증가시키지 않는다.

    Raises:
        ValueError: 정책, 날짜, ID, aware 시간/양의 지속시간 조건이 잘못된 경우.
            RNG 소비 전에 거부한다. 미래 Session 선택/DB/상품 예약은 수행하지 않는다.
    """
    _validate_session_payment_policy(
        payer_profile, remaining_payment_count, payment_probability, payment_count_weights,
    )
    _validate_payment_session_timing(session_timing)
    if type(analysis_start_date) is not date or type(analysis_end_date) is not date:
        raise ValueError("analysis dates must be date values")
    if analysis_end_date < analysis_start_date:
        raise ValueError("analysis start date must not be later than end date")
    started_at, ended_at, session_id = session_timing
    if session_id is None or not analysis_start_date <= started_at.astimezone(GAME_TIMEZONE).date() <= analysis_end_date:
        return []
    count = determine_session_payment_count(
        payer_profile, remaining_payment_count, payment_probability, payment_count_weights, rng,
    )
    payment_times = []
    for _ in range(count):
        paid_at = generate_payment_time_in_session(started_at, ended_at, rng)
        if analysis_start_date <= paid_at.astimezone(GAME_TIMEZONE).date() <= analysis_end_date:
            payment_times.append((paid_at, cast(int, session_id)))
    payment_times.sort(key=lambda item: item[0])
    return payment_times


def filter_payment_times_after_session_end(
    payment_times: list[tuple[datetime, int]],
    session_timing: tuple[datetime, datetime, int],
    actual_ended_at: datetime,
    include_end: bool,
) -> list[tuple[datetime, int]]:
    """실제 종료보다 늦은 잠정 계획을 재배치 없이 제외한다. RNG/DB는 사용하지 않는다.

    Args:
        payment_times: 같은 Session의 예정 범위 안에서 생성한 (시각, ID) 목록.
        session_timing: 양의 실제 ID를 가진 (시작, 예정 종료, ID).
        actual_ended_at: 시작보다 늦고 예정 종료 이하인 실제 종료 시각.
        include_end: 종료와 같은 시각을 허용할지 caller가 명시하는 정책.
            확정된 정상 종료 정책은 True, Crash 정책은 False로 전달한다.
            함수 자체는 end_reason을 조회하거나 경계값을 추론하지 않는다.

    Returns:
        입력 순서와 tuple을 보존하는 새 목록. 취소된 계획의 RNG를 되돌리거나
        실제 성공 횟수를 집계하지 않는다. 원본 목록을 변경하지 않는다.

    Raises:
        ValueError: 잘못된 Session/실제 종료/경계 정책 또는 다른 Session/범위의 계획.
    """
    _validate_payment_session_timing(session_timing)
    started_at, planned_end, session_id = session_timing
    if session_id is None:
        raise ValueError("filtering requires an inserted session ID")
    if (
        not isinstance(actual_ended_at, datetime)
        or actual_ended_at.tzinfo is None
        or actual_ended_at.utcoffset() is None
        or not started_at < actual_ended_at <= planned_end
    ):
        raise ValueError("actual session end must lie within the planned session")
    if type(include_end) is not bool:
        raise ValueError("include_end must explicitly select the end boundary policy")
    if not isinstance(payment_times, list):
        raise ValueError("payment_times must be a list")
    for item in payment_times:
        if not isinstance(item, tuple) or len(item) != 2:
            raise ValueError("payment times must contain (paid_at, session_id) tuples")
        paid_at, payment_session_id = item
        if (
            not isinstance(paid_at, datetime) or paid_at.tzinfo is None or paid_at.utcoffset() is None
            or type(payment_session_id) is not int or payment_session_id != session_id
            or not started_at <= paid_at <= planned_end
        ):
            raise ValueError("payment plan must lie within the same planned session")
    return [
        item for item in payment_times
        if item[0] < actual_ended_at or (include_end and item[0] == actual_ended_at)
    ]


def generate_payment_provider_reference(
    user_id: int,
    paid_at: datetime,
    payment_sequence: int,
) -> str:
    """사용자·KST 결제 시각·순번으로 참조 문자열을 생성한다. RNG는 쓰지 않는다.

    Args:
        user_id: 양의 정수 사용자 ID.
        paid_at: timezone-aware datetime. KST로 변환해 마이크로초까지 표시한다.
        payment_sequence: 호출자가 지정한 1 이상의 정수 결제 순번.

    Returns:
        gameops-{user_id}-{KST timestamp}-{payment_sequence} 형식의 str.
        DB 중복 여부나 payments 참조값의 100자 제한은 검사하지 않는다.

    Raises:
        ValueError: 사용자 ID·순번이 위 범위를 벗어나거나 시각이 naive인 경우.
    """
    if user_id <= 0:
        raise ValueError("user_id must be positive")

    if payment_sequence < 1:
        raise ValueError("payment_sequence must be at least 1")

    if paid_at.tzinfo is None or paid_at.utcoffset() is None:
        raise ValueError("paid_at must be a timezone-aware datetime")

    paid_at_kst = paid_at.astimezone(GAME_TIMEZONE)

    timestamp = paid_at_kst.strftime("%Y%m%dT%H%M%S%f")

    return f"gameops-{user_id}-{timestamp}-{payment_sequence}"


def filter_payment_products_by_release_time(
    available_products: list[dict[str, object]],
    paid_at: datetime,
) -> list[dict[str, object]]:
    """결제 시각에 출시된 상품의 새 목록을 반환한다. DB·RNG를 사용하지 않는다.

    Args:
        available_products: 활성·재구매 조건을 별도로 필터링한 상품 dict 목록.
        paid_at: 출시 설정 datetime과 비교 가능한 결제 시각. aware 검증은 caller 책임.

    Returns:
        출시 설정이 없거나 available_from <= paid_at인 상품 목록.
        입력 순서와 원본 dict 참조를 유지하며 입력은 변경하지 않는다.

    Raises:
        KeyError: 상품에 product_code가 없는 경우.
        TypeError: 출시 설정 시각과 결제 시각을 비교할 수 없는 경우.
    """
    filtered_products = []

    for product in available_products:
        product_code = cast(str, product["product_code"])

        available_from = PAYMENT_PRODUCT_AVAILABLE_FROM.get(product_code)

        if available_from is None:
            filtered_products.append(product)
        else:
            if available_from <= paid_at:
                filtered_products.append(product)

    return filtered_products
