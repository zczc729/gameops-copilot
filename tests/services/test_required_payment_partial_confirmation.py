"""Partial prefixes preserve required priority without closing the Session."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import inspect
import random
from unittest.mock import Mock, call

import pytest

from src.models.analysis_session_timeline_models import SavedTimelinePayment
from src.services import data_generation_service as service
from test_required_payment_confirmation import PAYMENT, START, confirmation


def partial(setup, payments):
    before = deepcopy(vars(setup.state))
    plans, records = setup.session.prepared_payments, setup.session.stage_records
    refunds = setup.state.refund_plans
    result = service._confirm_required_refund_payment(
        setup.context, setup.state, setup.session, payments, session_complete=False)
    expected = dict(before)
    if result is not None:
        expected.update(required_payment_id=result.payment_id,
                        required_refund_prepared_payment_sequence=result.prepared.payment_sequence)
        assert any(result is payment for payment in payments)
    assert vars(setup.state) == expected
    assert setup.state.refund_plans is refunds
    assert setup.session.prepared_payments is plans and setup.session.stage_records is records
    setup.timeline.assert_not_called()
    setup.planner.assert_not_called()
    return result


def test_session_complete_is_optional_keyword_only_and_old_four_arguments_still_work(confirmation):
    setup = confirmation
    parameter = inspect.signature(service._confirm_required_refund_payment).parameters["session_complete"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.default is True
    saved = setup.timeline.return_value.payments[0]
    with pytest.raises(TypeError):
        service._confirm_required_refund_payment(setup.context, setup.state, setup.session, [saved], False)
    setup.product.assert_not_called()
    assert service._confirm_required_refund_payment(setup.context, setup.state, setup.session, [saved]) is saved


@pytest.mark.parametrize("same_time", [False, True])
@pytest.mark.parametrize("natural_product", [3, 9])
def test_growing_prefix_irrevocably_selects_first_saved_eligible_payment_b2(confirmation, same_time, natural_product):
    setup = confirmation
    first = replace(PAYMENT, product_id=natural_product, payment_sequence=9, provider_reference="natural-9")
    second = replace(first, payment_sequence=10, provider_reference="natural-10")
    required = replace(PAYMENT, paid_at=START if same_time else START + timedelta(minutes=1))
    later = replace(PAYMENT, payment_sequence=12, provider_reference="later-12",
                    paid_at=START if same_time else START + timedelta(minutes=2))
    setup.session.prepared_payments = first, second, required, later
    saved = [SavedTimelinePayment(first, 600), SavedTimelinePayment(second, 601), SavedTimelinePayment(required, 501)]
    prefix = []
    selected = saved[0] if natural_product == 3 else saved[-1]
    for payment in saved:
        prefix.append(payment)
        assert partial(setup, prefix) is (selected if payment is selected else None)
    assert setup.state.required_payment_id == selected.payment_id
    assert setup.state.required_refund_prepared_payment_sequence == selected.prepared.payment_sequence
    prefix.append(SavedTimelinePayment(later, 602))
    assert partial(setup, prefix) is None
    expected_products = [3] if natural_product == 3 else [9, 9, 9, 3]
    assert setup.product.call_args_list == [call(connection=setup.context.connection, product_id=p) for p in expected_products]
    assert setup.eligible.call_count == (1 if natural_product == 3 else 6)


@pytest.mark.parametrize("order", [(9, 10), (10, 9)])
def test_ineligible_required_payment_falls_back_in_existing_stable_input_order(confirmation, order):
    setup = confirmation
    naturals = [replace(PAYMENT, payment_sequence=sequence, provider_reference=f"natural-{sequence}") for sequence in order]
    required = replace(PAYMENT, product_id=9)
    setup.session.prepared_payments = (*naturals, required)
    saved = [*(SavedTimelinePayment(item, 600 + index) for index, item in enumerate(naturals)),
             SavedTimelinePayment(required, 501)]

    assert partial(setup, saved[:-1]) is saved[0]
    assert partial(setup, saved) is None

    assert setup.state.required_refund_prepared_payment_sequence == order[0]
    assert setup.product.call_args_list == [call(connection=setup.context.connection, product_id=3)]
    assert setup.eligible.call_count == 1


def test_later_natural_payment_can_resolve_an_already_observed_ineligible_candidate(confirmation):
    setup = confirmation
    required = replace(PAYMENT, product_id=9)
    natural = replace(PAYMENT, payment_sequence=12, provider_reference="later-natural")
    setup.session.prepared_payments = required, natural
    prefix = [SavedTimelinePayment(required, 501)]

    assert partial(setup, prefix) is None
    assert setup.state.required_payment_id is None and setup.state.required_refund_prepared_payment_sequence == 11
    prefix.append(SavedTimelinePayment(natural, 502))
    assert partial(setup, prefix) is prefix[-1]

    assert setup.state.required_payment_id == 502 and setup.state.required_refund_prepared_payment_sequence == 12
    assert setup.product.call_args_list == [call(connection=setup.context.connection, product_id=9),
                                           call(connection=setup.context.connection, product_id=9),
                                           call(connection=setup.context.connection, product_id=3)]


@pytest.mark.parametrize("pending", [None, 99])
@pytest.mark.parametrize("eligible", [False, True])
def test_no_current_session_candidate_allows_natural_selection_or_preserves_foreign_candidate(confirmation, pending, eligible):
    setup = confirmation
    setup.state.required_refund_prepared_payment_sequence = pending
    first = replace(PAYMENT, product_id=9)
    second = replace(PAYMENT, product_id=3 if eligible else 9, payment_sequence=12, provider_reference="second")
    setup.session.prepared_payments = first, second
    saved = [SavedTimelinePayment(first, 501), SavedTimelinePayment(second, 502)]

    assert partial(setup, saved) is (saved[1] if eligible else None)

    assert setup.state.required_payment_id == (502 if eligible else None)
    assert setup.state.required_refund_prepared_payment_sequence == (12 if eligible else pending)
    assert setup.product.call_count == (2 if eligible else 1)


@pytest.mark.parametrize("case", ["empty", "ineligible", "missing-with-ineligible", "missing-with-eligible"])
def test_only_session_completion_releases_or_resolves_an_unsatisfied_candidate(confirmation, case):
    setup = confirmation
    required = replace(PAYMENT, product_id=9 if case == "ineligible" else 3)
    natural = replace(PAYMENT, payment_sequence=10, provider_reference="natural",
                      product_id=3 if case == "missing-with-eligible" else 9)
    setup.session.prepared_payments = natural, required
    saved = ([SavedTimelinePayment(required, 501)] if case == "ineligible" else
             [SavedTimelinePayment(natural, 600)] if case.startswith("missing") else [])
    selected = partial(setup, saved)
    assert selected is (saved[0] if case == "missing-with-eligible" else None)
    assert setup.state.required_payment_id == (600 if selected is not None else None)
    assert setup.state.required_refund_prepared_payment_sequence == (10 if selected is not None else 11)
    if case == "empty": setup.product.assert_not_called()
    assert service._confirm_required_refund_payment(setup.context, setup.state, setup.session, saved) is None
    assert setup.state.required_refund_prepared_payment_sequence == (10 if selected is not None else None)
    assert setup.state.actual_payment_count == 0 and setup.state.refund_plans == [] and setup.state.required_refund_id is None
    setup.planner.assert_not_called()


def prepare_validation_case(setup, confirmed):
    first = PAYMENT if confirmed else replace(PAYMENT, payment_sequence=9, provider_reference="first")
    second = replace(PAYMENT, payment_sequence=12 if confirmed else 10, provider_reference="second")
    setup.session.prepared_payments = (first, second) if confirmed else (first, second, PAYMENT)
    first_saved = SavedTimelinePayment(first, 501 if confirmed else 600)
    if confirmed:
        assert partial(setup, [first_saved]) is first_saved
        setup.product.reset_mock()
        setup.eligible.reset_mock()
    return first_saved, second


@pytest.mark.parametrize("confirmed", [False, True], ids=["waiting", "already-confirmed"])
@pytest.mark.parametrize("mismatch", ["user", "session", "product", "paid_at", "reference", "sequence", "amount", "grant",
                                     "prepared-sequence", "saved-sequence", "saved-id"])
def test_all_prefix_validation_runs_before_waiting_or_already_confirmed_return(confirmation, confirmed, mismatch):
    setup = confirmation
    first, second = prepare_validation_case(setup, confirmed)
    changes = {
        "user": dict(user_id=99), "session": dict(session_id=99), "product": dict(product_id=5),
        "paid_at": dict(paid_at=START + timedelta(seconds=1)), "reference": dict(provider_reference="other"),
        "sequence": dict(payment_sequence=99), "amount": dict(amount_krw=9999), "grant": dict(grant_diamonds=121),
    }
    saved = [first, SavedTimelinePayment(replace(second, **changes.get(mismatch, {})), 502)]
    if mismatch == "prepared-sequence":
        setup.session.prepared_payments += (replace(second, payment_sequence=first.prepared.payment_sequence),)
        message = "required refund payment plans have duplicate sequences"
    elif mismatch == "saved-sequence":
        saved[-1] = SavedTimelinePayment(first.prepared, 502)
        message = "saved refund payments require unique sequences and positive IDs"
    elif mismatch == "saved-id":
        saved[-1] = SavedTimelinePayment(second, first.payment_id)
        message = "saved refund payments require unique sequences and positive IDs"
    else:
        message = "saved refund payment does not match the session payment plan"
    before = deepcopy(vars(setup.state))

    with pytest.raises(RuntimeError, match=f"^{message}$"):
        partial(setup, saved)

    assert vars(setup.state) == before
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()
    setup.planner.assert_not_called()


@pytest.mark.parametrize("confirmed", [False, True], ids=["waiting", "already-confirmed"])
@pytest.mark.parametrize("payment_id", [0, -1, True, 501.0, "501", None])
def test_invalid_new_ids_are_rejected_even_after_confirmation(confirmation, confirmed, payment_id):
    setup = confirmation
    first, second = prepare_validation_case(setup, confirmed)
    before = deepcopy(vars(setup.state))
    with pytest.raises(RuntimeError, match="^saved refund payments require unique sequences and positive IDs$"):
        partial(setup, [first, SavedTimelinePayment(second, payment_id)])
    assert vars(setup.state) == before
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()


@pytest.mark.parametrize("paid_at", [START - timedelta(days=2), START + timedelta(days=6), START - timedelta(seconds=1)])
def test_partial_mode_keeps_period_and_availability_eligibility_boundaries(confirmation, paid_at):
    setup = confirmation
    setup.context = replace(setup.context, required_refund_available_from=START)
    prepared = replace(PAYMENT, paid_at=paid_at)
    setup.session.prepared_payments = (prepared,)

    assert partial(setup, [SavedTimelinePayment(prepared, 501)]) is None

    assert setup.state.required_refund_prepared_payment_sequence == 11
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()


def test_product_cache_remains_local_one_select_per_product_per_confirmation_call(confirmation):
    setup = confirmation
    first = replace(PAYMENT, product_id=9)
    second = replace(first, payment_sequence=12, provider_reference="second")
    setup.session.prepared_payments = first, second
    saved = [SavedTimelinePayment(first, 501), SavedTimelinePayment(second, 502)]

    assert partial(setup, saved[:1]) is None
    assert partial(setup, saved) is None

    assert setup.product.call_args_list == [call(connection=setup.context.connection, product_id=9)] * 2
    assert setup.eligible.call_count == 3
    assert setup.state.required_refund_prepared_payment_sequence == 11


@pytest.mark.parametrize("failure", ["product", "eligibility"])
def test_lookup_and_policy_errors_propagate_without_releasing_the_candidate(confirmation, failure):
    setup = confirmation
    marker = RuntimeError("original lookup or eligibility failure")
    (setup.product if failure == "product" else setup.eligible).side_effect = marker
    before = deepcopy(vars(setup.state))

    with pytest.raises(RuntimeError) as caught:
        partial(setup, [SavedTimelinePayment(PAYMENT, 501)])

    assert caught.value is marker and vars(setup.state) == before
    setup.planner.assert_not_called()


@pytest.mark.parametrize("case", ["required", "natural", "fallback", "empty", "ineligible", "foreign", "already-confirmed", "no-source", "invalid-id"])
def test_default_and_explicit_complete_mode_preserve_results_errors_and_query_patterns(confirmation, case):
    setup = confirmation
    prepared = replace(PAYMENT, product_id=9 if case in ("ineligible", "foreign") else 3)
    natural = replace(PAYMENT, payment_sequence=10, provider_reference="natural")
    setup.session.prepared_payments = natural, prepared
    saved = [SavedTimelinePayment(prepared, 501)]
    if case in ("natural", "foreign"):
        setup.state.required_refund_prepared_payment_sequence = None if case == "natural" else 99
    elif case == "fallback":
        saved = [SavedTimelinePayment(natural, 600)]
    elif case == "empty":
        saved = []
    elif case == "already-confirmed":
        setup.state.required_payment_id = 123
        saved = [SavedTimelinePayment(prepared, 0)]  # The legacy complete fast path still skips validation.
    elif case == "no-source":
        setup.context = replace(setup.context, required_refund_source=None)
        saved = [SavedTimelinePayment(prepared, 0)]
    elif case == "invalid-id":
        saved = [SavedTimelinePayment(prepared, 0)]
    original_state = deepcopy(setup.state)
    observations = []
    for keyword in ({}, dict(session_complete=True)):
        setup.state = deepcopy(original_state)
        setup.product.reset_mock()
        setup.eligible.reset_mock()
        result, error = None, None
        try:
            result = service._confirm_required_refund_payment(setup.context, setup.state, setup.session, saved, **keyword)
        except RuntimeError as caught:
            error = type(caught), str(caught)
        observations.append((result, error, deepcopy(vars(setup.state)),
                             list(setup.product.mock_calls), list(setup.eligible.mock_calls)))
    assert observations[0] == observations[1]
    expected_queries = 0 if case in ("empty", "already-confirmed", "no-source", "invalid-id") else 1
    assert setup.product.call_count == expected_queries
    if case == "invalid-id":
        assert observations[0][1] == (RuntimeError, "saved refund payments require unique sequences and positive IDs")
    else:
        assert observations[0][1] is None
    expected = 501 if case in ("required", "natural") else 600 if case == "fallback" else 123 if case == "already-confirmed" else None
    assert setup.state.required_payment_id == expected
    assert setup.state.actual_payment_count == 0 and setup.state.refund_plans == [] and setup.state.required_refund_id is None
    setup.planner.assert_not_called()


@pytest.mark.parametrize("case", ["waiting", "eligible", "ineligible", "already-confirmed", "no-source"])
def test_partial_mode_never_consumes_user_or_global_rng_or_executes_storage(confirmation, monkeypatch, case):
    setup = confirmation
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    setup.context = replace(setup.context, rng=owned)
    if case == "no-source":
        setup.context = replace(setup.context, required_refund_source=None)
    if case == "already-confirmed":
        setup.state.required_payment_id = 501
    prepared = replace(PAYMENT, product_id=9 if case == "ineligible" else 3)
    setup.session.prepared_payments = (prepared,)
    saved = [] if case == "waiting" else [SavedTimelinePayment(prepared, 501)]
    forbidden = Mock(side_effect=AssertionError("confirmation must not draw RNG or store events"))
    with monkeypatch.context() as patch:
        for target in (random, owned):
            for name in ("random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "setstate"):
                patch.setattr(target, name, forbidden)
        patch.setattr(random, "Random", forbidden)
        for name in ("_plan_required_analysis_refund", "save_analysis_session_timeline_with_connection",
                     "_save_analysis_refund_request_if_due", "_complete_analysis_refund_if_due"):
            patch.setattr(service, name, forbidden)
        partial(setup, saved)
    assert forbidden.call_count == 0 and owned.getstate() == owned_before and random.getstate() == global_before
