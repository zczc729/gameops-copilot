from copy import deepcopy
from datetime import datetime, timedelta, timezone
from random import Random
import random
from unittest.mock import Mock

import pytest

from src.generators import historical_payment_generator as generator
from src.models.user_models import GeneratedUser
from src.services.historical_payment_service import generate_and_save_historical_payments_with_connection

START = datetime(2026, 9, 25, tzinfo=timezone(timedelta(hours=9)))
PRODUCTS = [dict(product_id=pid, product_code=code, product_type="diamond",
                 price_krw=price, grant_diamonds=amount, grant_gold=0,
                 grant_material=0, grant_tickets=0, is_repeatable=True, is_active=True)
            for pid, code, price, amount in ((3, "DIAMOND_SMALL", 1200, 120),
                                             (4, "DIAMOND_MEDIUM", 11900, 1300))]


@pytest.mark.parametrize("payer,count", [("non_payer", 0), ("low", 1), ("middle", 2), ("high", 3)])
@pytest.mark.parametrize("age,eligible", [(timedelta(days=8, microseconds=-1), False),
                                          (timedelta(days=8), True), (timedelta(days=180), True)])
def test_exact_elapsed_age_and_profile_count(payer, count, age, eligible):
    plans = generator.plan_historical_payments(
        user_id=1, signup_at=START-age, analysis_start=START,
        payer_profile=payer, random_seed=42, products=PRODUCTS,
    )
    assert len(plans) == (count if eligible else 0)
    assert all(START-age < p.paid_at < START and p.paid_at >= START-timedelta(days=90) for p in plans)


def test_same_inputs_seed_timezone_and_catalog_order_reproduce_without_mutation():
    products = deepcopy(PRODUCTS)
    arguments = dict(user_id=7, signup_at=START-timedelta(days=180), analysis_start=START,
                     payer_profile="high", random_seed=100, products=products)
    state = random.getstate()
    plans = generator.plan_historical_payments(**arguments)
    assert plans == generator.plan_historical_payments(**arguments)
    assert plans == generator.plan_historical_payments(**dict(
        arguments, signup_at=arguments["signup_at"].astimezone(timezone.utc),
        analysis_start=START.astimezone(timezone.utc), products=products[::-1],
    ))
    assert products == PRODUCTS and random.getstate() == state
    assert plans != generator.plan_historical_payments(**dict(arguments, random_seed=101))
    assert [p.paid_at for p in plans] == sorted({p.paid_at for p in plans})
    assert len({p.provider_reference for p in plans}) == 3
    for plan in plans:
        product = next(p for p in PRODUCTS if p["product_id"] == plan.product_id)
        assert plan.amount_krw == product["price_krw"]
        assert all(getattr(plan, key) == product[key] for key in
                   ("grant_diamonds", "grant_gold", "grant_material", "grant_tickets"))
        assert plan.provider_reference.startswith("historical-gameops-7-")


@pytest.mark.parametrize("age", [8, 180])
def test_first_and_last_microsecond_are_in_bounds(monkeypatch, age):
    class EdgeRandom(Random):
        def sample(self, population, k):
            return [population[0], population[-1]]
    monkeypatch.setattr(generator, "_HistoricalRandom", EdgeRandom)
    signup = START-timedelta(days=age)
    plans = generator.plan_historical_payments(
        user_id=1, signup_at=signup, analysis_start=START,
        payer_profile="middle", random_seed=42, products=PRODUCTS,
    )
    assert plans[0].paid_at == max(signup+timedelta(microseconds=1), START-timedelta(days=90))
    assert plans[-1].paid_at == START-timedelta(microseconds=1)


def test_only_seeded_active_repeatable_diamond_products_are_candidates():
    rejected = [dict(PRODUCTS[0], product_id=10, product_code="UNSEEDED_DIAMOND"),
                dict(PRODUCTS[0], product_type="starter_pack"),
                dict(PRODUCTS[0], is_repeatable=False), dict(PRODUCTS[0], is_active=False)]
    plans = generator.plan_historical_payments(
        user_id=1, signup_at=START-timedelta(days=30), analysis_start=START,
        payer_profile="low", random_seed=42, products=PRODUCTS+rejected,
    )
    assert [p.product_id for p in plans] == [3]
    with pytest.raises(ValueError, match="No seeded repeatable diamond"):
        generator.plan_historical_payments(
            user_id=1, signup_at=START-timedelta(days=30), analysis_start=START,
            payer_profile="high", random_seed=42, products=rejected,
        )


@pytest.mark.parametrize("payer,age", [("non_payer", 180), ("high", 7)])
def test_ineligible_service_does_not_access_database(payer, age):
    connection = Mock()
    user = GeneratedUser(1, START-timedelta(days=age), "ios", 1, 0, 900, 3,
                         "normal", payer, .82, .5, .5, 42)
    assert generate_and_save_historical_payments_with_connection(connection, user, START) == []
    assert connection.mock_calls == []
