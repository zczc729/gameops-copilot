"""결제 횟수·상품·시각·Session 선택과 record 검증, 입력 보존을 확인한다."""

import random
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import Mock, call

import pytest

from src.generation_config import GAME_TIMEZONE, PAYMENT_PRODUCT_TYPE_WEIGHTS
from src.generators import payment_generator
from src.generators.payment_generator import (
    determine_seven_day_payment_count,
    determine_period_payment_budget,
    filter_available_payment_products,
    filter_payment_products_by_release_time,
    generate_payment_provider_reference,
    generate_payment_record,
    generate_payment_time_in_session,
    generate_payment_times_for_period,
    select_payment_product_id,
    select_payment_product_type,
    select_payment_session,
)

AVAILABLE_PRODUCTS: list[dict[str, object]] = [
    {
        "product_id": 1,
        "product_code": "MONTHLY_PASS",
        "product_type": "monthly_pass",
    },
    {
        "product_id": 2,
        "product_code": "STARTER_PACK",
        "product_type": "starter_pack",
    },
    {
        "product_id": 3,
        "product_code": "DIAMOND_SMALL",
        "product_type": "diamond",
    },
    {
        "product_id": 4,
        "product_code": "DIAMOND_MEDIUM",
        "product_type": "diamond",
    },
    {
        "product_id": 5,
        "product_code": "ADENA_GACHA_PACK",
        "product_type": "gacha_pack",
    },
]


@pytest.mark.parametrize(
    ("payer_profile", "min_count", "max_count", "random_value"),
    [
        ("low", 1, 2, 1),
        ("middle", 2, 4, 3),
        ("high", 5, 7, 6),
    ],
)
def test_determine_seven_day_payment_count_returns_expected_count(
    payer_profile,
    min_count,
    max_count,
    random_value,
):
    rng = Mock(spec=random.Random)
    rng.randint.return_value = random_value

    result = determine_seven_day_payment_count(
        payer_profile=payer_profile,
        rng=rng,
    )

    assert result == random_value
    rng.randint.assert_called_once_with(min_count, max_count)


def test_determine_seven_day_payment_count_returns_zero_for_non_payer():
    rng = Mock(spec=random.Random)

    result = determine_seven_day_payment_count(
        payer_profile="non_payer",
        rng=rng,
    )

    assert result == 0
    rng.randint.assert_not_called()


def test_determine_seven_day_payment_count_rejects_invalid_profile():
    with pytest.raises(ValueError, match="Unsupported payer_profile: unknown"):
        determine_seven_day_payment_count(
            payer_profile="unknown", rng=random.Random(42)
        )


@pytest.mark.parametrize("payer_profile", ["non_payer", "low", "middle", "high"])
@pytest.mark.parametrize("seed", [0, 42, 2026])
def test_period_payment_budget_seven_days_preserves_result_calls_and_rng_state(
    payer_profile, seed,
):
    legacy_rng = random.Random(seed)
    period_rng = random.Random(seed)
    legacy_spy = Mock(wraps=legacy_rng, spec=random.Random)
    period_spy = Mock(wraps=period_rng, spec=random.Random)

    expected = determine_seven_day_payment_count(payer_profile, legacy_spy)

    assert determine_period_payment_budget(payer_profile, 7, period_spy) == expected
    assert period_spy.mock_calls == legacy_spy.mock_calls
    assert period_rng.getstate() == legacy_rng.getstate()


@pytest.mark.parametrize("day_count", [1, 7, 14, 30, 90])
def test_period_payment_budget_non_payer_does_not_consume_rng(day_count):
    rng = random.Random(42)
    before = rng.getstate()
    spy = Mock(wraps=rng, spec=random.Random)

    assert determine_period_payment_budget("non_payer", day_count, spy) == 0
    assert spy.mock_calls == []
    assert rng.getstate() == before


@pytest.mark.parametrize("payer_profile", ["non_payer", "low"])
@pytest.mark.parametrize("day_count", [0, -1, 7.0, 1.5, True, False, "30", None])
def test_period_payment_budget_rejects_invalid_days_before_rng(
    payer_profile, day_count,
):
    rng = random.Random(42)
    before = rng.getstate()
    spy = Mock(wraps=rng, spec=random.Random)

    with pytest.raises(ValueError, match="day_count must be a positive integer"):
        determine_period_payment_budget(payer_profile, day_count, spy)

    assert spy.mock_calls == []
    assert rng.getstate() == before


@pytest.mark.parametrize("day_count", [7, 30, 90])
def test_period_payment_budget_rejects_unknown_profile_without_rng(day_count):
    rng = random.Random(42)
    before = rng.getstate()
    spy = Mock(wraps=rng, spec=random.Random)

    with pytest.raises(ValueError, match="Unsupported payer_profile: unknown"):
        determine_period_payment_budget("unknown", day_count, spy)

    assert spy.mock_calls == []
    assert rng.getstate() == before


@pytest.mark.parametrize(
    ("payer_profile", "weekly_count", "day_count", "draw", "expected"),
    [
        ("low", 2, 30, 0.5, 9),    # 60/7 = 8 + 4/7 → 올림
        ("low", 2, 30, 0.6, 8),
        ("middle", 3, 90, 0.5, 39),  # 270/7 = 38 + 4/7 → 올림
        ("middle", 3, 90, 0.6, 38),
        ("low", 1, 1, 0.0, 1),
        ("low", 1, 1, 1 / 7, 0),  # 확률 경계는 올림 제외
        ("high", 7, 30, None, 30),
        ("high", 7, 90, None, 90),
        ("low", 2, 14, None, 4),
    ],
)
def test_period_payment_budget_scales_and_rounds_fraction_only(
    payer_profile, weekly_count, day_count, draw, expected,
):
    rng = Mock(spec=random.Random)
    rng.randint.return_value = weekly_count
    rng.random.return_value = draw

    result = determine_period_payment_budget(payer_profile, day_count, rng)

    assert type(result) is int
    assert result == expected
    limits = payment_generator.PAYMENT_COUNT_RANGES_7_DAYS[payer_profile]
    expected_calls = [call.randint(*limits)]
    if draw is not None:
        expected_calls.append(call.random())
    assert rng.mock_calls == expected_calls


@pytest.mark.parametrize("payer_profile", ["non_payer", "low", "middle", "high"])
@pytest.mark.parametrize("day_count", [1, 7, 30, 90])
def test_period_payment_budget_is_reproducible_and_preserves_inputs_and_config(
    payer_profile, day_count,
):
    from src import generation_config

    settings = {
        name: value for name, value in vars(generation_config).items()
        if name.isupper()
    }
    settings_before = deepcopy(settings)
    rng = random.Random(42)
    inputs = {"payer_profile": payer_profile, "day_count": day_count, "rng": rng}
    inputs_before = inputs.copy()
    repeat_rng = random.Random(42)

    result = determine_period_payment_budget(**inputs)

    assert result == determine_period_payment_budget(payer_profile, day_count, repeat_rng)
    assert rng.getstate() == repeat_rng.getstate()
    assert inputs == inputs_before
    assert all(inputs[key] is value for key, value in inputs_before.items())
    assert {
        name: value for name, value in vars(generation_config).items()
        if name.isupper()
    } == settings_before


@pytest.mark.parametrize(
    ("payer_profile", "available_product_types", "random_value"),
    [
        ("low", {"monthly_pass"}, "monthly_pass"),
        ("middle", {"monthly_pass", "starter_pack"}, "starter_pack"),
        ("high", {"monthly_pass", "starter_pack", "diamond", "gacha_pack"}, "diamond"),
    ],
)
def test_select_payment_product_type_uses_filtered_weights(
    payer_profile,
    available_product_types,
    random_value,
):
    rng = Mock(spec=random.Random)
    rng.choices.return_value = [random_value]

    result = select_payment_product_type(
        payer_profile=payer_profile,
        available_product_types=available_product_types,
        rng=rng,
    )

    weights = PAYMENT_PRODUCT_TYPE_WEIGHTS[payer_profile]

    expected_product_types = [key for key in weights if key in available_product_types]

    expected_weights = [weights[key] for key in expected_product_types]

    assert result == random_value

    rng.choices.assert_called_once_with(
        population=expected_product_types,
        weights=expected_weights,
        k=1,
    )


@pytest.mark.parametrize("payer_profile", ["unknown", "non_payer"])
def test_select_payment_product_type_rejects_invalid_profile(
    payer_profile,
):
    with pytest.raises(
        ValueError,
        match=f"Unsupported payer_profile: {payer_profile}",
    ):
        select_payment_product_type(
            payer_profile=payer_profile,
            available_product_types={
                "monthly_pass",
                "starter_pack",
                "diamond",
                "gacha_pack",
            },
            rng=random.Random(42),
        )


@pytest.mark.parametrize(
    "available_product_types",
    [set(), {"test1", "test2", "test3", "test4"}],
)
def test_select_payment_product_type_rejects_no_available_types(
    available_product_types,
):
    with pytest.raises(
        ValueError,
        match="No available payment product types for payer_profile: low",
    ):
        select_payment_product_type(
            payer_profile="low",
            available_product_types=available_product_types,
            rng=random.Random(42),
        )


def test_select_payment_product_type_with_real_rng():
    payer_profile = "low"
    available_product_types = {"monthly_pass", "starter_pack"}
    rng = random.Random(42)

    result = select_payment_product_type(
        payer_profile=payer_profile,
        available_product_types=available_product_types,
        rng=rng,
    )

    assert result in available_product_types


@pytest.mark.parametrize(
    ("payer_profile", "expected_product_ids", "expected_weights", "selected_id"),
    [
        ("low", [3], [1.0], 3),
        ("middle", [3, 4], [0.7, 0.3], 4),
        ("high", [3, 4], [0.2, 0.8], 4),
    ],
)
def test_select_payment_product_id_uses_diamond_weights(
    payer_profile,
    expected_product_ids,
    expected_weights,
    selected_id,
):
    rng = Mock(spec=random.Random)

    selected_product = next(
        product
        for product in AVAILABLE_PRODUCTS
        if product["product_id"] == selected_id
    )

    rng.choices.return_value = [selected_product]

    result = select_payment_product_id(
        payer_profile=payer_profile,
        product_type="diamond",
        available_products=AVAILABLE_PRODUCTS,
        rng=rng,
    )

    expected_products = [
        product
        for product in AVAILABLE_PRODUCTS
        if product["product_id"] in expected_product_ids
    ]

    assert result == selected_id

    rng.choices.assert_called_once_with(
        population=expected_products,
        weights=expected_weights,
        k=1,
    )


@pytest.mark.parametrize(
    ("payer_profile", "available_product_ids", "expected_weights", "expected_id"),
    [
        ("middle", [3], [0.7], 3),
        ("middle", [4], [0.3], 4),
        ("high", [4], [0.8], 4),
    ],
)
def test_select_payment_product_id_filters_unavailable_diamonds(
    payer_profile,
    available_product_ids,
    expected_weights,
    expected_id,
):
    rng = Mock(spec=random.Random)

    available_products = [
        product
        for product in AVAILABLE_PRODUCTS
        if product["product_id"] in available_product_ids
    ]

    rng.choices.return_value = [available_products[0]]

    result = select_payment_product_id(
        payer_profile=payer_profile,
        product_type="diamond",
        available_products=available_products,
        rng=rng,
    )

    assert result == expected_id

    rng.choices.assert_called_once_with(
        population=available_products,
        weights=expected_weights,
        k=1,
    )


@pytest.mark.parametrize(
    ("product_type", "expected_id"),
    [
        ("monthly_pass", 1),
        ("starter_pack", 2),
        ("gacha_pack", 5),
    ],
)
def test_select_payment_product_id_selects_non_diamond_product(
    product_type,
    expected_id,
):
    rng = Mock(spec=random.Random)

    result = select_payment_product_id(
        payer_profile="middle",
        product_type=product_type,
        available_products=AVAILABLE_PRODUCTS,
        rng=rng,
    )

    assert result == expected_id
    assert rng.mock_calls == []


@pytest.mark.parametrize(
    ("payer_profile", "product_type", "available_products", "expected_message"),
    [
        (
            "unknown",
            "diamond",
            AVAILABLE_PRODUCTS,
            "Unsupported payer_profile: unknown",
        ),
        (
            "non_payer",
            "diamond",
            AVAILABLE_PRODUCTS,
            "Unsupported payer_profile: non_payer",
        ),
        (
            "low",
            "diamond",
            [],
            "No available products for product_type: diamond",
        ),
        (
            "middle",
            "unknown",
            AVAILABLE_PRODUCTS,
            "No available products for product_type: unknown",
        ),
        (
            "low",
            "diamond",
            [AVAILABLE_PRODUCTS[3]],
            "No eligible diamond products for payer_profile: low",
        ),
        (
            "middle",
            "monthly_pass",
            [
                AVAILABLE_PRODUCTS[0],
                {**AVAILABLE_PRODUCTS[0], "product_id": 6},
            ],
            "Expected exactly one available product for product_type: monthly_pass",
        ),
    ],
)
def test_select_payment_product_id_rejects_invalid_input(
    payer_profile,
    product_type,
    available_products,
    expected_message,
):
    rng = Mock(spec=random.Random)

    with pytest.raises(ValueError, match=expected_message):
        select_payment_product_id(
            payer_profile=payer_profile,
            product_type=product_type,
            available_products=available_products,
            rng=rng,
        )

    assert rng.mock_calls == []


def test_select_payment_product_id_with_real_rng():
    rng = random.Random(42)

    result = select_payment_product_id(
        payer_profile="middle",
        product_type="diamond",
        available_products=AVAILABLE_PRODUCTS,
        rng=rng,
    )

    assert result in {3, 4}

    repeated_result = select_payment_product_id(
        payer_profile="middle",
        product_type="diamond",
        available_products=AVAILABLE_PRODUCTS,
        rng=random.Random(42),
    )

    assert result == repeated_result


@pytest.mark.parametrize(
    ("purchased_product_ids", "expect"),
    [
        (
            set(),
            [
                {
                    "product_id": 1,
                    "product_code": "MONTHLY_PASS",
                    "product_type": "monthly_pass",
                    "is_repeatable": False,
                },
                {
                    "product_id": 2,
                    "product_code": "STARTER_PACK",
                    "product_type": "starter_pack",
                    "is_repeatable": False,
                },
                {
                    "product_id": 3,
                    "product_code": "DIAMOND_SMALL",
                    "product_type": "diamond",
                    "is_repeatable": True,
                },
                {
                    "product_id": 4,
                    "product_code": "DIAMOND_MEDIUM",
                    "product_type": "diamond",
                    "is_repeatable": True,
                },
                {
                    "product_id": 5,
                    "product_code": "ADENA_GACHA_PACK",
                    "product_type": "gacha_pack",
                    "is_repeatable": True,
                },
            ],
        ),
        (
            {1, 2},
            [
                {
                    "product_id": 3,
                    "product_code": "DIAMOND_SMALL",
                    "product_type": "diamond",
                    "is_repeatable": True,
                },
                {
                    "product_id": 4,
                    "product_code": "DIAMOND_MEDIUM",
                    "product_type": "diamond",
                    "is_repeatable": True,
                },
                {
                    "product_id": 5,
                    "product_code": "ADENA_GACHA_PACK",
                    "product_type": "gacha_pack",
                    "is_repeatable": True,
                },
            ],
        ),
        (
            {3, 4, 5},
            [
                {
                    "product_id": 1,
                    "product_code": "MONTHLY_PASS",
                    "product_type": "monthly_pass",
                    "is_repeatable": False,
                },
                {
                    "product_id": 2,
                    "product_code": "STARTER_PACK",
                    "product_type": "starter_pack",
                    "is_repeatable": False,
                },
                {
                    "product_id": 3,
                    "product_code": "DIAMOND_SMALL",
                    "product_type": "diamond",
                    "is_repeatable": True,
                },
                {
                    "product_id": 4,
                    "product_code": "DIAMOND_MEDIUM",
                    "product_type": "diamond",
                    "is_repeatable": True,
                },
                {
                    "product_id": 5,
                    "product_code": "ADENA_GACHA_PACK",
                    "product_type": "gacha_pack",
                    "is_repeatable": True,
                },
            ],
        ),
    ],
)
def test_filter_available_payment_products(
    purchased_product_ids,
    expect,
):
    active_products: list[dict[str, object]] = [
        {
            "product_id": 1,
            "product_code": "MONTHLY_PASS",
            "product_type": "monthly_pass",
            "is_repeatable": False,
        },
        {
            "product_id": 2,
            "product_code": "STARTER_PACK",
            "product_type": "starter_pack",
            "is_repeatable": False,
        },
        {
            "product_id": 3,
            "product_code": "DIAMOND_SMALL",
            "product_type": "diamond",
            "is_repeatable": True,
        },
        {
            "product_id": 4,
            "product_code": "DIAMOND_MEDIUM",
            "product_type": "diamond",
            "is_repeatable": True,
        },
        {
            "product_id": 5,
            "product_code": "ADENA_GACHA_PACK",
            "product_type": "gacha_pack",
            "is_repeatable": True,
        },
    ]

    result = filter_available_payment_products(
        active_products=active_products,
        purchased_product_ids=purchased_product_ids,
    )

    assert result == expect


def test_filter_available_payment_products_does_not_modify_inputs():
    active_products: list[dict[str, object]] = [
        {
            "product_id": 1,
            "product_code": "MONTHLY_PASS",
            "product_type": "monthly_pass",
            "is_repeatable": False,
        },
        {
            "product_id": 2,
            "product_code": "STARTER_PACK",
            "product_type": "starter_pack",
            "is_repeatable": False,
        },
        {
            "product_id": 3,
            "product_code": "DIAMOND_SMALL",
            "product_type": "diamond",
            "is_repeatable": True,
        },
        {
            "product_id": 4,
            "product_code": "DIAMOND_MEDIUM",
            "product_type": "diamond",
            "is_repeatable": True,
        },
        {
            "product_id": 5,
            "product_code": "ADENA_GACHA_PACK",
            "product_type": "gacha_pack",
            "is_repeatable": True,
        },
    ]
    active_products_copy = deepcopy(active_products)

    purchased_product_ids = {1, 2, 3, 4, 5}
    purchased_product_ids_copy = deepcopy(purchased_product_ids)

    filter_available_payment_products(
        active_products=active_products,
        purchased_product_ids=purchased_product_ids,
    )

    assert active_products == active_products_copy
    assert purchased_product_ids == purchased_product_ids_copy


def test_generate_payment_record_returns_expected_record():
    user_id = 1
    product_id = 101
    amount_krw = 10_000
    paid_at = datetime(2026, 9, 27, 12, 0, 0, tzinfo=GAME_TIMEZONE)
    provider_reference = "test"

    result = generate_payment_record(
        user_id=user_id,
        product_id=product_id,
        amount_krw=amount_krw,
        paid_at=paid_at,
        provider_reference=provider_reference,
    )

    assert result["user_id"] == user_id
    assert result["product_id"] == product_id
    assert result["amount_krw"] == amount_krw
    assert result["paid_at"] == paid_at
    assert result["provider_reference"] == provider_reference
    assert result["status"] == "succeeded"


@pytest.mark.parametrize(
    ("user_id", "product_id", "amount_krw", "error"),
    [
        (0, 101, 10_000, "user_id and product_id must be positive"),
        (1, -1, 10_000, "user_id and product_id must be positive"),
        (1, 101, -10_000, "amount_krw must be positive"),
        (1, 0, 10_000, "user_id and product_id must be positive"),
        (1, 101, 0, "amount_krw must be positive"),
    ],
)
def test_generate_payment_record_rejects_invalid_numbers(
    user_id,
    product_id,
    amount_krw,
    error,
):
    with pytest.raises(ValueError, match=error):
        generate_payment_record(
            user_id=user_id,
            product_id=product_id,
            amount_krw=amount_krw,
            paid_at=datetime(2026, 9, 27, 12, 0, 0, tzinfo=GAME_TIMEZONE),
            provider_reference="test",
        )


@pytest.mark.parametrize("provider_reference", ["", " " * 101, "t" * 101])
def test_generate_payment_record_rejects_invalid_provider_reference(provider_reference):
    with pytest.raises(
        ValueError,
        match="provider_reference must be non-empty and at most 100 characters",
    ):
        generate_payment_record(
            user_id=1,
            product_id=101,
            amount_krw=10_000,
            paid_at=datetime(2026, 9, 27, 12, 0, 0, tzinfo=GAME_TIMEZONE),
            provider_reference=provider_reference,
        )


@pytest.mark.parametrize(
    "paid_at",
    [
        datetime.now(),
        datetime(2026, 9, 27, 12, 0, 0),
    ],
)
def test_generate_payment_record_rejects_naive_datetime(
    paid_at,
):
    with pytest.raises(
        ValueError,
        match="paid_at must be a timezone-aware datetime",
    ):
        generate_payment_record(
            user_id=1,
            product_id=101,
            amount_krw=10_000,
            paid_at=paid_at,
            provider_reference="test",
        )


def test_generate_payment_time_in_session():
    session_start = datetime(
        2026,
        9,
        27,
        12,
        0,
        0,
    )
    session_end = datetime(2026, 9, 27, 12, 1, 0, 0)
    rng = Mock(spec=random.Random)
    rng.uniform.return_value = 30

    result = generate_payment_time_in_session(
        session_start=session_start,
        session_end=session_end,
        rng=rng,
    )

    assert result == datetime(2026, 9, 27, 12, 0, 30)
    rng.uniform.assert_called_once_with(0, 60)


@pytest.mark.parametrize(
    ("session_start", "session_end"),
    [
        (datetime(2026, 9, 27, 12, 0, 0), datetime(2026, 9, 27, 12, 0, 0)),
        (datetime(2026, 9, 27, 12, 0, 0), datetime(2026, 7, 29, 12, 0, 0)),
    ],
)
def test_generate_payment_time_in_session_rejects_invalid_range(
    session_start,
    session_end,
):
    with pytest.raises(
        ValueError, match="session_end must be later than session_start"
    ):
        generate_payment_time_in_session(
            session_start=session_start, session_end=session_end, rng=random.Random(42)
        )


def test_generate_payment_time_in_session_stays_within_session():
    session_start = datetime(
        2026,
        9,
        27,
        12,
        0,
        0,
    )
    session_end = datetime(2026, 9, 27, 12, 1, 0, 0)
    rng = random.Random(42)

    result = generate_payment_time_in_session(
        session_start=session_start,
        session_end=session_end,
        rng=rng,
    )

    assert session_start <= result <= session_end


def test_select_payment_session():
    session_timings = [
        (
            datetime(2026, 9, 27, 12, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 27, 12, 30, tzinfo=GAME_TIMEZONE),
            1,
        ),
        (
            datetime(2026, 9, 28, 15, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 28, 15, 45, tzinfo=GAME_TIMEZONE),
            2,
        ),
        (
            datetime(2026, 9, 29, 20, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 29, 21, 0, tzinfo=GAME_TIMEZONE),
            3,
        ),
    ]
    rng = Mock(spec=random.Random)
    rng.choice.return_value = session_timings[1]

    result = select_payment_session(
        session_timings=session_timings,
        rng=rng,
    )

    assert result == session_timings[1]
    rng.choice.assert_called_once_with(session_timings)


def test_select_payment_session_rejects_empty_sessions():
    with pytest.raises(ValueError, match="session_timings must not be empty"):
        select_payment_session(session_timings=[], rng=random.Random(42))


def test_select_payment_session_allows_repeated_selection():
    session_timings = [
        (
            datetime(2026, 9, 27, 12, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 27, 12, 30, tzinfo=GAME_TIMEZONE),
            1,
        ),
        (
            datetime(2026, 9, 28, 15, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 28, 15, 45, tzinfo=GAME_TIMEZONE),
            2,
        ),
        (
            datetime(2026, 9, 29, 20, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 29, 21, 0, tzinfo=GAME_TIMEZONE),
            3,
        ),
    ]
    session_timings_copy = deepcopy(session_timings)
    rng = Mock(spec=random.Random)
    rng.choice.return_value = session_timings[0]

    results = [
        select_payment_session(
            session_timings=session_timings,
            rng=rng,
        )
        for _ in range(3)
    ]

    assert results == [session_timings[0]] * 3
    assert rng.choice.call_count == 3
    assert session_timings == session_timings_copy


SESSION_TIMINGS = [
    (
        datetime(2026, 9, 27, 12, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 27, 12, 30, tzinfo=GAME_TIMEZONE),
        1,
    ),
    (
        datetime(2026, 9, 28, 15, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 28, 15, 45, tzinfo=GAME_TIMEZONE),
        2,
    ),
    (
        datetime(2026, 9, 29, 20, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 29, 21, 0, tzinfo=GAME_TIMEZONE),
        3,
    ),
]


def test_generate_payment_times_for_period(
    monkeypatch,
):
    payment_count = 3
    session_timings = SESSION_TIMINGS.copy()
    selected_sessions = iter(
        [
            SESSION_TIMINGS[2],
            SESSION_TIMINGS[0],
            SESSION_TIMINGS[1],
        ]
    )
    rng = Mock(spec=random.Random)

    def fake_select_payment_session(
        session_timings,
        rng,
    ):
        return next(selected_sessions)

    monkeypatch.setattr(
        payment_generator,
        "select_payment_session",
        fake_select_payment_session,
    )

    rng.uniform.side_effect = [30, 60, 90]

    result = generate_payment_times_for_period(
        payment_count=payment_count,
        session_timings=session_timings,
        rng=rng,
    )

    expected = [
        (datetime(2026, 9, 27, 12, 1, tzinfo=GAME_TIMEZONE), 1),
        (datetime(2026, 9, 28, 15, 1, 30, tzinfo=GAME_TIMEZONE), 2),
        (datetime(2026, 9, 29, 20, 0, 30, tzinfo=GAME_TIMEZONE), 3),
    ]

    assert result == expected


def test_generate_payment_times_for_period_zero_count():
    payment_count = 0
    session_timings = []
    rng = Mock(spec=random.Random)

    result = generate_payment_times_for_period(
        payment_count=payment_count,
        session_timings=session_timings,
        rng=rng,
    )

    assert result == []
    rng.choice.assert_not_called()
    rng.uniform.assert_not_called()


@pytest.mark.parametrize(
    ("payment_count", "session_timings", "error"),
    [
        (-1, SESSION_TIMINGS, "payment_count must be non-negative"),
        (3, [], "session_timings must not be empty when payment_count is positive"),
    ],
)
def test_generate_payment_times_for_period_rejects_invalid_inputs(
    payment_count,
    session_timings,
    error,
):
    with pytest.raises(
        ValueError,
        match=error,
    ):
        generate_payment_times_for_period(
            payment_count=payment_count,
            session_timings=session_timings,
            rng=random.Random(42),
        )


def test_generate_payment_times_for_period_allows_repeated_sessions():
    payment_count = 3
    session_timings = [SESSION_TIMINGS[0]]
    rng = random.Random(42)

    result = generate_payment_times_for_period(
        payment_count=payment_count,
        session_timings=session_timings,
        rng=rng,
    )

    assert len(result) == 3
    assert all(
        session_timings[0][0] <= payment_time <= session_timings[0][1]
        for payment_time, session_id in result
    )
    assert {session_id for _, session_id in result} == {1}


def test_generate_payment_provider_reference():
    user_id = 1
    paid_at = datetime(2026, 9, 27, 12, 0, 0, tzinfo=GAME_TIMEZONE)
    payment_sequence = 100

    result = generate_payment_provider_reference(
        user_id=user_id,
        paid_at=paid_at,
        payment_sequence=payment_sequence,
    )

    assert result == "gameops-1-20260927T120000000000-100"


@pytest.mark.parametrize(
    ("user_id", "payment_sequence", "error"),
    [
        (0, 100, "user_id must be positive"),
        (1, -1, "payment_sequence must be at least 1"),
    ],
)
def test_generate_payment_provider_reference_rejects_invalid_inputs(
    user_id, payment_sequence, error
):
    with pytest.raises(ValueError, match=error):
        generate_payment_provider_reference(
            user_id=user_id,
            paid_at=datetime(2026, 9, 27, 12, 0, 0, tzinfo=GAME_TIMEZONE),
            payment_sequence=payment_sequence,
        )


def test_generate_payment_provider_reference_distinguishes_payment_sequences():
    user_id = 1
    paid_at = datetime(2026, 9, 27, 12, 0, 0, tzinfo=GAME_TIMEZONE)
    payment_sequence_1 = 101
    payment_sequence_2 = 102

    result1 = generate_payment_provider_reference(
        user_id=user_id,
        paid_at=paid_at,
        payment_sequence=payment_sequence_1,
    )

    result2 = generate_payment_provider_reference(
        user_id=user_id,
        paid_at=paid_at,
        payment_sequence=payment_sequence_2,
    )

    assert result1 == "gameops-1-20260927T120000000000-101"
    assert result2 == "gameops-1-20260927T120000000000-102"


def test_generate_payment_provider_reference_converts_to_kst():
    user_id = 1
    paid_at = datetime(2026, 9, 27, 3, 0, 0, tzinfo=timezone.utc)
    payment_sequence = 100

    result = generate_payment_provider_reference(
        user_id=user_id,
        paid_at=paid_at,
        payment_sequence=payment_sequence,
    )

    assert result == "gameops-1-20260927T120000000000-100"



AVAILABLE_PRODUCTS_for_filter_payment_products_by_release_time = [
    {
        "product_id": 1,
        "product_code": "MONTHLY_PASS",
        "product_type": "monthly_pass",
        "is_repeatable": False,
        "is_active": True,
    },
    {
        "product_id": 3,
        "product_code": "DIAMOND_SMALL",
        "product_type": "diamond",
        "is_repeatable": True,
        "is_active": True,
    },
    {
        "product_id": 5,
        "product_code": "ADENA_GACHA_PACK",
        "product_type": "gacha_pack",
        "is_repeatable": True,
        "is_active": True,
    },
]


@pytest.mark.parametrize(
    ("paid_at", "expect"),
    [
        (
            datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
            AVAILABLE_PRODUCTS_for_filter_payment_products_by_release_time[:2],
        ),
        (
            datetime(2026, 9, 26, 10, 0, tzinfo=GAME_TIMEZONE),
            AVAILABLE_PRODUCTS_for_filter_payment_products_by_release_time,
        ),
        (
            datetime(2026, 9, 27, 10, 0, tzinfo=GAME_TIMEZONE),
            AVAILABLE_PRODUCTS_for_filter_payment_products_by_release_time,
        ),
    ],
)
def test_filter_payment_products_by_release_time(
    paid_at,
    expect,
):
    available_products = (
        AVAILABLE_PRODUCTS_for_filter_payment_products_by_release_time.copy()
    )

    result = filter_payment_products_by_release_time(
        available_products=available_products,
        paid_at=paid_at,
    )

    assert result == expect


def test_filter_payment_products_by_release_time_does_not_modify_inputs():
    availbale_products = deepcopy(
        AVAILABLE_PRODUCTS_for_filter_payment_products_by_release_time
    )

    filter_payment_products_by_release_time(
        available_products=availbale_products,
        paid_at=datetime(2026, 9, 3, 12, 0, 0, tzinfo=GAME_TIMEZONE),
    )

    assert (
        availbale_products
        == AVAILABLE_PRODUCTS_for_filter_payment_products_by_release_time
    )


def test_filter_payment_products_by_release_time_empty_products():
    paid_at = datetime(2026, 9, 27, 12, 0, 0, tzinfo=GAME_TIMEZONE)

    result = filter_payment_products_by_release_time(
        available_products=[],
        paid_at=paid_at,
    )

    assert result == []
