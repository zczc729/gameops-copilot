"""환불 순수 함수의 정책·RNG 소비·요청 시각 경계를 검증한다."""

import random
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from unittest.mock import Mock, call

import pytest

from src.generation_config import (
    GAME_TIMEZONE,
    REFUND_PARTIAL_REQUEST_PERCENTS,
)

from src.models.refund_models import RefundPaymentContext

from src.generators import refund_generator
from src.generators.refund_generator import (
    determine_latest_refund_requested_at,
    determine_refund_reason,
    generate_refund_requested_at,
    is_eligible_refund_payment,
    should_generate_additional_refund,
    calculate_remaining_refundable_amount,
    calculate_refund_requested_amount,
    select_refund_percent,
    determine_refund_review_status,
    should_complete_refund,
    generate_refund_completed_at,
    calculate_refund_revoke_amount,
    select_required_refund_target_user_ids,
    select_required_refund_payment_id,
    prepare_refund_request,
    calculate_refund_revoke_resources,
)

from src.models.refund_models import (
    PreparedRefundRequest,
    RefundPaymentContext,
)

KST = timezone(timedelta(hours=9))

PAID_AT = datetime(2026, 9, 25, 20, 46, tzinfo=KST)
REQUEST_LIMIT = datetime(2026, 10, 1, 23, 59, 59, tzinfo=KST)
LATEST_REQUESTED_AT = datetime(2026, 9, 26, 23, 59, 59, tzinfo=KST)
REQUESTED_AT = datetime(2026, 9, 26, 13, 0, tzinfo=KST)
COMPLETION_LIMIT = datetime(2026, 10, 2, 0, 0, tzinfo=KST)
COMPLETED_AT = datetime(2026, 9, 27, 15, 0, tzinfo=KST)


@pytest.mark.parametrize(
    ("payer_profile", "random_value", "expect"),
    [
        ("low", 0.00, True),
        ("low", 0.009, True),
        ("low", 0.01, False),
        ("middle", 0.029, True),
        ("middle", 0.03, False),
        ("middle", 0.031, False),
        ("high", 0.049, True),
        ("high", 0.05, False),
        ("high", 0.06, False),
    ],
)
def test_should_generate_additional_refund_respects_probability(
    payer_profile,
    random_value,
    expect,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = random_value

    result = should_generate_additional_refund(
        payer_profile=payer_profile,
        rng=rng,
    )

    assert result == expect
    rng.random.assert_called_once_with()


@pytest.mark.parametrize("payer_profile", ["non_payer", "unknown"])
def test_should_generate_additional_refund_rejects_invalid_profile(payer_profile):
    rng = Mock(spec=random.Random)

    with pytest.raises(
        ValueError,
        match=f"Unsupported payer_profile for additional refund: {payer_profile}",
    ):
        should_generate_additional_refund(
            payer_profile=payer_profile,
            rng=rng,
        )

    rng.random.assert_not_called()


@pytest.mark.parametrize(
    ("refund_source", "expect"),
    [
        ("payment_error", "payment_error"),
        ("balance_complaint", "balance_complaint"),
        ("additional", "purchase_regret"),
    ],
)
def test_determine_refund_reason_returns_correct_reason(
    refund_source,
    expect,
):
    result = determine_refund_reason(refund_source)

    assert result == expect


@pytest.mark.parametrize("refund_source", ["unknown", "", "purchase_regret"])
def test_determine_refund_reason_rejects_invalid_source(refund_source):
    with pytest.raises(ValueError, match=f"Unsupported refund_source: {refund_source}"):
        determine_refund_reason(refund_source)


@pytest.mark.parametrize(
    (
        "payment_status",
        "product_type",
        "product_code",
        "payer_profile",
        "refund_source",
        "expected",
    ),
    [
        # payment_error
        ("succeeded", "diamond", "DIAMOND_SMALL", "low", "payment_error", True),
        ("succeeded", "diamond", "DIAMOND_SMALL", "middle", "payment_error", True),
        ("succeeded", "monthly_pass", "MONTHLY_PASS", "low", "payment_error", False),
        ("failed", "diamond", "DIAMOND_SMALL", "low", "payment_error", False),
        ("cancelled", "diamond", "DIAMOND_SMALL", "low", "payment_error", False),
        ("succeeded", "diamond", "DIAMOND_SMALL", "non_payer", "payment_error", False),
        # balance_complaint
        (
            "succeeded",
            "gacha_pack",
            "ADENA_GACHA_PACK",
            "middle",
            "balance_complaint",
            True,
        ),
        (
            "succeeded",
            "gacha_pack",
            "ADENA_GACHA_PACK",
            "high",
            "balance_complaint",
            True,
        ),
        (
            "succeeded",
            "gacha_pack",
            "ADENA_GACHA_PACK",
            "low",
            "balance_complaint",
            False,
        ),
        ("succeeded", "diamond", "DIAMOND_SMALL", "middle", "balance_complaint", False),
        (
            "failed",
            "gacha_pack",
            "ADENA_GACHA_PACK",
            "high",
            "balance_complaint",
            False,
        ),
        (
            "succeeded",
            "gacha_pack",
            "ADENA_GACHA_PACK",
            "non_payer",
            "balance_complaint",
            False,
        ),
        # additional
        ("succeeded", "diamond", "DIAMOND_SMALL", "low", "additional", True),
        ("succeeded", "monthly_pass", "MONTHLY_PASS", "middle", "additional", True),
        ("succeeded", "gacha_pack", "ADENA_GACHA_PACK", "high", "additional", True),
        ("succeeded", "diamond", "DIAMOND_SMALL", "non_payer", "additional", False),
        ("failed", "diamond", "DIAMOND_SMALL", "low", "additional", False),
        ("cancelled", "diamond", "DIAMOND_SMALL", "high", "additional", False),
    ],
)
def test_is_eligible_refund_payment_returns_expected_result(
    payment_status,
    product_type,
    product_code,
    payer_profile,
    refund_source,
    expected,
):
    result = is_eligible_refund_payment(
        payment_status=payment_status,
        product_type=product_type,
        product_code=product_code,
        payer_profile=payer_profile,
        refund_source=refund_source,
    )

    assert result == expected


@pytest.mark.parametrize("refund_source", ["unknown", "", "purchase_regret"])
def test_is_eligible_refund_payment_rejects_invalid_source(refund_source):
    with pytest.raises(ValueError, match=f"Unsupported refund_source: {refund_source}"):
        is_eligible_refund_payment(
            payment_status="succeeded",
            product_type="diamond",
            product_code="1001",
            payer_profile="low",
            refund_source=refund_source,
        )


@pytest.mark.parametrize("payer_profile", ["unknown", ""])
def test_is_eligible_refund_payment_rejects_invalid_payer_profile(payer_profile):
    with pytest.raises(ValueError, match=f"Unsupported payer_profile: {payer_profile}"):
        is_eligible_refund_payment(
            payment_status="succeeded",
            product_type="diamond",
            product_code="1001",
            payer_profile=payer_profile,
            refund_source="additional",
        )


@pytest.mark.parametrize(
    ("paid_at", "latest_requested_at", "random_seconds", "expect"),
    [
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(2026, 9, 27, 12, 0, 0),
            0,
            datetime(2026, 9, 27, 12, 0, 0),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(2026, 9, 27, 13, 0, 0),
            0,
            datetime(2026, 9, 27, 12, 0, 0),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(2026, 9, 27, 12, 1, 0),
            30,
            datetime(2026, 9, 27, 12, 0, 30),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(2026, 9, 27, 12, 1, 0),
            60,
            datetime(2026, 9, 27, 12, 1, 0),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(2026, 9, 27, 12, 1, 0),
            0.5,
            datetime(2026, 9, 27, 12, 0, 0, 500_000),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(2026, 9, 27, 12, 0, 0, 500_000),
            0.25,
            datetime(2026, 9, 27, 12, 0, 0, 250_000),
        ),
    ],
)
def test_generate_refund_requested_at_returns_expected_datetime(
    paid_at, latest_requested_at, random_seconds, expect
):
    rng = Mock(spec=random.Random)
    rng.uniform.return_value = random_seconds

    time_duration = (latest_requested_at - paid_at).total_seconds()

    result = generate_refund_requested_at(
        paid_at=paid_at,
        latest_requested_at=latest_requested_at,
        rng=rng,
    )

    assert result == expect
    rng.uniform.assert_called_once_with(0, time_duration)


def test_generate_refund_requested_at_rejects_invalid_range():
    paid_at = datetime(2026, 9, 27, 12, 0, 0)
    latest_requested_at = datetime(2026, 9, 26, 12, 0, 0)

    rng = Mock(spec=random.Random)

    with pytest.raises(
        ValueError, match="latest_requested_at must not be earlier than paid_at"
    ):
        generate_refund_requested_at(
            paid_at=paid_at,
            latest_requested_at=latest_requested_at,
            rng=rng,
        )

    rng.uniform.assert_not_called()


@pytest.mark.parametrize(
    ("paid_at", "refund_source", "latest_allowed_at", "expect"),
    [
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            "payment_error",
            datetime(
                2026,
                9,
                29,
                12,
                0,
            ),
            datetime(2026, 9, 28, 23, 59, 59, 999_999),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            "payment_error",
            datetime(
                2026,
                9,
                28,
                12,
                0,
            ),
            datetime(
                2026,
                9,
                28,
                12,
                0,
            ),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            "balance_complaint",
            datetime(
                2026,
                9,
                29,
                12,
                0,
            ),
            datetime(
                2026,
                9,
                29,
                12,
                0,
            ),
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            "additional",
            datetime(
                2026,
                9,
                29,
                12,
                0,
            ),
            datetime(
                2026,
                9,
                29,
                12,
                0,
            ),
        ),
    ],
)
def test_determine_latest_refund_requested_at_returns_expected_datetime(
    paid_at,
    refund_source,
    latest_allowed_at,
    expect,
):
    result = determine_latest_refund_requested_at(
        paid_at=paid_at,
        refund_source=refund_source,
        latest_allowed_at=latest_allowed_at,
    )

    assert result == expect


@pytest.mark.parametrize(
    ("paid_at", "refund_source", "latest_allowed_at", "error"),
    [
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            "unknown",
            datetime(
                2026,
                9,
                29,
                12,
                0,
            ),
            "Unsupported refund_source: unknown",
        ),
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            "balance_complaint",
            datetime(
                2026,
                9,
                26,
                12,
                0,
            ),
            "latest_allowed_at must not be earlier than paid_at",
        ),
    ],
)
def test_determine_latest_refund_requested_at_rejects_invalid_input(
    paid_at, refund_source, latest_allowed_at, error
):
    with pytest.raises(ValueError, match=error):
        determine_latest_refund_requested_at(
            paid_at=paid_at,
            refund_source=refund_source,
            latest_allowed_at=latest_allowed_at,
        )


@pytest.mark.parametrize(
    ("payer_profile", "probability"),
    [("low", 0.01), ("middle", 0.03), ("high", 0.05)],
)
def test_additional_refund_preserves_seed_and_rng_consumption(
    payer_profile, probability
):
    rng = random.Random(42)
    replay_rng = random.Random(42)
    reference_rng = random.Random(42)

    results = [
        should_generate_additional_refund(payer_profile, rng) for _ in range(100)
    ]
    replay = [
        should_generate_additional_refund(payer_profile, replay_rng) for _ in range(100)
    ]
    expected = [reference_rng.random() < probability for _ in range(100)]

    assert results == replay == expected
    assert rng.getstate() == replay_rng.getstate() == reference_rng.getstate()


@pytest.mark.parametrize("duration_seconds", [0, 0.000001, 0.5, 172800])
def test_requested_at_preserves_seed_bounds_and_rng_consumption(duration_seconds):
    paid_at = datetime(2026, 9, 30, 23, 59, 59, 123456, tzinfo=GAME_TIMEZONE)
    latest_requested_at = paid_at + timedelta(seconds=duration_seconds)
    rng = random.Random(42)
    replay_rng = random.Random(42)
    reference_rng = random.Random(42)

    results = [
        generate_refund_requested_at(paid_at, latest_requested_at, rng)
        for _ in range(20)
    ]
    replay = [
        generate_refund_requested_at(paid_at, latest_requested_at, replay_rng)
        for _ in range(20)
    ]
    for _ in range(20):
        reference_rng.uniform(0, duration_seconds)

    assert results == replay
    assert all(paid_at <= result <= latest_requested_at for result in results)
    assert all(result.tzinfo is GAME_TIMEZONE for result in results)
    assert rng.getstate() == replay_rng.getstate() == reference_rng.getstate()


@pytest.mark.parametrize(
    ("paid_at", "latest_allowed_at", "expected"),
    [
        # 결제 당일의 분석 종료 시각이 다음 날 마감보다 우선한다.
        (
            datetime(2026, 10, 1, 12, tzinfo=GAME_TIMEZONE),
            datetime(2026, 10, 1, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
            datetime(2026, 10, 1, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
        ),
        # 자정 결제와 다음 날 마지막 마이크로초를 포함한다.
        (
            datetime(2026, 9, 27, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 29, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 28, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
        ),
        (
            datetime(2026, 9, 27, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 28, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 28, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
        ),
        # 월말·연말·윤일에도 24시간이 아닌 다음 달력 날짜의 끝을 사용한다.
        (
            datetime(2026, 9, 30, 12, tzinfo=GAME_TIMEZONE),
            datetime(2026, 10, 3, tzinfo=GAME_TIMEZONE),
            datetime(2026, 10, 1, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
        ),
        (
            datetime(2026, 12, 31, 12, tzinfo=GAME_TIMEZONE),
            datetime(2027, 1, 3, tzinfo=GAME_TIMEZONE),
            datetime(2027, 1, 1, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
        ),
        (
            datetime(2028, 2, 28, 12, tzinfo=GAME_TIMEZONE),
            datetime(2028, 3, 2, tzinfo=GAME_TIMEZONE),
            datetime(2028, 2, 29, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE),
        ),
    ],
)
def test_payment_error_deadline_uses_kst_calendar_boundary(
    paid_at, latest_allowed_at, expected
):
    result = determine_latest_refund_requested_at(
        paid_at, "payment_error", latest_allowed_at
    )

    assert result == expected
    assert result.tzinfo is GAME_TIMEZONE


@pytest.mark.parametrize(
    "refund_source", ["payment_error", "balance_complaint", "additional"]
)
def test_latest_requested_at_allows_payment_at_analysis_end(refund_source):
    paid_at = datetime(2026, 10, 1, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE)

    result = determine_latest_refund_requested_at(paid_at, refund_source, paid_at)

    assert result == paid_at


@pytest.mark.parametrize(
    "refund_source", ["payment_error", "balance_complaint", "additional"]
)
def test_latest_requested_at_rejects_upper_bound_one_microsecond_before_payment(
    refund_source,
):
    paid_at = datetime(2026, 10, 1, 12, tzinfo=GAME_TIMEZONE)

    with pytest.raises(ValueError) as error:
        determine_latest_refund_requested_at(
            paid_at, refund_source, paid_at - timedelta(microseconds=1)
        )

    assert str(error.value) == "latest_allowed_at must not be earlier than paid_at"


@pytest.mark.parametrize("refund_source", ["", "purchase_regret"])
def test_latest_requested_at_rejects_reason_used_as_source(refund_source):
    paid_at = datetime(2026, 10, 1, 12, tzinfo=GAME_TIMEZONE)

    with pytest.raises(ValueError) as error:
        determine_latest_refund_requested_at(paid_at, refund_source, paid_at)

    assert str(error.value) == f"Unsupported refund_source: {refund_source}"


@pytest.mark.parametrize(
    (
        "payment_status",
        "product_type",
        "product_code",
        "payer_profile",
        "refund_source",
        "expected",
    ),
    [
        ("succeeded", "diamond", "DIAMOND_MEDIUM", "high", "payment_error", True),
        ("succeeded", "starter_pack", "STARTER_PACK", "low", "additional", True),
        ("succeeded", "gacha_pack", "ADENA_GACHA_PACK", "high", "payment_error", False),
        (
            "cancelled",
            "gacha_pack",
            "ADENA_GACHA_PACK",
            "middle",
            "balance_complaint",
            False,
        ),
    ],
)
def test_refund_eligibility_covers_remaining_product_and_status_cases(
    payment_status, product_type, product_code, payer_profile, refund_source, expected
):
    assert (
        is_eligible_refund_payment(
            payment_status, product_type, product_code, payer_profile, refund_source
        )
        == expected
    )


def test_requested_at_rejects_negative_microsecond_without_consuming_rng():
    paid_at = datetime(2026, 10, 1, 12, tzinfo=GAME_TIMEZONE)
    rng = random.Random(42)
    state_before = rng.getstate()

    with pytest.raises(ValueError) as error:
        generate_refund_requested_at(paid_at, paid_at - timedelta(microseconds=1), rng)

    assert str(error.value) == "latest_requested_at must not be earlier than paid_at"
    assert rng.getstate() == state_before


@pytest.mark.parametrize(
    ("payment_amount_krw", "reserved_refund_amount_krw", "expected"),
    [
        (11900, 0, 11900),
        (11900, 4000, 7900),
        (11900, 11900, 0),
        (1, 0, 1),
    ],
)
def test_calculate_remaining_refundable_amount_returns_expected_amount(
    payment_amount_krw, reserved_refund_amount_krw, expected
):
    result = calculate_remaining_refundable_amount(
        payment_amount_krw=payment_amount_krw,
        reserved_refund_amount_krw=reserved_refund_amount_krw,
    )

    assert result == expected


@pytest.mark.parametrize(
    ("payment_amount_krw", "reserved_refund_amount_krw", "error"),
    [
        (0, 0, "payment_amount_krw must be positive"),
        (-100, 0, "payment_amount_krw must be positive"),
        (11900, -1, "reserved_refund_amount_krw must not be negative"),
        (11900, 12000, "reserved_refund_amount_krw exceeds payment_amount_krw"),
    ],
)
def test_calculate_remaining_refundable_amount_rejects_invalid_amount(
    payment_amount_krw, reserved_refund_amount_krw, error
):
    with pytest.raises(
        ValueError,
        match=error,
    ):
        calculate_remaining_refundable_amount(
            payment_amount_krw=payment_amount_krw,
            reserved_refund_amount_krw=reserved_refund_amount_krw,
        )


@pytest.mark.parametrize(
    (
        "remaining_refundable_amount_krw",
        "refund_percent",
        "expected",
    ),
    [
        (
            10000,
            100,
            10000,
        ),
        (
            10000,
            50,
            5000,
        ),
        (
            10000,
            25,
            2500,
        ),
        (
            10000,
            33,
            3300,
        ),
        (
            10,
            1,
            1,
        ),
    ],
)
def test_calculate_refund_requested_amount_returns_expected_amount(
    remaining_refundable_amount_krw,
    refund_percent,
    expected,
):
    result = calculate_refund_requested_amount(
        remaining_refundable_amount_krw=remaining_refundable_amount_krw,
        refund_percent=refund_percent,
    )

    assert result == expected


@pytest.mark.parametrize(
    ("remaining_refundable_amount_krw", "refund_percent", "error"),
    [
        (0, 100, "remaining_refundable_amount_krw must be positive"),
        (-1, 100, "remaining_refundable_amount_krw must be positive"),
        (10_000, 101, "refund_percent must be between 1 and 100"),
    ],
)
def test_calculate_refund_requested_amount_rejects_invalid_input(
    remaining_refundable_amount_krw,
    refund_percent,
    error,
):
    with pytest.raises(
        ValueError,
        match=error,
    ):
        calculate_refund_requested_amount(
            remaining_refundable_amount_krw=remaining_refundable_amount_krw,
            refund_percent=refund_percent,
        )


@pytest.mark.parametrize(
    ("refund_source", "random_probability", "random_value", "expected"),
    [
        ("payment_error", 0.0, 25, 100),
        ("balance_complaint", 0.0, 25, 100),
        ("balance_complaint", 0.69999, 50, 100),
        ("balance_complaint", 0.7, 25, 25),
        ("balance_complaint", 0.9999, 50, 50),
        ("additional", 0.0, 75, 100),
        ("additional", 0.7, 75, 75),
        ("additional", 0.9999, 25, 25),
    ],
)
def test_select_refund_percent_returns_expected_percent(
    refund_source,
    random_probability,
    random_value,
    expected,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = random_probability
    rng.choice.return_value = random_value

    result = select_refund_percent(
        refund_source=refund_source,
        rng=rng,
    )

    assert result == expected

    if refund_source == "payment_error":
        rng.random.assert_not_called()
        rng.choice.assert_not_called()

    elif expected == 100:
        rng.random.assert_called_once_with()
        rng.choice.assert_not_called()

    else:
        rng.random.assert_called_once_with()
        rng.choice.assert_called_once_with(REFUND_PARTIAL_REQUEST_PERCENTS)


@pytest.mark.parametrize(
    ("refund_source", "expected_error"),
    [
        ("unknown", "Unsupported refund_source: unknown"),
        ("purchase_regret", "Unsupported refund_source: purchase_regret"),
        ("", "Unsupported refund_source: "),
        ("payment", "Unsupported refund_source: payment"),
    ],
)
def test_select_refund_percent_rejects_invalid_source(
    refund_source,
    expected_error,
):
    rng = Mock(spec=random.Random)

    with pytest.raises(ValueError, match=expected_error):
        select_refund_percent(
            refund_source=refund_source,
            rng=rng,
        )

    rng.random.assert_not_called()
    rng.choice.assert_not_called()


@pytest.mark.parametrize(
    ("refund_source", "random_probability", "expected_calls"),
    [
        ("payment_error", 0.0, []),
        ("balance_complaint", 0.6999, [call.random()]),
        (
            "balance_complaint",
            0.7,
            [
                call.random(),
                call.choice(REFUND_PARTIAL_REQUEST_PERCENTS),
            ],
        ),
        ("additional", 0.0, [call.random()]),
        (
            "additional",
            0.7,
            [
                call.random(),
                call.choice(REFUND_PARTIAL_REQUEST_PERCENTS),
            ],
        ),
    ],
)
def test_select_refund_percent_uses_expected_rng_calls(
    refund_source,
    random_probability,
    expected_calls,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = random_probability
    rng.choice.return_value = 25

    select_refund_percent(
        refund_source=refund_source,
        rng=rng,
    )

    assert rng.mock_calls == expected_calls


@pytest.mark.parametrize(
    ("refund_source", "random_values", "expected_status"),
    [
        # 심사 대기 (15%)
        ("payment_error", [0.0], "requested"),
        ("payment_error", [0.14999], "requested"),
        ("payment_error", [0.15, 0.0], "approved"),
        # 결제 오류 (승인 90%)
        ("payment_error", [0.3, 0.89999], "approved"),
        ("payment_error", [0.3, 0.9], "rejected"),
        ("payment_error", [0.3, 0.99999], "rejected"),
        # 밸런스 불만 (승인 20%)
        ("balance_complaint", [0.1], "requested"),
        ("balance_complaint", [0.3, 0.0], "approved"),
        ("balance_complaint", [0.3, 0.19999], "approved"),
        ("balance_complaint", [0.3, 0.2], "rejected"),
        ("balance_complaint", [0.3, 0.99999], "rejected"),
        # 구매 후회 (승인 50%)
        ("additional", [0.1], "requested"),
        ("additional", [0.3, 0.0], "approved"),
        ("additional", [0.3, 0.49999], "approved"),
        ("additional", [0.3, 0.5], "rejected"),
        ("additional", [0.3, 0.99999], "rejected"),
    ],
)
def test_determine_refund_review_status_returns_expected_status(
    refund_source,
    random_values,
    expected_status,
):
    rng = Mock(spec=random.Random)
    rng.random.side_effect = random_values

    result = determine_refund_review_status(
        refund_source=refund_source,
        rng=rng,
    )

    assert result == expected_status

    if result == "requested":
        assert rng.random.call_count == 1
    else:
        assert rng.random.call_count == 2


def test_determine_refund_review_status_rejects_invalid_source():
    rng = Mock(spec=random.Random)

    with pytest.raises(ValueError, match="Unsupported refund_source: unknown"):
        determine_refund_review_status(
            refund_source="unknown",
            rng=rng,
        )

    rng.random.assert_not_called()


@pytest.mark.parametrize(
    ("review_status", "random_value", "expected"),
    [
        ("requested", 0, False),
        ("rejected", 0, False),
        ("approved", 0.0, True),
        ("approved", 0.89999, True),
        ("approved", 0.9, False),
        ("approved", 0.9999, False),
    ],
)
def test_should_complete_refund_returns_expected_result(
    review_status,
    random_value,
    expected,
):
    rng = Mock(spec=random.Random)
    rng.random.return_value = random_value

    result = should_complete_refund(
        review_status=review_status,
        rng=rng,
    )

    assert result == expected

    if review_status != "approved":
        rng.random.assert_not_called()
    else:
        assert rng.random.call_count == 1


@pytest.mark.parametrize("review_status", ["unknown", "completed", " "])
def test_should_complete_refund_rejects_invalid_status(
    review_status,
):
    rng = Mock(spec=random.Random)

    with pytest.raises(ValueError, match=f"Unsupported review_status: {review_status}"):
        should_complete_refund(
            review_status=review_status,
            rng=rng,
        )

    rng.random.assert_not_called()


@pytest.mark.parametrize(
    ("requested_at", "latest_allowed_at", "random_seconds", "expected"),
    [
        # 최소 지연 시간 1시간
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(
                2026,
                10,
                5,
                12,
                0,
                0,
            ),
            3600,
            datetime(
                2026,
                9,
                27,
                13,
                0,
                0,
            ),
        ),
        # 최대 지연 시간 72시간
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(
                2026,
                10,
                5,
                12,
                0,
                0,
            ),
            259_200,
            datetime(
                2026,
                9,
                30,
                12,
                0,
                0,
            ),
        ),
        # 중간 지연 시간 및 소수점 이하 초
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(
                2026,
                10,
                5,
                12,
                0,
                0,
            ),
            3600.5,
            datetime(2026, 9, 27, 13, 0, 0, microsecond=500_000),
        ),
        # 완료 예정 시각이 분석 종료 시각과 정확히 일치하는 경우
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(
                2026,
                9,
                27,
                13,
                0,
                0,
            ),
            3600,
            datetime(
                2026,
                9,
                27,
                13,
                0,
                0,
            ),
        ),
        # 완료 예정 시각이 분석 종료 시각을 초과해 None을 반환하는 경우
        (
            datetime(
                2026,
                9,
                27,
                12,
                0,
                0,
            ),
            datetime(
                2026,
                9,
                27,
                13,
                0,
                0,
            ),
            259_200,
            None,
        ),
    ],
)
def test_generate_refund_completed_at_returns_expected_datetime(
    requested_at, latest_allowed_at, random_seconds, expected
):
    rng = Mock(spec=random.Random)
    rng.uniform.return_value = random_seconds

    result = generate_refund_completed_at(
        requested_at=requested_at,
        latest_allowed_at=latest_allowed_at,
        rng=rng,
    )

    assert result == expected
    rng.uniform.assert_called_once_with(3600, 259_200)


def test_generate_refund_completed_at_rejects_invalid_range():
    requested_at = datetime(
        2026,
        9,
        27,
        12,
        0,
        0,
    )
    latest_allowed_at = datetime(
        2026,
        9,
        27,
        11,
        59,
        59,
    )

    rng = Mock(spec=random.Random)

    with pytest.raises(
        ValueError, match="latest_allowed_at must not be earlier than requested_at"
    ):
        generate_refund_completed_at(
            requested_at=requested_at,
            latest_allowed_at=latest_allowed_at,
            rng=rng,
        )

    rng.uniform.assert_not_called()


@pytest.mark.parametrize(
    (
        "granted_amount",
        "payment_amount_krw",
        "cumulative_completed_refund_amount_krw",
        "already_revoked_amount",
        "expected",
    ),
    [
        (1000, 10000, 10000, 0, 1000),  # 전액 환불
        (1000, 10000, 2500, 0, 250),  # 25% 부분 환불
        (1000, 10000, 5000, 0, 500),  # 50% 부분 환불
        (1000, 10000, 5000, 250, 250),  # 기존 회수량 차감
        (1000, 10000, 10000, 500, 500),  # 누적 전액 환불
        (7, 100, 33, 0, 2),  # 소수점 이하 버림
        (0, 10000, 5000, 0, 0),  # 지급 재화 0개
        (1000, 10000, 2500, 250, 0),  # 이미 목표량 회수
        (1000, 10000, 0, 0, 0),  # 완료된 환불 없음
    ],
)
def test_calculate_refund_revoke_amount_returns_expected_amount(
    granted_amount,
    payment_amount_krw,
    cumulative_completed_refund_amount_krw,
    already_revoked_amount,
    expected,
):
    result = calculate_refund_revoke_amount(
        granted_amount=granted_amount,
        payment_amount_krw=payment_amount_krw,
        cumulative_completed_refund_amount_krw=cumulative_completed_refund_amount_krw,
        already_revoked_amount=already_revoked_amount,
    )

    assert result == expected


@pytest.mark.parametrize(
    (
        "granted_amount",
        "payment_amount_krw",
        "cumulative_completed_refund_amount_krw",
        "already_revoked_amount",
        "error",
    ),
    [
        (-1, 10000, 0, 0, "granted_amount must not be negative"),
        (1000, 0, 0, 0, "payment_amount_krw must be positive"),
        (1000, -1, 0, 0, "payment_amount_krw must be positive"),
        (
            1000,
            10000,
            -1,
            0,
            "cumulative_completed_refund_amount_krw must be between 0 and payment_amount_krw",
        ),
        (
            1000,
            10000,
            10001,
            0,
            "cumulative_completed_refund_amount_krw must be between 0 and payment_amount_krw",
        ),
        (
            1000,
            10000,
            5000,
            -1,
            "already_revoked_amount must be between 0 and granted_amount",
        ),
        (
            1000,
            10000,
            5000,
            1001,
            "already_revoked_amount must be between 0 and granted_amount",
        ),
        (1000, 10000, 2500, 251, "already_revoked_amount exceeds target_revoke_amount"),
    ],
)
def test_calculate_refund_revoke_amount_rejects_invalid_input(
    granted_amount,
    payment_amount_krw,
    cumulative_completed_refund_amount_krw,
    already_revoked_amount,
    error,
):
    with pytest.raises(ValueError, match=error):
        calculate_refund_revoke_amount(
            granted_amount=granted_amount,
            payment_amount_krw=payment_amount_krw,
            cumulative_completed_refund_amount_krw=cumulative_completed_refund_amount_krw,
            already_revoked_amount=already_revoked_amount,
        )


@pytest.mark.parametrize(
    ("remaining_amount", "refund_percent", "expected"),
    [(101, 75, 75), (1, 25, 1), (999999999999999999, 75, 749999999999999999)],
)
def test_requested_amount_preserves_integer_rounding_and_minimum(
    remaining_amount, refund_percent, expected
):
    result = calculate_refund_requested_amount(remaining_amount, refund_percent)

    assert result == expected
    assert isinstance(result, int)
    assert 1 <= result <= remaining_amount


@pytest.mark.parametrize("refund_percent", [0, -1])
def test_requested_amount_rejects_nonpositive_percent(refund_percent):
    with pytest.raises(ValueError) as error:
        calculate_refund_requested_amount(100, refund_percent)

    assert str(error.value) == "refund_percent must be between 1 and 100"


@pytest.mark.parametrize("boundary_offset_us", [-1, 0, 1])
def test_completed_at_uses_inclusive_kst_analysis_boundary(boundary_offset_us):
    requested_at = datetime(2026, 10, 1, tzinfo=GAME_TIMEZONE)
    completed_at = requested_at + timedelta(hours=1)
    latest_allowed_at = completed_at + timedelta(microseconds=boundary_offset_us)
    rng = Mock(spec=random.Random)
    rng.uniform.return_value = 3600

    result = generate_refund_completed_at(requested_at, latest_allowed_at, rng)

    assert result == (None if boundary_offset_us < 0 else completed_at)
    if result is not None:
        assert result.tzinfo is GAME_TIMEZONE
    assert rng.mock_calls == [call.uniform(3600, 259200)]


def test_completed_at_with_no_remaining_time_still_consumes_one_draw():
    requested_at = datetime(2026, 10, 1, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE)
    rng = random.Random(42)
    reference_rng = random.Random(42)
    reference_rng.uniform(3600, 259200)

    assert generate_refund_completed_at(requested_at, requested_at, rng) is None
    assert rng.getstate() == reference_rng.getstate()


def test_completed_at_rejects_negative_microsecond_without_consuming_rng():
    requested_at = datetime(2026, 10, 1, tzinfo=GAME_TIMEZONE)
    rng = random.Random(42)
    state_before = rng.getstate()

    with pytest.raises(ValueError) as error:
        generate_refund_completed_at(
            requested_at, requested_at - timedelta(microseconds=1), rng
        )

    assert str(error.value) == "latest_allowed_at must not be earlier than requested_at"
    assert rng.getstate() == state_before


def test_cumulative_revoke_avoids_rounding_loss_and_duplicate_recovery():
    already_revoked = 0
    recovered = []
    checkpoints = [(25, 1), (50, 2), (75, 2), (100, 2)]
    for cumulative_completed, expected_increment in checkpoints:
        increment = calculate_refund_revoke_amount(
            7, 100, cumulative_completed, already_revoked
        )
        assert increment == expected_increment
        already_revoked += increment
        recovered.append(increment)
        assert (
            calculate_refund_revoke_amount(
                7, 100, cumulative_completed, already_revoked
            )
            == 0
        )
        assert already_revoked <= 7

    assert recovered == [1, 2, 2, 2]
    assert already_revoked == 7


@pytest.mark.parametrize(
    "refund_source", ["payment_error", "balance_complaint", "additional"]
)
def test_refund_policy_draws_replay_with_same_seed(refund_source):
    requested_at = datetime(2026, 9, 27, 12, tzinfo=GAME_TIMEZONE)
    latest_allowed_at = requested_at + timedelta(hours=72)
    first_rng = random.Random(42)
    second_rng = random.Random(42)
    first_results, second_results = [], []

    for rng, results in [(first_rng, first_results), (second_rng, second_results)]:
        for _ in range(30):
            percent = select_refund_percent(refund_source, rng)
            status = determine_refund_review_status(refund_source, rng)
            should_complete = should_complete_refund(status, rng)
            completed_at = (
                generate_refund_completed_at(requested_at, latest_allowed_at, rng)
                if should_complete
                else None
            )
            results.append((percent, status, should_complete, completed_at))

    assert first_results == second_results
    assert first_rng.getstate() == second_rng.getstate()


@pytest.mark.parametrize(
    ("user_payer_profiles", "choice_results", "expected", "expected_calls"),
    [
        # 기본 정상 선정
        (
            [
                (1, "non_payer"),
                (2, "low"),
                (3, "middle"),
                (4, "high"),
                (5, "low"),
                (6, "non_payer"),
                (7, "middle"),
                (8, "high"),
                (9, "low"),
                (10, "non_payer"),
            ],
            [7, 2],
            (2, 7),
            [
                call([3, 4, 7, 8]),
                call([2, 3, 4, 5, 8, 9]),
            ],
        ),
        # 입력 순서가 뒤섞여도 정렬된 후보 사용
        (
            [
                (9, "low"),
                (7, "middle"),
                (2, "low"),
                (8, "high"),
                (4, "high"),
                (3, "middle"),
                (5, "low"),
            ],
            [4, 9],
            (9, 4),
            [
                call([3, 4, 7, 8]),
                call([2, 3, 5, 7, 8, 9]),
            ],
        ),
        # 중복 사용자 ID 제거
        (
            [
                (4, "high"),
                (2, "low"),
                (4, "high"),
                (3, "middle"),
                (2, "low"),
                (3, "middle"),
                (5, "low"),
            ],
            [3, 4],
            (4, 3),
            [
                call([3, 4]),
                call([2, 4, 5]),
            ],
        ),
        # 유효한 사용자가 정확히 2명
        (
            [
                (2, "low"),
                (3, "middle"),
            ],
            [3, 2],
            (2, 3),
            [
                call([3]),
                call([2]),
            ],
        ),
    ],
)
def test_select_required_refund_target_user_ids_returns_expected_ids(
    user_payer_profiles,
    choice_results,
    expected,
    expected_calls,
):
    original_user_payer_profiles = user_payer_profiles.copy()
    rng = Mock(spec=random.Random)
    rng.choice.side_effect = choice_results

    result = select_required_refund_target_user_ids(
        user_payer_profiles=user_payer_profiles,
        rng=rng,
    )

    assert result == expected
    assert rng.choice.call_args_list == expected_calls
    assert user_payer_profiles == original_user_payer_profiles


@pytest.mark.parametrize(
    ("user_payer_profiles"),
    [
        [],
        [
            (1, "non_payer"),
            (2, "non_payer"),
            (3, "non_payer"),
            (4, "non_payer"),
            (5, "non_payer"),
        ],
        [
            (1, "low"),
            (2, "low"),
            (3, "low"),
            (4, "low"),
            (5, "low"),
        ],
        [
            (1, "middle"),
            (1, "middle"),
            (1, "middle"),
        ],
        [
            (1, "low"),
            (1, "low"),
            (1, "low"),
            (1, "low"),
            (1, "middle"),
        ],
    ],
)
def test_select_required_refund_target_user_ids_rejects_insufficient_users(
    user_payer_profiles,
):
    rng = Mock(spec=random.Random)

    with pytest.raises(
        ValueError, match="Insufficient eligible users for required refunds"
    ):
        select_required_refund_target_user_ids(
            user_payer_profiles=user_payer_profiles,
            rng=rng,
        )

    rng.choice.assert_not_called()


@pytest.mark.parametrize(
    (
        "payment_candidates",
        "payer_profile",
        "refund_source",
        "selected_payment_id",
        "expected_candidate_ids",
    ),
    [
        # payment_error: low 사용자, 중복 제거 및 정렬
        (
            [
                (105, "succeeded", "diamond", "DIAMOND_SMALL"),
                (102, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
                (101, "succeeded", "diamond", "DIAMOND_SMALL"),
                (104, "failed", "diamond", "DIAMOND_SMALL"),
                (105, "succeeded", "diamond", "DIAMOND_SMALL"),
            ],
            "low",
            "payment_error",
            101,
            [101, 105],
        ),
        # payment_error: high 사용자, 적격 결제 1개
        (
            [
                (101, "succeeded", "diamond", "DIAMOND_SMALL"),
                (102, "failed", "diamond", "DIAMOND_SMALL"),
                (103, "succeeded", "monthly_pass", "MONTHLY_PASS"),
            ],
            "high",
            "payment_error",
            101,
            [101],
        ),
        # balance_complaint: middle 사용자, 중복 제거 및 정렬
        (
            [
                (107, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
                (102, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
                (104, "failed", "gacha_pack", "ADENA_GACHA_PACK"),
                (101, "succeeded", "diamond", "DIAMOND_SMALL"),
                (102, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
            ],
            "middle",
            "balance_complaint",
            107,
            [102, 107],
        ),
        # balance_complaint: high 사용자, 적격 결제 1개
        (
            [
                (102, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
                (101, "succeeded", "diamond", "DIAMOND_SMALL"),
            ],
            "high",
            "balance_complaint",
            102,
            [102],
        ),
    ],
)
def test_select_required_refund_payment_id_returns_expected_id(
    payment_candidates,
    payer_profile,
    refund_source,
    selected_payment_id,
    expected_candidate_ids,
):
    rng = Mock(spec=random.Random)
    rng.choice.return_value = selected_payment_id

    original_candidates = payment_candidates.copy()

    result = select_required_refund_payment_id(
        payment_candidates=payment_candidates,
        payer_profile=payer_profile,
        refund_source=refund_source,
        rng=rng,
    )

    assert result == selected_payment_id
    assert payment_candidates == original_candidates
    rng.choice.assert_called_once_with(expected_candidate_ids)


@pytest.mark.parametrize(
    ("payment_candidates", "payer_profile", "refund_source"),
    [
        # 빈 결제 목록
        (
            [],
            "low",
            "payment_error",
        ),
        # 실패한 결제만 존재
        (
            [
                (101, "failed", "diamond", "DIAMOND_SMALL"),
                (102, "failed", "diamond", "DIAMOND_SMALL"),
            ],
            "low",
            "payment_error",
        ),
        # payment_error에 적합한 상품이 없음
        (
            [
                (101, "succeeded", "monthly_pass", "MONTHLY_PASS"),
                (102, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
            ],
            "middle",
            "payment_error",
        ),
        # balance_complaint에 적합한 상품이 없음
        (
            [
                (101, "succeeded", "diamond", "DIAMOND_SMALL"),
                (102, "succeeded", "monthly_pass", "MONTHLY_PASS"),
            ],
            "high",
            "balance_complaint",
        ),
        # low 사용자는 balance_complaint 대상이 아님
        (
            [
                (101, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
            ],
            "low",
            "balance_complaint",
        ),
        # non_payer는 환불 대상이 아님
        (
            [
                (101, "succeeded", "diamond", "DIAMOND_SMALL"),
            ],
            "non_payer",
            "payment_error",
        ),
    ],
)
def test_select_required_refund_payment_id_rejects_no_eligible_payment(
    payment_candidates, payer_profile, refund_source
):
    rng = Mock(spec=random.Random)

    with pytest.raises(ValueError, match="No eligible payment for required refund"):
        select_required_refund_payment_id(
            payment_candidates=payment_candidates,
            payer_profile=payer_profile,
            refund_source=refund_source,
            rng=rng,
        )

    rng.choice.assert_not_called()


@pytest.mark.parametrize(
    "refund_source",
    [
        "unknown",
        "additional",
        "purchase_regret",
        "",
        "PAYMENT_ERROR",
        "BALANCE_COMPLAINT",
    ],
)
def test_select_required_refund_payment_id_rejects_invalid_source(refund_source):
    payment_candidates = [
        (105, "succeeded", "diamond", "DIAMOND_MEDIUM"),
        (102, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
        (101, "succeeded", "diamond", "DIAMOND_SMALL"),
        (104, "failed", "diamond", "DIAMOND_SMALL"),
        (103, "succeeded", "monthly_pass", "MONTHLY_PASS"),
        (106, "cancelled", "gacha_pack", "ADENA_GACHA_PACK"),
        (105, "succeeded", "diamond", "DIAMOND_MEDIUM"),
        (107, "succeeded", "gacha_pack", "ADENA_GACHA_PACK"),
    ]
    payer_profile = "middle"

    rng = Mock(spec=random.Random)

    with pytest.raises(ValueError, match="Unsupported required refund_source"):
        select_required_refund_payment_id(
            payment_candidates=payment_candidates,
            payer_profile=payer_profile,
            refund_source=refund_source,
            rng=rng,
        )

    rng.choice.assert_not_called()


@pytest.fixture
def context():
    return RefundPaymentContext(
        user_id=6,
        payment_id=1,
        product_id=3,
        amount_krw=1200,
        paid_at=PAID_AT,
        payment_status="succeeded",
        product_type="diamond",
        product_code="DIAMOND_SMALL",
        payer_profile="low",
        granted_resources={"diamond": 120},
        reserved_refund_amount_krw=0,
        completed_refund_amount_krw=0,
        revoked_resources={},
    )


@pytest.fixture
def dependencies(monkeypatch):
    # 각 순수 함수가 반환할 값을 고정한다.
    return_values = {
        "is_eligible_refund_payment": True,
        "calculate_remaining_refundable_amount": 1200,
        "determine_latest_refund_requested_at": LATEST_REQUESTED_AT,
        "generate_refund_requested_at": REQUESTED_AT,
        "select_refund_percent": 100,
        "calculate_refund_requested_amount": 1200,
        "determine_refund_reason": "payment_error",
        "determine_refund_review_status": "approved",
        "should_complete_refund": True,
        "generate_refund_completed_at": COMPLETED_AT,
    }

    mocks = {}

    for function_name, return_value in return_values.items():
        mock = Mock(return_value=return_value)
        monkeypatch.setattr(refund_generator, function_name, mock)
        mocks[function_name] = mock

    return mocks


@pytest.mark.parametrize(
    (
        "review_status",
        "should_complete",
        "completed_at",
        "expected_completed_at",
    ),
    [
        ("approved", True, COMPLETED_AT, COMPLETED_AT),
        ("approved", True, None, None),
        ("approved", False, COMPLETED_AT, None),
        ("requested", True, COMPLETED_AT, None),
        ("rejected", True, COMPLETED_AT, None),
    ],
)
def test_prepare_refund_request_returns_expected_record(
    context,
    dependencies,
    review_status,
    should_complete,
    completed_at,
    expected_completed_at,
):
    # 심사 상태 및 완료 여부를 케이스별로 설정한다.
    dependencies["determine_refund_review_status"].return_value = review_status
    dependencies["should_complete_refund"].return_value = should_complete
    dependencies["generate_refund_completed_at"].return_value = completed_at

    rng = random.Random(42)

    result = refund_generator.prepare_refund_request(
        context=context,
        refund_source="payment_error",
        request_limit=REQUEST_LIMIT,
        completion_limit=COMPLETION_LIMIT,
        rng=rng,
    )

    # 최종 반환 객체와 필드 검증
    assert result == PreparedRefundRequest(
        user_id=6,
        payment_id=1,
        refund_source="payment_error",
        reason="payment_error",
        amount_krw=1200,
        requested_at=REQUESTED_AT,
        review_status=review_status,
        completion_candidate_at=expected_completed_at,
    )

    # 승인된 경우에만 완료 여부를 판단한다.
    if review_status == "approved":
        dependencies["should_complete_refund"].assert_called_once_with(
            review_status="approved",
            rng=rng,
        )
    else:
        dependencies["should_complete_refund"].assert_not_called()

    # 승인 + 완료 시도 성공 시에만 완료 시각을 생성한다.
    if review_status == "approved" and should_complete:
        dependencies["generate_refund_completed_at"].assert_called_once_with(
            requested_at=REQUESTED_AT,
            latest_allowed_at=COMPLETION_LIMIT,
            rng=rng,
        )
    else:
        dependencies["generate_refund_completed_at"].assert_not_called()


def test_prepare_refund_request_passes_correct_arguments(
    context,
    dependencies,
):
    rng = random.Random(42)

    refund_generator.prepare_refund_request(
        context=context,
        refund_source="payment_error",
        request_limit=REQUEST_LIMIT,
        completion_limit=COMPLETION_LIMIT,
        rng=rng,
    )

    # 실제 결제 Context를 적격성 검사에 전달하는지 확인
    dependencies["is_eligible_refund_payment"].assert_called_once_with(
        payment_status="succeeded",
        product_type="diamond",
        product_code="DIAMOND_SMALL",
        payer_profile="low",
        refund_source="payment_error",
    )

    # 기존 예약액을 차감하는지 확인
    dependencies["calculate_remaining_refundable_amount"].assert_called_once_with(
        payment_amount_krw=1200,
        reserved_refund_amount_krw=0,
    )

    # 환불 요청 상한과 완료 상한을 혼동하지 않는지 확인
    dependencies["determine_latest_refund_requested_at"].assert_called_once_with(
        paid_at=PAID_AT,
        refund_source="payment_error",
        latest_allowed_at=REQUEST_LIMIT,
    )

    dependencies["generate_refund_requested_at"].assert_called_once_with(
        paid_at=PAID_AT,
        latest_requested_at=LATEST_REQUESTED_AT,
        rng=rng,
    )

    dependencies["select_refund_percent"].assert_called_once_with(
        refund_source="payment_error",
        rng=rng,
    )

    dependencies["calculate_refund_requested_amount"].assert_called_once_with(
        remaining_refundable_amount_krw=1200,
        refund_percent=100,
    )

    dependencies["determine_refund_reason"].assert_called_once_with(
        refund_source="payment_error",
    )

    dependencies["determine_refund_review_status"].assert_called_once_with(
        refund_source="payment_error",
        rng=rng,
    )


def test_prepare_refund_request_rejects_ineligible_payment(
    context,
    dependencies,
):
    dependencies["is_eligible_refund_payment"].return_value = False

    with pytest.raises(ValueError, match="Payment is not eligible"):
        refund_generator.prepare_refund_request(
            context=context,
            refund_source="payment_error",
            request_limit=REQUEST_LIMIT,
            completion_limit=COMPLETION_LIMIT,
            rng=random.Random(42),
        )

    # 적격하지 않으면 이후 금액·시간 계산을 진행하지 않는다.
    dependencies["calculate_remaining_refundable_amount"].assert_not_called()
    dependencies["generate_refund_requested_at"].assert_not_called()


def test_prepare_refund_request_rejects_zero_remaining_amount(
    context,
    dependencies,
):
    dependencies["calculate_remaining_refundable_amount"].return_value = 0

    with pytest.raises(ValueError, match="No refundable amount remains"):
        refund_generator.prepare_refund_request(
            context=context,
            refund_source="payment_error",
            request_limit=REQUEST_LIMIT,
            completion_limit=COMPLETION_LIMIT,
            rng=random.Random(42),
        )

    # 남은 환불액이 없다면 요청 시각을 추첨하지 않는다.
    dependencies["generate_refund_requested_at"].assert_not_called()
    dependencies["select_refund_percent"].assert_not_called()


KST = timezone(timedelta(hours=9))


@pytest.fixture
def refund_context():
    return RefundPaymentContext(
        user_id=6,
        payment_id=15,
        product_id=3,
        amount_krw=1200,
        paid_at=datetime(2026, 9, 25, 10, 0, tzinfo=KST),
        payment_status="succeeded",
        product_type="diamond",
        product_code="DIAMOND_SMALL",
        payer_profile="low",
        granted_resources={"diamond": 120},
        reserved_refund_amount_krw=0,
        completed_refund_amount_krw=0,
        revoked_resources={},
    )


@pytest.mark.parametrize(
    (
        "granted_resources",
        "completed_refund_amount_krw",
        "revoked_resources",
        "refund_amount_krw",
        "expected",
    ),
    [
        # 최초 전액 환불
        (
            {"diamond": 120},
            0,
            {},
            1200,
            {"diamond": 120},
        ),
        # 최초 부분 환불: 300 / 1200 = 25%
        (
            {"diamond": 120},
            0,
            {},
            300,
            {"diamond": 30},
        ),
        # 두 번째 환불: 누적 900원, 기존 회수 30개
        (
            {"diamond": 120},
            300,
            {"diamond": 30},
            600,
            {"diamond": 60},
        ),
        # 마지막 환불: 누적 전액 환불
        (
            {"diamond": 120},
            900,
            {"diamond": 90},
            300,
            {"diamond": 30},
        ),
        # 여러 종류의 재화를 동시에 회수
        (
            {"diamond": 120, "gacha_ticket": 5},
            0,
            {},
            600,
            {"diamond": 60, "gacha_ticket": 2},
        ),
        # 소수점 버림: 5 * 300 // 1200 = 1
        (
            {"gacha_ticket": 5},
            0,
            {},
            300,
            {"gacha_ticket": 1},
        ),
        # 누적 환불에서 소수점 버림 및 기존 회수량 차감
        (
            {"gacha_ticket": 5},
            300,
            {"gacha_ticket": 1},
            300,
            {"gacha_ticket": 1},
        ),
        # 이번 회수량이 0인 재화는 반환하지 않음
        (
            {"diamond": 120, "gacha_ticket": 1},
            0,
            {},
            300,
            {"diamond": 30},
        ),
        # 모든 재화의 회수량이 0이면 빈 딕셔너리 반환
        (
            {"diamond": 1},
            0,
            {},
            100,
            {},
        ),
        # 지급 이력이 없는 결제
        (
            {},
            0,
            {},
            1200,
            {},
        ),
    ],
)
def test_calculate_refund_revoke_resources(
    refund_context,
    granted_resources,
    completed_refund_amount_krw,
    revoked_resources,
    refund_amount_krw,
    expected,
):
    context = replace(
        refund_context,
        granted_resources=granted_resources,
        completed_refund_amount_krw=completed_refund_amount_krw,
        revoked_resources=revoked_resources,
    )

    result = calculate_refund_revoke_resources(
        context=context,
        refund_amount_krw=refund_amount_krw,
    )

    assert result == expected


@pytest.mark.parametrize(
    (
        "context_overrides",
        "refund_amount_krw",
        "error_message",
    ),
    [
        # 환불 금액 0원
        (
            {},
            0,
            "Invalid refund amount",
        ),
        # 음수 환불 금액
        (
            {},
            -100,
            "Invalid refund amount",
        ),
        # 원본 결제 금액 0원
        (
            {"amount_krw": 0},
            600,
            "Invalid payment amount",
        ),
        # 원본 결제 금액 음수
        (
            {"amount_krw": -1200},
            600,
            "Invalid payment amount",
        ),
        # 최초 환불 금액이 결제 금액을 초과
        (
            {},
            1201,
            "Cumulative refund amount exceeds payment amount",
        ),
        # 기존 완료 환불액을 포함하면 원금 초과
        (
            {"completed_refund_amount_krw": 900},
            301,
            "Cumulative refund amount exceeds payment amount",
        ),
        # 기존 완료 환불액 음수
        (
            {"completed_refund_amount_krw": -100},
            300,
            "Invalid completed refund amount",
        ),
        # 기존 회수량이 목표 누적 회수량보다 많음
        (
            {
                "completed_refund_amount_krw": 300,
                "revoked_resources": {"diamond": 91},
            },
            600,
            "Already revoked resources exceed target",
        ),
    ],
)
def test_calculate_refund_revoke_resources_invalid_input(
    refund_context,
    context_overrides,
    refund_amount_krw,
    error_message,
):
    context = replace(
        refund_context,
        **context_overrides,
    )

    with pytest.raises(ValueError, match=error_message):
        calculate_refund_revoke_resources(
            context=context,
            refund_amount_krw=refund_amount_krw,
        )


def test_calculate_refund_revoke_resources_does_not_mutate_context(
    refund_context,
):
    granted = {"diamond": 120, "gacha_ticket": 5}
    revoked = {"diamond": 30, "gacha_ticket": 1}

    context = replace(
        refund_context,
        granted_resources=granted,
        completed_refund_amount_krw=300,
        revoked_resources=revoked,
    )

    result = calculate_refund_revoke_resources(
        context=context,
        refund_amount_krw=600,
    )

    assert result == {
        "diamond": 60,
        "gacha_ticket": 2,
    }

    # 원본 Mapping은 변경되지 않아야 한다.
    assert granted == {
        "diamond": 120,
        "gacha_ticket": 5,
    }
    assert revoked == {
        "diamond": 30,
        "gacha_ticket": 1,
    }
