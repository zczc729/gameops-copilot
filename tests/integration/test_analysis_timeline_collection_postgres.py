"""Compare real ledgers and ordered SQL with a pre-extraction capture.

Only generated identities are normalized to their original plan/record position.
Amounts, balance_after, timestamps, power, references and SQL order stay exact.
The small reference was captured before the collection helper was extracted.
"""
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import random

import pytest
from sqlalchemy import event, text

from src.database import engine
from src.services import analysis_session_timeline_service as timeline
from test_analysis_session_timeline_postgres import (
    END, START, assert_ledger, context, force_battles, mission, payment,
    prepare, save_records,
)


SCENARIOS = ("mixed", "crash", "end-payment", "empty", "mission-only")
REFERENCE = Path(__file__).with_name("analysis_timeline_before_collection.json")


def _normalize(value):
    if is_dataclass(value):
        return _normalize(asdict(value))
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _normalize(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_normalize(item) for item in value]
    return value


def observe_timeline(context, monkeypatch, scenario):
    """Use the existing actual-PostgreSQL fixtures and Stage generation path."""
    force_battles(
        monkeypatch, results=("win", "loss", "loss", "loss") if scenario == "mixed" else ("loss",) * 4,
        action="session_end" if scenario == "end-payment" else None,
        crash=scenario == "crash",
    )
    with engine.begin() as connection:
        if scenario in ("empty", "mission-only"):
            context.end = START + timedelta(seconds=50)  # No valid battle duration fits.
            connection.execute(text("UPDATE ops.sessions SET ended_at=:end WHERE session_id=:sid"),
                               dict(end=context.end, sid=context.session_id))
        if scenario == "mixed":
            payments = [payment(context, 500, 3, 3), payment(context, 95), payment(context, 500, 5, 2)]
            missions = [mission(context, 500)]
        elif scenario == "crash":
            payments = [payment(context, 252 - 0.000001), payment(context, 252, sequence=2),
                        payment(context, 252 + 0.000001, sequence=3)]
            missions = [mission(context, 200)]
        elif scenario == "end-payment":
            payments, missions = [payment(context, 1800)], []
        else:
            payments = []
            missions = [mission(context, 30)] if scenario == "mission-only" else []

        prepared, rng, incident = prepare(connection, context, payments, crash=scenario == "crash")
        saved = save_records(connection, context, prepared, incident)
        inputs_before = deepcopy((saved, payments, missions))
        rng_before, global_before = rng.getstate(), random.getstate()
        statements = []

        def trace(conn, cursor, statement, parameters, execution_context, executemany):
            statements.append((" ".join(statement.split()), executemany))

        event.listen(connection, "before_cursor_execute", trace)
        try:
            returned = timeline.save_analysis_session_timeline_with_connection(
                connection, saved, payments, missions)
        finally:
            event.remove(connection, "before_cursor_execute", trace)

        assert (saved, payments, missions) == inputs_before
        assert rng.getstate() == rng_before and random.getstate() == global_before
        assert returned.stage_records is saved
        assert all(any(item.prepared is original for original in payments) for item in returned.payments)
        assert all(any(item.planned is original for original in missions) for item in returned.missions)
        assert all(any(item is original for original in payments) for item in returned.cancelled_payments)
        assert_ledger(connection, context, prepared)

        growths = connection.execute(text("""
            SELECT g.growth_event_id,uc.character_id,g.growth_type,g.power_before,
                   g.power_after,g.power_delta,g.occurred_at
            FROM ops.growth_events g JOIN ops.user_characters uc USING(user_character_id)
            WHERE g.user_id=:uid ORDER BY g.growth_event_id
        """), dict(uid=context.user_id)).mappings().all()
        references = {
            "stage_attempt": {value: index for index, value in enumerate(saved.stage_attempt_ids)},
            "payment": {item.payment_id: item.prepared.payment_sequence for item in returned.payments},
            "growth_event": {row["growth_event_id"]: index for index, row in enumerate(growths)},
            "daily_mission_event": {item.daily_mission_event_id: item.planned.mission_date.isoformat()
                                    for item in returned.missions},
        }
        rows = connection.execute(text("""
            SELECT resource_type,amount_delta,balance_after,transaction_type,reference_type,
                   reference_id,occurred_at,session_id
            FROM ops.resource_transactions WHERE user_id=:uid ORDER BY resource_transaction_id
        """), dict(uid=context.user_id)).mappings().all()
        ledger = []
        for row in rows:
            item = dict(row)
            if item["reference_type"] is not None:
                item["reference_id"] = references[item["reference_type"]][item["reference_id"]]
            if item["session_id"] is not None:
                assert item["session_id"] == context.session_id
                item["session_id"] = "session"
            ledger.append(item)
        resources = connection.execute(text("""
            SELECT resource_type,balance,updated_at FROM ops.user_resources
            WHERE user_id=:uid ORDER BY resource_type
        """), dict(uid=context.user_id)).mappings().all()
        result = asdict(prepared.result)
        for record in result["stage_attempt_records"]:
            assert record["session_id"] == context.session_id
            record["session_id"] = "session"
        completed_missions = []
        for item in returned.missions:
            assert item.planned.user_id == context.user_id
            planned = asdict(item.planned)
            # This unchanged pre-extraction fixture describes the original
            # ticket-only API. Verify every new field is its compatibility
            # default before projecting onto that historical DTO shape.
            for field, default in (("reward_gold", 0), ("reward_material", 0),
                                   ("account_exp", 0), ("daily_mission_event_id", None)):
                assert planned.pop(field) == default
            completed_missions.append(dict(planned, user_id="owner"))
        sql = json.dumps(statements, separators=(",", ":"))
        return _normalize(dict(
            sql_count=len(statements), sql_sha256=hashlib.sha256(sql.encode()).hexdigest(),
            ledger=ledger, resources=[dict(row) for row in resources],
            growths=[{key: value for key, value in row.items() if key != "growth_event_id"} for row in growths],
            result=result,
            rng_state_sha256=hashlib.sha256(json.dumps(rng.getstate()).encode()).hexdigest(),
            payment_sequences=[item.prepared.payment_sequence for item in returned.payments],
            cancelled_sequences=[item.payment_sequence for item in returned.cancelled_payments],
            missions=completed_missions,
        ))


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_ledger_balances_sql_order_and_counts_match_before_collection_extraction(context, monkeypatch, scenario):
    expected = json.loads(REFERENCE.read_text())

    assert observe_timeline(context, monkeypatch, scenario) == expected["cases"][scenario]
