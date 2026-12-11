"""Actual Crash cancellation stays pending until complete confirmation."""
from datetime import date
import random
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text

from src.database import engine
from src.models.session_models import SessionUserProfile
from src.services import analysis_session_timeline_service as timeline
from src.services import data_generation_service as owner
from test_analysis_session_timeline_postgres import (
    START, assert_ledger, context, force_battles, payment, prepare, save_records, snapshot,
)


@pytest.mark.parametrize("offset", [0, 0.000001], ids=["crash-exact", "after-crash"])
@pytest.mark.parametrize("natural", [False, True], ids=["no-fallback", "natural-fallback"])
def test_real_crash_candidate_waits_in_partial_mode_then_releases_or_uses_saved_natural(context, monkeypatch, offset, natural):
    force_battles(monkeypatch, crash=True)
    forbidden = Mock(side_effect=AssertionError("confirmation must not register or execute refunds"))
    for name in ("_plan_required_analysis_refund", "_save_analysis_refund_request_if_due", "_complete_analysis_refund_if_due"):
        monkeypatch.setattr(owner, name, forbidden)
    with engine.begin() as connection:
        candidate = payment(context, 252 + offset, product=3, sequence=11)
        payments = [payment(context, 200, product=3, sequence=10), candidate] if natural else [candidate]
        prepared, rng, incident = prepare(connection, context, payments, crash=True)
        saved = save_records(connection, context, prepared, incident)
        result = timeline.save_analysis_session_timeline_with_connection(connection, saved, payments)
        actual_session = dict(connection.execute(text("""
            SELECT started_at,ended_at,end_reason FROM ops.sessions WHERE session_id=:sid
        """), dict(sid=context.session_id)).mappings().one())
        assert actual_session["end_reason"] == "crash"
        assert candidate.paid_at >= actual_session["ended_at"]
        assert result.cancelled_payments == (candidate,) and len(result.payments) == int(natural)
        analysis_context = owner._AnalysisPeriodContext(
            connection=connection,
            user_profile=SessionUserProfile(context.user_id, "ios", "normal", .8, 1729),
            start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
            stage_configs_by_id=context.stages, required_exp_by_level=context.levels,
            characters_by_id=context.characters, game_versions=[], incident_rule=incident,
            behavior_probabilities={}, next_day_login_penalty_pp={}, rng=rng,
            required_refund_source="payment_error", required_refund_available_from=START,
        )
        state = owner._AnalysisPeriodState(
            payer_profile="middle", target_payment_count=7,
            required_refund_prepared_payment_sequence=candidate.payment_sequence)
        session = owner._PlannedAnalysisSession(
            record=actual_session, session_id=context.session_id, stage_records=saved,
            prepared_payments=tuple(payments))
        before = snapshot(connection, context)
        owned_before, global_before = rng.getstate(), random.getstate()
        sql = []

        def trace(conn, cursor, statement, parameters, execution_context, executemany):
            sql.append(statement)

        event.listen(connection, "before_cursor_execute", trace)
        try:
            selected = owner._confirm_required_refund_payment(
                analysis_context, state, session, result.payments, session_complete=False)
            assert selected is (result.payments[0] if natural else None)
            assert state.required_payment_id == (result.payments[0].payment_id if natural else None)
            assert state.required_refund_prepared_payment_sequence == (10 if natural else 11)
            assert len(sql) == int(natural)
            confirmed = owner._confirm_required_refund_payment(analysis_context, state, session, result.payments)
            assert len(sql) == int(natural)
            if natural:
                assert sql[0].lstrip().upper().startswith("SELECT") and "ops.products" in sql[0]
                assert confirmed is None  # B2 selected at the first actual storage boundary.
                assert state.required_payment_id == result.payments[0].payment_id
                assert state.required_refund_prepared_payment_sequence == 10
                sql.clear()
                assert owner._confirm_required_refund_payment(
                    analysis_context, state, session, result.payments, session_complete=False) is None
                assert sql == []
            else:
                assert confirmed is None and state.required_payment_id is None
                assert state.required_refund_prepared_payment_sequence is None
        finally:
            event.remove(connection, "before_cursor_execute", trace)

        assert snapshot(connection, context) == before
        assert rng.getstate() == owned_before and random.getstate() == global_before
        assert state.actual_payment_count == 0 and state.refund_plans == [] and state.required_refund_id is None
        assert session.stage_records is saved and session.prepared_payments == tuple(payments)
        assert forbidden.call_count == 0
        assert_ledger(connection, context, prepared)
