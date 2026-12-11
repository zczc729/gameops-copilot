"""Compare chunks with continuous execution and the unchanged five SQL baselines.

The existing observation fixture owns scenario/Stage preparation and ID
normalization. A test-only transaction owner rolls each run back, so A and B
start from identical rows without resetting PostgreSQL identity sequences.
Only server audit updated_at columns on users/characters are omitted from the
additional snapshot; logical resource updated_at and all event times stay exact.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
import json
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from analysis_timeline_resume_support import MODES, PHASE, PUBLIC_SAVE, SplitTimeline
from src.database import engine
from src.services import analysis_session_timeline_service as timeline
import test_analysis_timeline_collection_postgres as baseline
from test_analysis_session_timeline_postgres import context, force_battles, payment, prepare, save_records, snapshot


COUNTS = {"mixed": 12, "crash": 5, "end-payment": 2, "empty": 0, "mission-only": 1}
SQL_COUNTS = {"mixed": 41, "crash": 21, "end-payment": 18, "empty": 7, "mission-only": 11}
CASES = [(scenario, mode) for scenario, count in COUNTS.items() for mode in MODES
         if mode not in ("after-one", "after-three") or count >= (1 if mode == "after-one" else 3)]


def normalized_state_and_result(connection, context, returned):
    """Additional DTO/DB evidence outside both core SQL captures."""
    state = snapshot(connection, context)
    state["stage_party_members"] = [dict(row) for row in connection.execute(text("""
        SELECT p.* FROM ops.stage_party_members p JOIN ops.stage_attempts a USING(stage_attempt_id)
        JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid ORDER BY p.stage_attempt_id,p.slot_number
    """), dict(uid=context.user_id)).mappings()]
    ids = {
        "stage_attempt_id": {value: index for index, value in enumerate(returned.stage_records.stage_attempt_ids)},
        "payment_id": {item.payment_id: item.prepared.payment_sequence for item in returned.payments},
        "daily_mission_event_id": {item.daily_mission_event_id: item.planned.mission_date.isoformat() for item in returned.missions},
        "growth_event_id": {row["growth_event_id"]: index for index, row in enumerate(state["growth_events"])},
        "resource_transaction_id": {row["resource_transaction_id"]: index for index, row in enumerate(state["resource_transactions"])},
        "crash_event_id": {row["crash_event_id"]: index for index, row in enumerate(state["crash_events"])},
        "user_character_id": {row["user_character_id"]: row["character_id"] for row in state["user_characters"]},
    }
    reference_keys = {"stage_attempt": "stage_attempt_id", "payment": "payment_id",
                      "growth_event": "growth_event_id", "daily_mission_event": "daily_mission_event_id"}

    def normalize(value, key=None):
        if value is None:
            return None
        if isinstance(value, dict):
            result = {name: normalize(item, name) for name, item in value.items()}
            if value.get("reference_type") in reference_keys:
                result["reference_id"] = ids[reference_keys[value["reference_type"]]][value["reference_id"]]
            return result
        if key == "stage_attempt_ids":
            return [ids["stage_attempt_id"][item] for item in value]
        if isinstance(value, (tuple, list)):
            return [normalize(item) for item in value]
        if key in ids:
            return ids[key][value]
        return value

    # Verify the audit trigger rather than comparing wall-clock values from two transactions.
    now = connection.execute(text("SELECT CURRENT_TIMESTAMP")).scalar_one()
    assert state["users"][0]["updated_at"] == now
    grown_characters = {row["user_character_id"] for row in state["growth_events"]}
    for row in state["user_characters"]:
        if row["user_character_id"] in grown_characters:
            assert row["updated_at"] == now
    for table in ("users", "user_characters"):
        for row in state[table]:
            row.pop("updated_at")
    result = asdict(returned)
    # This mapping has character IDs as keys and generated ownership IDs as values.
    result["stage_records"]["prepared"]["user_character_id_by_character_id"] = {
        key: ids["user_character_id"][value]
        for key, value in result["stage_records"]["prepared"]["user_character_id_by_character_id"].items()}
    return baseline._normalize(normalize(dict(state=state, returned=result)))


def observe(context, scenario, mode):
    evidence = SimpleNamespace(sql=[], pauses=[], steps=[], controls=[], initializations=0, advance_outcomes=[])
    with engine.connect() as observer:
        before = snapshot(observer, context)
    real_prepare = baseline.prepare

    @contextmanager
    def owner_transaction():
        with engine.connect() as connection:
            transaction = connection.begin()
            evidence.connection = connection
            evidence.transaction = transaction
            event.listen(connection, "commit", lambda conn: evidence.controls.append("commit"))
            event.listen(connection, "rollback", lambda conn: evidence.controls.append("rollback"))
            event.listen(connection, "savepoint", lambda conn, name: evidence.controls.append("savepoint"))
            try:
                yield connection
                assert evidence.controls == [] and connection.get_transaction() is transaction
                evidence.extra = normalized_state_and_result(connection, context, evidence.returned)
            finally:
                transaction.rollback()
                # The completed Cursor is never used after owner rollback/connection close.
                evidence.returned = None

    def prepare_and_retain(*args, **kwargs):
        result = real_prepare(*args, **kwargs)
        evidence.rng = result[1]
        return result

    def driver(connection, records, prepared_payments=(), mission_events=()):
        assert connection is evidence.connection and connection.get_transaction() is evidence.transaction
        owned_before, global_before = evidence.rng.getstate(), random.getstate()
        forbidden = Mock(side_effect=AssertionError("Timeline chunks must not consume RNG"))
        constructed = []
        payment_returns = []
        cursor_type = timeline._AnalysisTimelineCursor
        original_advance = timeline._advance_analysis_timeline_once

        def observe_advance(actual_connection, actual_records, cursor):
            before = cursor.phase
            index = cursor.next_event_index
            kind = cursor.plan.events[index][3] if before is PHASE.READY and cursor.plan.events else None
            saved_payment = original_advance(actual_connection, actual_records, cursor)
            if before is PHASE.READY:
                if kind == "payment":
                    assert saved_payment is cursor.payments[-1]
                    assert saved_payment.prepared is cursor.plan.events[index][4]
                    payment_returns.append(saved_payment)
                else:
                    assert saved_payment is None
                evidence.advance_outcomes.append((index, cursor.next_event_index, cursor.phase,
                    len(cursor.payments), len(cursor.missions),
                    saved_payment.prepared.payment_sequence if saved_payment is not None else None))
            else:
                assert saved_payment is None
            return saved_payment

        def construct(**kwargs):
            cursor = cursor_type(**kwargs)
            constructed.append(cursor)
            evidence.initializations += 1
            return cursor

        def trace(conn, db_cursor, statement, parameters, execution_context, executemany):
            evidence.sql.append((" ".join(statement.split()), executemany))

        def on_pause(run):
            count = len(evidence.sql)
            assert run.connection is connection and connection.get_transaction() is evidence.transaction
            assert connection.in_transaction() and evidence.controls == []
            assert evidence.rng.getstate() == owned_before and random.getstate() == global_before
            assert len(evidence.sql) == count

        event.listen(connection, "before_cursor_execute", trace)
        try:
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(timeline, "_AnalysisTimelineCursor", construct)
                patch.setattr(timeline, "_advance_analysis_timeline_once", observe_advance)
                for target in (random, evidence.rng):
                    for name in ("random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "setstate"):
                        patch.setattr(target, name, forbidden)
                patch.setattr(random, "Random", forbidden)
                if mode is None:
                    returned = PUBLIC_SAVE(connection, records, prepared_payments, mission_events)
                else:
                    run = SplitTimeline(connection, records, prepared_payments, mission_events, on_pause)
                    assert len(run.cursor.plan.events) == COUNTS[scenario]
                    run.drain(mode)
                    count = len(evidence.sql)
                    assert timeline._advance_analysis_timeline_once(connection, records, run.cursor) is None
                    assert len(evidence.sql) == count  # DRAINED never inserts again.
                    returned = run.finalize()
                    evidence.pauses, evidence.steps = run.pauses, run.steps
                assert len(constructed) == 1
                cursor = constructed[0]
                assert cursor.phase is PHASE.FINALIZED and cursor.finalized_result is returned
                assert cursor.next_event_index == len(cursor.plan.events) == COUNTS[scenario]
                assert all(actual is original for actual, original in zip(cursor.payments, returned.payments))
                assert all(actual is original for actual, original in zip(cursor.missions, returned.missions))
                assert len(payment_returns) == len(returned.payments)
                assert all(actual is original for actual, original in zip(returned.payments, payment_returns))
                count = len(evidence.sql)
                assert timeline._finalize_analysis_timeline(connection, records, cursor) is returned
                assert timeline._advance_analysis_timeline_once(connection, records, cursor) is None
                assert len(evidence.sql) == count
                assert evidence.controls == [] and connection.get_transaction() is evidence.transaction
        finally:
            event.remove(connection, "before_cursor_execute", trace)
        assert forbidden.call_count == 0
        assert evidence.rng.getstate() == owned_before and random.getstate() == global_before
        evidence.returned = returned
        return returned

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(baseline, "engine", SimpleNamespace(begin=owner_transaction))
        patch.setattr(baseline, "prepare", prepare_and_retain)
        patch.setattr(timeline, "save_analysis_session_timeline_with_connection", driver)
        evidence.observation = baseline.observe_timeline(context, patch, scenario)
    assert evidence.initializations == 1 and evidence.controls == ["rollback"]
    assert not evidence.connection.in_transaction() and evidence.connection.closed
    with engine.connect() as observer:
        assert snapshot(observer, context) == before
    return evidence


@pytest.mark.parametrize("scenario,mode", CASES, ids=[f"{scenario}-{mode}" for scenario, mode in CASES])
def test_split_sql_ledger_balances_ids_and_whole_result_match_continuous_and_original_fixture(context, scenario, mode):
    reference = json.loads(baseline.REFERENCE.read_text())["cases"][scenario]
    continuous = observe(context, scenario, None)
    divided = observe(context, scenario, mode)

    assert continuous.observation == divided.observation == reference
    assert continuous.sql == divided.sql and len(divided.sql) == SQL_COUNTS[scenario]
    assert continuous.extra == divided.extra
    assert continuous.advance_outcomes == divided.advance_outcomes
    assert continuous.rng is not divided.rng and continuous.rng.getstate() == divided.rng.getstate()
    count = COUNTS[scenario]
    if mode == "before-first":
        expected = [0]
    elif mode in ("after-one", "after-three"):
        expected = [1 if mode == "after-one" else 3]
    elif mode == "every-event":
        expected = list(range(1, count + 1)) or [0]
    else:
        expected = [count]
    assert [index for index, _ in divided.pauses] == expected
    assert all(phase is (PHASE.DRAINED if index == count and mode != "before-first" else PHASE.READY)
               for index, phase in divided.pauses)
    if not count:
        assert divided.steps == [(0, None, 0, PHASE.DRAINED)]


@pytest.mark.parametrize("failure", ["mission-python", "mission-database", "final-balance", "final-update"])
def test_split_failure_preserves_partial_effects_rolls_back_and_restarts_with_fresh_state(context, failure):
    with engine.connect() as observer:
        before = snapshot(observer, context)
    controls, stored_missions = [], []
    marker = RuntimeError("failure after actual Mission INSERT and reward")
    original_mission = timeline.save_completed_daily_mission

    def fail_mission(**kwargs):
        stored_missions.append(original_mission(**kwargs))
        if failure == "mission-python":
            raise marker
        kwargs["connection"].execute(text("""
            INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
            VALUES (:uid,'gold',-1000000000,'growth_cost',:at)
        """), dict(uid=context.user_id, at=kwargs["completed_at"]))

    with pytest.MonkeyPatch.context() as patch:
        force_battles(patch, results=("win", "loss", "loss", "loss"))
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                payments = [payment(context, 95), payment(context, 500, 5, 2)]
                missions = [baseline.mission(context, 500)]
                prepared, rng, _ = prepare(connection, context, payments)
                saved = save_records(connection, context, prepared)
                rng_before = rng.getstate()
                event.listen(connection, "commit", lambda conn: controls.append("commit"))
                event.listen(connection, "rollback", lambda conn: controls.append("rollback"))
                event.listen(connection, "savepoint", lambda conn, name: controls.append("savepoint"))
                run = SplitTimeline(connection, saved, payments, missions)
                cursor = run.cursor
                if failure.startswith("mission"):
                    index = next(index for index, event in enumerate(cursor.plan.events) if event[3] == "mission")
                    run.advance(index)
                    run.pause()
                    assert len(cursor.payments) == 2 and cursor.missions == []
                    patch.setattr(timeline, "save_completed_daily_mission", fail_mission)
                    expected = RuntimeError if failure == "mission-python" else DBAPIError
                    with pytest.raises(expected) as caught:
                        run.advance(1)
                    if failure == "mission-python":
                        assert caught.value is marker
                        partial = snapshot(connection, context)
                        assert partial["daily_mission_events"][0]["daily_mission_event_id"] == stored_missions[0][0]
                        assert any(row["resource_transaction_id"] == stored_missions[0][1] for row in partial["resource_transactions"])
                    assert len(stored_missions) == 1 and cursor.next_event_index == index and cursor.missions == []
                else:
                    run.drain("every-event")
                    state = prepared.result.updated_player_state
                    if failure == "final-balance":
                        state.current_gold += 1
                        state.account_exp_total += 1
                    else:
                        state.account_level = 9999
                    with pytest.raises(ValueError if failure == "final-balance" else DBAPIError) as caught:
                        run.finalize()
                    if failure == "final-balance":
                        assert str(caught.value) == "timeline final Stage balances/progress/power do not match prepared state"
                        partial = snapshot(connection, context)
                        assert partial["users"][0]["account_exp_total"] == state.account_exp_total
                        assert len(partial["payments"]) == 2 and len(partial["daily_mission_events"]) == 1
                    assert cursor.next_event_index == len(cursor.plan.events)
                assert cursor.phase is PHASE.FAILED and cursor.finalized_result is None
                assert controls == [] and connection.get_transaction() is transaction and rng.getstate() == rng_before
                with pytest.raises(RuntimeError, match="requires a READY cursor"):
                    timeline._advance_analysis_timeline_once(connection, saved, cursor)
                with pytest.raises(RuntimeError, match="requires a DRAINED cursor"):
                    timeline._finalize_analysis_timeline(connection, saved, cursor)
                assert controls == []
            finally:
                transaction.rollback()
    assert controls == ["rollback"]
    with engine.connect() as observer:
        assert snapshot(observer, context) == before
    # Dispose execution state, then explicitly start over through public validation.
    # This is a new test-owned transaction, not a production retry policy.
    del run, cursor, saved, prepared
    restarted = observe(context, "mixed", "every-event")
    assert restarted.initializations == 1
    assert restarted.observation == json.loads(baseline.REFERENCE.read_text())["cases"]["mixed"]
