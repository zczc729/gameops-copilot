"""Real shared initialization retains the five SQL/ledger baselines and rollback."""
from copy import deepcopy
from dataclasses import replace
import json
import random

import pytest
from sqlalchemy import text

from src.database import engine
from src.services import analysis_session_timeline_service as timeline
import test_analysis_timeline_collection_postgres as baseline
from test_analysis_refund_request_save_postgres import trace
from test_analysis_session_timeline_postgres import (
    END, START, context, force_battles, mission, payment, prepare, save_records, snapshot,
)


PHASE = timeline._AnalysisTimelinePhase
INITIAL_SQL_COUNTS = {"mixed": 6, "crash": 6, "end-payment": 5, "empty": 4, "mission-only": 6}
TOTAL_SQL_COUNTS = {"mixed": 41, "crash": 21, "end-payment": 18, "empty": 7, "mission-only": 11}


@pytest.mark.parametrize("scenario", baseline.SCENARIOS)
def test_direct_shared_initialization_then_execution_matches_unchanged_sql_and_ledger_fixture(context, monkeypatch, scenario):
    collected, cursors = [], []
    original_collect = timeline._collect_analysis_session_timeline_events

    def collect(**kwargs):
        plan = original_collect(**kwargs)
        collected.append(plan)
        return plan

    def driver(connection, records, prepared_payments=(), mission_events=()):
        transaction = connection.get_transaction()
        inputs_before = deepcopy((records, prepared_payments, mission_events))
        global_before = random.getstate()
        with trace(connection) as initial:
            cursor = timeline._create_analysis_timeline_cursor(connection, records, prepared_payments, mission_events)
        cursors.append(cursor)
        assert len(initial.sql) == INITIAL_SQL_COUNTS[scenario] and initial.control == []
        assert all(statement.lstrip().startswith("SELECT ") for statement in initial.sql)
        assert "FROM ops.users" in initial.sql[0] and "FOR UPDATE" in initial.sql[0]
        assert "FROM ops.sessions" in initial.sql[1] and "FOR UPDATE" in initial.sql[1]
        assert "FROM ops.stage_attempts" in initial.sql[2]
        assert "SELECT EXISTS" in initial.sql[3]
        assert connection.get_transaction() is transaction and transaction.is_active
        assert not connection.in_nested_transaction()
        assert cursor.plan is collected[-1] and cursor.plan.events is collected[-1].events
        assert cursor.plan.events == sorted(cursor.plan.events, key=lambda event: event[:3])
        assert cursor.phase is PHASE.READY and cursor.next_event_index == 0
        assert cursor.payments == cursor.missions == [] and cursor.payments is not cursor.missions
        assert cursor.finalized_result is None
        for _, _, _, kind, payload in cursor.plan.events:
            if kind == "payment":
                assert any(payload is original for original in prepared_payments)
            elif kind == "mission":
                assert any(payload is original for original in mission_events)
            elif kind in ("reward", "growth"):
                originals = (records.prepared.result.stage_reward_records if kind == "reward"
                             else records.prepared.result.growth_retry_records)
                assert any(payload is original for original in originals)
        assert all(any(item is original for original in prepared_payments) for item in cursor.plan.cancelled_payments)
        if scenario == "mixed":
            assert [event[4].payment_sequence for event in cursor.plan.events if event[3] == "payment"] == [1, 2, 3]
        elif scenario == "crash":
            assert [item.payment_sequence for item in cursor.plan.cancelled_payments] == [2, 3]
        elif scenario == "empty":
            assert cursor.plan.events == []
        assert (records, prepared_payments, mission_events) == inputs_before and random.getstate() == global_before
        while cursor.phase is PHASE.READY:
            timeline._advance_analysis_timeline_once(connection, records, cursor)
        assert cursor.phase is PHASE.DRAINED
        returned = timeline._finalize_analysis_timeline(connection, records, cursor)
        assert cursor.finalized_result is returned and cursor.phase is PHASE.FINALIZED
        return returned

    monkeypatch.setattr(timeline, "_collect_analysis_session_timeline_events", collect)
    monkeypatch.setattr(timeline, "save_analysis_session_timeline_with_connection", driver)
    actual = baseline.observe_timeline(context, monkeypatch, scenario)
    assert len(cursors) == len(collected) == 1
    assert actual == json.loads(baseline.REFERENCE.read_text())["cases"][scenario]
    assert actual["sql_count"] == TOTAL_SQL_COUNTS[scenario]


@pytest.mark.parametrize("case,message,sql_count", [
    ("invalid-mapping", "invalid timeline stage attempt ID mapping", 0),
    ("wrong-id-order", "timeline stage attempt IDs do not match saved session records", 3),
    ("session-owner", "timeline requires an ended session belonging to the user", 2),
    ("missing-session", "timeline requires an ended session belonging to the user", 2),
    ("crash-link", "timeline crash ID and index must be present together", 2),
    ("payment-plan", "timeline Payment user/session does not match", 2),
    ("existing-ledger", "session timeline resources have already been saved", 4),
    ("existing-mission", "timeline mission date has already been saved", 5),
    ("past-transaction", "timeline event precedes an already saved transaction for the same resource", 6),
])
def test_real_initialization_rejects_invalid_context_or_storage_in_original_order_without_writes(
    context, monkeypatch, case, message, sql_count,
):
    crash = case == "crash-link"
    force_battles(monkeypatch, results=("loss",) * 4 if crash else ("win",) * 4, crash=crash)
    with engine.begin() as connection:
        payments, missions = [payment(context, 95)], [mission(context, 200 if crash else 500)]
        prepared, rng, incident = prepare(connection, context, payments, crash=crash)
        saved = save_records(connection, context, prepared, incident)
        if case == "invalid-mapping":
            saved = replace(saved, stage_attempt_ids=[])
        elif case == "wrong-id-order":
            saved = replace(saved, stage_attempt_ids=list(reversed(saved.stage_attempt_ids)))
        elif case == "session-owner":
            saved = replace(saved, prepared=replace(saved.prepared, user_id=context.other_id))
        elif case == "missing-session":
            saved = replace(saved, prepared=replace(saved.prepared, session_id=-1))
        elif case == "crash-link":
            saved = replace(saved, crash_event_id=None)
        elif case == "payment-plan":
            payments = [replace(payments[0], user_id=context.other_id)]
        elif case == "existing-ledger":
            timeline.save_analysis_session_timeline_with_connection(connection, saved, payments, missions)
        elif case == "existing-mission":
            completion = missions[0]
            timeline.save_completed_daily_mission(connection, context.user_id, completion.mission_date,
                                                 completion.completed_at, completion.reward_ticket)
        else:
            connection.execute(text("""
                INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'gold',1,'initial_balance',:at)
            """), dict(uid=context.user_id, at=END))
        before = snapshot(connection, context)
        inputs_before = deepcopy((saved, payments, missions))
        owned_before, global_before = rng.getstate(), random.getstate()
        transaction = connection.get_transaction()
        with trace(connection) as initialization:
            with pytest.raises(ValueError) as caught:
                timeline._create_analysis_timeline_cursor(connection, saved, payments, missions)
        assert str(caught.value) == message
        assert len(initialization.sql) == sql_count and initialization.control == []
        assert all(statement.lstrip().startswith("SELECT ") for statement in initialization.sql)
        assert snapshot(connection, context) == before
        assert connection.get_transaction() is transaction and transaction.is_active
        assert rng.getstate() == owned_before and random.getstate() == global_before
        assert (saved, payments, missions) == inputs_before


def test_initialization_keeps_outer_transaction_and_record_storage_rolls_back_with_owner(context, monkeypatch):
    force_battles(monkeypatch, results=("win",) * 4)
    with engine.connect() as connection:
        before = snapshot(connection, context)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            prepared, rng, incident = prepare(connection, context)
            saved = save_records(connection, context, prepared, incident)
            before_initialization = snapshot(connection, context)
            rng_before = rng.getstate()
            with trace(connection) as initialization:
                cursor = timeline._create_analysis_timeline_cursor(connection, saved)
            assert cursor.phase is PHASE.READY and cursor.finalized_result is None
            assert initialization.control == [] and len(initialization.sql) == 5
            assert all(statement.lstrip().startswith("SELECT ") for statement in initialization.sql)
            assert snapshot(connection, context) == before_initialization
            assert connection.get_transaction() is transaction and transaction.is_active
            assert not connection.in_nested_transaction() and rng.getstate() == rng_before
        finally:
            transaction.rollback()
        # Cursor and its provisional Stage IDs cannot survive owner rollback.
        del cursor, saved, prepared
    with engine.connect() as connection:
        assert snapshot(connection, context) == before
