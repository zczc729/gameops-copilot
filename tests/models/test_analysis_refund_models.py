from datetime import datetime, timedelta

import pytest

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import AnalysisRefundCompletionOutcome, PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest


def test_completion_outcomes_are_distinct_enum_values():
    outcome = AnalysisRefundCompletionOutcome
    assert {member.value for member in outcome} == {'skipped', 'completed', 'insufficient_resources'}
    assert outcome.COMPLETED is not outcome.INSUFFICIENT_RESOURCES
    assert outcome.SKIPPED is outcome('skipped')


@pytest.fixture
def prepared_request():
    requested_at = datetime(2026, 9, 26, 12, tzinfo=GAME_TIMEZONE)
    return PreparedRefundRequest(
        user_id=42, payment_id=501, refund_source="payment_error",
        reason="payment_error", amount_krw=1200, requested_at=requested_at,
        review_status="approved", completion_candidate_at=requested_at + timedelta(hours=1),
    )


def test_plan_preserves_original_request_without_duplicate_payment_or_time_fields(prepared_request):
    plan = PlannedAnalysisRefund(prepared_request=prepared_request, plan_sequence=1)

    assert plan.prepared_request is prepared_request
    assert not {"requested_at", "completion_candidate_at", "payment_id"}.intersection(vars(plan))
    assert plan.prepared_request.payment_id == 501
    assert plan.prepared_request.requested_at == prepared_request.requested_at
    assert plan.prepared_request.completion_candidate_at == prepared_request.completion_candidate_at
    assert plan.refund_id is None
    assert plan.is_required is False
    assert plan.completion_attempted is False
    assert plan.completion_succeeded is None


@pytest.mark.parametrize("review_status", ["requested", "approved", "rejected"])
def test_plan_without_completion_candidate_does_not_invent_an_attempt(prepared_request, review_status):
    request = PreparedRefundRequest(
        user_id=prepared_request.user_id, payment_id=prepared_request.payment_id,
        refund_source=prepared_request.refund_source, reason=prepared_request.reason,
        amount_krw=prepared_request.amount_krw, requested_at=prepared_request.requested_at,
        review_status=review_status, completion_candidate_at=None,
    )
    plan = PlannedAnalysisRefund(prepared_request=request, plan_sequence=1, is_required=True)

    assert plan.prepared_request is request
    assert plan.prepared_request.review_status == review_status
    assert plan.prepared_request.completion_candidate_at is None
    assert plan.refund_id is None
    assert plan.is_required is True
    assert plan.completion_attempted is False
    assert plan.completion_succeeded is None


@pytest.mark.parametrize("succeeded", [True, False])
def test_saved_request_and_completion_result_can_be_recorded_without_changing_original(
    prepared_request, succeeded,
):
    plan = PlannedAnalysisRefund(prepared_request=prepared_request, plan_sequence=7, is_required=True)
    other_plan = PlannedAnalysisRefund(prepared_request=prepared_request, plan_sequence=8)

    plan.refund_id = 601
    assert plan.completion_attempted is False and plan.completion_succeeded is None
    plan.completion_attempted = True
    plan.completion_succeeded = succeeded

    assert plan.refund_id == 601
    assert plan.completion_attempted is True
    assert plan.completion_succeeded is succeeded
    assert plan.plan_sequence == 7 and plan.is_required is True
    assert plan.prepared_request is prepared_request
    assert prepared_request.review_status == "approved"
    assert other_plan.refund_id is None
    assert other_plan.completion_attempted is False
    assert other_plan.completion_succeeded is None
