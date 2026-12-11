"""The observer delegates partial selection and planning without executing refunds."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock, call

import pytest
from sqlalchemy.exc import SQLAlchemyError

from src.models.analysis_session_timeline_models import SavedTimelinePayment
from src.services import data_generation_service as service
from test_required_refund_planning import planning


@pytest.fixture
def observation(planning, monkeypatch):
    setup = planning
    monkeypatch.setattr(service, "should_generate_additional_refund", lambda profile, rng: False)
    setup.state.required_payment_id = None
    setup.session = service._PlannedAnalysisSession(
        record=dict(started_at=setup.payment.prepared.paid_at,
                    ended_at=setup.payment.prepared.paid_at + timedelta(minutes=30), end_reason="logout"),
        session_id=setup.payment.prepared.session_id, prepared_payments=(setup.payment.prepared,))
    catalog = {
        3: dict(product_type="diamond", product_code="DIAMOND_SMALL"),
        5: dict(product_type="gacha_pack", product_code="ADENA_GACHA_PACK"),
        9: dict(product_type="starter_pack", product_code="STARTER_PACK"),
    }
    setup.product = Mock(side_effect=lambda **kwargs: catalog[kwargs["product_id"]])
    setup.original_confirm = service._confirm_required_refund_payment
    setup.original_plan = service._plan_required_analysis_refund
    setup.confirmer = Mock(wraps=setup.original_confirm)
    setup.planner = Mock(wraps=setup.original_plan)
    monkeypatch.setattr(service, "fetch_payment_product_for_save", setup.product)
    monkeypatch.setattr(service, "_confirm_required_refund_payment", setup.confirmer)
    monkeypatch.setattr(service, "_plan_required_analysis_refund", setup.planner)
    setup.execution = Mock(side_effect=AssertionError("the observer must only register a plan"))
    for name in ("_save_analysis_refund_request_if_due", "_run_due_analysis_refund_requests",
                 "_complete_analysis_refund_if_due", "save_prepared_refund_request_with_connection",
                 "complete_refund_with_connection", "save_analysis_session_timeline_with_connection"):
        monkeypatch.setattr(service, name, setup.execution)

    def observe(payment, payments):
        allowed = {"required_payment_id", "required_refund_prepared_payment_sequence",
                   "refund_plans", "next_refund_plan_sequence", "saved_refund_payments",
                   "payment_sequence_by_id", "additional_refund_decisions", "refund_plans_by_payment",
                   "refund_plans_by_sequence", "refund_plan_origins", "unsaved_refund_reservations",
                   "refund_request_heap", "refund_completion_heap", "indexed_refund_plan_count"}
        before = deepcopy({key: value for key, value in vars(setup.state).items() if key not in allowed})
        plans = setup.state.refund_plans
        session_before = deepcopy(setup.session.record)
        prepared, records = setup.session.prepared_payments, setup.session.stage_records
        try:
            return service._observe_saved_analysis_payment(setup.context, setup.state, setup.session, payment, payments)
        finally:
            assert {key: value for key, value in vars(setup.state).items() if key not in allowed} == before
            assert setup.state.refund_plans is plans
            assert setup.session.record == session_before
            assert setup.session.prepared_payments is prepared and setup.session.stage_records is records
            setup.execution.assert_not_called()

    setup.observe = observe
    yield setup
    setup.execution.assert_not_called()


def configure_source(setup, source):
    setup.context = replace(setup.context, required_refund_source=source)
    if source == "balance_complaint":
        setup.state.payer_profile = "middle"
        setup.payment = replace(setup.payment, prepared=replace(setup.payment.prepared,
            product_id=5, amount_krw=33000, grant_diamonds=500, grant_tickets=30))
        setup.fetch.return_value = replace(setup.fetch.return_value, product_id=5, amount_krw=33000,
            product_type="gacha_pack", product_code="ADENA_GACHA_PACK", payer_profile="middle",
            granted_resources={"diamond": 500, "gacha_ticket": 30})
    setup.session.prepared_payments = (setup.payment.prepared,)


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
@pytest.mark.parametrize("container", [list, tuple], ids=["list", "tuple"])
def test_observer_forwards_exact_objects_to_partial_confirmation_and_registers_one_plan(observation, source, container):
    setup = observation
    configure_source(setup, source)
    setup.state.next_refund_plan_sequence = 7
    payments = container([setup.payment])

    plan = setup.observe(setup.payment, payments)

    setup.confirmer.assert_called_once_with(setup.context, setup.state, setup.session, payments, session_complete=False)
    assert setup.confirmer.call_args.args[3] is payments
    setup.planner.assert_called_once_with(setup.context, setup.state, setup.payment)
    assert plan is setup.state.refund_plans[0]
    assert plan.is_required and plan.plan_sequence == 7 and setup.state.next_refund_plan_sequence == 8
    assert plan.prepared_request.payment_id == setup.payment.payment_id == setup.state.required_payment_id
    assert setup.state.required_refund_prepared_payment_sequence == setup.payment.prepared.payment_sequence == 11
    assert plan.refund_id is None and plan.completion_attempted is False and plan.completion_succeeded is None
    setup.fetch.assert_called_once_with(connection=setup.context.connection, user_id=42, payment_id=501)
    assert setup.product.call_count == setup.prepare.call_count == 1
    assert setup.state.actual_payment_count == 1 and setup.state.required_refund_id is None


def test_observer_irrevocably_plans_first_saved_eligible_natural_payment_b2(observation):
    setup = observation
    natural = SavedTimelinePayment(replace(setup.payment.prepared, payment_sequence=10, provider_reference="natural"), 600)
    setup.session.prepared_payments = natural.prepared, setup.payment.prepared
    prefix = [natural]

    setup.fetch.return_value = replace(setup.fetch.return_value, payment_id=natural.payment_id)
    plan = setup.observe(natural, prefix)
    assert setup.state.required_payment_id == 600 and setup.state.required_refund_prepared_payment_sequence == 10
    prefix.append(setup.payment)
    assert setup.observe(setup.payment, prefix) is None

    assert plan is setup.state.refund_plans[0] and plan.prepared_request.payment_id == 600
    assert setup.confirmer.call_count == 2
    setup.planner.assert_called_once_with(setup.context, setup.state, natural)
    assert setup.prepare.call_count == setup.product.call_count == 1


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
def test_ineligible_new_candidate_plans_the_previous_natural_payment_not_the_new_object(observation, source):
    setup = observation
    configure_source(setup, source)
    natural = replace(setup.payment, payment_id=600, prepared=replace(setup.payment.prepared,
        payment_sequence=10, provider_reference="natural"))
    candidate = replace(setup.payment, prepared=replace(setup.payment.prepared, product_id=9))
    setup.session.prepared_payments = natural.prepared, candidate.prepared
    setup.fetch.return_value = replace(setup.fetch.return_value, payment_id=natural.payment_id)
    prefix = [natural]
    plan = setup.observe(natural, prefix)
    prefix.append(candidate)

    assert setup.observe(candidate, prefix) is None

    assert candidate is not natural and plan.prepared_request.payment_id == 600
    assert setup.planner.call_args.args[2] is natural
    assert setup.state.required_payment_id == 600 and setup.state.required_refund_prepared_payment_sequence == 10
    assert setup.product.call_args_list == [call(connection=setup.context.connection, product_id=natural.prepared.product_id)]
    setup.fetch.assert_called_once_with(connection=setup.context.connection, user_id=42, payment_id=600)


@pytest.mark.parametrize("pending", [None, 99])
def test_session_without_current_required_candidate_can_plan_a_natural_payment(observation, pending):
    setup = observation
    setup.state.required_refund_prepared_payment_sequence = pending
    plan = setup.observe(setup.payment, [setup.payment])
    assert plan is setup.state.refund_plans[0] and setup.state.required_payment_id == 501
    assert setup.state.required_refund_prepared_payment_sequence == 11


@pytest.mark.parametrize("case", ["ineligible", "outside-period", "before-availability", "no-source"])
def test_no_selection_returns_none_without_calling_the_planner(observation, case):
    setup = observation
    if case == "ineligible":
        setup.payment = replace(setup.payment, prepared=replace(setup.payment.prepared, product_id=9))
    elif case == "outside-period":
        setup.payment = replace(setup.payment, prepared=replace(setup.payment.prepared,
            paid_at=setup.payment.prepared.paid_at + timedelta(days=8)))
    elif case == "before-availability":
        setup.context = replace(setup.context, required_refund_available_from=setup.payment.prepared.paid_at + timedelta(seconds=1))
    else:
        setup.context = replace(setup.context, required_refund_source=None)
    setup.session.prepared_payments = (setup.payment.prepared,)
    before = deepcopy(vars(setup.state))

    assert setup.observe(setup.payment, [setup.payment]) is None

    for name in ("saved_refund_payments", "payment_sequence_by_id", "additional_refund_decisions"):
        before[name] = getattr(setup.state, name)
    assert vars(setup.state) == before and setup.confirmer.call_count == 1
    setup.planner.assert_not_called()
    setup.fetch.assert_not_called()
    setup.prepare.assert_not_called()


def test_repeated_observation_and_later_valid_payment_validate_without_duplicate_plans(observation):
    setup = observation
    later = SavedTimelinePayment(replace(setup.payment.prepared, payment_sequence=12, provider_reference="later"), 502)
    setup.session.prepared_payments = setup.payment.prepared, later.prepared
    prefix = [setup.payment]
    plan = setup.observe(setup.payment, prefix)
    refund_rng = setup.prepare.call_args.kwargs["rng"]
    before_rng = refund_rng.getstate()

    assert setup.observe(setup.payment, prefix) is None
    prefix.append(later)
    assert setup.observe(later, prefix) is None
    assert setup.observe(later, prefix) is None

    assert setup.confirmer.call_count == 4
    assert all(item.kwargs == {"session_complete": False} for item in setup.confirmer.call_args_list)
    setup.planner.assert_called_once_with(setup.context, setup.state, setup.payment)
    assert setup.state.refund_plans == [plan] and setup.state.next_refund_plan_sequence == 2
    assert setup.prepare.call_count == setup.fetch.call_count == setup.product.call_count == 1
    assert refund_rng.getstate() == before_rng


def test_existing_planner_result_is_forwarded_without_reconstruction_or_extra_draws(observation):
    setup = observation
    prefix = [setup.payment]
    plan = setup.observe(setup.payment, prefix)
    # Exercise delegation if the confirmer supplies the same selection again.
    setup.confirmer.return_value = setup.payment
    assert setup.observe(setup.payment, prefix) is plan
    assert setup.planner.call_count == 2 and setup.fetch.call_count == setup.prepare.call_count == 1
    assert setup.state.refund_plans == [plan] and setup.state.next_refund_plan_sequence == 2


@pytest.mark.parametrize("no_source", [False, True])
@pytest.mark.parametrize("case", ["empty", "equal-copy", "not-last", "prepared-only", "none", "arbitrary-object"])
def test_invalid_new_object_or_tail_correspondence_is_rejected_before_dependencies(observation, no_source, case):
    setup = observation
    if no_source:
        setup.context = replace(setup.context, required_refund_source=None)
    payment, prefix = setup.payment, [setup.payment]
    if case == "empty":
        prefix = []
    elif case == "equal-copy":
        payment = replace(setup.payment)
        assert payment == setup.payment and payment is not setup.payment
    elif case == "not-last":
        prefix.append(replace(setup.payment, payment_id=502))
    else:
        payment = setup.payment.prepared if case == "prepared-only" else None if case == "none" else object()
        prefix = [payment]
    before = deepcopy(vars(setup.state))
    with pytest.raises(ValueError, match="^observed payment must be the last saved payment object$"):
        setup.observe(payment, prefix)
    assert vars(setup.state) == before
    setup.confirmer.assert_not_called()
    setup.planner.assert_not_called()


@pytest.mark.parametrize("confirmed", [False, True], ids=["unconfirmed", "already-confirmed"])
@pytest.mark.parametrize("position", ["new", "earlier"])
def test_mixed_session_results_are_rejected_by_partial_confirmation(observation, confirmed, position):
    setup = observation
    if confirmed:
        setup.observe(setup.payment, [setup.payment])
    foreign = replace(setup.payment, payment_id=502, prepared=replace(setup.payment.prepared, session_id=8))
    prefix = [setup.payment, foreign] if position == "new" else [foreign, setup.payment]
    before = deepcopy(vars(setup.state))
    plan_calls = setup.planner.call_count
    with pytest.raises(RuntimeError, match="does not match the session payment plan"):
        setup.observe(prefix[-1], prefix)
    assert vars(setup.state) == before and setup.planner.call_count == plan_calls
    assert setup.confirmer.call_args.kwargs == {"session_complete": False}


@pytest.mark.parametrize("confirmed", [False, True], ids=["unconfirmed", "already-confirmed"])
@pytest.mark.parametrize("case", ["duplicate-id", "duplicate-sequence", "plan-mismatch", "invalid-id"])
def test_observer_never_bypasses_incremental_validation_after_confirmation(observation, confirmed, case):
    setup = observation
    later = SavedTimelinePayment(replace(setup.payment.prepared, payment_sequence=12, provider_reference="later"), 502)
    setup.session.prepared_payments = setup.payment.prepared, later.prepared
    if confirmed:
        setup.observe(setup.payment, [setup.payment])
    if case == "duplicate-id":
        later = replace(later, payment_id=501)
    elif case == "duplicate-sequence":
        later = replace(later, prepared=setup.payment.prepared)
    elif case == "plan-mismatch":
        later = replace(later, prepared=replace(later.prepared, provider_reference="wrong"))
    else:
        later = replace(later, payment_id=0)
    before = deepcopy(vars(setup.state))
    plan_calls = setup.planner.call_count
    with pytest.raises(RuntimeError, match="unique sequences and positive IDs|does not match the session payment plan"):
        setup.observe(later, [setup.payment, later])
    assert vars(setup.state) == before and setup.planner.call_count == plan_calls
    assert setup.confirmer.call_args.kwargs == {"session_complete": False}


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
@pytest.mark.parametrize("payment_id", [501, 987654321])
def test_observer_rng_plan_and_times_equal_direct_existing_confirmation_and_planning(observation, source, payment_id):
    setup = observation
    configure_source(setup, source)
    setup.payment = replace(setup.payment, payment_id=payment_id)
    setup.fetch.return_value = replace(setup.fetch.return_value, payment_id=payment_id)
    direct_state = deepcopy(setup.state)
    prefix = [setup.payment]
    observed = setup.observe(setup.payment, prefix)
    observed_rng = setup.prepare.call_args.kwargs["rng"]
    selected = setup.original_confirm(setup.context, direct_state, setup.session, prefix, session_complete=False)
    direct = setup.original_plan(setup.context, direct_state, selected)

    assert observed == direct and observed.prepared_request == direct.prepared_request
    assert observed.prepared_request.requested_at == direct.prepared_request.requested_at
    assert observed.prepared_request.completion_candidate_at == direct.prepared_request.completion_candidate_at
    assert observed_rng is not setup.prepare.call_args.kwargs["rng"]
    assert observed_rng.getstate() == setup.prepare.call_args.kwargs["rng"].getstate()
    # Direct legacy planning has no Payment observation; C1's observation index is extra state.
    assert setup.state.saved_refund_payments == {setup.payment.prepared.payment_sequence: setup.payment}
    assert setup.state.additional_refund_decisions == {setup.payment.prepared.payment_sequence: False}
    for name in ("saved_refund_payments", "payment_sequence_by_id", "additional_refund_decisions"):
        setattr(direct_state, name, getattr(setup.state, name))
    assert vars(setup.state) == vars(direct_state) and setup.prepare.call_count == 2
    assert setup.context.rng.mock_calls == []


@pytest.mark.parametrize("failure", ["confirm", "product", "refund-context", "prepare", "context-mismatch"])
def test_existing_errors_propagate_without_retry_or_memory_restoration(observation, failure):
    setup = observation
    marker = SQLAlchemyError("existing confirmation or planning dependency failed")
    if failure == "confirm":
        setup.confirmer.side_effect = marker
    elif failure == "product":
        setup.product.side_effect = marker
    elif failure == "refund-context":
        setup.fetch.side_effect = marker
    elif failure == "prepare":
        setup.prepare.side_effect = marker
    else:
        setup.fetch.return_value = replace(setup.fetch.return_value, product_id=4)
    with pytest.raises(RuntimeError if failure == "context-mismatch" else SQLAlchemyError) as caught:
        setup.observe(setup.payment, [setup.payment])
    if failure != "context-mismatch":
        assert caught.value is marker
    assert setup.planner.call_count == int(failure not in ("confirm", "product"))
    assert setup.state.required_payment_id == (None if failure in ("confirm", "product") else 501)
    assert setup.state.required_refund_prepared_payment_sequence == 11
    assert setup.state.refund_plans == [] and setup.state.next_refund_plan_sequence == 1
    assert setup.state.required_refund_id is None and setup.state.actual_payment_count == 1
