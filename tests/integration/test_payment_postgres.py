"""격리 PostgreSQL에서 결제 계획·실행, 실제 Trigger와 원자성을 검증한다.

Analysis Period에 Payment가 통합됐다는 검증은 아니다. 실제 기존 participant를
외부 사용자 transaction에 조합해 안전한 공통 기능과 현재 설계 제약을 확인한다.
"""

import random
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE, PAYMENT_PRODUCT_AVAILABLE_FROM
from src.generators.payment_generator import (
    determine_seven_day_payment_count,
    generate_payment_times_for_period,
)
from src.models.payment_models import PreparedPaymentRecord
from src.repositories.crash_repository import update_crash_event_reconnection
from src.repositories.master_data_repository import (
    fetch_character_configs_by_id,
    fetch_required_exp_by_level,
    fetch_stage_configs_by_id,
)
from src.repositories.payment_repository import (
    fetch_user_payment_session_timings,
    insert_payment,
)
from src.repositories.session_repository import (
    insert_session_records,
    update_session_after_crash,
)
from src.services import payment_service as service
from src.services.daily_mission_service import save_completed_daily_mission
from src.services.gacha_service import (
    generate_and_save_gacha_pull_results_with_connection,
)
from src.services.growth_action_service import (
    generate_and_save_daily_growth_action_with_connection,
)
from src.services.stage_attempt_service import (
    generate_and_save_stage_session_with_connection,
)

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)


class PreferTypeRng(random.Random):
    """실제 후보 필터 검증용: 지정 유형이 남아 있으면 선택하고 그 외에는 diamond."""

    def __init__(self, preferred="starter_pack"):
        super().__init__(42)
        self.preferred = preferred

    def choices(self, population, weights=None, *, cum_weights=None, k=1):
        if self.preferred in population:
            return [self.preferred]
        if "diamond" in population:
            return ["diamond"]
        return super().choices(population, weights, cum_weights=cum_weights, k=k)


def insert_session(connection, user_id, start=START, end=None, reason="logout"):
    record = dict(user_id=user_id, game_version_id=1, platform="ios", started_at=start,
                  ended_at=start + timedelta(hours=1) if end is None else end, end_reason=reason)
    return insert_session_records(connection, [record])[0]


@pytest.fixture
def payment_context(postgres_sample):
    user_id, other_user_id = postgres_sample
    with engine.begin() as connection:
        session_id = insert_session(connection, user_id)
        other_session_id = insert_session(connection, other_user_id)
    try:
        yield SimpleNamespace(user_id=user_id, session_id=session_id,
                              other_session_id=other_session_id,
                              timings=[(START, START + timedelta(hours=1), session_id)])
    finally:
        # postgres_sample owns user cleanup; logical payment references are removed first.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM ops.payments WHERE user_id=:uid"), {"uid": user_id})
            connection.execute(text("""
                DELETE FROM ops.stage_party_members WHERE stage_attempt_id IN (
                    SELECT a.stage_attempt_id FROM ops.stage_attempts a
                    JOIN ops.sessions s ON s.session_id=a.session_id WHERE s.user_id=:uid)
            """), {"uid": user_id})
            connection.execute(text("""
                DELETE FROM ops.stage_attempts WHERE session_id IN (
                    SELECT session_id FROM ops.sessions WHERE user_id=:uid)
            """), {"uid": user_id})


def snapshot(connection, user_id):
    state = {}
    for table, columns, ordering in (
        ("payments", "product_id, paid_at, amount_krw, status, provider_reference", "paid_at, payment_id"),
        ("resource_transactions", "resource_type, amount_delta, balance_after, occurred_at, transaction_type, session_id", "resource_transaction_id"),
        ("user_resources", "resource_type, balance, updated_at", "resource_type"),
        ("sessions", "session_id, started_at, ended_at, end_reason", "session_id"),
        ("daily_mission_events", "mission_date, completed_at, reward_ticket", "mission_date"),
    ):
        state[table] = [tuple(row) for row in connection.execute(
            text(f"SELECT {columns} FROM ops.{table} WHERE user_id=:uid ORDER BY {ordering}"),
            {"uid": user_id},
        )]
    return state


def assert_chronological_ledger(connection, user_id):
    mismatches = connection.execute(text("""
        WITH ledger AS (
            SELECT *, SUM(amount_delta) OVER (
                PARTITION BY resource_type ORDER BY occurred_at, resource_transaction_id
                ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS chronological_balance
            FROM ops.resource_transactions WHERE user_id=:uid
        ) SELECT COUNT(*) FROM ledger
          WHERE balance_after <> chronological_balance OR chronological_balance < 0
    """), {"uid": user_id}).scalar_one()
    assert mismatches == 0
    rows = connection.execute(text("""
        SELECT r.resource_type, r.balance, r.updated_at, SUM(t.amount_delta) AS total,
               MAX(t.occurred_at) AS latest
        FROM ops.user_resources r JOIN ops.resource_transactions t
          ON t.user_id=r.user_id AND t.resource_type=r.resource_type
        WHERE r.user_id=:uid GROUP BY r.resource_type, r.balance, r.updated_at
    """), {"uid": user_id}).mappings().all()
    assert all(row["balance"] == row["total"] and row["updated_at"] == row["latest"] for row in rows)


@pytest.mark.parametrize("payer,minimum,maximum", [("non_payer", 0, 0), ("low", 1, 2), ("middle", 2, 4), ("high", 5, 7)])
def test_seven_day_wrapper_decides_count_once_and_links_actual_sessions(payment_context, payer, minimum, maximum):
    context = payment_context
    with engine.begin() as connection:
        rng = random.Random(1729)
        with patch.object(service, "determine_seven_day_payment_count", wraps=determine_seven_day_payment_count) as count:
            ids = service.generate_and_save_user_payments_with_connection(
                connection, context.user_id, payer, context.timings, rng,
            )
        count.assert_called_once_with(payer_profile=payer, rng=rng)
        assert minimum <= len(ids) <= maximum
        assert connection.in_transaction()
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT p.payment_id, p.paid_at, p.product_id, r.session_id, r.occurred_at,
                   r.resource_type, r.amount_delta, s.started_at, s.ended_at
            FROM ops.payments p JOIN ops.resource_transactions r
              ON r.reference_type='payment' AND r.reference_id=p.payment_id
            JOIN ops.sessions s ON s.session_id=r.session_id AND s.user_id=p.user_id
            WHERE p.user_id=:uid
        """), {"uid": context.user_id}).mappings().all()
        assert {row["payment_id"] for row in rows} == set(ids)
        assert all(row["session_id"] == context.session_id
                   and row["started_at"] <= row["paid_at"] <= row["ended_at"]
                   and row["paid_at"] == row["occurred_at"] for row in rows)
        if payer == "low":
            assert all(row["product_id"] != 4 for row in rows)
        if payer == "non_payer":
            assert rng.getstate() == random.Random(1729).getstate()
        assert_chronological_ledger(connection, context.user_id)


def test_plan_reads_crash_shortening_and_direct_reconnection(payment_context):
    context = payment_context
    crash_time = START + timedelta(minutes=2)
    reconnect_time = crash_time + timedelta(seconds=60)
    with engine.begin() as connection:
        update_session_after_crash(connection, context.session_id, crash_time)
        reconnect_id = insert_session(connection, context.user_id, reconnect_time, reconnect_time + timedelta(minutes=20))
        crash_id = connection.execute(text("""
            INSERT INTO ops.crash_events (user_id, session_id, game_version_id, occurred_at, crash_code)
            VALUES (:uid, :sid, 1, :at, 'PAYMENT_TEST') RETURNING crash_event_id
        """), dict(uid=context.user_id, sid=context.session_id, at=crash_time)).scalar_one()
        update_crash_event_reconnection(connection, crash_id, reconnect_id, reconnect_time)
        stale_timings = context.timings + [(reconnect_time, reconnect_time + timedelta(minutes=20), reconnect_id)]
        plan = service.plan_user_payment_times_with_connection(connection, context.user_id, 30, stale_timings, random.Random(42))
        assert {sid for _, sid in plan} == {context.session_id, reconnect_id}
        assert all((START <= at <= crash_time if sid == context.session_id else
                    reconnect_time <= at <= reconnect_time + timedelta(minutes=20)) for at, sid in plan)
        for sequence, (at, sid) in enumerate(plan, 1):
            service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", sid, at, sequence, PreferTypeRng("diamond"),
            )
    with engine.connect() as connection:
        assert_chronological_ledger(connection, context.user_id)


@pytest.mark.parametrize("kind", ["cancelled", "other_owner", "open", "zero_duration", "duplicate"])
def test_plan_rejects_nonactual_sessions_without_rng_consumption(payment_context, kind):
    context = payment_context
    with engine.connect() as connection:
        with connection.begin():
            sid = {"cancelled": -1, "other_owner": context.other_session_id}.get(kind, context.session_id)
            if kind in ("open", "zero_duration"):
                connection.execute(text("""
                    UPDATE ops.sessions SET ended_at=:end, end_reason=:reason WHERE session_id=:sid
                """), dict(sid=sid, end=None if kind == "open" else START,
                           reason=None if kind == "open" else "logout"))
            timings = [(START, START + timedelta(hours=1), sid)]
            if kind == "duplicate":
                timings *= 2
            rng = random.Random(42)
            before = rng.getstate()
            with pytest.raises(ValueError, match="payment session"):
                service.plan_user_payment_times_with_connection(connection, context.user_id, 1, timings, rng)
            assert rng.getstate() == before
            assert not snapshot(connection, context.user_id)["payments"]


def test_execution_revalidates_session_if_crash_shortens_after_planning(payment_context):
    context = payment_context
    with engine.begin() as connection:
        update_session_after_crash(connection, context.session_id, START + timedelta(minutes=1))
        with pytest.raises(ValueError, match="outside actual session"):
            service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", context.session_id,
                START + timedelta(minutes=2), 1, random.Random(42),
            )
        assert not snapshot(connection, context.user_id)["payments"]


def test_period_end_payment_after_real_stage_rejects_backdated_starter_grant(payment_context, monkeypatch):
    context = payment_context
    characters = fetch_character_configs_by_id()
    stages = fetch_stage_configs_by_id()
    levels = fetch_required_exp_by_level()
    # Fix the combat outcome only; use the real generator, Service, Repository and Trigger.
    monkeypatch.setattr("src.generators.stage_attempt_generator.determine_stage_battle_result", lambda **kwargs: "win")
    with engine.begin() as connection:
        result, crash_id = generate_and_save_stage_session_with_connection(
            connection, context.user_id, context.session_id, "normal", START,
            START + timedelta(hours=1), stages, levels, characters, None, random.Random(42),
        )
        assert crash_id is None
        assert result.stage_reward_records or result.growth_retry_records
        assert connection.execute(text("""
            SELECT COUNT(*) FROM ops.resource_transactions
            WHERE user_id=:uid AND resource_type IN ('gold', 'growth_material') AND occurred_at > :start
        """), dict(uid=context.user_id, start=START)).scalar_one() > 0
        with pytest.raises(ValueError, match="already saved transaction for the same resource"):
            service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", context.session_id, START, 1, PreferTypeRng(),
            )
        assert not snapshot(connection, context.user_id)["payments"]
        assert_chronological_ledger(connection, context.user_id)


def test_release_inactive_and_nonrepeatable_rules_use_real_products_and_history(payment_context):
    context = payment_context
    release = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"]
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            before = service.select_payment_product_for_user(
                connection, context.user_id, "high", release - timedelta(microseconds=1), PreferTypeRng("gacha_pack"),
            )
            after = service.select_payment_product_for_user(
                connection, context.user_id, "high", release, PreferTypeRng("gacha_pack"),
            )
            assert before in (3, 4) and after == 5
            connection.execute(text("UPDATE ops.products SET is_active=FALSE WHERE product_id=5"))
            assert service.select_payment_product_for_user(
                connection, context.user_id, "high", release, PreferTypeRng("gacha_pack"),
            ) in (3, 4)
            first = service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", context.session_id, START + timedelta(minutes=1), 1, PreferTypeRng(),
            )
            second = service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", context.session_id, START + timedelta(minutes=2), 2, PreferTypeRng(),
            )
            product_ids = connection.execute(text("SELECT product_id FROM ops.payments WHERE payment_id IN (:a,:b) ORDER BY paid_at"),
                                             dict(a=first, b=second)).scalars().all()
            assert product_ids == [2, 3]
            assert_chronological_ledger(connection, context.user_id)
        finally:
            transaction.rollback()


def test_payment_mission_growth_and_gacha_share_transaction_and_chronological_balances(payment_context):
    context = payment_context
    characters = fetch_character_configs_by_id()
    with engine.begin() as connection:
        save_completed_daily_mission(connection, context.user_id, START.date(), START + timedelta(minutes=1), 1)
        payment_id = service.generate_and_save_payment_with_connection(
            connection, context.user_id, "low", context.session_id, START + timedelta(minutes=2), 1, PreferTypeRng(),
        )
        growth_id = generate_and_save_daily_growth_action_with_connection(
            connection, context.user_id, context.session_id, "hardcore", True,
            START + timedelta(minutes=3), random.Random(0),
        )
        _, pulls, _ = generate_and_save_gacha_pull_results_with_connection(
            connection, context.user_id, context.session_id, START + timedelta(minutes=4),
            "ADENA_PICKUP", "hardcore", characters, random.Random(0),
        )
        assert growth_id is not None and pulls
        grant_rows = connection.execute(text("""
            SELECT resource_type, amount_delta, occurred_at, session_id FROM ops.resource_transactions
            WHERE reference_type='payment' AND reference_id=:pid ORDER BY resource_type
        """), {"pid": payment_id}).all()
        assert grant_rows == [(resource, amount, START + timedelta(minutes=2), context.session_id)
                              for resource, amount in [("diamond", 100), ("gacha_ticket", 10),
                                                       ("gold", 100000), ("growth_material", 1200)]]
        assert_chronological_ledger(connection, context.user_id)


def test_failed_grant_rolls_back_payment_earlier_grant_session_and_mission(payment_context, monkeypatch):
    context = payment_context
    with engine.connect() as connection:
        before = snapshot(connection, context.user_id)
    original = service.insert_payment_grant_resource_transactions
    observed = []

    def fail_after_first_grant(**kwargs):
        original(**{**kwargs, "grants": {"grant_diamonds": kwargs["grants"]["grant_diamonds"]}})
        observed.append(snapshot(kwargs["connection"], context.user_id))
        kwargs["connection"].execute(text("""
            INSERT INTO ops.resource_transactions (user_id, resource_type, amount_delta, transaction_type, occurred_at)
            VALUES (:uid, 'gold', -1000000000, 'growth_cost', :at)
        """), dict(uid=context.user_id, at=kwargs["occurred_at"]))

    monkeypatch.setattr(service, "insert_payment_grant_resource_transactions", fail_after_first_grant)
    with pytest.raises(DBAPIError, match="Insufficient resource balance"):
        with engine.begin() as connection:
            session_id = insert_session(connection, context.user_id, START + timedelta(hours=2))
            save_completed_daily_mission(connection, context.user_id, START.date(), START + timedelta(hours=2, minutes=1), 1)
            service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", session_id,
                START + timedelta(hours=2, minutes=2), 1, PreferTypeRng(),
            )
    assert len(observed) == 1 and observed[0]["payments"]
    assert len(observed[0]["resource_transactions"]) == len(before["resource_transactions"]) + 2
    with engine.connect() as connection:
        assert snapshot(connection, context.user_id) == before


def test_price_trigger_error_rolls_back_prior_payment_and_grants(payment_context):
    context = payment_context
    with engine.connect() as connection:
        before = snapshot(connection, context.user_id)
    with pytest.raises(DBAPIError, match="does not match product price"):
        with engine.begin() as connection:
            service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", context.session_id, START, 1, PreferTypeRng(),
            )
            insert_payment(connection, dict(user_id=context.user_id, product_id=3,
                                           paid_at=START + timedelta(minutes=1), amount_krw=1201,
                                           status="succeeded", provider_reference=f"wrong-price-{context.user_id}"))
    with engine.connect() as connection:
        assert snapshot(connection, context.user_id) == before


@pytest.mark.parametrize("resource,preferred,rejected", [("gold", "starter_pack", True), ("stamina", "diamond", False)])
def test_backdated_grant_is_rejected_only_for_related_resources(payment_context, resource, preferred, rejected):
    context = payment_context
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO ops.resource_transactions (user_id, resource_type, amount_delta, transaction_type, occurred_at)
            VALUES (:uid, :resource, 1, 'admin_adjustment', :at)
        """), dict(uid=context.user_id, resource=resource, at=START + timedelta(minutes=10)))
        arguments = (connection, context.user_id, "low", context.session_id,
                     START + timedelta(minutes=5), 1, PreferTypeRng(preferred))
        if rejected:
            with pytest.raises(ValueError, match="already saved transaction for the same resource"):
                service.generate_and_save_payment_with_connection(*arguments)
            assert not snapshot(connection, context.user_id)["payments"]
        else:
            assert service.generate_and_save_payment_with_connection(*arguments) > 0
            assert_chronological_ledger(connection, context.user_id)


def test_real_trigger_allows_future_grant_to_fund_earlier_cost(payment_context):
    """현재 DB 제약의 한계를 증명한다. 이 경로를 owner 통합으로 허용하지 않는다."""
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("""
                INSERT INTO ops.resource_transactions (user_id, resource_type, amount_delta, transaction_type, occurred_at)
                VALUES (:uid, 'gold', -9000, 'admin_adjustment', :at)
            """), dict(uid=context.user_id, at=START - timedelta(seconds=1)))
            service.generate_and_save_payment_with_connection(
                connection, context.user_id, "low", context.session_id,
                START + timedelta(minutes=10), 1, PreferTypeRng(),
            )
            # The real Growth service reads the future-funded current balance, not an as-of balance.
            growth_id = generate_and_save_daily_growth_action_with_connection(
                connection, context.user_id, context.session_id, "hardcore", True,
                START + timedelta(minutes=5), PreferTypeRng("rarity_upgrade"),
            )
            assert growth_id is not None
            rows = connection.execute(text("""
                SELECT balance_after, SUM(amount_delta) OVER (ORDER BY occurred_at, resource_transaction_id) AS by_time
                FROM ops.resource_transactions WHERE user_id=:uid AND resource_type='gold' ORDER BY occurred_at
            """), {"uid": context.user_id}).all()
            assert any(row.by_time < 0 for row in rows)
            assert any(row.balance_after != row.by_time for row in rows)
        finally:
            transaction.rollback()


def test_wrapper_matches_split_execution_and_rng_state_with_real_sql(payment_context):
    context = payment_context
    outputs = []
    for split in (False, True):
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                rng = random.Random(1729)
                if split:
                    count = determine_seven_day_payment_count("high", rng)
                    actual = fetch_user_payment_session_timings(connection, context.user_id, [context.session_id])
                    plan = generate_payment_times_for_period(count, actual, rng)
                    for sequence, (at, sid) in enumerate(plan, 1):
                        service.generate_and_save_payment_with_connection(
                            connection, context.user_id, "high", sid, at, sequence, rng,
                        )
                else:
                    service.generate_and_save_user_payments_with_connection(
                        connection, context.user_id, "high", context.timings, rng,
                    )
                assert_chronological_ledger(connection, context.user_id)
                outputs.append((snapshot(connection, context.user_id), rng.getstate()))
            finally:
                transaction.rollback()
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("product_id,product_type,price,grants", [
    (1, "monthly_pass", 9900, (300, 0, 0, 0)),
    (2, "starter_pack", 4900, (100, 100000, 1200, 10)),
    (3, "diamond", 1200, (120, 0, 0, 0)),
    (4, "diamond", 11900, (1300, 0, 0, 0)),
    (5, "gacha_pack", 33000, (500, 0, 0, 30)),
])
def test_preparation_in_readonly_transaction_fixes_real_price_and_grants(
    payment_context, product_id, product_type, price, grants,
):
    context = payment_context

    class PreferProductRng(PreferTypeRng):
        def choices(self, population, weights=None, *, cum_weights=None, k=1):
            if population and isinstance(population[0], dict):
                return [next(product for product in population if product["product_id"] == product_id)]
            return super().choices(population, weights, cum_weights=cum_weights, k=k)

    statements = []

    def record_sql(conn, cursor, statement, parameters, execution_context, executemany):
        statements.append(statement.strip().upper())

    with engine.begin() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        before = snapshot(connection, context.user_id)
        event.listen(connection, "before_cursor_execute", record_sql)
        try:
            prepared = service.prepare_payment_records_with_connection(
                connection, context.user_id, "high", [(START, context.session_id)],
                1, PreferProductRng(product_type),
            )
        finally:
            event.remove(connection, "before_cursor_execute", record_sql)
        assert len(statements) == 3
        assert all(statement.startswith("SELECT ") for statement in statements)
        record = prepared[0]
        assert (record.user_id, record.session_id, record.paid_at) == (
            context.user_id, context.session_id, START,
        )
        assert record.product_id == product_id and record.amount_krw == price
        assert (record.grant_diamonds, record.grant_gold,
                record.grant_material, record.grant_tickets) == grants
        assert snapshot(connection, context.user_id) == before
        assert connection.in_transaction()


def test_preparation_reservations_do_not_become_successful_purchases(payment_context):
    context = payment_context
    with engine.begin() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        before = snapshot(connection, context.user_id)
        records = service.prepare_payment_records_with_connection(
            connection, context.user_id, "low",
            [(START + timedelta(minutes=2), context.session_id),
             (START + timedelta(minutes=1), context.session_id)],
            10, PreferTypeRng(),
        )
        assert [record.product_id for record in records] == [2, 3]
        assert [record.payment_sequence for record in records] == [10, 11]
        # 취소된 잠정 결제는 DB 성공 이력도 다음 호출의 예약도 남기지 않는다.
        next_records = service.prepare_payment_records_with_connection(
            connection, context.user_id, "low", [(records[0].paid_at, context.session_id)],
            12, PreferTypeRng(),
        )
        assert next_records[0].product_id == 2
        assert next_records[0].provider_reference not in {r.provider_reference for r in records}
        assert snapshot(connection, context.user_id) == before


@pytest.mark.parametrize("status,expected_product_id", [
    ("succeeded", 3), ("failed", 2), ("cancelled", 2),
])
def test_preparation_uses_only_successful_purchase_history(payment_context, status, expected_product_id):
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            insert_payment(connection, dict(
                user_id=context.user_id, product_id=2, paid_at=START,
                amount_krw=4900, status=status,
                provider_reference=f"prepare-history-{context.user_id}-{status}",
            ))
            before = snapshot(connection, context.user_id)
            records = service.prepare_payment_records_with_connection(
                connection, context.user_id, "low", [(START, context.session_id)],
                2, PreferTypeRng(),
            )
            assert records[0].product_id == expected_product_id
            assert snapshot(connection, context.user_id) == before
        finally:
            transaction.rollback()


@pytest.mark.parametrize("offset,expected_type", [(-1, "diamond"), (0, "gacha_pack"), (1, "gacha_pack")])
def test_preparation_release_boundary_and_inactive_filter(payment_context, offset, expected_type):
    context = payment_context
    release = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"]
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            session_id = insert_session(connection, context.user_id,
                                        release - timedelta(minutes=1), release + timedelta(minutes=1))
            paid_at = release + timedelta(microseconds=offset)
            record = service.prepare_payment_records_with_connection(
                connection, context.user_id, "high", [(paid_at, session_id)],
                1, PreferTypeRng("gacha_pack"),
            )[0]
            assert (record.product_id == 5) == (expected_type == "gacha_pack")
            connection.execute(text("UPDATE ops.products SET is_active=FALSE WHERE product_id=5"))
            record = service.prepare_payment_records_with_connection(
                connection, context.user_id, "high", [(paid_at, session_id)],
                2, PreferTypeRng("gacha_pack"),
            )[0]
            assert record.product_id in (3, 4)
        finally:
            transaction.rollback()


@pytest.mark.parametrize("kind", ["missing", "other_owner", "crash_shortened"])
def test_preparation_validates_stored_session_before_using_rng(payment_context, kind):
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            sid = {"missing": -1, "other_owner": context.other_session_id}.get(kind, context.session_id)
            # missing은 양의 미존재 ID로 전달하여 실제 Session 조회를 검증한다.
            if kind == "missing":
                sid = 9_000_000_000_000_000_000
            if kind == "crash_shortened":
                update_session_after_crash(connection, sid, START + timedelta(minutes=1))
            rng = random.Random(11)
            before_rng = rng.getstate()
            before_db = snapshot(connection, context.user_id)
            with pytest.raises(ValueError, match="payment session|outside stored session time"):
                service.prepare_payment_records_with_connection(
                    connection, context.user_id, "low", [(START + timedelta(minutes=2), sid)],
                    1, rng,
                )
            assert rng.getstate() == before_rng
            assert snapshot(connection, context.user_id) == before_db
        finally:
            transaction.rollback()


def test_preparation_midway_exhaustion_has_no_db_effect_and_keeps_rng_consumption(payment_context):
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            # 후보 소진을 재현하는 변경은 테스트 transaction 안에서만 수행한다.
            connection.execute(text("UPDATE ops.products SET is_active=FALSE WHERE product_id <> 2"))
            before = snapshot(connection, context.user_id)
            rng = random.Random(11)
            before_rng = rng.getstate()
            with pytest.raises(ValueError, match="No available payment product types"):
                service.prepare_payment_records_with_connection(
                    connection, context.user_id, "low",
                    [(START, context.session_id), (START + timedelta(minutes=1), context.session_id)],
                    1, rng,
                )
            assert snapshot(connection, context.user_id) == before
            assert rng.getstate() != before_rng
            # 실패해도 연결은 caller의 transaction 안에서 계속 사용 가능하다.
            assert connection.in_transaction()
            retry = service.prepare_payment_records_with_connection(
                connection, context.user_id, "low", [(START, context.session_id)],
                3, random.Random(11),
            )
            assert retry[0].product_id == 2
        finally:
            transaction.rollback()


PREPARED_PRODUCT_VALUES = {
    1: (9900, 300, 0, 0, 0),
    2: (4900, 100, 100000, 1200, 10),
    3: (1200, 120, 0, 0, 0),
    4: (11900, 1300, 0, 0, 0),
    5: (33000, 500, 0, 0, 30),
}


def fixed_payment(context, product_id=2, paid_at=START, sequence=1):
    price, diamonds, gold, material, tickets = PREPARED_PRODUCT_VALUES[product_id]
    return PreparedPaymentRecord(
        context.user_id, context.session_id, paid_at, sequence, product_id, price,
        f"fixed-{context.user_id}-{sequence}", diamonds, gold, material, tickets,
    )


@pytest.mark.parametrize("product_id", [1, 2, 3, 4, 5])
def test_prepared_save_commits_fixed_product_values_and_real_payment_references(payment_context, product_id):
    context = payment_context
    prepared = fixed_payment(context, product_id)
    before_prepared = asdict(prepared)
    rng = random.Random(42)
    before_rng = rng.getstate()
    with engine.begin() as connection:
        with patch.object(service, "select_payment_product_for_user", side_effect=AssertionError("no redraw")), \
             patch.object(service, "generate_payment_provider_reference", side_effect=AssertionError("no new reference")):
            payment_id = service.save_prepared_payment_with_connection(connection, prepared)
        assert connection.in_transaction()
    assert rng.getstate() == before_rng and asdict(prepared) == before_prepared
    with engine.connect() as connection:
        row = connection.execute(text("SELECT * FROM ops.payments WHERE payment_id=:pid"),
                                 {"pid": payment_id}).mappings().one()
        assert (row["user_id"], row["product_id"], row["paid_at"], row["amount_krw"],
                row["provider_reference"], row["status"]) == (
            prepared.user_id, prepared.product_id, prepared.paid_at, prepared.amount_krw,
            prepared.provider_reference, "succeeded",
        )
        grants = connection.execute(text("""
            SELECT resource_type, amount_delta, session_id, occurred_at, transaction_type
            FROM ops.resource_transactions WHERE reference_type='payment' AND reference_id=:pid
            ORDER BY resource_transaction_id
        """), {"pid": payment_id}).mappings().all()
        expected = [(resource, amount) for resource, amount in (
            ("diamond", prepared.grant_diamonds), ("gold", prepared.grant_gold),
            ("growth_material", prepared.grant_material), ("gacha_ticket", prepared.grant_tickets),
        ) if amount > 0]
        assert [(row["resource_type"], row["amount_delta"]) for row in grants] == expected
        assert all(row["session_id"] == prepared.session_id and row["occurred_at"] == prepared.paid_at
                   and row["transaction_type"] == "payment_grant" for row in grants)
        assert_chronological_ledger(connection, context.user_id)


@pytest.mark.parametrize("reason,offset,allowed", [
    ("logout", 0, True), ("completed", 0, True), ("crash", -1, True),
    ("crash", 0, False), ("crash", 1, False),
])
def test_prepared_save_rechecks_actual_normal_or_crash_end(payment_context, reason, offset, allowed):
    context = payment_context
    end = START + timedelta(minutes=10)
    prepared = fixed_payment(context, paid_at=end + timedelta(microseconds=offset))
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("UPDATE ops.sessions SET ended_at=:end,end_reason=:reason WHERE session_id=:sid"),
                               dict(end=end, reason=reason, sid=context.session_id))
            before = snapshot(connection, context.user_id)
            if allowed:
                service.save_prepared_payment_with_connection(connection, prepared)
                assert_chronological_ledger(connection, context.user_id)
            else:
                with pytest.raises(ValueError, match="outside valid session time"):
                    service.save_prepared_payment_with_connection(connection, prepared)
                assert snapshot(connection, context.user_id) == before
        finally:
            transaction.rollback()


@pytest.mark.parametrize("kind", ["missing", "other_owner", "open", "zero"])
def test_prepared_save_rejects_invalid_actual_session(payment_context, kind):
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            prepared = fixed_payment(context)
            if kind == "missing":
                prepared = replace(prepared, session_id=9_000_000_000_000_000_000)
            elif kind == "other_owner":
                prepared = replace(prepared, session_id=context.other_session_id)
            else:
                connection.execute(text("UPDATE ops.sessions SET ended_at=:end,end_reason=:reason WHERE session_id=:sid"),
                                   dict(end=None if kind == "open" else START,
                                        reason=None if kind == "open" else "logout", sid=context.session_id))
            before = snapshot(connection, context.user_id)
            with pytest.raises(ValueError, match="ended session belonging"):
                service.save_prepared_payment_with_connection(connection, prepared)
            assert snapshot(connection, context.user_id) == before
        finally:
            transaction.rollback()


@pytest.mark.parametrize("status,allowed", [("succeeded", False), ("failed", True), ("cancelled", True)])
def test_prepared_save_nonrepeatable_uses_only_successful_history(payment_context, status, allowed):
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            insert_payment(connection, dict(user_id=context.user_id, product_id=2, paid_at=START,
                                           amount_krw=4900, status=status, provider_reference=f"history-{context.user_id}"))
            prepared = fixed_payment(context, paid_at=START + timedelta(minutes=1))
            before = snapshot(connection, context.user_id)
            if allowed:
                service.save_prepared_payment_with_connection(connection, prepared)
            else:
                with pytest.raises(ValueError, match="already been purchased successfully"):
                    service.save_prepared_payment_with_connection(connection, prepared)
                assert snapshot(connection, context.user_id) == before
        finally:
            transaction.rollback()


def test_prepared_save_rejects_second_nonrepeatable_success_in_same_transaction(payment_context):
    context = payment_context
    with engine.begin() as connection:
        service.save_prepared_payment_with_connection(connection, fixed_payment(context))
        before = snapshot(connection, context.user_id)
        with pytest.raises(ValueError, match="already been purchased successfully"):
            service.save_prepared_payment_with_connection(connection, fixed_payment(context, sequence=2))
        assert snapshot(connection, context.user_id) == before


def test_prepared_save_duplicate_reference_rolls_back_earlier_success(payment_context):
    context = payment_context
    prepared = fixed_payment(context, product_id=3)
    with engine.connect() as connection:
        before = snapshot(connection, context.user_id)
    with pytest.raises(DBAPIError, match="uq_payments_provider_reference"):
        with engine.begin() as connection:
            service.save_prepared_payment_with_connection(connection, prepared)
            service.save_prepared_payment_with_connection(connection, prepared)
    with engine.connect() as connection:
        assert snapshot(connection, context.user_id) == before


@pytest.mark.parametrize("resource", ["gold", "diamond", "growth_material", "gacha_ticket", "stamina"])
def test_prepared_save_rejects_future_transactions_only_for_positive_grant_resources(payment_context, resource):
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("""
                INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:resource,1,'initial_balance',:at)
            """), dict(uid=context.user_id, resource=resource, at=START + timedelta(minutes=20)))
            before = snapshot(connection, context.user_id)
            prepared = fixed_payment(context, paid_at=START + timedelta(minutes=10))
            if resource == "stamina":
                service.save_prepared_payment_with_connection(connection, prepared)
                assert_chronological_ledger(connection, context.user_id)
            else:
                with pytest.raises(ValueError, match="precedes an already saved"):
                    service.save_prepared_payment_with_connection(connection, prepared)
                assert snapshot(connection, context.user_id) == before
        finally:
            transaction.rollback()


def test_prepared_save_price_change_uses_db_trigger_and_rolls_back_prior_writes(payment_context):
    context = payment_context
    with engine.connect() as connection:
        before = snapshot(connection, context.user_id)
    with pytest.raises(DBAPIError, match="does not match product price"):
        with engine.begin() as connection:
            prepared = service.prepare_payment_records_with_connection(
                connection, context.user_id, "middle", [(START + timedelta(minutes=1), context.session_id)],
                2, PreferTypeRng(),
            )[0]
            assert prepared.product_id == 2
            service.save_prepared_payment_with_connection(connection, fixed_payment(context, product_id=3))
            connection.execute(text("UPDATE ops.products SET price_krw=price_krw+1 WHERE product_id=2"))
            service.save_prepared_payment_with_connection(connection, prepared)
    with engine.connect() as connection:
        assert snapshot(connection, context.user_id) == before


@pytest.mark.parametrize("change", ["inactive", "grants"])
def test_prepared_save_does_not_replace_fixed_data_after_master_change(payment_context, change):
    context = payment_context
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            prepared = service.prepare_payment_records_with_connection(
                connection, context.user_id, "middle", [(START, context.session_id)], 1, PreferTypeRng(),
            )[0]
            before = snapshot(connection, context.user_id)
            if change == "inactive":
                connection.execute(text("UPDATE ops.products SET is_active=FALSE WHERE product_id=2"))
                with pytest.raises(ValueError, match="must be active"):
                    service.save_prepared_payment_with_connection(connection, prepared)
                assert snapshot(connection, context.user_id) == before
            else:
                connection.execute(text("UPDATE ops.products SET grant_gold=999999 WHERE product_id=2"))
                payment_id = service.save_prepared_payment_with_connection(connection, prepared)
                amount = connection.execute(text("""
                    SELECT amount_delta FROM ops.resource_transactions
                    WHERE reference_type='payment' AND reference_id=:pid AND resource_type='gold'
                """), {"pid": payment_id}).scalar_one()
                assert amount == prepared.grant_gold == 100000
        finally:
            transaction.rollback()


@pytest.mark.parametrize("offset,allowed", [(-1, False), (0, True)])
def test_prepared_save_release_boundary_in_real_db(payment_context, offset, allowed):
    context = payment_context
    release = PAYMENT_PRODUCT_AVAILABLE_FROM["ADENA_GACHA_PACK"]
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            sid = insert_session(connection, context.user_id, release - timedelta(minutes=1), release + timedelta(minutes=1))
            prepared = replace(fixed_payment(context, 5, release + timedelta(microseconds=offset)), session_id=sid)
            if allowed:
                service.save_prepared_payment_with_connection(connection, prepared)
            else:
                before = snapshot(connection, context.user_id)
                with pytest.raises(ValueError, match="not released"):
                    service.save_prepared_payment_with_connection(connection, prepared)
                assert snapshot(connection, context.user_id) == before
        finally:
            transaction.rollback()


def test_prepared_save_partial_grant_failure_rolls_back_payment_prior_grants_and_session(payment_context, monkeypatch):
    context = payment_context
    original = service.insert_payment_grant_resource_transactions
    observed = []

    def fail_after_diamond_grant(**kwargs):
        original(**{**kwargs, "grants": {"grant_diamonds": kwargs["grants"]["grant_diamonds"]}})
        observed.append(snapshot(kwargs["connection"], context.user_id))
        kwargs["connection"].execute(text("""
            INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
            VALUES (:uid,'gold',-1000000000,'growth_cost',:at)
        """), dict(uid=context.user_id, at=kwargs["occurred_at"]))

    with engine.connect() as connection:
        before = snapshot(connection, context.user_id)
    with pytest.raises(DBAPIError, match="Insufficient resource balance"):
        with engine.begin() as connection:
            service.save_prepared_payment_with_connection(connection, fixed_payment(context, 3))
            sid = insert_session(connection, context.user_id, START + timedelta(hours=2))
            prepared = replace(fixed_payment(context, paid_at=START + timedelta(hours=2), sequence=2), session_id=sid)
            monkeypatch.setattr(service, "insert_payment_grant_resource_transactions", fail_after_diamond_grant)
            service.save_prepared_payment_with_connection(connection, prepared)
    assert len(observed[0]["payments"]) == 2
    assert len(observed[0]["sessions"]) == len(before["sessions"]) + 1
    assert len(observed[0]["resource_transactions"]) == len(before["resource_transactions"]) + 2
    with engine.connect() as connection:
        assert snapshot(connection, context.user_id) == before


def test_prepared_save_serializes_same_user_across_sessions_before_purchase_check(payment_context):
    context = payment_context
    with engine.begin() as connection:
        other_sid = insert_session(connection, context.user_id, START + timedelta(hours=2))
    second_prepared = replace(fixed_payment(context, paid_at=START + timedelta(hours=2), sequence=2), session_id=other_sid)
    with engine.connect() as first, engine.connect() as second:
        assert first.get_isolation_level() == second.get_isolation_level() == "READ COMMITTED"
        # get_isolation_level은 SQLAlchemy transaction을 시작하지 않는다.
        first_transaction = first.begin()
        try:
            service.save_prepared_payment_with_connection(first, fixed_payment(context))
            with pytest.raises(DBAPIError, match="lock timeout"):
                with second.begin():
                    second.execute(text("SET LOCAL lock_timeout='100ms'"))
                    service.save_prepared_payment_with_connection(second, second_prepared)
            first_transaction.commit()
        finally:
            if first_transaction.is_active:
                first_transaction.rollback()
        with second.begin():
            with pytest.raises(ValueError, match="already been purchased successfully"):
                service.save_prepared_payment_with_connection(second, second_prepared)
