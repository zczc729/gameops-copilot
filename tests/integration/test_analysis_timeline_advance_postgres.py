"""Inspect actual event prefixes and preserve caller-owned rollback semantics."""
from copy import deepcopy
from datetime import timedelta
import random

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.services import analysis_session_timeline_service as timeline
from test_analysis_session_timeline_postgres import (
    START, assert_ledger, context, force_battles, mission, payment, prepare, save_records, snapshot,
)


PHASE = timeline._AnalysisTimelinePhase


def economic_snapshot(connection, context):
    parameters = dict(uid=context.user_id)
    values = {}
    for table, order in (("payments", "payment_id"), ("growth_events", "growth_event_id"),
                         ("daily_mission_events", "daily_mission_event_id"),
                         ("resource_transactions", "resource_transaction_id"), ("user_resources", "resource_type")):
        values[table] = [dict(row) for row in connection.execute(
            text(f"SELECT * FROM ops.{table} WHERE user_id=:uid ORDER BY {order}"), parameters).mappings()]
    return values


def progress(connection, context):
    return tuple(connection.execute(text("""
        SELECT current_stage_id,account_exp_total,account_level FROM ops.users WHERE user_id=:uid
    """), dict(uid=context.user_id)).one())


@pytest.mark.parametrize("scenario", ["mixed", "crash", "empty"])
def test_public_driver_exposes_one_actual_event_prefix_per_call_and_no_terminal_replay(context, monkeypatch, scenario):
    force_battles(monkeypatch, results=("win", "loss", "loss", "loss") if scenario == "mixed" else ("loss",) * 4,
                  crash=scenario == "crash")
    with engine.begin() as connection:
        if scenario == "empty":
            context.end = START + timedelta(seconds=50)
            connection.execute(text("UPDATE ops.sessions SET ended_at=:end WHERE session_id=:sid"),
                               dict(end=context.end, sid=context.session_id))
            payments, missions = [], []
        elif scenario == "mixed":
            payments = [payment(context, 500, 3, 3), payment(context, 95), payment(context, 500, 5, 2)]
            missions = [mission(context, 500)]
        else:
            payments = [payment(context, 252 - 0.000001), payment(context, 252, sequence=2),
                        payment(context, 252 + 0.000001, sequence=3)]
            missions = [mission(context, 200)]
        prepared, rng, incident = prepare(connection, context, payments, crash=scenario == "crash")
        saved = save_records(connection, context, prepared, incident)
        before_input = deepcopy((saved, payments, missions))
        rng_before, global_before = rng.getstate(), random.getstate()
        progress_before = progress(connection, context)
        original = timeline._advance_analysis_timeline_once
        observed = []

        def observe(actual_connection, stage_records, cursor):
            assert actual_connection is connection and stage_records is saved
            assert cursor.phase is PHASE.READY
            index = cursor.next_event_index
            kind = cursor.plan.events[index][3] if cursor.plan.events else None
            before = economic_snapshot(connection, context)
            payment_count, mission_count = len(cursor.payments), len(cursor.missions)
            saved_payment = original(connection, stage_records, cursor)
            after = economic_snapshot(connection, context)
            observed.append((cursor, kind, cursor.next_event_index, saved_payment))
            assert cursor.next_event_index == index + int(kind is not None)
            assert len(cursor.payments) == payment_count + int(kind == "payment")
            assert len(cursor.missions) == mission_count + int(kind == "mission")
            if kind == "payment":
                assert saved_payment is cursor.payments[-1]
                assert saved_payment.prepared is cursor.plan.events[index][4]
                assert after["payments"][-1]["payment_id"] == saved_payment.payment_id
                grants = [row for row in after["resource_transactions"] if row["reference_type"] == "payment"
                          and row["reference_id"] == saved_payment.payment_id and row["transaction_type"] == "payment_grant"]
                assert {row["resource_type"]: row["amount_delta"] for row in grants} == {
                    resource: getattr(saved_payment.prepared, name)
                    for resource, name in (("diamond", "grant_diamonds"), ("gold", "grant_gold"),
                                           ("growth_material", "grant_material"), ("gacha_ticket", "grant_tickets"))
                    if getattr(saved_payment.prepared, name)
                }
            else:
                assert saved_payment is None
            for table, event_kind in (("payments", "payment"), ("growth_events", "growth"),
                                      ("daily_mission_events", "mission")):
                assert len(after[table]) == len(before[table]) + int(kind == event_kind)
                if kind != event_kind:
                    assert after[table] == before[table]
            if kind is None:
                assert after == before
            assert progress(connection, context) == progress_before
            assert cursor.phase is (PHASE.DRAINED if cursor.next_event_index == len(cursor.plan.events) else PHASE.READY)
            if cursor.phase is PHASE.DRAINED:
                assert original(connection, stage_records, cursor) is None
                assert economic_snapshot(connection, context) == after
            return saved_payment

        monkeypatch.setattr(timeline, "_advance_analysis_timeline_once", observe)
        returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments, missions)
        cursor = observed[0][0]

        assert len(observed) == max(1, len(cursor.plan.events))
        assert all(item[0] is cursor for item in observed)
        assert cursor.phase is PHASE.FINALIZED and cursor.next_event_index == len(cursor.plan.events)
        assert tuple(cursor.payments) == returned.payments and tuple(cursor.missions) == returned.missions
        payment_returns = [item[3] for item in observed if item[3] is not None]
        assert len(payment_returns) == len(returned.payments)
        assert all(actual is original for actual, original in zip(returned.payments, payment_returns))
        assert returned.stage_records is saved and (saved, payments, missions) == before_input
        assert rng.getstate() == rng_before and random.getstate() == global_before
        assert_ledger(connection, context, prepared)
        if scenario == "mixed":
            assert [item.prepared.payment_sequence for item in returned.payments] == [1, 2, 3]
        elif scenario == "crash":
            assert [item.prepared.payment_sequence for item in returned.payments] == [1]
            assert [item.payment_sequence for item in returned.cancelled_payments] == [2, 3]
        before = economic_snapshot(connection, context)
        sql = []

        def trace(conn, db_cursor, statement, parameters, execution_context, executemany):
            sql.append(statement)

        event.listen(connection, "before_cursor_execute", trace)
        try:
            assert original(connection, saved, cursor) is None
        finally:
            event.remove(connection, "before_cursor_execute", trace)
        assert sql == [] and economic_snapshot(connection, context) == before


@pytest.mark.parametrize("failure", ["python-after-write", "database"])
def test_partial_payment_failure_keeps_failed_cursor_and_rolls_back_only_with_owner(context, monkeypatch, failure):
    force_battles(monkeypatch)
    with engine.connect() as observer:
        before = snapshot(observer, context)
    original_save = timeline.save_prepared_payment_with_connection
    original_advance = timeline._advance_analysis_timeline_once
    captured, inserted_ids, controls, successful_results = [], [], [], []
    marker = RuntimeError("failure after actual payment and grants")

    def fail_after_write(*, connection, prepared):
        inserted_ids.append(original_save(connection=connection, prepared=prepared))
        if failure == "python-after-write":
            raise marker
        connection.execute(text("""
            INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
            VALUES (:uid,'gold',-1000000000,'growth_cost',:at)
        """), dict(uid=context.user_id, at=prepared.paid_at))

    def observe(connection, stage_records, cursor):
        captured.append(cursor)
        returned = original_advance(connection, stage_records, cursor)
        successful_results.append(returned)
        return returned

    monkeypatch.setattr(timeline, "save_prepared_payment_with_connection", fail_after_write)
    monkeypatch.setattr(timeline, "_advance_analysis_timeline_once", observe)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            payments = [payment(context, 0)]
            prepared, rng, _ = prepare(connection, context, payments)
            saved = save_records(connection, context, prepared)
            rng_before = rng.getstate()
            event.listen(connection, "savepoint", lambda conn, name: controls.append("savepoint"))
            event.listen(connection, "commit", lambda conn: controls.append("commit"))
            event.listen(connection, "rollback", lambda conn: controls.append("rollback"))
            with pytest.raises(RuntimeError if failure == "python-after-write" else DBAPIError) as caught:
                timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
            if failure == "python-after-write":
                assert caught.value is marker
                # The helper does not roll back successful statements before a Python error.
                assert connection.execute(text("SELECT payment_id FROM ops.payments WHERE user_id=:uid"),
                                          dict(uid=context.user_id)).scalars().all() == inserted_ids
                assert connection.execute(text("""
                    SELECT COUNT(*) FROM ops.resource_transactions
                    WHERE user_id=:uid AND transaction_type='payment_grant'
                """), dict(uid=context.user_id)).scalar_one() == 4
            cursor = captured[0]
            assert cursor.phase is PHASE.FAILED and cursor.next_event_index == 0
            assert cursor.payments == cursor.missions == [] and controls == []
            assert successful_results == [] and cursor.finalized_result is None
            assert connection.in_transaction() and rng.getstate() == rng_before
            with pytest.raises(RuntimeError, match="requires a READY cursor"):
                original_advance(connection, saved, cursor)
            assert len(inserted_ids) == 1 and controls == []
        finally:
            transaction.rollback()
    assert controls == ["rollback"] and captured[0].phase is PHASE.FAILED
    with engine.connect() as observer:
        assert snapshot(observer, context) == before
