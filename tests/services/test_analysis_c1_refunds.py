"""C1 original Payment identity, unsaved budgets and independent deterministic trials."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.generators import refund_generator
from src.models.refund_models import PreparedRefundRequest
from src.services import data_generation_service as owner
from test_required_refund_planning import planning


@pytest.fixture
def c1(planning, monkeypatch):
    p = planning
    p.state.required_payment_id = None
    p.session = owner._PlannedAnalysisSession(
        dict(started_at=p.payment.prepared.paid_at, ended_at=p.payment.prepared.paid_at+timedelta(hours=4), end_reason="logout"),
        session_id=p.payment.prepared.session_id, prepared_payments=(p.payment.prepared,))
    monkeypatch.setattr(owner, "fetch_payment_product_for_save", Mock(return_value=dict(product_type="diamond", product_code="DIAMOND_SMALL")))
    p.trial = Mock(return_value=True)
    monkeypatch.setattr(owner, "should_generate_additional_refund", p.trial)
    p.budgets = []
    p.review = "approved"
    def prepare(**kw):
        context = kw["context"]
        p.budgets.append(context.reserved_refund_amount_krw)
        remaining = context.amount_krw-context.reserved_refund_amount_krw
        return PreparedRefundRequest(context.user_id, context.payment_id, kw["refund_source"], "C1 unit",
            max(1, remaining//2), context.paid_at+timedelta(minutes=1), p.review,
            context.paid_at+timedelta(hours=len(p.budgets)+1) if p.review == "approved" else None)
    p.prepare.side_effect = prepare
    p.observe = lambda: owner._observe_saved_analysis_payment(p.context, p.state, p.session, p.payment, [p.payment])
    return p


def test_required_then_additional_reserve_unsaved_budget_and_do_not_redraw(c1):
    p = c1
    first = p.observe()
    assert first.is_required and p.budgets == [0, 600]
    assert [r.prepared_request.amount_krw for r in p.state.refund_plans] == [600, 300]
    assert p.state.unsaved_refund_reservations == {501: {1: 600, 2: 300}}
    assert [(r.payment_sequence, r.prepared_request.refund_source, r.request_ordinal) for r in p.state.refund_plans] == [(11,"payment_error",1),(11,"additional",1)]
    assert p.observe() is None
    assert p.trial.call_count == 1 and p.prepare.call_count == 2
    assert p.state.actual_payment_count == 1 and p.state.required_refund_id is None


def test_stored_reservation_replaces_unsaved_amount_without_double_counting(c1, monkeypatch):
    p = c1
    p.observe()
    first, additional = p.state.refund_plans
    save = Mock(return_value=901)
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", save)
    monkeypatch.setattr(owner, "generate_and_save_required_refund_cs_ticket_with_connection", Mock(return_value=1001))
    owner._save_analysis_refund_request_if_due(p.context,p.state,first,first.prepared_request.requested_at)
    assert p.state.unsaved_refund_reservations == {501: {2: 300}}
    p.fetch.return_value = replace(p.fetch.return_value, reserved_refund_amount_krw=600)
    actual = owner._analysis_refund_planning_context(p.context,p.state,p.payment)
    assert actual.reserved_refund_amount_krw == 900
    assert save.call_count == 1 and first.refund_id == p.state.required_refund_id == 901


@pytest.mark.parametrize("status,expected", [("rejected",[0,0]),("requested",[0,600]),("approved",[0,600])])
def test_only_nonrejected_unsaved_plans_occupy_budget(c1,status,expected):
    c1.review = status
    c1.observe()
    assert c1.budgets == expected
    assert sum(c1.state.unsaved_refund_reservations.get(501,{}).values()) <= 1200
    assert c1.observe() is None and c1.trial.call_count == 1


def test_zero_remaining_amount_still_trials_once_but_does_not_prepare_zero_or_redraw(c1):
    p=c1
    original=p.prepare.side_effect
    def full(**kw): return replace(original(**kw), amount_krw=1200)
    p.prepare.side_effect=full
    p.observe();p.observe()
    assert p.trial.call_count == 1 and p.prepare.call_count == 1
    assert len(p.state.refund_plans)==1 and p.state.additional_refund_decisions == {11:True}


@pytest.mark.parametrize("remaining",[1,2,3,1199])
def test_integer_residual_boundary_uses_existing_context_without_overbooking(c1,remaining):
    p=c1;p.context=replace(p.context,required_refund_source=None)
    p.fetch.return_value=replace(p.fetch.return_value,reserved_refund_amount_krw=1200-remaining)
    plan=p.observe()
    assert 1 <= plan.prepared_request.amount_krw <= remaining
    assert p.budgets == [1200-remaining]


@pytest.mark.parametrize("profile",["low","middle","high"])
def test_actual_additional_rng_is_deterministic_and_separate_from_user_rng(c1,monkeypatch,profile):
    p=c1;p.context=replace(p.context,required_refund_source=None)
    p.state.payer_profile=profile
    states=[]
    def trial(profile,rng):
        states.append(rng.getstate())
        return refund_generator.should_generate_additional_refund(profile,rng)
    monkeypatch.setattr(owner,"should_generate_additional_refund",trial)
    p.observe()
    other=owner._AnalysisPeriodState(payer_profile=profile)
    owner._observe_saved_analysis_payment(p.context,other,p.session,p.payment,[p.payment])
    assert states[0] == states[1]
    assert p.state.additional_refund_decisions == other.additional_refund_decisions
    assert p.context.rng.mock_calls == []


@pytest.mark.parametrize("changed",["id","sequence"])
def test_duplicate_delivery_cannot_rebind_actual_payment_identity(c1,changed):
    p=c1;p.observe()
    value=replace(p.payment,payment_id=502) if changed=="id" else replace(p.payment,prepared=replace(p.payment.prepared,payment_sequence=12))
    p.session.prepared_payments=(value.prepared,)
    with pytest.raises(ValueError): owner._observe_saved_analysis_payment(p.context,p.state,p.session,value,[value])
    assert p.trial.call_count == 1


def test_plan_indices_are_independent_and_only_new_tail_is_indexed(c1):
    c1.observe()
    other=owner._AnalysisPeriodState()
    assert not other.refund_plan_origins and not other.unsaved_refund_reservations
    before=(list(c1.state.refund_request_heap),list(c1.state.refund_completion_heap))
    owner._index_analysis_refund_plans(c1.state)
    assert before==(c1.state.refund_request_heap,c1.state.refund_completion_heap)
    assert owner._analysis_refund_candidates(c1.state,c1.payment.prepared.paid_at+timedelta(days=2)) == c1.state.refund_plans


@pytest.mark.parametrize("profile,draw,expected",[("low",.009999,True),("low",.01,False),
    ("middle",.029999,True),("middle",.03,False),("high",.049999,True),("high",.05,False)])
def test_owner_uses_original_one_three_five_percent_thresholds_once(c1,monkeypatch,profile,draw,expected):
    p=c1;p.context=replace(p.context,required_refund_source=None);p.state.payer_profile=profile
    rng=Mock();rng.random.return_value=draw
    monkeypatch.setattr(owner,"_AdditionalRefundRandom",Mock(return_value=rng))
    monkeypatch.setattr(owner,"should_generate_additional_refund",refund_generator.should_generate_additional_refund)
    p.observe();p.observe()
    rng.random.assert_called_once_with()
    assert p.state.additional_refund_decisions == {11:expected}
    assert len(p.state.refund_plans) == int(expected)
    assert p.context.rng.mock_calls == []
