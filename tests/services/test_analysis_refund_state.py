from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.services.data_generation_service import _AnalysisPeriodState


@pytest.fixture
def prepared_request():
    requested_at = datetime(2026, 9, 26, 12, tzinfo=GAME_TIMEZONE)
    return PreparedRefundRequest(
        user_id=42, payment_id=501, refund_source="additional",
        reason="purchase_regret", amount_krw=300, requested_at=requested_at,
        review_status="approved", completion_candidate_at=requested_at + timedelta(hours=1),
    )


def test_new_user_has_no_refund_plans_saved_request_or_completion_state():
    state = _AnalysisPeriodState()

    assert state.refund_plans == []
    assert state.next_refund_plan_sequence == 1
    assert state.required_refund_id is None
    assert state.required_payment_id is None


def test_refund_plans_and_sequence_are_not_shared_between_users(prepared_request):
    first = _AnalysisPeriodState()
    second = _AnalysisPeriodState()
    plan = PlannedAnalysisRefund(prepared_request, first.next_refund_plan_sequence, is_required=True)
    first.refund_plans.append(plan)
    first.next_refund_plan_sequence += 1
    plan.refund_id = 601
    first.required_refund_id = plan.refund_id

    assert first.refund_plans is not second.refund_plans
    assert first.refund_plans == [plan]
    assert first.next_refund_plan_sequence == 2
    assert second.refund_plans == []
    assert second.next_refund_plan_sequence == 1
    assert second.required_refund_id is None
    assert _AnalysisPeriodState().refund_plans == []


def test_multiple_requests_for_same_payment_keep_separate_ids_results_and_plan_order(prepared_request):
    state = _AnalysisPeriodState()
    requests = [prepared_request, replace(prepared_request, amount_krw=600),
                replace(prepared_request, payment_id=502)]
    for request in requests:
        state.refund_plans.append(PlannedAnalysisRefund(
            prepared_request=request, plan_sequence=state.next_refund_plan_sequence,
        ))
        state.next_refund_plan_sequence += 1
    first, second, third = state.refund_plans

    # DB 저장 순서와 완료 결과가 달라도 계획 순번이나 목록 순서를 바꾸지 않는다.
    second.refund_id = 602
    first.refund_id = 601
    second.completion_attempted = True
    second.completion_succeeded = False
    first.completion_attempted = True
    first.completion_succeeded = True

    assert [plan.prepared_request.payment_id for plan in state.refund_plans] == [501, 501, 502]
    assert [plan.prepared_request.amount_krw for plan in state.refund_plans] == [300, 600, 300]
    assert [plan.plan_sequence for plan in state.refund_plans] == [1, 2, 3]
    assert [plan.refund_id for plan in state.refund_plans] == [601, 602, None]
    assert [plan.completion_succeeded for plan in state.refund_plans] == [True, False, None]
    assert third.completion_attempted is False
    assert state.next_refund_plan_sequence == 4
    assert state.required_refund_id is None


def test_required_payment_and_plan_do_not_mean_required_request_was_saved(prepared_request):
    state = _AnalysisPeriodState(required_payment_id=prepared_request.payment_id)
    plan = PlannedAnalysisRefund(prepared_request, plan_sequence=1, is_required=True)
    state.refund_plans.append(plan)

    assert state.required_payment_id == 501
    assert state.required_refund_id is None
    assert plan.refund_id is None

    plan.refund_id = 601
    state.required_refund_id = plan.refund_id

    assert state.required_refund_id == 601
    assert state.required_payment_id == 501
    assert plan.completion_attempted is False
    assert plan.completion_succeeded is None
    assert state.refund_plans[0] is plan
