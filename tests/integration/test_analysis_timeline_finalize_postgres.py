"""Finalize actual ledgers without replay, extra SQL or transaction ownership."""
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


@pytest.mark.parametrize("scenario", ["mixed", "crash", "empty"])
def test_finalize_updates_only_progress_checks_real_state_and_reuses_result_without_sql(context, monkeypatch, scenario):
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
        original = timeline._finalize_analysis_timeline
        observed = []

        def observe(actual_connection, stage_records, cursor):
            assert actual_connection is connection and stage_records is saved
            assert cursor.phase is PHASE.DRAINED and cursor.finalized_result is None
            assert cursor.next_event_index == len(cursor.plan.events)
            before = snapshot(connection, context)
            references = cursor.plan, cursor.payments, cursor.missions
            sql = []

            def trace(conn, db_cursor, statement, parameters, execution_context, executemany):
                sql.append(statement)

            event.listen(connection, "before_cursor_execute", trace)
            try:
                returned = original(connection, stage_records, cursor)
            finally:
                event.remove(connection, "before_cursor_execute", trace)
            after = snapshot(connection, context)
            assert len(sql) == 3
            assert sql[0].lstrip().upper().startswith("UPDATE OPS.USERS")
            assert sql[1].lstrip().upper().startswith("SELECT") and "ops.user_resources" in sql[1]
            assert sql[2].lstrip().upper().startswith("SELECT") and "ops.user_characters" in sql[2]
            assert {key: value for key, value in before.items() if key != "users"} == {
                key: value for key, value in after.items() if key != "users"}
            state = prepared.result.updated_player_state
            assert all(after["users"][0][name] == getattr(state, name)
                       for name in ("current_stage_id", "account_exp_total", "account_level"))
            assert cursor.phase is PHASE.FINALIZED and cursor.finalized_result is returned
            assert cursor.plan is references[0] and cursor.payments is references[1] and cursor.missions is references[2]
            sql.clear()
            event.listen(connection, "before_cursor_execute", trace)
            try:
                assert original(connection, stage_records, cursor) is returned
            finally:
                event.remove(connection, "before_cursor_execute", trace)
            assert sql == [] and snapshot(connection, context) == after
            observed.append(cursor)
            return returned

        monkeypatch.setattr(timeline, "_finalize_analysis_timeline", observe)
        returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments, missions)

        assert len(observed) == 1 and observed[0].finalized_result is returned
        assert returned.stage_records is saved and (saved, payments, missions) == before_input
        assert tuple(observed[0].payments) == returned.payments and tuple(observed[0].missions) == returned.missions
        assert rng.getstate() == rng_before and random.getstate() == global_before
        assert_ledger(connection, context, prepared)
        if scenario == "mixed":
            assert [item.prepared.payment_sequence for item in returned.payments] == [1, 2, 3]
        elif scenario == "crash":
            assert [item.prepared.payment_sequence for item in returned.payments] == [1]
            assert [item.payment_sequence for item in returned.cancelled_payments] == [2, 3]
        else:
            assert observed[0].next_event_index == 0
            assert returned.payments == returned.missions == returned.cancelled_payments == ()


@pytest.mark.parametrize("failure", ["validation", "database"])
def test_finalize_failure_keeps_prior_updates_until_caller_rolls_back(context, monkeypatch, failure):
    force_battles(monkeypatch, results=("win", "loss", "loss", "loss"))
    with engine.connect() as observer:
        before = snapshot(observer, context)
    original = timeline._finalize_analysis_timeline
    captured, controls = [], []

    def observe(connection, saved, cursor):
        captured.append(cursor)
        state = saved.prepared.result.updated_player_state
        if failure == "validation":
            state.current_gold += 1
            state.account_exp_total += 1
        else:
            state.account_level = 9999  # Real master FK/check failure in the existing UPDATE.
        return original(connection, saved, cursor)

    monkeypatch.setattr(timeline, "_finalize_analysis_timeline", observe)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            payments = [payment(context, 95)]
            prepared, rng, _ = prepare(connection, context, payments)
            saved = save_records(connection, context, prepared)
            rng_before = rng.getstate()
            event.listen(connection, "savepoint", lambda conn, name: controls.append("savepoint"))
            event.listen(connection, "commit", lambda conn: controls.append("commit"))
            event.listen(connection, "rollback", lambda conn: controls.append("rollback"))
            with pytest.raises(ValueError if failure == "validation" else DBAPIError) as caught:
                timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
            if failure == "validation":
                assert str(caught.value) == "timeline final Stage balances/progress/power do not match prepared state"
                # The UPDATE and all economic writes remain visible until the owner rolls back.
                partial = snapshot(connection, context)
                state = prepared.result.updated_player_state
                assert partial["users"][0]["account_exp_total"] == state.account_exp_total
                assert partial["users"][0]["account_exp_total"] != before["users"][0]["account_exp_total"]
                assert len(partial["payments"]) == 1 and len(partial["resource_transactions"]) > len(before["resource_transactions"])
            cursor = captured[0]
            assert cursor.phase is PHASE.FAILED and cursor.finalized_result is None
            assert cursor.next_event_index == len(cursor.plan.events) and len(cursor.payments) == 1
            assert controls == [] and connection.in_transaction() and rng.getstate() == rng_before
            with pytest.raises(RuntimeError, match="requires a DRAINED cursor"):
                original(connection, saved, cursor)
            assert controls == []
        finally:
            transaction.rollback()
    assert controls == ["rollback"] and captured[0].phase is PHASE.FAILED
    with engine.connect() as observer:
        assert snapshot(observer, context) == before


def test_successful_finalization_does_not_commit_the_callers_transaction(context, monkeypatch):
    force_battles(monkeypatch, results=("win", "loss", "loss", "loss"))
    with engine.connect() as observer:
        before = snapshot(observer, context)
    original = timeline._finalize_analysis_timeline
    captured, controls = [], []

    def observe(connection, saved, cursor):
        captured.append(cursor)
        return original(connection, saved, cursor)

    monkeypatch.setattr(timeline, "_finalize_analysis_timeline", observe)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            payments = [payment(context, 95)]
            prepared, _, _ = prepare(connection, context, payments)
            saved = save_records(connection, context, prepared)
            event.listen(connection, "savepoint", lambda conn, name: controls.append("savepoint"))
            event.listen(connection, "commit", lambda conn: controls.append("commit"))
            event.listen(connection, "rollback", lambda conn: controls.append("rollback"))
            returned = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
            assert captured[0].phase is PHASE.FINALIZED and captured[0].finalized_result is returned
            assert_ledger(connection, context, prepared)
            assert snapshot(connection, context) != before and controls == [] and connection.in_transaction()
        finally:
            transaction.rollback()
    # A cached result is provisional until commit; the owner discards its Cursor on rollback.
    assert controls == ["rollback"]
    with engine.connect() as observer:
        assert snapshot(observer, context) == before
