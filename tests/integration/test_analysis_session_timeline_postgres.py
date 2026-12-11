"""기존 기록 저장 뒤 통합 원장을 실제 PostgreSQL Trigger/제약으로 검증한다."""

import random
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.analysis_session_timeline_models import PlannedMissionCompletion
from src.models.payment_models import PreparedPaymentRecord
from src.repositories.master_data_repository import (
    fetch_character_configs_by_id, fetch_required_exp_by_level, fetch_stage_configs_by_id,
)
from src.repositories.stage_attempt_repository import fetch_player_simulation_state
from src.services import analysis_session_timeline_service as timeline
from src.services import payment_service, stage_attempt_service as stage
from src.services.gacha_service import generate_and_save_gacha_pull_results_with_connection

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
END = START + timedelta(minutes=30)


@pytest.fixture
def context(postgres_sample):
    user_id, other_id = postgres_sample
    with engine.begin() as connection:
        session_id = connection.execute(text("""
            INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
            VALUES (:uid,1,'ios',:start,:end,'logout') RETURNING session_id
        """), dict(uid=user_id, start=START, end=END)).scalar_one()
        for resource, delta in (("gold", -9999), ("growth_material", -999)):
            connection.execute(text("""
                INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:resource,:delta,'growth_cost',:at)
            """), dict(uid=user_id, resource=resource, delta=delta, at=START - timedelta(days=1)))
    value = SimpleNamespace(user_id=user_id, other_id=other_id, session_id=session_id,
                            end=END, stages=fetch_stage_configs_by_id(),
                            levels=fetch_required_exp_by_level(), characters=fetch_character_configs_by_id())
    try:
        yield value
    finally:
        # 공통 fixture보다 먼저 이번 사용자 소유의 논리 참조/Stage FK를 제거한다.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM ops.crash_events WHERE user_id=:uid"), dict(uid=user_id))
            connection.execute(text("DELETE FROM ops.payments WHERE user_id=:uid"), dict(uid=user_id))
            connection.execute(text("""
                DELETE FROM ops.stage_party_members WHERE stage_attempt_id IN
                    (SELECT a.stage_attempt_id FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid)
            """), dict(uid=user_id))
            connection.execute(text("DELETE FROM ops.stage_attempts WHERE session_id IN (SELECT session_id FROM ops.sessions WHERE user_id=:uid)"), dict(uid=user_id))


def payment(context, seconds, product=2, sequence=1):
    price, grants = {2: (4900, (100, 100000, 1200, 10)), 3: (1200, (120, 0, 0, 0)),
                     5: (33000, (500, 0, 0, 30))}[product]
    return PreparedPaymentRecord(context.user_id, context.session_id, START + timedelta(seconds=seconds),
                                 sequence, product, price, f"timeline-{context.user_id}-{sequence}", *grants)


def mission(context, seconds=500):
    at = START + timedelta(seconds=seconds)
    return PlannedMissionCompletion(context.user_id, at.astimezone(GAME_TIMEZONE).date(), at, 1)


def force_battles(monkeypatch, results=("loss",) * 4, action=None, crash=False):
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=4))
    monkeypatch.setattr(generator, "should_attempt_new_stage", Mock(return_value=True))
    duration, timing = generator.determine_stage_attempt_duration, generator.generate_stage_attempt_timing
    # 실제 구간의 최솟값과 허용된 0초 시작 지연을 사용한다.
    fixed_rng = SimpleNamespace(randint=lambda minimum, maximum: minimum)
    monkeypatch.setattr(generator, "determine_stage_attempt_duration", lambda **kw: duration(**{**kw, "rng": fixed_rng}))
    monkeypatch.setattr(generator, "generate_stage_attempt_timing", lambda **kw: timing(**{**kw, "rng": fixed_rng}))
    monkeypatch.setattr(generator, "determine_stage_battle_result", Mock(side_effect=list(results)))
    monkeypatch.setattr(generator, "determine_post_loss_action", lambda action_probabilities, rng: (
        action if action else "growth_retry" if action_probabilities["growth_retry"] > 0 else "immediate_retry"
    ))
    monkeypatch.setattr(generator, "select_growth_type", Mock(return_value="character_level"))
    monkeypatch.setattr(generator, "determine_growth_power_gain", Mock(return_value=20))
    if crash:
        monkeypatch.setattr(generator, "should_generate_crash", Mock(side_effect=[False, False, True]))


def prepare(connection, context, payments=(), crash=False):
    rng = random.Random(42)
    incident = dict(starts_at=START, ends_at=END, target_platform="ios", target_version_id=1,
                    target_stage_id=3, parameter_config=dict(baseline_crash_probability=0.01,
                    incident_crash_probability=0.18, crash_code="TIMELINE_TEST")) if crash else None
    prepared = stage.prepare_stage_session_with_connection(
        connection, context.user_id, context.session_id, "normal", START, context.end,
        context.stages, context.levels, context.characters, None, rng,
        platform="ios" if crash else None, game_version_id=1 if crash else None,
        incident_rule=incident, prepared_payments=payments,
    )
    return prepared, rng, incident


def save_records(connection, context, prepared, incident=None, version=1):
    return stage.save_stage_session_records_with_connection(
        connection, context.user_id, context.session_id, prepared,
        game_version_id=version if incident else None, incident_rule=incident,
    )


def assert_ledger(connection, context, prepared):
    invalid = connection.execute(text("""
        WITH ordered AS (
            SELECT balance_after,SUM(amount_delta) OVER(PARTITION BY resource_type
                ORDER BY occurred_at,resource_transaction_id ROWS UNBOUNDED PRECEDING) AS total
            FROM ops.resource_transactions WHERE user_id=:uid
        ) SELECT COUNT(*) FROM ordered WHERE total <> balance_after OR total < 0
    """), dict(uid=context.user_id)).scalar_one()
    assert invalid == 0
    times = connection.execute(text("SELECT occurred_at FROM ops.resource_transactions WHERE user_id=:uid ORDER BY resource_transaction_id"),
                               dict(uid=context.user_id)).scalars().all()
    assert times == sorted(times)
    assert fetch_player_simulation_state(connection, context.user_id) == prepared.result.updated_player_state
    levels, powers, _, _ = stage.fetch_user_character_state(connection, context.user_id)
    assert all(powers[key] == value for key, value in prepared.result.updated_power_contribution_by_character_id.items())
    assert levels == prepared.result.updated_breakthrough_level_by_character_id
    mismatches = connection.execute(text("""
        SELECT COUNT(*) FROM ops.user_resources r WHERE r.user_id=:uid AND
            (r.balance <> (SELECT SUM(t.amount_delta) FROM ops.resource_transactions t
                WHERE t.user_id=r.user_id AND t.resource_type=r.resource_type)
             OR r.updated_at <> (SELECT MAX(t.occurred_at) FROM ops.resource_transactions t
                WHERE t.user_id=r.user_id AND t.resource_type=r.resource_type))
    """), dict(uid=context.user_id)).scalar_one()
    assert mismatches == 0


def snapshot(connection, context):
    state = {}
    for table, key, where in (
        ("users", "user_id", "user_id=:uid"), ("sessions", "session_id", "user_id=:uid"),
        ("user_characters", "user_character_id", "user_id=:uid"),
        ("user_resources", "resource_type", "user_id=:uid"),
        ("resource_transactions", "resource_transaction_id", "user_id=:uid"),
        ("growth_events", "growth_event_id", "user_id=:uid"),
        ("daily_mission_events", "daily_mission_event_id", "user_id=:uid"),
        ("payments", "payment_id", "user_id=:uid"), ("crash_events", "crash_event_id", "user_id=:uid"),
        ("stage_attempts", "stage_attempt_id", "session_id IN (SELECT session_id FROM ops.sessions WHERE user_id=:uid)"),
    ):
        state[table] = [dict(row) for row in connection.execute(text(f"SELECT * FROM ops.{table} WHERE {where} ORDER BY {key}"),
                                                             dict(uid=context.user_id)).mappings()]
    return state


@pytest.mark.parametrize("seconds,first_growth", [(0, 90), (90, 90), (91, 171), (172, 252), (1800, None)])
def test_payment_before_at_or_after_growth_uses_only_available_funds(context, monkeypatch, seconds, first_growth):
    force_battles(monkeypatch)
    payments = [payment(context, seconds)]
    with engine.begin() as connection:
        prepared, rng, incident = prepare(connection, context, payments)
        saved = save_records(connection, context, prepared, incident)
        before_rng = rng.getstate()
        returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
        assert rng.getstate() == before_rng
        assert returned.payments[0].prepared is payments[0]
        assert len(returned.payments) == 1
        growth_times = [row["occurred_at"] for row in prepared.result.growth_retry_records]
        assert (growth_times[0] if growth_times else None) == (
            START + timedelta(seconds=first_growth) if first_growth is not None else None
        )
        assert_ledger(connection, context, prepared)
        at = START + timedelta(seconds=seconds)
        writes = connection.execute(text("""
            SELECT transaction_type FROM ops.resource_transactions WHERE user_id=:uid
                AND occurred_at=:at ORDER BY resource_transaction_id
        """), dict(uid=context.user_id, at=at)).scalars().all()
        if "growth_cost" in writes:
            assert max(i for i, value in enumerate(writes) if value == "payment_grant") < writes.index("growth_cost")


def test_reward_then_payment_then_growth_keeps_saved_attempt_references(context, monkeypatch):
    force_battles(monkeypatch, results=("win", "loss", "loss", "loss"))
    payments = [payment(context, 95)]
    with engine.begin() as connection:
        prepared, _, _ = prepare(connection, context, payments)
        saved = save_records(connection, context, prepared)
        timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
        assert prepared.result.stage_reward_records[0]["occurred_at"] < payments[0].paid_at
        assert prepared.result.growth_retry_records[0]["occurred_at"] > payments[0].paid_at
        references = connection.execute(text("SELECT DISTINCT reference_id FROM ops.resource_transactions WHERE user_id=:uid AND reference_type='stage_attempt' AND transaction_type='stage_reward'"),
                                        dict(uid=context.user_id)).scalars().all()
        assert references == [saved.stage_attempt_ids[0]]
        assert_ledger(connection, context, prepared)


def test_multiple_payments_and_mission_share_ticket_ledger_and_gacha_follows(context, monkeypatch):
    force_battles(monkeypatch)
    payments = [payment(context, 90, sequence=1), payment(context, 500, 5, 2), payment(context, 500, 3, 3)]
    completion = mission(context, 500)
    before = deepcopy(payments)
    with engine.begin() as connection:
        prepared, rng, _ = prepare(connection, context, payments)
        saved = save_records(connection, context, prepared)
        before_rng = rng.getstate()
        returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments, [completion])
        assert rng.getstate() == before_rng and payments == before
        assert [item.prepared.payment_sequence for item in returned.payments] == [1, 2, 3]
        assert returned.missions[0].planned is completion
        tickets = connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='gacha_ticket'"),
                                     dict(uid=context.user_id)).scalar_one()
        assert tickets == 10 + 10 + 30 + 1
        rows = connection.execute(text("SELECT transaction_type,reference_id,session_id FROM ops.resource_transactions WHERE user_id=:uid AND resource_type='gacha_ticket' AND occurred_at=:at ORDER BY resource_transaction_id"),
                                  dict(uid=context.user_id, at=completion.completed_at)).mappings().all()
        assert [row["transaction_type"] for row in rows] == ["payment_grant", "daily_mission_reward"]
        assert rows[1]["session_id"] is None  # 기존 Mission 저장 계약을 보존한다.
        assert_ledger(connection, context, prepared)
        _, pull_ids, _ = generate_and_save_gacha_pull_results_with_connection(
            connection, context.user_id, context.session_id, END, "standard", "light", context.characters, random.Random(7),
        )
        assert pull_ids
        assert connection.execute(text("""
            SELECT COUNT(*) FROM ops.resource_transactions WHERE user_id=:uid AND transaction_type='gacha_cost'
                AND resource_transaction_id <= (SELECT MAX(resource_transaction_id) FROM ops.resource_transactions
                    WHERE user_id=:uid AND transaction_type IN ('payment_grant','daily_mission_reward'))
        """), dict(uid=context.user_id)).scalar_one() == 0


@pytest.mark.parametrize("offset,allowed", [(-1, True), (0, False), (1, False)])
def test_crash_before_exact_and_after_payment_with_real_trigger(context, monkeypatch, offset, allowed):
    force_battles(monkeypatch, crash=True)
    payments = [payment(context, 252 + offset / 1000000)]
    with engine.begin() as connection:
        prepared, rng, incident = prepare(connection, context, payments, crash=True)
        saved = save_records(connection, context, prepared, incident)
        before_rng = rng.getstate()
        returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
        assert len(returned.payments) == int(allowed)
        assert returned.cancelled_payments == (() if allowed else tuple(payments))
        assert prepared.result.stage_attempt_records[-1]["ended_at"] == START + timedelta(seconds=252)
        assert connection.execute(text("SELECT stage_attempt_id FROM ops.crash_events WHERE crash_event_id=:id"),
                                  dict(id=saved.crash_event_id)).scalar_one() == saved.stage_attempt_ids[2]
        assert rng.getstate() == before_rng
        assert_ledger(connection, context, prepared)


@pytest.mark.parametrize("kind", ["short", "zero", "early_end"])
def test_no_battle_or_early_stage_end_keeps_actual_session_payments(context, monkeypatch, kind):
    force_battles(monkeypatch, action="session_end" if kind == "early_end" else None)
    with engine.begin() as connection:
        if kind != "early_end":
            context.end = START if kind == "zero" else START + timedelta(seconds=50)
            connection.execute(text("UPDATE ops.sessions SET ended_at=:end WHERE session_id=:sid"), dict(end=context.end, sid=context.session_id))
        payments = [] if kind == "zero" else [payment(context, (context.end - START).total_seconds())]
        prepared, _, _ = prepare(connection, context, payments)
        saved = save_records(connection, context, prepared)
        returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
        assert len(prepared.result.stage_attempt_records) == (1 if kind == "early_end" else 0)
        assert len(returned.payments) == len(payments)
        assert prepared.result.growth_retry_records == []
        assert_ledger(connection, context, prepared)


def test_replay_stage_resources_or_mission_is_rejected_without_duplicate_writes(context, monkeypatch):
    force_battles(monkeypatch, results=("win",) * 4)
    with engine.begin() as connection:
        prepared, _, _ = prepare(connection, context)
        saved = save_records(connection, context, prepared)
        timeline.save_analysis_session_timeline_with_connection(connection, saved, (), [mission(context)])
        before = snapshot(connection, context)
        with pytest.raises(ValueError, match="already been saved"):
            timeline.save_analysis_session_timeline_with_connection(connection, saved, (), [mission(context)])
        assert snapshot(connection, context) == before
        assert len(before["stage_attempts"]) == len(saved.stage_attempt_ids)
        assert len(before["daily_mission_events"]) == 1


@pytest.mark.parametrize("future_resource", ["gold", "gacha_ticket"])
def test_existing_future_stage_or_mission_resource_is_rejected(context, monkeypatch, future_resource):
    force_battles(monkeypatch, results=("win",) * 4)
    with engine.begin() as connection:
        prepared, _, _ = prepare(connection, context)
        saved = save_records(connection, context, prepared)
        connection.execute(text("""
            INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
            VALUES (:uid,:resource,1,'initial_balance',:at)
        """), dict(uid=context.user_id, resource=future_resource, at=END))
        before = snapshot(connection, context)
        with pytest.raises(ValueError, match="precedes an already saved"):
            timeline.save_analysis_session_timeline_with_connection(connection, saved, (), [mission(context)])
        assert snapshot(connection, context) == before


@pytest.mark.parametrize("failure", ["mission", "partial_payment", "progress", "deferred_crash"])
def test_whole_outer_transaction_rolls_back_records_and_timeline(context, monkeypatch, failure):
    force_battles(monkeypatch, crash=failure == "deferred_crash")
    with engine.connect() as connection:
        before = snapshot(connection, context)
    if failure == "mission":
        original = timeline.save_completed_daily_mission

        def fail(**kw):
            original(**kw)
            raise RuntimeError("timeline failure")

        monkeypatch.setattr(timeline, "save_completed_daily_mission", fail)
    elif failure == "progress":
        original = timeline.update_player_progress_state

        def fail(**kw):
            original(**kw)
            raise RuntimeError("timeline failure")

        monkeypatch.setattr(timeline, "update_player_progress_state", fail)
    elif failure == "partial_payment":
        original = payment_service.insert_payment_grant_resource_transactions

        def fail(**kw):
            original(**{**kw, "grants": {"grant_diamonds": kw["grants"]["grant_diamonds"]}})
            kw["connection"].execute(text("""
                INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'gold',-1000000000,'growth_cost',:at)
            """), dict(uid=kw["user_id"], at=kw["occurred_at"]))

        monkeypatch.setattr(payment_service, "insert_payment_grant_resource_transactions", fail)
    expected = DBAPIError if failure in ("partial_payment", "deferred_crash") else RuntimeError
    with pytest.raises(expected):
        with engine.begin() as connection:
            payments = [payment(context, 0)]
            prepared, _, incident = prepare(connection, context, payments, crash=failure == "deferred_crash")
            version = 1
            if failure == "deferred_crash":
                version = connection.execute(text("SELECT game_version_id FROM ops.game_versions WHERE game_version_id<>1 LIMIT 1")).scalar_one()
            saved = save_records(connection, context, prepared, incident, version)
            timeline.save_analysis_session_timeline_with_connection(
                connection, saved, payments, [] if failure == "deferred_crash" else [mission(context)],
            )
    with engine.connect() as connection:
        assert snapshot(connection, context) == before


def test_stage_without_payment_matches_original_stage_save_and_rng(context):
    outputs = []
    for integrated in (False, True):
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                prepared, rng, _ = prepare(connection, context)
                before_rng = rng.getstate()
                if integrated:
                    saved = save_records(connection, context, prepared)
                    timeline.save_analysis_session_timeline_with_connection(connection, saved)
                else:
                    stage.save_stage_session_with_connection(connection, context.user_id, context.session_id, prepared)
                assert rng.getstate() == before_rng
                rows = connection.execute(text("""
                    SELECT resource_type,amount_delta,balance_after,transaction_type,occurred_at
                    FROM ops.resource_transactions WHERE user_id=:uid ORDER BY resource_transaction_id
                """), dict(uid=context.user_id)).all()
                outputs.append((prepared.result, [tuple(row) for row in rows], rng.getstate()))
                assert_ledger(connection, context, prepared)
            finally:
                transaction.rollback()
    assert outputs[0] == outputs[1]


def test_mission_only_replay_is_rejected_by_existing_date_even_without_stage_events(context, monkeypatch):
    force_battles(monkeypatch)
    with engine.begin() as connection:
        context.end = START + timedelta(seconds=50)
        connection.execute(text("UPDATE ops.sessions SET ended_at=:end WHERE session_id=:sid"), dict(end=context.end, sid=context.session_id))
        prepared, _, _ = prepare(connection, context)
        saved = save_records(connection, context, prepared)
        completed = mission(context, 30)
        assert saved.stage_attempt_ids == []
        timeline.save_analysis_session_timeline_with_connection(connection, saved, (), [completed])
        before = snapshot(connection, context)
        with pytest.raises(ValueError, match="mission date has already been saved"):
            timeline.save_analysis_session_timeline_with_connection(connection, saved, (), [completed])
        assert snapshot(connection, context) == before


@pytest.mark.parametrize("miswire", ["extra_payment", "future_payment"])
def test_mismatched_stage_payment_inputs_cannot_commit_inconsistent_state(context, monkeypatch, miswire):
    force_battles(monkeypatch)
    with engine.connect() as connection:
        before = snapshot(connection, context)
    expected = ValueError if miswire == "extra_payment" else DBAPIError
    with pytest.raises(expected):
        with engine.begin() as connection:
            stage_payments = [] if miswire == "extra_payment" else [payment(context, 0)]
            prepared, _, _ = prepare(connection, context, stage_payments)
            saved = save_records(connection, context, prepared)
            timeline.save_analysis_session_timeline_with_connection(
                connection, saved, [payment(context, 1800 if miswire == "extra_payment" else 172)],
            )
    with engine.connect() as connection:
        assert snapshot(connection, context) == before


@pytest.mark.parametrize("kind", ["owner", "ids"])
def test_actual_session_ownership_and_attempt_id_order_are_verified(context, monkeypatch, kind):
    force_battles(monkeypatch)
    with engine.begin() as connection:
        prepared, _, _ = prepare(connection, context)
        saved = save_records(connection, context, prepared)
        if kind == "owner":
            saved = replace(saved, prepared=replace(saved.prepared, user_id=context.other_id))
        else:
            saved = replace(saved, stage_attempt_ids=list(reversed(saved.stage_attempt_ids)))
        before = snapshot(connection, context)
        with pytest.raises(ValueError):
            timeline.save_analysis_session_timeline_with_connection(connection, saved)
        assert snapshot(connection, context) == before


def test_crash_requires_owner_to_supply_valid_mission_without_rescheduling(context, monkeypatch):
    force_battles(monkeypatch, crash=True)
    invalid_mission = mission(context, 500)
    with engine.begin() as connection:
        prepared, rng, incident = prepare(connection, context, crash=True)
        saved = save_records(connection, context, prepared, incident)
        before = snapshot(connection, context)
        before_rng = rng.getstate()
        with pytest.raises(ValueError, match="Mission user/time"):
            timeline.save_analysis_session_timeline_with_connection(connection, saved, (), [invalid_mission])
        assert snapshot(connection, context) == before
        assert invalid_mission.completed_at == START + timedelta(seconds=500)
        returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, (), [mission(context, 200)])
        assert len(returned.missions) == 1 and rng.getstate() == before_rng
        assert_ledger(connection, context, prepared)
