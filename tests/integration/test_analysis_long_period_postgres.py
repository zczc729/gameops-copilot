"""Sparse single-user periods reuse the existing real E1/D2 regression fixtures."""
from collections import defaultdict
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import ANALYSIS_START
from src.repositories.historical_payment_repository import insert_historical_payment_with_snapshot
from src.services import data_generation_service as owner
from src.generators import stage_attempt_generator as stage
from test_analysis_period_payment_postgres import (
    context, record, canonical_state, assert_ledger, fixed_daily_growth,
)
from test_analysis_refund_gap_completion_postgres import gap_owner as base_gap_owner, rows
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_reconnection_closed_days_postgres import reconnect_owner
import test_analysis_period_barrier_postgres as boundary


@pytest.fixture(params=[7, 8, 30, 90])
def gap_owner(base_gap_owner, request):
    g = base_gap_owner
    # fixed_sessions in the existing fixture sets its own start/end. Extend only
    # after that setup; keep real writes limited to the explicitly listed rows.
    g.context.arguments["end_date"] = g.context.arguments["start_date"] + timedelta(days=request.param - 1)
    return g


def assert_observation_and_final_wallet(connection, uid, h):
    """The H-exclusive observation balance is distinct from the final wallet."""
    assert_ledger(connection, uid)
    observed, following = defaultdict(int), defaultdict(int)
    for row in rows(connection, uid):
        (observed if row["occurred_at"] < h else following)[row["resource_type"]] += row["amount_delta"]
    wallet = dict(connection.execute(text(
        "SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"
    ), dict(uid=uid)).all())
    for resource in set(wallet) | set(observed) | set(following):
        assert wallet.get(resource, 0) == observed[resource] + following[resource]
        assert observed[resource] >= 0
    invalid = connection.execute(text("""
        SELECT COUNT(*) FROM ops.resource_transactions t
        WHERE t.user_id=:uid AND (
            (t.reference_type='payment' AND NOT EXISTS (
                SELECT 1 FROM ops.payments p WHERE p.payment_id=t.reference_id AND p.user_id=t.user_id))
            OR (t.reference_type='refund' AND NOT EXISTS (
                SELECT 1 FROM ops.refunds r JOIN ops.payments p USING(payment_id)
                WHERE r.refund_id=t.reference_id AND p.user_id=t.user_id))
            OR (t.reference_type='stage_attempt' AND NOT EXISTS (
                SELECT 1 FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
                WHERE a.stage_attempt_id=t.reference_id AND s.user_id=t.user_id AND a.session_id=t.session_id))
            OR (t.reference_type='growth_event' AND NOT EXISTS (
                SELECT 1 FROM ops.growth_events e WHERE e.growth_event_id=t.reference_id
                  AND e.user_id=t.user_id AND e.session_id IS NOT DISTINCT FROM t.session_id)))
    """), dict(uid=uid)).scalar_one()
    assert invalid == 0
    return observed, following, wallet


@pytest.mark.parametrize("inside", ["required"], indirect=True)
def test_long_period_crossing_session_settles_q_before_future_economy(inside):
    boundary.test_owner_crossing_fixed_battle_drains_q_before_future_reward_and_growth(inside, 0)
    q, h = boundary.bounds(inside)
    assert owner._analysis_period_bounds(SimpleNamespace(end_date=inside.context.arguments["end_date"])) == (q, h)
    with engine.connect() as connection:
        observed, following, wallet = assert_observation_and_final_wallet(connection, inside.context.user_id, h)
        assert any(following.values())
        assert any(wallet[r] != observed[r] for r in following if following[r])


@pytest.mark.parametrize("inside", ["required"], indirect=True)
def test_long_period_refund_candidate_at_h_is_not_clamped_to_q(inside):
    boundary.test_owner_outside_candidate_is_not_delivered_even_inside_crossing_session(inside)


@pytest.mark.parametrize("inside", ["required"], indirect=True)
def test_long_period_direct_reconnect_follows_closed_barrier(reconnect_owner):
    boundary.test_owner_resolved_final_crash_completes_before_outside_reconnect_insert_recovery(reconnect_owner)
    _, h = boundary.bounds(reconnect_owner)
    with engine.connect() as connection:
        assert_observation_and_final_wallet(connection, reconnect_owner.context.user_id, h)


@pytest.mark.parametrize("inside", ["required"], indirect=True)
@pytest.mark.parametrize("issue", ["mission", "future-ledger"])
def test_long_period_unresolved_sources_block_and_roll_back(reconnect_owner, monkeypatch, issue):
    boundary.test_owner_barrier_failure_rolls_back_entire_user_before_outside_reconnect(
        reconnect_owner, monkeypatch, issue,
    )


@pytest.mark.parametrize("inside", ["required"], indirect=True)
def test_long_period_insufficient_refund_preserves_approved_state(reconnect_owner, monkeypatch):
    boundary.test_owner_eof_retains_insufficient_and_actual_unapproved_contracts(
        reconnect_owner, monkeypatch, "insufficient_resources",
    )


@pytest.mark.parametrize("inside", ["required"], indirect=True)
def test_long_period_completion_sql_failure_rolls_back_entire_user(inside, monkeypatch):
    boundary.test_failure_inside_crossing_q_completion_invalidates_barrier_and_rolls_back(inside, monkeypatch)


@pytest.mark.parametrize("inside", ["required"], indirect=True)
def test_long_period_same_time_payment_and_refund_keep_d2_order(inside, monkeypatch):
    boundary.test_owner_q_payment_then_q_refund_is_one_owned_d2_group(inside, monkeypatch)


@pytest.mark.parametrize("inside", ["required"], indirect=True)
def test_long_period_final_mission_stays_at_q(inside, monkeypatch):
    boundary.test_last_date_mission_input_is_saved_at_q_or_before_without_outside_calendar(inside, monkeypatch, 0)


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
def test_sparse_period_preserves_cumulative_state_and_excludes_historical_budget(gap_owner, monkeypatch, source):
    g = gap_owner
    start, end = g.context.arguments["start_date"], g.context.arguments["end_date"]
    dates = sorted({start, start + timedelta(days=6), min(start + timedelta(days=7), end), end})
    g.rows[:] = [record(g.context, g.start + timedelta(days=(day - start).days), 20) for day in dates]
    monkeypatch.setattr(stage, "should_generate_crash", Mock(return_value=False))
    monkeypatch.setattr(stage, "determine_stage_battle_result", Mock(return_value="win"))
    fixed_daily_growth(monkeypatch)
    budget = Mock(wraps=owner.determine_period_payment_budget)
    monkeypatch.setattr(owner, "determine_period_payment_budget", budget)
    with engine.begin() as connection:
        connection.execute(text("UPDATE ops.user_characters SET breakthrough_level=2 WHERE user_id=:uid AND character_id=1"), dict(uid=g.context.user_id))
        historical_id = insert_historical_payment_with_snapshot(connection, dict(
            user_id=g.context.user_id, product_id=3, paid_at=ANALYSIS_START-timedelta(days=1),
            amount_krw=1200, status="succeeded", provider_reference="17f3-"+uuid4().hex,
        ), dict(grant_diamonds=120, grant_gold=0, grant_material=0, grant_tickets=0), analysis_start_at=ANALYSIS_START)
    snapshots = []
    insert, save = owner.insert_session_records, owner._save_analysis_session_events

    def inserting(connection, records):
        if snapshots:
            previous = snapshots[-1]
            actual = canonical_state(connection, g.context.user_id)
            for key in ("user", "characters", "growth", "attempts", "party"):
                assert actual[key] == previous[key]
            state = g.seen.states[0]
            assert state.actual_payment_count == 1
            assert state.required_payment_id is not None
            assert state.required_refund_prepared_payment_sequence == 1
        return insert(connection, records)

    def saved(c, state, session, result):
        save(c, state, session, result)
        snapshots.append(canonical_state(c.connection, g.context.user_id))

    monkeypatch.setattr(owner, "insert_session_records", inserting)
    monkeypatch.setattr(owner, "_save_analysis_session_events", saved)
    try:
        owner.generate_and_save_user_analysis_period(**g.context.arguments, required_refund_source=source)
        budget.assert_called_once()
        assert budget.call_args.kwargs["day_count"] == (end-start).days+1
        state = g.seen.states[0]
        assert state.actual_payment_count == 1 <= state.target_payment_count
        assert state.remaining_payment_count == state.target_payment_count-1
        assert state.next_payment_sequence == 2
        assert len([p for p in state.refund_plans if p.is_required]) == 1
        assert len(snapshots) == len(dates)
        exp = [snapshot["user"][0][3] for snapshot in snapshots]
        progress = [snapshot["user"][0][0] for snapshot in snapshots]
        assert all(after > before for before, after in zip(exp, exp[1:]))
        assert progress == sorted(progress)
        assert state.period_barrier.phase == "passed"
        assert state.last_session_ended_at.date() == end
        assert set(state.event_plans) == {start+timedelta(days=i) for i in range((end-start).days+1)}
        with engine.connect() as connection:
            _, h = owner._analysis_period_bounds(SimpleNamespace(end_date=end))
            assert_observation_and_final_wallet(connection, g.context.user_id, h)
            assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == state.actual_payment_count+1
            assert connection.execute(text("SELECT breakthrough_level FROM ops.user_characters WHERE user_id=:uid AND character_id=1"), dict(uid=g.context.user_id)).scalar_one() >= 2
            assert connection.execute(text("SELECT account_exp_total FROM ops.users WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() > 0
            assert state.required_refund_cs_ticket_id is not None
            assert connection.execute(text("SELECT COUNT(*) FROM ops.cs_tickets WHERE user_id=:uid AND related_payment_id=:pid"), dict(uid=g.context.user_id, pid=state.required_payment_id)).scalar_one() == 1
    finally:
        # Snapshot is a child of Payment; remove it before the base fixture's FK cleanup.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM ops.historical_payment_grant_snapshots WHERE payment_id=:pid"), dict(pid=historical_id))
