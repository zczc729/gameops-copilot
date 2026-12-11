"""결제 계획과 단건 실행의 분리, 외부 RNG/Connection 계약을 검증한다."""

import random
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.generation_config import GAME_TIMEZONE
from src.generators.payment_generator import generate_payment_times_for_period
from src.services import payment_service as service

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
TIMINGS = [(START, START + timedelta(minutes=2), 101)]


def test_plan_uses_actual_crash_bounds_without_count_or_product_draw(monkeypatch):
    connection = Mock(spec=Connection)
    fetch = Mock(return_value=TIMINGS)
    count = Mock(side_effect=AssertionError("count must be decided by owner"))
    product = Mock(side_effect=AssertionError("product selection belongs to execution"))
    monkeypatch.setattr(service, "fetch_user_payment_session_timings", fetch)
    monkeypatch.setattr(service, "determine_seven_day_payment_count", count)
    monkeypatch.setattr(service, "select_payment_product_for_user", product)
    rng = random.Random(1729)
    expected_rng = random.Random(1729)
    expected = generate_payment_times_for_period(7, TIMINGS, expected_rng)
    stale_timings = [(START, START + timedelta(hours=1), 101)]
    assert service.plan_user_payment_times_with_connection(
        connection, 1, 7, stale_timings, rng,
    ) == expected
    assert rng.getstate() == expected_rng.getstate()
    fetch.assert_called_once_with(connection=connection, user_id=1, session_ids=[101])
    count.assert_not_called()
    product.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("count", [-1, 0])
def test_plan_validates_count_before_db_or_rng(count):
    connection = Mock(spec=Connection)
    rng = random.Random(1729)
    before = rng.getstate()
    if count < 0:
        with pytest.raises(ValueError, match="non-negative"):
            service.plan_user_payment_times_with_connection(connection, 1, count, [], rng)
    else:
        assert service.plan_user_payment_times_with_connection(connection, 1, count, [], rng) == []
    assert rng.getstate() == before
    connection.execute.assert_not_called()


@pytest.mark.parametrize("paid_at", [START - timedelta(seconds=1), START + timedelta(minutes=3)])
def test_execution_rejects_time_outside_actual_session_before_product_selection(monkeypatch, paid_at):
    connection = Mock(spec=Connection)
    product = Mock()
    monkeypatch.setattr(service, "fetch_user_payment_session_timings", Mock(return_value=TIMINGS))
    monkeypatch.setattr(service, "select_payment_product_for_user", product)
    with pytest.raises(ValueError, match="outside actual session"):
        service.generate_and_save_payment_with_connection(
            connection, 1, "low", 101, paid_at, 1, random.Random(42),
        )
    product.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("bad_field,value", [("paid_at", START.replace(tzinfo=None)), ("payment_sequence", 0)])
def test_execution_validates_reference_before_db(monkeypatch, bad_field, value):
    fetch = Mock()
    monkeypatch.setattr(service, "fetch_user_payment_session_timings", fetch)
    arguments = dict(connection=Mock(spec=Connection), user_id=1, payer_profile="low",
                     session_id=101, paid_at=START, payment_sequence=1, rng=random.Random(42))
    arguments[bad_field] = value
    with pytest.raises(ValueError):
        service.generate_and_save_payment_with_connection(**arguments)
    fetch.assert_not_called()


def test_execution_passes_same_rng_and_connection_and_never_redraws_count(monkeypatch):
    connection = Mock(spec=Connection)
    rng = random.Random(42)
    monkeypatch.setattr(service, "fetch_user_payment_session_timings", Mock(return_value=TIMINGS))
    monkeypatch.setattr(service, "fetch_payment_product_price", Mock(return_value=4900))
    grants = dict(grant_diamonds=100, grant_gold=100000, grant_material=1200, grant_tickets=10)
    monkeypatch.setattr(service, "fetch_payment_product_grants", Mock(return_value=grants))
    monkeypatch.setattr(service, "fetch_latest_payment_grant_resource_time", Mock(return_value=None))
    product = Mock(return_value=2)
    payment = Mock(return_value=501)
    grant = Mock(return_value=[601, 602, 603, 604])
    count = Mock(side_effect=AssertionError("unexpected count draw"))
    monkeypatch.setattr(service, "select_payment_product_for_user", product)
    monkeypatch.setattr(service, "insert_payment", payment)
    monkeypatch.setattr(service, "insert_payment_grant_resource_transactions", grant)
    monkeypatch.setattr(service, "determine_seven_day_payment_count", count)
    assert service.generate_and_save_payment_with_connection(
        connection, 1, "low", 101, START, 1, rng,
    ) == 501
    product.assert_called_once_with(connection=connection, user_id=1, payer_profile="low", paid_at=START, rng=rng)
    grant.assert_called_once_with(connection=connection, user_id=1, payment_id=501,
                                 grants=grants, occurred_at=START, session_id=101)
    assert payment.call_args.kwargs["record"]["paid_at"] == START
    count.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_product_selection_rejects_naive_time_without_rng_or_db():
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError, match="timezone-aware"):
        service.select_payment_product_for_user(connection, 1, "low", START.replace(tzinfo=None), rng)
    assert rng.mock_calls == []
    connection.execute.assert_not_called()
