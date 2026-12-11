import random
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import GAME_TIMEZONE
from src.generators import refund_generator
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.analysis_session_timeline_models import SavedTimelinePayment
from src.models.payment_models import PreparedPaymentRecord
from src.models.refund_models import RefundPaymentContext
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as service


@pytest.fixture
def planning(monkeypatch):
    paid_at = datetime(2026, 9, 26, 12, tzinfo=GAME_TIMEZONE)
    original_rng = random.Random(1729)
    rng_state, global_state = original_rng.getstate(), random.getstate()
    context = service._AnalysisPeriodContext(
        connection=Mock(spec=Connection),
        user_profile=SessionUserProfile(42, "ios", "normal", .8, 1729),
        start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
        stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={}, game_versions=[],
        incident_rule={}, behavior_probabilities={}, next_day_login_penalty_pp={},
        rng=Mock(spec=random.Random, wraps=original_rng), required_refund_source="payment_error",
    )
    payment = SavedTimelinePayment(
        PreparedPaymentRecord(42, 7, paid_at, 11, 3, 1200, "fixed-42-11", 120, 0, 0, 0), 501,
    )
    state = service._AnalysisPeriodState(
        payer_profile="low", target_payment_count=2, actual_payment_count=1,
        required_payment_id=501, required_refund_prepared_payment_sequence=11,
    )
    refund_context = RefundPaymentContext(
        user_id=42, payment_id=501, product_id=3, amount_krw=1200,
        paid_at=paid_at.astimezone(timezone.utc), payment_status="succeeded",
        product_type="diamond", product_code="DIAMOND_SMALL", payer_profile="low",
        granted_resources={"diamond": 120}, reserved_refund_amount_krw=0,
        completed_refund_amount_krw=0, revoked_resources={},
    )
    fetch = Mock(return_value=refund_context)
    prepare = Mock(wraps=refund_generator.prepare_refund_request)
    monkeypatch.setattr(service, "fetch_refund_payment_context", fetch)
    monkeypatch.setattr(service, "prepare_refund_request", prepare)
    setup = SimpleNamespace(context=context, state=state, payment=payment, fetch=fetch, prepare=prepare)
    setup.run = lambda: service._plan_required_analysis_refund(setup.context, state, setup.payment)
    yield setup
    assert context.connection.mock_calls == []
    assert context.rng.mock_calls == []
    assert original_rng.getstate() == rng_state
    assert random.getstate() == global_state


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
def test_plan_reuses_actual_context_and_generator_with_kst_limits(planning, source):
    setup = planning
    setup.context = replace(setup.context, required_refund_source=source)
    if source == "balance_complaint":
        setup.payment = replace(setup.payment, prepared=replace(
            setup.payment.prepared, product_id=5, amount_krw=33000,
            grant_diamonds=500, grant_tickets=30,
        ))
        setup.fetch.return_value = replace(
            setup.fetch.return_value, product_id=5, amount_krw=33000,
            product_type="gacha_pack", product_code="ADENA_GACHA_PACK", payer_profile="middle",
            granted_resources={"diamond": 500, "gacha_ticket": 30},
        )
    setup.state.next_refund_plan_sequence = 7

    plan = setup.run()

    assert isinstance(plan, PlannedAnalysisRefund)
    assert setup.state.refund_plans == [plan]
    assert plan.plan_sequence == 7 and setup.state.next_refund_plan_sequence == 8
    assert plan.is_required is True
    assert plan.refund_id is None and setup.state.required_refund_id is None
    assert plan.completion_attempted is False and plan.completion_succeeded is None
    assert plan.prepared_request.payment_id == 501
    assert plan.prepared_request.refund_source == source
    assert setup.state.required_payment_id == 501 and setup.state.actual_payment_count == 1
    setup.fetch.assert_called_once_with(connection=setup.context.connection, user_id=42, payment_id=501)
    arguments = setup.prepare.call_args.kwargs
    assert setup.prepare.call_count == 1
    assert arguments["context"].paid_at.tzinfo is GAME_TIMEZONE
    assert arguments["context"].granted_resources == setup.fetch.return_value.granted_resources
    assert arguments["refund_source"] == source
    limit = datetime.combine(setup.context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    assert arguments["request_limit"] == arguments["completion_limit"] == limit
    assert arguments["rng"] is not setup.context.rng
    assert setup.payment.prepared.paid_at <= plan.prepared_request.requested_at <= limit


def test_duplicate_required_plan_is_returned_without_query_draw_or_sequence_change(planning):
    setup = planning
    plan = setup.run()
    # 일반 계획은 같은 결제에도 공존할 수 있다. 필수 계획만 중복 확인한다.
    ordinary = replace(plan, plan_sequence=99, is_required=False, payment_sequence=None)
    setup.state.refund_plans.insert(0, ordinary)
    plan.refund_id = 601
    setup.state.required_refund_id = 601
    plan.completion_attempted = True
    plan.completion_succeeded = False
    refund_rng_state = setup.prepare.call_args.kwargs["rng"].getstate()

    assert setup.run() is plan

    assert setup.state.refund_plans == [ordinary, plan]
    assert setup.state.next_refund_plan_sequence == 2
    assert setup.state.required_refund_id == plan.refund_id == 601
    assert plan.completion_attempted is True and plan.completion_succeeded is False
    assert setup.prepare.call_args.kwargs["rng"].getstate() == refund_rng_state
    assert setup.fetch.call_count == setup.prepare.call_count == 1


def test_normal_plan_for_same_payment_does_not_replace_required_plan(planning):
    setup = planning
    ordinary_request = refund_generator.prepare_refund_request(
        setup.fetch.return_value, "additional",
        datetime(2026, 10, 1, 23, tzinfo=GAME_TIMEZONE),
        datetime(2026, 10, 1, 23, tzinfo=GAME_TIMEZONE), random.Random(3),
    )
    ordinary = PlannedAnalysisRefund(ordinary_request, plan_sequence=1)
    setup.state.refund_plans.append(ordinary)
    setup.state.next_refund_plan_sequence = 2

    plan = setup.run()

    assert plan is not ordinary and plan.is_required is True
    assert setup.state.refund_plans == [ordinary, plan]
    assert plan.plan_sequence == 2 and setup.state.next_refund_plan_sequence == 3


@pytest.mark.parametrize("source", [None, "additional", "unknown"])
def test_unsupported_source_is_rejected_without_query_or_plan(planning, source):
    setup = planning
    setup.context = replace(setup.context, required_refund_source=source)
    with pytest.raises(ValueError, match="Unsupported required_refund_source"):
        setup.run()
    setup.fetch.assert_not_called()
    setup.prepare.assert_not_called()
    assert setup.state.refund_plans == [] and setup.state.next_refund_plan_sequence == 1


@pytest.mark.parametrize("mismatch", ["unconfirmed", "payment_id", "user", "sequence"])
def test_unconfirmed_payment_is_rejected_before_fetch(planning, mismatch):
    setup = planning
    if mismatch == "unconfirmed":
        setup.state.required_payment_id = None
    elif mismatch == "payment_id":
        setup.payment = replace(setup.payment, payment_id=502)
    else:
        changes = {"user_id": 99} if mismatch == "user" else {"payment_sequence": 12}
        setup.payment = replace(setup.payment, prepared=replace(setup.payment.prepared, **changes))
    with pytest.raises(RuntimeError, match="requires the confirmed payment"):
        setup.run()
    setup.fetch.assert_not_called()
    setup.prepare.assert_not_called()
    assert setup.state.refund_plans == [] and setup.state.required_refund_id is None


@pytest.mark.parametrize("changes", [
    {"user_id": 99}, {"payment_id": 502}, {"product_id": 4}, {"amount_krw": 11900},
    {"paid_at": datetime(2026, 9, 27, 12, tzinfo=GAME_TIMEZONE)},
])
def test_actual_context_must_match_saved_payment(planning, changes):
    setup = planning
    setup.fetch.return_value = replace(setup.fetch.return_value, **changes)
    with pytest.raises(RuntimeError, match="context does not match the saved payment"):
        setup.run()
    setup.prepare.assert_not_called()
    assert setup.state.refund_plans == [] and setup.state.next_refund_plan_sequence == 1


@pytest.mark.parametrize("failure", ["fetch", "prepare", "ineligible", "reserved"])
def test_planning_errors_propagate_without_partial_plan_or_retry(planning, failure):
    setup = planning
    if failure in {"fetch", "prepare"}:
        dependency = setup.fetch if failure == "fetch" else setup.prepare
        dependency.side_effect = SQLAlchemyError("planning dependency failed")
        expected = SQLAlchemyError
    else:
        setup.fetch.return_value = replace(setup.fetch.return_value, **(
            {"payment_status": "failed"} if failure == "ineligible" else {"reserved_refund_amount_krw": 1200}
        ))
        expected = ValueError
    with pytest.raises(expected):
        setup.run()
    assert setup.fetch.call_count == 1
    assert setup.prepare.call_count == (0 if failure == "fetch" else 1)
    assert setup.state.refund_plans == [] and setup.state.next_refund_plan_sequence == 1
    assert setup.state.required_refund_id is None


def test_payment_error_calendar_deadline_uses_kst_after_database_utc_read(planning):
    setup = planning
    paid_at = datetime(2026, 9, 25, 15, 30, tzinfo=timezone.utc)  # KST 9/26 00:30
    setup.payment = replace(setup.payment, prepared=replace(setup.payment.prepared, paid_at=paid_at))
    setup.fetch.return_value = replace(setup.fetch.return_value, paid_at=paid_at)

    plan = setup.run()

    normalized = setup.prepare.call_args.kwargs["context"].paid_at
    assert normalized.date() == date(2026, 9, 26) and normalized.tzinfo is GAME_TIMEZONE
    assert refund_generator.determine_latest_refund_requested_at(
        normalized, "payment_error", setup.prepare.call_args.kwargs["request_limit"],
    ) == datetime(2026, 9, 27, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE)
    assert normalized <= plan.prepared_request.requested_at
    assert plan.prepared_request.requested_at.date() <= date(2026, 9, 27)


def test_last_inclusive_microsecond_keeps_approved_without_shortening_completion_delay(planning, monkeypatch):
    setup = planning
    paid_at = datetime.combine(setup.context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    setup.payment = replace(setup.payment, prepared=replace(setup.payment.prepared, paid_at=paid_at))
    setup.fetch.return_value = replace(setup.fetch.return_value, paid_at=paid_at)
    monkeypatch.setattr(refund_generator, "determine_refund_review_status", Mock(return_value="approved"))
    monkeypatch.setattr(refund_generator, "should_complete_refund", Mock(return_value=True))

    plan = setup.run()

    assert plan.prepared_request.requested_at == paid_at
    assert plan.prepared_request.review_status == "approved"
    assert plan.prepared_request.completion_candidate_at is None
    assert plan.refund_id is None and setup.state.required_refund_id is None


def test_refund_replay_is_independent_of_db_ids_and_existing_rng_position(planning):
    setup = planning
    first = setup.run().prepared_request
    setup.state.refund_plans.clear()
    setup.state.next_refund_plan_sequence = 1
    setup.state.required_payment_id = 999
    setup.payment = replace(setup.payment, payment_id=999)
    setup.fetch.return_value = replace(setup.fetch.return_value, payment_id=999)
    setup.context = replace(setup.context, rng=Mock(spec=random.Random, wraps=random.Random(9)))

    replay = setup.run().prepared_request

    assert replace(first, payment_id=999) == replay
    assert setup.prepare.call_args_list[0].kwargs["rng"] is not setup.prepare.call_args_list[1].kwargs["rng"]
    setup.context.rng.assert_not_called()
    assert setup.context.rng.mock_calls == []
