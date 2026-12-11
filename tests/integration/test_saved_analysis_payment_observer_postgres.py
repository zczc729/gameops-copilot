"""Observe real successful payments without storing or executing any refund."""
import random
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.models.analysis_session_timeline_models import SavedTimelinePayment
from src.models.payment_models import PreparedPaymentRecord
from src.services import data_generation_service as owner
from src.services.payment_service import save_prepared_payment_with_connection
from test_analysis_period_payment_postgres import context, set_payer
from test_analysis_refund_request_save_postgres import trace


START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)


def database_snapshot(connection, user_id):
    rows = {
        table: connection.execute(text(
            "SELECT to_jsonb(t)::text FROM ops." + table + " t WHERE user_id=:uid ORDER BY 1"
        ), dict(uid=user_id)).scalars().all()
        for table in ("payments", "resource_transactions", "user_resources", "users", "user_characters")
    }
    rows["refunds"] = connection.execute(text("""
        SELECT to_jsonb(r)::text FROM ops.refunds r JOIN ops.payments p USING(payment_id)
        WHERE p.user_id=:uid ORDER BY r.refund_id
    """), dict(uid=user_id)).scalars().all()
    return rows


@pytest.mark.parametrize("source,payer,scenario", [
    ("payment_error", "low", "required"),
    ("balance_complaint", "middle", "required"),
    ("payment_error", "low", "wait-then-required"),
    ("balance_complaint", "middle", "wait-then-required"),
    ("payment_error", "low", "fallback"),
    ("payment_error", "low", "ineligible"),
])
def test_real_payment_observation_reads_actual_grants_and_only_changes_allowed_memory(context, source, payer, scenario):
    set_payer(context, payer, seed=1729)
    with engine.begin() as connection:
        session_id = connection.execute(text("""
            INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
            VALUES (:uid,1,'ios',:start,:end,'logout') RETURNING session_id
        """), dict(uid=context.user_id, start=START, end=START + timedelta(minutes=30))).scalar_one()
        product_ids = [3 if source == "payment_error" else 5]
        if scenario in ("wait-then-required", "fallback"):
            product_ids.insert(0, product_ids[0])
        if scenario in ("fallback", "ineligible"):
            product_ids[-1] = 2
        prepared = []
        for index, product_id in enumerate(product_ids):
            product = connection.execute(text("SELECT * FROM ops.products WHERE product_id=:pid"),
                                         dict(pid=product_id)).mappings().one()
            sequence = 11 - len(product_ids) + 1 + index
            prepared.append(PreparedPaymentRecord(
                user_id=context.user_id, session_id=session_id,
                paid_at=START + timedelta(minutes=index), payment_sequence=sequence,
                product_id=product_id, amount_krw=product["price_krw"],
                provider_reference=f"observer-{context.user_id}-{sequence}",
                **{key: product[key] for key in ("grant_diamonds", "grant_gold", "grant_material", "grant_tickets")},
            ))
        analysis_context = owner._AnalysisPeriodContext(
            **context.arguments, connection=connection, incident_rule={}, behavior_probabilities={},
            next_day_login_penalty_pp={}, rng=random.Random(1729),
            required_refund_source=source, required_refund_available_from=START,
        )
        state = owner._AnalysisPeriodState(
            payer_profile=payer, target_payment_count=7, required_refund_session_id=session_id,
            required_refund_prepared_payment_sequence=11,
        )
        session = owner._PlannedAnalysisSession(
            record=dict(started_at=START, ended_at=START + timedelta(minutes=30), end_reason="logout"),
            session_id=session_id, prepared_payments=tuple(prepared),
        )
        transaction = connection.get_transaction()
        shared_rng, global_rng = analysis_context.rng.getstate(), random.getstate()
        saved_payments, results = [], []
        for index, record in enumerate(prepared):
            payment_id = save_prepared_payment_with_connection(connection, record)
            saved = SavedTimelinePayment(record, payment_id)
            saved_payments.append(saved)
            before = database_snapshot(connection, context.user_id)
            with trace(connection) as observed:
                plan = owner._observe_saved_analysis_payment(
                    analysis_context, state, session, saved, saved_payments)
            results.append(plan)
            assert all(statement.lstrip().startswith("SELECT ") for statement in observed.sql)
            expected_sql = 0 if index > 0 else 1 if scenario == "ineligible" else 5
            assert len(observed.sql) == expected_sql and observed.control == []
            assert database_snapshot(connection, context.user_id) == before
            assert before["refunds"] == []
            assert connection.get_transaction() is transaction and transaction.is_active
            assert not connection.in_nested_transaction()
            assert state.actual_payment_count == 0 and state.required_refund_id is None
            assert state.required_refund_session_id == session_id
            assert state.next_payment_sequence == 1 and session.prepared_payments == tuple(prepared)
            assert analysis_context.rng.getstate() == shared_rng and random.getstate() == global_rng

        if scenario == "ineligible":
            assert results == [None] and state.refund_plans == []
            assert state.required_payment_id is None and state.next_refund_plan_sequence == 1
            assert state.required_refund_prepared_payment_sequence == 11
        else:
            if len(prepared) == 2:
                assert results[1] is None
            plan = results[0]
            selected = saved_payments[0]
            assert plan is state.refund_plans[0] and plan.is_required
            assert state.refund_plans == [plan] and state.next_refund_plan_sequence == 2
            assert state.required_payment_id == plan.prepared_request.payment_id == selected.payment_id
            assert state.required_refund_prepared_payment_sequence == selected.prepared.payment_sequence
            assert plan.refund_id is None and plan.completion_attempted is False and plan.completion_succeeded is None
            assert plan.prepared_request.requested_at >= selected.prepared.paid_at
            assert plan.prepared_request.completion_candidate_at is None or (
                plan.prepared_request.completion_candidate_at >= plan.prepared_request.requested_at)
            before = database_snapshot(connection, context.user_id)
            with trace(connection) as repeated:
                assert owner._observe_saved_analysis_payment(
                    analysis_context, state, session, saved_payments[-1], saved_payments) is None
            assert repeated.sql == repeated.control == []
            assert state.refund_plans == [plan] and state.next_refund_plan_sequence == 2
            assert database_snapshot(connection, context.user_id) == before
            assert analysis_context.rng.getstate() == shared_rng and random.getstate() == global_rng
