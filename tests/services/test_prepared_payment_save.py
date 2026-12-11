"""확정 결제 저장의 무추첨·검증·외부 Connection 계약을 검증한다."""

import random
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from unittest.mock import Mock, call, patch

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import GAME_TIMEZONE, PAYMENT_PRODUCT_AVAILABLE_FROM
from src.models.payment_models import PreparedPaymentRecord
from src.services import payment_service as service

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
END = START + timedelta(hours=1)
PREPARED = PreparedPaymentRecord(42, 7, START, 37, 2, 4900, "fixed-reference",
                                 100, 100000, 1200, 10)


@pytest.fixture
def setup(monkeypatch):
    connection = Mock(spec=Connection)
    values = dict(
        fetch_payment_session_for_save=(START, END, "logout"),
        # 현재 master와 준비 값이 달라도 Service가 재선택하지 않는지 검사한다.
        # 실제 가격 불일치 거부는 PostgreSQL의 Payment Trigger 테스트가 담당한다.
        fetch_payment_product_for_save=dict(product_id=2, product_code="STARTER_PACK",
                                           is_active=True, is_repeatable=False,
                                           price_krw=9999, grant_gold=999999),
        fetch_user_successfully_purchased_product_ids=set(),
        fetch_latest_payment_grant_resource_time=None,
        insert_payment=501,
        insert_payment_grant_resource_transactions=[601, 602, 603, 604],
    )
    mocks = {}
    pipeline = Mock()
    for name, value in values.items():
        participant = Mock(return_value=value)
        monkeypatch.setattr(service, name, participant)
        pipeline.attach_mock(participant, name)
        mocks[name] = participant
    for name in ("select_payment_product_for_user", "select_payment_product_type",
                 "select_payment_product_id", "generate_payment_provider_reference",
                 "fetch_payment_product_price", "fetch_payment_product_grants"):
        participant = Mock(side_effect=AssertionError("prepared values must not be selected again"))
        monkeypatch.setattr(service, name, participant)
        mocks[name] = participant
    yield connection, mocks, pipeline
    assert connection.mock_calls == []


def test_save_uses_fixed_values_actual_payment_id_and_same_connection_without_rng(setup):
    connection, mocks, pipeline = setup
    rng = random.Random(42)
    before_rng = rng.getstate()
    before_prepared = asdict(PREPARED)
    with patch.object(service.random, "Random", side_effect=AssertionError("no new RNG")):
        assert service.save_prepared_payment_with_connection(connection, PREPARED) == 501
    grants = dict(grant_diamonds=100, grant_gold=100000, grant_material=1200, grant_tickets=10)
    assert pipeline.mock_calls == [
        call.fetch_payment_session_for_save(connection=connection, user_id=42, session_id=7),
        call.fetch_payment_product_for_save(connection=connection, product_id=2),
        call.fetch_user_successfully_purchased_product_ids(connection=connection, user_id=42),
        call.fetch_latest_payment_grant_resource_time(connection=connection, user_id=42, grants=grants),
        call.insert_payment(connection=connection, record=dict(
            user_id=42, product_id=2, paid_at=START, amount_krw=4900,
            status="succeeded", provider_reference="fixed-reference")),
        call.insert_payment_grant_resource_transactions(
            connection=connection, user_id=42, payment_id=501, grants=grants,
            occurred_at=START, session_id=7),
    ]
    assert rng.getstate() == before_rng
    assert asdict(PREPARED) == before_prepared


@pytest.mark.parametrize("reason,paid_at,allowed", [
    ("logout", START, True), ("completed", END, True),
    ("crash", END - timedelta(microseconds=1), True), ("crash", END, False),
    ("crash", END + timedelta(microseconds=1), False),
    ("logout", START - timedelta(microseconds=1), False),
    ("logout", END + timedelta(microseconds=1), False),
])
def test_save_respects_normal_and_strict_crash_boundaries(setup, reason, paid_at, allowed):
    connection, mocks, _ = setup
    mocks["fetch_payment_session_for_save"].return_value = (START, END, reason)
    prepared = replace(PREPARED, paid_at=paid_at)
    if allowed:
        assert service.save_prepared_payment_with_connection(connection, prepared) == 501
    else:
        with pytest.raises(ValueError, match="outside valid session time"):
            service.save_prepared_payment_with_connection(connection, prepared)
        mocks["fetch_payment_product_for_save"].assert_not_called()
        mocks["insert_payment"].assert_not_called()


def test_nonrepeatable_purchase_is_rejected_before_inserts(setup):
    connection, mocks, _ = setup
    mocks["fetch_user_successfully_purchased_product_ids"].return_value = {2}
    with pytest.raises(ValueError, match="already been purchased successfully"):
        service.save_prepared_payment_with_connection(connection, PREPARED)
    mocks["insert_payment"].assert_not_called()
    mocks["insert_payment_grant_resource_transactions"].assert_not_called()


def test_repeatable_product_does_not_query_nonrepeatable_history(setup):
    connection, mocks, _ = setup
    mocks["fetch_payment_product_for_save"].return_value["is_repeatable"] = True
    service.save_prepared_payment_with_connection(connection, PREPARED)
    mocks["fetch_user_successfully_purchased_product_ids"].assert_not_called()


def test_inactive_product_is_rejected_without_replacement(setup):
    connection, mocks, _ = setup
    mocks["fetch_payment_product_for_save"].return_value["is_active"] = False
    with pytest.raises(ValueError, match="must be active"):
        service.save_prepared_payment_with_connection(connection, PREPARED)
    mocks["insert_payment"].assert_not_called()


@pytest.mark.parametrize("offset,allowed", [(-1, False), (0, True), (1, True)])
def test_release_boundary_is_checked_without_product_draw(setup, offset, allowed):
    connection, mocks, _ = setup
    release = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"]
    mocks["fetch_payment_session_for_save"].return_value = (release - timedelta(minutes=1), release + timedelta(minutes=1), "logout")
    mocks["fetch_payment_product_for_save"].return_value.update(product_id=5, product_code="ADENA_GACHA_PACK", is_repeatable=True)
    prepared = replace(PREPARED, product_id=5, paid_at=release + timedelta(microseconds=offset))
    if allowed:
        service.save_prepared_payment_with_connection(connection, prepared)
    else:
        with pytest.raises(ValueError, match="not released"):
            service.save_prepared_payment_with_connection(connection, prepared)
        mocks["insert_payment"].assert_not_called()


@pytest.mark.parametrize("offset,allowed", [(-1, True), (0, True), (1, False)])
def test_already_saved_resource_time_is_checked_before_inserts(setup, offset, allowed):
    connection, mocks, _ = setup
    mocks["fetch_latest_payment_grant_resource_time"].return_value = START + timedelta(microseconds=offset)
    if allowed:
        service.save_prepared_payment_with_connection(connection, PREPARED)
    else:
        with pytest.raises(ValueError, match="precedes an already saved"):
            service.save_prepared_payment_with_connection(connection, PREPARED)
        mocks["insert_payment"].assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("user_id", 0), ("user_id", True), ("session_id", -1), ("session_id", 1.5),
    ("product_id", 0), ("amount_krw", 0), ("amount_krw", 1.5), ("payment_sequence", 0),
    ("paid_at", START.replace(tzinfo=None)), ("paid_at", None),
    ("provider_reference", " "), ("provider_reference", "x" * 101), ("provider_reference", None),
    ("grant_diamonds", -1), ("grant_gold", -1), ("grant_material", -1), ("grant_tickets", -1),
    ("grant_gold", True), ("grant_material", 1.5),
])
def test_invalid_prepared_values_fail_before_queries_or_writes(setup, field, value):
    connection, _, pipeline = setup
    with pytest.raises(ValueError):
        service.save_prepared_payment_with_connection(connection, replace(PREPARED, **{field: value}))
    assert pipeline.mock_calls == []


@pytest.mark.parametrize("name", [
    "fetch_payment_session_for_save", "fetch_payment_product_for_save",
    "fetch_user_successfully_purchased_product_ids", "fetch_latest_payment_grant_resource_time",
    "insert_payment", "insert_payment_grant_resource_transactions",
])
def test_repository_errors_propagate_without_transaction_management(setup, name):
    connection, mocks, _ = setup
    error = SQLAlchemyError("prepared payment failure")
    mocks[name].side_effect = error
    with pytest.raises(SQLAlchemyError) as caught:
        service.save_prepared_payment_with_connection(connection, PREPARED)
    assert caught.value is error
    if name == "insert_payment_grant_resource_transactions":
        mocks["insert_payment"].assert_called_once()
