import random
from datetime import datetime, timezone
from unittest.mock import DEFAULT, Mock, call, patch

import pytest
from sqlalchemy.engine import Connection

from src.services.payment_service import select_payment_product_for_user

PAID_AT = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)


def test_select_payment_product_for_user():
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)

    active_products = [
        {
            "product_id": 1,
            "product_code": "MONTHLY_PASS",
            "product_type": "monthly_pass",
            "is_repeatable": False,
        },
        {
            "product_id": 3,
            "product_code": "DIAMOND_SMALL",
            "product_type": "diamond",
            "is_repeatable": True,
        },
    ]

    purchased_product_ids = {1}
    available_products = [active_products[1]]

    with patch.multiple(
        "src.services.payment_service",
        fetch_active_payment_products=DEFAULT,
        fetch_user_successfully_purchased_product_ids=DEFAULT,
        filter_available_payment_products=DEFAULT,
        filter_payment_products_by_release_time=DEFAULT,
        select_payment_product_type=DEFAULT,
        select_payment_product_id=DEFAULT,
    ) as mocks:
        mocks["fetch_active_payment_products"].return_value = active_products
        mocks["fetch_user_successfully_purchased_product_ids"].return_value = (
            purchased_product_ids
        )
        mocks["filter_available_payment_products"].return_value = available_products
        mocks["filter_payment_products_by_release_time"].return_value = available_products
        mocks["select_payment_product_type"].return_value = "diamond"
        mocks["select_payment_product_id"].return_value = 3

        pipeline = Mock()

        for name, participant in mocks.items():
            pipeline.attach_mock(participant, name)

        result = select_payment_product_for_user(
            connection=connection,
            user_id=42,
            payer_profile="middle",
            paid_at=PAID_AT,
            rng=rng,
        )

        assert result == 3

        assert pipeline.mock_calls == [
            call.fetch_active_payment_products(
                connection=connection,
            ),
            call.fetch_user_successfully_purchased_product_ids(
                connection=connection,
                user_id=42,
            ),
            call.filter_available_payment_products(
                active_products=active_products,
                purchased_product_ids=purchased_product_ids,
            ),
            call.filter_payment_products_by_release_time(
                available_products=available_products,
                paid_at=PAID_AT,
            ),
            call.select_payment_product_type(
                payer_profile="middle",
                available_product_types={"diamond"},
                rng=rng,
            ),
            call.select_payment_product_id(
                payer_profile="middle",
                product_type="diamond",
                available_products=available_products,
                rng=rng,
            ),
        ]

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_select_payment_product_for_user_no_available_products():
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)

    with patch.multiple(
        "src.services.payment_service",
        fetch_active_payment_products=DEFAULT,
        fetch_user_successfully_purchased_product_ids=DEFAULT,
        filter_available_payment_products=DEFAULT,
        select_payment_product_id=DEFAULT,
    ) as mocks:
        mocks["fetch_active_payment_products"].return_value = []
        mocks["fetch_user_successfully_purchased_product_ids"].return_value = set()
        mocks["filter_available_payment_products"].return_value = []

        with pytest.raises(
            ValueError,
            match="No available payment product types for payer_profile: middle",
        ):
            select_payment_product_for_user(
                connection=connection,
                user_id=42,
                payer_profile="middle",
                paid_at=PAID_AT,
                rng=rng,
            )

        mocks["select_payment_product_id"].assert_not_called()

    assert rng.mock_calls == []
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize(
    "failing_function",
    [
        "fetch_active_payment_products",
        "fetch_user_successfully_purchased_product_ids",
        "filter_available_payment_products",
        "filter_payment_products_by_release_time",
        "select_payment_product_type",
        "select_payment_product_id",
    ],
)
def test_select_payment_product_for_user_propagates_errors(
    failing_function,
):
    connection = Mock(spec=Connection)
    rng = Mock(spec=random.Random)

    active_products = [
        {
            "product_id": 3,
            "product_code": "DIAMOND_SMALL",
            "product_type": "diamond",
            "is_repeatable": True,
        }
    ]

    with patch.multiple(
        "src.services.payment_service",
        fetch_active_payment_products=DEFAULT,
        fetch_user_successfully_purchased_product_ids=DEFAULT,
        filter_available_payment_products=DEFAULT,
        filter_payment_products_by_release_time=DEFAULT,
        select_payment_product_type=DEFAULT,
        select_payment_product_id=DEFAULT,
    ) as mocks:
        mocks["fetch_active_payment_products"].return_value = active_products
        mocks["fetch_user_successfully_purchased_product_ids"].return_value = set()
        mocks["filter_available_payment_products"].return_value = active_products
        mocks["filter_payment_products_by_release_time"].return_value = active_products
        mocks["select_payment_product_type"].return_value = "diamond"
        mocks["select_payment_product_id"].return_value = 3

        expected_error = RuntimeError("Simulated payment selection failure")
        mocks[failing_function].side_effect = expected_error

        with pytest.raises(RuntimeError) as exc_info:
            select_payment_product_for_user(
                connection=connection,
                user_id=42,
                payer_profile="middle",
                paid_at=PAID_AT,
                rng=rng,
            )

        assert exc_info.value is expected_error

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
