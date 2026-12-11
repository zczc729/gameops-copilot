"""미저장 결제 준비의 상품 예약, 확정 값, Connection/RNG 계약을 검증한다."""

import random
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import (
    GAME_TIMEZONE,
    PAYMENT_DIAMOND_PRODUCT_WEIGHTS,
    PAYMENT_PRODUCT_AVAILABLE_FROM,
    PAYMENT_PRODUCT_TYPE_WEIGHTS,
)
from src.generators.payment_generator import (
    filter_available_payment_products,
    filter_payment_products_by_release_time,
    generate_payment_provider_reference,
    select_payment_product_id,
    select_payment_product_type,
)
from src.models.payment_models import PreparedPaymentRecord
from src.services import payment_service as service

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
END = START + timedelta(hours=1)


def make_product(product_id=2, product_type="starter_pack", repeatable=False):
    return dict(
        product_id=product_id,
        product_code={2: "STARTER_PACK", 3: "DIAMOND_SMALL", 5: "ADENA_GACHA_PACK"}[product_id],
        product_type=product_type,
        price_krw=4900 if product_id == 2 else 1200,
        grant_diamonds=100,
        grant_gold=100000,
        grant_material=1200,
        grant_tickets=10,
        is_active=True,
        is_repeatable=repeatable,
    )


@pytest.fixture
def context():
    connection = Mock(spec=Connection)
    with ExitStack() as stack:
        mocks = {
            name: stack.enter_context(patch.object(service, name))
            for name in (
                "fetch_user_payment_session_timings",
                "fetch_active_payment_products",
                "fetch_user_successfully_purchased_product_ids",
                "insert_payment",
                "insert_payment_grant_resource_transactions",
                "fetch_payment_product_price",
                "fetch_payment_product_grants",
                "fetch_latest_payment_grant_resource_time",
            )
        }
        mocks["fetch_user_payment_session_timings"].return_value = [(START, END, 7)]
        mocks["fetch_active_payment_products"].return_value = [make_product()]
        mocks["fetch_user_successfully_purchased_product_ids"].return_value = set()
        value = SimpleNamespace(connection=connection, mocks=mocks)
        yield value
        for name in (
            "insert_payment", "insert_payment_grant_resource_transactions",
            "fetch_payment_product_price", "fetch_payment_product_grants",
            "fetch_latest_payment_grant_resource_time",
        ):
            mocks[name].assert_not_called()
        # Repository를 mock한 테스트에서도 Service의 직접 SQL/transaction 관리를 막는다.
        assert connection.mock_calls == []


def prepare(context, times=None, rng=None, start=1):
    return service.prepare_payment_records_with_connection(
        connection=context.connection,
        user_id=42,
        payer_profile="middle",
        payment_times=[(START, 7)] if times is None else times,
        payment_sequence_start=start,
        rng=random.Random(11) if rng is None else rng,
    )


def test_single_preparation_fixes_all_values_and_shares_connection(context):
    rng = Mock(spec=random.Random, wraps=random.Random(11))
    records = prepare(context, rng=rng, start=9)
    assert len(records) == 1
    record = records[0]
    assert isinstance(record, PreparedPaymentRecord)
    assert asdict(record) == dict(
        user_id=42, session_id=7, paid_at=START, payment_sequence=9,
        product_id=2, amount_krw=4900,
        provider_reference=generate_payment_provider_reference(42, START, 9),
        grant_diamonds=100, grant_gold=100000, grant_material=1200, grant_tickets=10,
    )
    context.mocks["fetch_user_payment_session_timings"].assert_called_once_with(
        connection=context.connection, user_id=42, session_ids=[7],
    )
    context.mocks["fetch_active_payment_products"].assert_called_once_with(
        connection=context.connection,
    )
    context.mocks["fetch_user_successfully_purchased_product_ids"].assert_called_once_with(
        connection=context.connection, user_id=42,
    )
    assert rng.mock_calls == [call.choices(
        population=["starter_pack"], weights=[0.15], k=1,
    )]
    with pytest.raises(FrozenInstanceError):
        record.grant_gold = 0
    # 카탈로그나 변환한 dict를 변경해도 반환된 확정 값은 달라지지 않는다.
    context.mocks["fetch_active_payment_products"].return_value[0]["grant_gold"] = 0
    copied = asdict(record)
    copied["grant_gold"] = 1
    assert record.grant_gold == 100000
    assert not hasattr(record, "status") and not hasattr(record, "payment_id")


def test_repeatable_product_can_be_prepared_multiple_times_at_same_time(context):
    product = make_product(3, "diamond", True)
    context.mocks["fetch_active_payment_products"].return_value = [product]
    # 이미 성공 구매한 반복 상품도 선택할 수 있다.
    context.mocks["fetch_user_successfully_purchased_product_ids"].return_value = {3}
    rng = Mock(spec=random.Random, wraps=random.Random(11))
    records = prepare(context, [(START, 7)] * 3, rng=rng, start=10)
    assert [record.product_id for record in records] == [3, 3, 3]
    assert [record.payment_sequence for record in records] == [10, 11, 12]
    assert len({record.provider_reference for record in records}) == 3
    assert len(rng.mock_calls) == 6  # 매 결제 유형 1회 + diamond 선택 1회.
    context.mocks["fetch_user_payment_session_timings"].assert_called_once_with(
        connection=context.connection, user_id=42, session_ids=[7],
    )


def test_nonrepeatable_product_is_reserved_only_within_preparation(context):
    products = [make_product(), make_product(3, "diamond", True)]
    purchased = set()
    context.mocks["fetch_active_payment_products"].return_value = products
    context.mocks["fetch_user_successfully_purchased_product_ids"].return_value = purchased
    originals = deepcopy(products)
    # middle/seed=1은 첫 유형으로 starter_pack을 고른다.
    records = prepare(context, [(START, 7), (END, 7)], rng=random.Random(1))
    assert [record.product_id for record in records] == [2, 3]
    assert products == originals
    assert purchased == set()


def test_successful_history_excludes_nonrepeatable_product(context):
    context.mocks["fetch_active_payment_products"].return_value = [
        make_product(), make_product(3, "diamond", True),
    ]
    purchased = {2}
    context.mocks["fetch_user_successfully_purchased_product_ids"].return_value = purchased
    assert prepare(context)[0].product_id == 3
    assert purchased == {2}


def test_cancelled_record_leaves_no_reservation_and_sequence_is_not_reused(context):
    cancelled = prepare(context, start=12)
    # 동일 시각의 후속 기회도 취소된 순번을 건너뛰어야 참조값이 겹치지 않는다.
    next_records = prepare(context, start=13)
    assert cancelled[0].product_id == next_records[0].product_id == 2
    assert cancelled[0].provider_reference != next_records[0].provider_reference
    assert context.mocks["fetch_user_successfully_purchased_product_ids"].call_count == 2


def test_times_are_stably_sorted_across_sessions_without_mutating_input(context):
    context.mocks["fetch_user_payment_session_timings"].return_value = [
        (START, END, 7), (START, END, 8),
    ]
    context.mocks["fetch_active_payment_products"].return_value = [make_product(3, "diamond", True)]
    times = [(END, 8), (START, 7), (START, 8)]
    original = times.copy()
    records = prepare(context, times, start=20)
    assert [(r.paid_at, r.session_id) for r in records] == [(START, 7), (START, 8), (END, 8)]
    assert [r.payment_sequence for r in records] == [20, 21, 22]
    assert times == original
    context.mocks["fetch_user_payment_session_timings"].assert_called_once_with(
        connection=context.connection, user_id=42, session_ids=[7, 8],
    )


@pytest.mark.parametrize("offset,available", [(-1, False), (0, True), (1, True)])
def test_release_time_boundary(context, offset, available):
    release = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"]
    context.mocks["fetch_user_payment_session_timings"].return_value = [
        (release - timedelta(minutes=1), release + timedelta(minutes=1), 7),
    ]
    context.mocks["fetch_active_payment_products"].return_value = [make_product(5, "gacha_pack", True)]
    rng = random.Random(11)
    before = rng.getstate()
    times = [(release + timedelta(microseconds=offset), 7)]
    if available:
        assert prepare(context, times, rng=rng)[0].product_id == 5
    else:
        with pytest.raises(ValueError, match="No available payment product types"):
            prepare(context, times, rng=rng)
        assert rng.getstate() == before


def test_replay_matches_sequential_existing_selection_and_rng_order(context):
    products = [make_product(), make_product(3, "diamond", True)]
    context.mocks["fetch_active_payment_products"].return_value = products
    times = [(END, 7), (START, 7), (START + timedelta(minutes=3), 7)]
    rng = random.Random(1)
    replay_rng = random.Random(1)
    first = prepare(context, times, rng=rng)
    second = prepare(context, times, rng=replay_rng)
    assert first == second
    assert rng.getstate() == replay_rng.getstate()

    legacy_rng = random.Random(1)
    history = context.mocks["fetch_user_successfully_purchased_product_ids"].return_value
    selected = []
    for at, _ in sorted(times):
        product_id = service.select_payment_product_for_user(
            context.connection, 42, "middle", at, legacy_rng,
        )
        selected.append(product_id)
        if product_id == 2:
            history.add(product_id)  # 실제 저장 시 DB 이력이 늘어나는 것을 모사한다.
    assert [record.product_id for record in first] == selected
    assert rng.getstate() == legacy_rng.getstate()


@pytest.mark.parametrize("payer_profile", ["non_payer", "low", "middle", "high"])
def test_empty_plan_has_no_queries_or_rng(context, payer_profile):
    rng = Mock(spec=random.Random)
    assert service.prepare_payment_records_with_connection(
        context.connection, 42, payer_profile, [], 1, rng,
    ) == []
    assert rng.mock_calls == []
    assert all(mock.call_count == 0 for mock in context.mocks.values())


@pytest.mark.parametrize("payer_profile", ["non_payer", "unknown"])
def test_nonempty_unsupported_profile_is_not_silently_converted(context, payer_profile):
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError, match="Unsupported payer_profile"):
        service.prepare_payment_records_with_connection(
            context.connection, 42, payer_profile, [(START, 7)], 1, rng,
        )
    assert rng.mock_calls == []


@pytest.mark.parametrize("argument,value", [
    ("user_id", 0), ("user_id", -1), ("user_id", True), ("user_id", 1.5),
    ("payment_sequence_start", 0), ("payment_sequence_start", -1),
    ("payment_sequence_start", True), ("payment_sequence_start", 1.5),
    ("payment_times", [(START.replace(tzinfo=None), 7)]),
    ("payment_times", [(None, 7)]), ("payment_times", [(START, None)]),
    ("payment_times", [(START, 0)]), ("payment_times", [(START, True)]),
])
def test_invalid_input_is_rejected_before_queries_or_rng(context, argument, value):
    kwargs = dict(connection=context.connection, user_id=42, payer_profile="middle",
                  payment_times=[(START, 7)], payment_sequence_start=1, rng=Mock(spec=random.Random))
    kwargs[argument] = value
    with pytest.raises(ValueError):
        service.prepare_payment_records_with_connection(**kwargs)
    assert kwargs["rng"].mock_calls == []
    assert all(mock.call_count == 0 for mock in context.mocks.values())


@pytest.mark.parametrize("at", [START - timedelta(microseconds=1), END + timedelta(microseconds=1)])
def test_outside_session_time_is_rejected_before_product_queries(context, at):
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError, match="outside stored session time"):
        prepare(context, [(START, 7), (at, 7)], rng=rng)
    context.mocks["fetch_active_payment_products"].assert_not_called()
    context.mocks["fetch_user_successfully_purchased_product_ids"].assert_not_called()
    assert rng.mock_calls == []


@pytest.mark.parametrize("name", [
    "fetch_user_payment_session_timings", "fetch_active_payment_products",
    "fetch_user_successfully_purchased_product_ids",
])
def test_query_error_is_propagated_without_transaction_management(context, name):
    error = SQLAlchemyError("preparation query failed")
    context.mocks[name].side_effect = error
    rng = Mock(spec=random.Random)
    with pytest.raises(SQLAlchemyError) as caught:
        prepare(context, rng=rng)
    assert caught.value is error
    assert rng.mock_calls == []


def test_exhaustion_midway_returns_no_partial_result_or_leaked_reservation(context):
    rng = random.Random(11)
    before = rng.getstate()
    with pytest.raises(ValueError, match="No available payment product types"):
        prepare(context, [(START, 7), (END, 7)], rng=rng)
    assert rng.getstate() != before  # 앞서 추첨한 RNG는 되돌리지 않는다.
    assert context.mocks["fetch_user_successfully_purchased_product_ids"].return_value == set()
    assert prepare(context, rng=rng, start=3)[0].product_id == 2


@pytest.mark.parametrize("field,value", [
    ("price_krw", 0), ("grant_diamonds", -1), ("grant_gold", -1),
    ("grant_material", -1), ("grant_tickets", -1),
])
def test_invalid_catalog_values_propagate_without_writes(context, field, value):
    context.mocks["fetch_active_payment_products"].return_value[0][field] = value
    with pytest.raises(ValueError):
        prepare(context)


def test_provider_reference_length_uses_existing_record_validation(context):
    with pytest.raises(ValueError, match="at most 100 characters"):
        prepare(context, start=10 ** 100)


@pytest.fixture
def catalog_products():
    # DB 조회 순서와 다른 입력으로도 필터와 diamond 후보의 순서 보존을 확인한다.
    return [
        dict(make_product(3, "diamond", True), product_id=4, product_code="DIAMOND_MEDIUM"),
        make_product(),
        make_product(5, "gacha_pack", True),
        dict(make_product(), product_id=1, product_code="MONTHLY_PASS", product_type="monthly_pass"),
        make_product(3, "diamond", True),
    ]


@pytest.mark.parametrize("payer_profile", ["low", "middle", "high"])
@pytest.mark.parametrize("seed", [1, 11])
@pytest.mark.parametrize("released", [False, True])
@pytest.mark.parametrize("purchased", [set(), {1, 2, 3}])
def test_unconstrained_catalog_matches_existing_selection_and_rng(
    catalog_products, payer_profile, seed, released, purchased,
):
    paid_at = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"]
    if not released:
        paid_at -= timedelta(microseconds=1)
    originals = deepcopy(catalog_products)
    original_purchased = purchased.copy()

    # 확장 전 파이프라인을 기존 Generator들로 실행해 결과와 전체 RNG trace를 비교한다.
    expected_random = random.Random(seed)
    expected_rng = Mock(spec=random.Random, wraps=expected_random)
    available = filter_available_payment_products(catalog_products, purchased)
    available = filter_payment_products_by_release_time(available, paid_at)
    product_type = select_payment_product_type(
        payer_profile, {product["product_type"] for product in available}, expected_rng,
    )
    expected = select_payment_product_id(payer_profile, product_type, available, expected_rng)

    for constraints in ({}, dict(required_product_type=None, required_product_code=None)):
        actual_random = random.Random(seed)
        actual_rng = Mock(spec=random.Random, wraps=actual_random)
        # 기존 5개 positional 인자 호출도 그대로 유지한다.
        actual = service._select_payment_product_from_catalog(
            catalog_products, purchased, payer_profile, paid_at, actual_rng, **constraints,
        )
        assert actual == expected
        assert actual_rng.mock_calls == expected_rng.mock_calls
        assert actual_random.getstate() == expected_random.getstate()
    assert catalog_products == originals
    assert purchased == original_purchased


@pytest.mark.parametrize("constraints,expected_type,expected_ids", [
    (dict(required_product_type="diamond"), "diamond", {3, 4}),
    (dict(required_product_type="gacha_pack"), "gacha_pack", {5}),
    (dict(required_product_type="starter_pack"), "starter_pack", {2}),
    (dict(required_product_code="DIAMOND_SMALL"), "diamond", {3}),
    (dict(required_product_code="DIAMOND_MEDIUM"), "diamond", {4}),
    (dict(required_product_code="ADENA_GACHA_PACK"), "gacha_pack", {5}),
    (dict(required_product_code="STARTER_PACK"), "starter_pack", {2}),
    (dict(required_product_type="diamond", required_product_code="DIAMOND_MEDIUM"), "diamond", {4}),
    (dict(required_product_type="gacha_pack", required_product_code="ADENA_GACHA_PACK"), "gacha_pack", {5}),
])
def test_catalog_constraints_preserve_existing_weighted_rng(
    catalog_products, constraints, expected_type, expected_ids,
):
    originals = deepcopy(catalog_products)
    purchased = set()
    rng = Mock(spec=random.Random, wraps=random.Random(11))
    result = service._select_payment_product_from_catalog(
        catalog_products, purchased, "middle", START, rng, **constraints,
    )
    assert result in expected_ids
    expected_calls = [call.choices(
        population=[expected_type],
        weights=[PAYMENT_PRODUCT_TYPE_WEIGHTS["middle"][expected_type]],
        k=1,
    )]
    if expected_type == "diamond":
        candidates = [product for product in catalog_products if product["product_id"] in expected_ids]
        expected_calls.append(call.choices(
            population=candidates,
            weights=[PAYMENT_DIAMOND_PRODUCT_WEIGHTS["middle"][product["product_code"]]
                     for product in candidates],
            k=1,
        ))
    assert rng.mock_calls == expected_calls
    assert catalog_products == originals
    assert purchased == set()


@pytest.mark.parametrize("constraints,purchased", [
    (dict(required_product_type="unknown"), set()),
    (dict(required_product_code="UNKNOWN"), set()),
    (dict(required_product_type=""), set()),
    (dict(required_product_code=""), set()),
    (dict(required_product_type="diamond", required_product_code="ADENA_GACHA_PACK"), set()),
    (dict(required_product_type="gacha_pack", required_product_code="DIAMOND_SMALL"), set()),
    (dict(required_product_type="starter_pack"), {2}),
    (dict(required_product_code="STARTER_PACK"), {2}),
    (dict(required_product_type="starter_pack", required_product_code="STARTER_PACK"), {2}),
])
def test_unavailable_catalog_constraints_do_not_fallback_or_consume_rng(
    catalog_products, constraints, purchased,
):
    originals = deepcopy(catalog_products)
    original_purchased = purchased.copy()
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError) as error:
        service._select_payment_product_from_catalog(
            catalog_products, purchased, "middle", START, rng, **constraints,
        )
    assert str(error.value) == (
        "No available payment product matches constraints: "
        f"product_type={constraints.get('required_product_type')!r}, "
        f"product_code={constraints.get('required_product_code')!r}"
    )
    assert rng.mock_calls == []
    assert catalog_products == originals
    assert purchased == original_purchased


@pytest.mark.parametrize("constraints", [
    dict(required_product_type="gacha_pack"),
    dict(required_product_code="ADENA_GACHA_PACK"),
    dict(required_product_type="gacha_pack", required_product_code="ADENA_GACHA_PACK"),
])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_catalog_constraints_respect_release_boundary(catalog_products, constraints, offset):
    paid_at = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"] + timedelta(microseconds=offset)
    rng = Mock(spec=random.Random, wraps=random.Random(11))
    if offset < 0:
        with pytest.raises(ValueError, match="No available payment product matches constraints"):
            service._select_payment_product_from_catalog(
                catalog_products, set(), "middle", paid_at, rng, **constraints,
            )
        assert rng.mock_calls == []
    else:
        assert service._select_payment_product_from_catalog(
            catalog_products, set(), "middle", paid_at, rng, **constraints,
        ) == 5
        assert rng.mock_calls == [call.choices(population=["gacha_pack"], weights=[0.35], k=1)]


@pytest.mark.parametrize("product_code,expected_id", [
    ("DIAMOND_SMALL", 3), ("ADENA_GACHA_PACK", 5),
])
def test_catalog_constraints_allow_purchased_repeatable_product(
    catalog_products, product_code, expected_id,
):
    purchased_or_reserved = {1, 2, 3, 4, 5}
    assert service._select_payment_product_from_catalog(
        catalog_products, purchased_or_reserved, "middle", START, random.Random(11),
        required_product_code=product_code,
    ) == expected_id
    assert purchased_or_reserved == {1, 2, 3, 4, 5}


def test_required_code_cannot_reintroduce_product_excluded_from_active_catalog(catalog_products):
    # 활성 조회에서 제외된 상품은 코드를 지정해도 원본 catalog 밖에서 가져오지 않는다.
    active_products = [product for product in catalog_products if product["product_id"] != 5]
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError, match="No available payment product matches constraints"):
        service._select_payment_product_from_catalog(
            active_products, set(), "middle", START, rng,
            required_product_code="ADENA_GACHA_PACK",
        )
    assert rng.mock_calls == []


def test_required_code_does_not_override_zero_diamond_weight(catalog_products):
    rng = Mock(spec=random.Random, wraps=random.Random(11))
    with pytest.raises(ValueError, match="No eligible diamond products for payer_profile: low"):
        service._select_payment_product_from_catalog(
            catalog_products, set(), "low", START, rng,
            required_product_code="DIAMOND_MEDIUM",
        )
    assert rng.mock_calls == [call.choices(population=["diamond"], weights=[0.10], k=1)]


@pytest.mark.parametrize("constraints,selector_constraints", [
    (dict(required_first_product_type="diamond"), dict(required_product_type="diamond")),
    (dict(required_first_product_code="DIAMOND_SMALL"), dict(required_product_code="DIAMOND_SMALL")),
    (
        dict(required_first_product_type="diamond", required_first_product_code="DIAMOND_SMALL"),
        dict(required_product_type="diamond", required_product_code="DIAMOND_SMALL"),
    ),
])
def test_preparation_constrains_only_first_payment_and_keeps_later_selection(
    context, constraints, selector_constraints,
):
    products = [make_product(), make_product(3, "diamond", True)]
    context.mocks["fetch_active_payment_products"].return_value = products
    purchased = context.mocks["fetch_user_successfully_purchased_product_ids"].return_value
    times = [(START, 7), (START + timedelta(minutes=1), 7), (END, 7)]
    originals = deepcopy(products)
    original_times = times.copy()
    rng = Mock(spec=random.Random, wraps=random.Random(2))

    with patch.object(service, "_select_payment_product_from_catalog",
                      wraps=service._select_payment_product_from_catalog) as select:
        records = service.prepare_payment_records_with_connection(
            context.connection, 42, "middle", times, 9, rng, **constraints,
        )
    # 첫 diamond 뒤 일반 가중치로 starter_pack을 선택하고, 다음 건은 로컬 예약을 따른다.
    assert [record.product_id for record in records] == [3, 2, 3]
    assert select.call_count == 3
    constraint_keys = {"required_product_type", "required_product_code"}
    assert {key: value for key, value in select.call_args_list[0].kwargs.items()
            if key in constraint_keys} == selector_constraints
    for invocation in select.call_args_list[1:]:
        assert constraint_keys.isdisjoint(invocation.kwargs)
    for invocation in select.call_args_list:
        assert invocation.kwargs["rng"] is rng

    for sequence, (record, (paid_at, session_id)) in enumerate(zip(records, times), start=9):
        product = next(product for product in products if product["product_id"] == record.product_id)
        assert asdict(record) == dict(
            user_id=42, session_id=session_id, paid_at=paid_at, payment_sequence=sequence,
            product_id=product["product_id"], amount_krw=product["price_krw"],
            provider_reference=generate_payment_provider_reference(42, paid_at, sequence),
            **{key: product[key] for key in
               ("grant_diamonds", "grant_gold", "grant_material", "grant_tickets")},
        )
    assert rng.mock_calls == [
        call.choices(population=["diamond"], weights=[0.35], k=1),
        call.choices(population=[products[1]], weights=[0.7], k=1),
        call.choices(population=["starter_pack", "diamond"], weights=[0.15, 0.35], k=1),
        call.choices(population=["diamond"], weights=[0.35], k=1),
        call.choices(population=[products[1]], weights=[0.7], k=1),
    ]
    for name in ("fetch_user_payment_session_timings", "fetch_active_payment_products",
                 "fetch_user_successfully_purchased_product_ids"):
        assert context.mocks[name].call_count == 1
    assert products == originals
    assert purchased == set()
    assert times == original_times


def test_first_prepared_product_uses_time_sort_and_input_order_for_ties(context):
    context.mocks["fetch_user_payment_session_timings"].return_value = [
        (START, END, 8), (START, END, 7),
    ]
    context.mocks["fetch_active_payment_products"].return_value = [
        make_product(), make_product(3, "diamond", True),
    ]
    times = [(END, 7), (START, 8), (START, 7)]
    original_times = times.copy()
    records = service.prepare_payment_records_with_connection(
        context.connection, 42, "middle", times, 20, random.Random(11),
        required_first_product_code="STARTER_PACK",
    )
    assert [(record.paid_at, record.session_id, record.product_id, record.payment_sequence)
            for record in records] == [
        (START, 8, 2, 20), (START, 7, 3, 21), (END, 7, 3, 22),
    ]
    context.mocks["fetch_user_payment_session_timings"].assert_called_once_with(
        connection=context.connection, user_id=42, session_ids=[8, 7],
    )
    assert times == original_times
    assert context.mocks["fetch_user_successfully_purchased_product_ids"].return_value == set()


@pytest.mark.parametrize("payer_profile", ["low", "middle", "high"])
@pytest.mark.parametrize("seed", [1, 11])
def test_unconstrained_preparation_keeps_default_none_results_rng_and_selector_calls(
    context, catalog_products, payer_profile, seed,
):
    context.mocks["fetch_active_payment_products"].return_value = catalog_products
    originals = deepcopy(catalog_products)
    times = [(END, 7), (START, 7), (START + timedelta(minutes=1), 7)]
    original_times = times.copy()
    outcomes = []
    for constraints in ({}, dict(required_first_product_type=None, required_first_product_code=None)):
        raw_rng = random.Random(seed)
        rng = Mock(spec=random.Random, wraps=raw_rng)
        with patch.object(service, "_select_payment_product_from_catalog",
                          wraps=service._select_payment_product_from_catalog) as select:
            records = service.prepare_payment_records_with_connection(
                context.connection, 42, payer_profile, times, 10, rng, **constraints,
            )
        assert select.call_count == len(times)
        for invocation in select.call_args_list:
            assert set(invocation.kwargs) == {
                "active_products", "purchased_product_ids", "payer_profile", "paid_at", "rng",
            }
        outcomes.append((records, rng.mock_calls, raw_rng.getstate()))
    assert outcomes[0] == outcomes[1]
    assert catalog_products == originals
    assert times == original_times
    assert context.mocks["fetch_user_successfully_purchased_product_ids"].return_value == set()


@pytest.mark.parametrize("constraints", [
    dict(required_first_product_type="gacha_pack"),
    dict(required_first_product_code="ADENA_GACHA_PACK"),
    dict(required_first_product_type="gacha_pack", required_first_product_code="ADENA_GACHA_PACK"),
])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_first_prepared_product_respects_release_time_without_postponing(
    context, constraints, offset,
):
    release = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"]
    context.mocks["fetch_user_payment_session_timings"].return_value = [
        (release - timedelta(minutes=1), release + timedelta(minutes=1), 7),
    ]
    context.mocks["fetch_active_payment_products"].return_value = [
        make_product(), make_product(5, "gacha_pack", True),
    ]
    first_at = release + timedelta(microseconds=offset)
    # 입력 첫 항목은 출시 후여도 시각 정렬 후 첫 결제가 제약을 충족해야 한다.
    times = [(release + timedelta(seconds=30), 7), (first_at, 7)]
    original_times = times.copy()
    rng = Mock(spec=random.Random, wraps=random.Random(11))
    if offset < 0:
        with pytest.raises(ValueError, match="No available payment product matches constraints"):
            service.prepare_payment_records_with_connection(
                context.connection, 42, "middle", times, 1, rng, **constraints,
            )
        assert rng.mock_calls == []
    else:
        records = service.prepare_payment_records_with_connection(
            context.connection, 42, "middle", times, 1, rng, **constraints,
        )
        assert records[0].product_id == 5
        assert records[0].paid_at == first_at
        assert [record.paid_at for record in records] == sorted(paid_at for paid_at, _ in times)
    assert times == original_times


@pytest.mark.parametrize("constraints,purchased", [
    (dict(required_first_product_type="unknown"), set()),
    (dict(required_first_product_code="UNKNOWN"), set()),
    (dict(required_first_product_type="diamond", required_first_product_code="ADENA_GACHA_PACK"), set()),
    (dict(required_first_product_type="starter_pack"), {2}),
    (dict(required_first_product_code="STARTER_PACK"), {2}),
])
def test_unavailable_first_product_does_not_fallback_or_change_inputs(
    context, catalog_products, constraints, purchased,
):
    context.mocks["fetch_active_payment_products"].return_value = catalog_products
    context.mocks["fetch_user_successfully_purchased_product_ids"].return_value = purchased
    originals = deepcopy(catalog_products)
    original_purchased = purchased.copy()
    times = [(END, 7), (START, 7)]
    original_times = times.copy()
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError, match="No available payment product matches constraints"):
        service.prepare_payment_records_with_connection(
            context.connection, 42, "middle", times, 1, rng, **constraints,
        )
    assert rng.mock_calls == []
    assert catalog_products == originals
    assert purchased == original_purchased
    assert times == original_times


def test_first_product_must_be_in_active_catalog(context):
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError, match="No available payment product matches constraints"):
        service.prepare_payment_records_with_connection(
            context.connection, 42, "middle", [(START, 7)], 1, rng,
            required_first_product_code="ADENA_GACHA_PACK",
        )
    assert rng.mock_calls == []


def test_first_product_selection_error_is_propagated_without_retry(context):
    error = ValueError("required product is unavailable")
    rng = Mock(spec=random.Random)
    with patch.object(service, "_select_payment_product_from_catalog", side_effect=error) as select:
        with pytest.raises(ValueError) as caught:
            service.prepare_payment_records_with_connection(
                context.connection, 42, "middle", [(START, 7), (END, 7)], 1, rng,
                required_first_product_code="ADENA_GACHA_PACK",
            )
    assert caught.value is error
    select.assert_called_once()
    assert rng.mock_calls == []


@pytest.mark.parametrize("constraints", [
    dict(required_first_product_type="diamond"),
    dict(required_first_product_code="ADENA_GACHA_PACK"),
    dict(required_first_product_type="diamond", required_first_product_code="ADENA_GACHA_PACK"),
])
def test_empty_preparation_with_first_product_constraints_has_no_queries_or_rng(context, constraints):
    rng = Mock(spec=random.Random)
    with patch.object(service, "_select_payment_product_from_catalog") as select:
        assert service.prepare_payment_records_with_connection(
            context.connection, 42, "middle", [], 1, rng, **constraints,
        ) == []
    select.assert_not_called()
    assert rng.mock_calls == []
    assert all(mock.call_count == 0 for mock in context.mocks.values())
