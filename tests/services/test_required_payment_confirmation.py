"""저장 성공 직후 관찰과 Session 종료 확인의 owner 내부 상태 계약."""

import random
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from sqlalchemy.engine import Connection

from analysis_owner_timeline_support import stub_owner_timeline

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_session_timeline_models import (
    AnalysisSessionTimelineResult,
    SavedTimelinePayment,
)
from src.models.payment_models import PreparedPaymentRecord
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as service


START = datetime(2026, 9, 26, 12, tzinfo=GAME_TIMEZONE)
PAYMENT = PreparedPaymentRecord(42, 7, START, 11, 3, 1200, "fixed-42-11", 120, 0, 0, 0)


@pytest.fixture
def confirmation(monkeypatch):
    context = service._AnalysisPeriodContext(
        connection=Mock(spec=Connection),
        user_profile=SessionUserProfile(42, "ios", "normal", .8, 1729),
        start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
        stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={},
        game_versions=[], incident_rule={}, behavior_probabilities={}, next_day_login_penalty_pp={},
        rng=Mock(spec=random.Random, wraps=random.Random(1729)),
        required_refund_source="payment_error",
        required_refund_available_from=datetime(2026, 9, 25, tzinfo=GAME_TIMEZONE),
    )
    state = service._AnalysisPeriodState(
        payer_profile="middle", target_payment_count=7,
        required_refund_prepared_payment_sequence=PAYMENT.payment_sequence,
    )
    session = service._PlannedAnalysisSession(
        record=dict(started_at=START, ended_at=START + timedelta(minutes=30), end_reason="logout"),
        session_id=7, stage_records=Mock(), prepared_payments=(PAYMENT,),
    )
    timeline = Mock(return_value=AnalysisSessionTimelineResult(
        stage_records=session.stage_records,
        payments=(SavedTimelinePayment(PAYMENT, 501),), missions=(), cancelled_payments=(),
    ))
    catalog = {
        3: dict(product_type="diamond", product_code="DIAMOND_SMALL"),
        5: dict(product_type="gacha_pack", product_code="ADENA_GACHA_PACK"),
        9: dict(product_type="package", product_code="STARTER_PACK"),
    }
    product = Mock(side_effect=lambda **kwargs: catalog[kwargs["product_id"]])
    eligible = Mock(wraps=service.is_eligible_refund_payment)
    planner = Mock()
    monkeypatch.setattr(service, "save_analysis_session_timeline_with_connection", timeline)
    stub_owner_timeline(monkeypatch, service, timeline)
    monkeypatch.setattr(service, "fetch_payment_product_for_save", product)
    monkeypatch.setattr(service, "is_eligible_refund_payment", eligible)
    monkeypatch.setattr(service, "_plan_required_analysis_refund", planner)
    setup = SimpleNamespace(context=context, state=state, session=session, timeline=timeline,
                            product=product, eligible=eligible, planner=planner)
    setup.save = lambda: service._save_analysis_session_events(
        setup.context, state, session, Mock(),
    )
    setup.confirm = lambda: service._confirm_required_refund_payment(
        setup.context, state, session, setup.timeline.return_value.payments,
    )
    yield setup
    # 실제 DB 및 새 transaction에 접근하지 않으며 RNG도 소비하지 않는다.
    assert context.connection.mock_calls == []
    assert context.rng.mock_calls == []


@pytest.mark.parametrize("source,product_id,payer,expected", [
    ("payment_error", 3, "low", 501),
    ("payment_error", 5, "middle", None),
    ("balance_complaint", 5, "middle", 501),
    ("balance_complaint", 5, "high", 501),
    ("balance_complaint", 5, "low", None),
    ("balance_complaint", 3, "middle", None),
    ("payment_error", 9, "middle", None),
    ("payment_error", 3, "non_payer", None),
])
def test_only_actual_saved_eligible_payment_records_id(confirmation, source, product_id, payer, expected):
    setup = confirmation
    setup.context = replace(setup.context, required_refund_source=source)
    setup.state.payer_profile = payer
    prepared = replace(PAYMENT, product_id=product_id)
    setup.session.prepared_payments = (prepared,)
    setup.timeline.return_value = replace(setup.timeline.return_value, payments=(SavedTimelinePayment(prepared, 501),))
    setup.save()
    assert setup.state.required_payment_id == expected
    assert setup.state.actual_payment_count == 1
    assert setup.state.required_refund_prepared_payment_sequence == (11 if expected else None)
    confirmations = 1 if expected is not None else 2  # Partial, then complete if still unmet.
    assert setup.product.call_args_list == [call(connection=setup.context.connection, product_id=product_id)] * confirmations
    assert setup.eligible.call_args_list == [call(
        payment_status="succeeded", payer_profile=payer, refund_source=source,
        **setup.product.side_effect(product_id=product_id),
    )] * confirmations
    assert setup.session.stage_records is None and setup.session.prepared_payments == ()
    if expected is not None:
        setup.planner.assert_called_once_with(
            setup.context, setup.state, setup.timeline.return_value.payments[0],
        )
    else:
        setup.planner.assert_not_called()


def test_naturally_saved_eligible_payment_prevents_another_forced_candidate(confirmation):
    setup = confirmation
    setup.state.required_refund_prepared_payment_sequence = None
    setup.save()
    assert setup.state.required_payment_id == 501
    assert setup.state.required_refund_prepared_payment_sequence == PAYMENT.payment_sequence


@pytest.mark.parametrize("offset", [0, 1])
def test_crash_cancelled_payment_is_not_confirmed_and_pending_sequence_is_released(confirmation, offset):
    setup = confirmation
    setup.session.record.update(end_reason="crash", ended_at=START + timedelta(minutes=1))
    prepared = replace(PAYMENT, paid_at=setup.session.record["ended_at"] + timedelta(seconds=offset))
    setup.session.prepared_payments = (prepared,)
    setup.timeline.return_value = replace(
        setup.timeline.return_value, payments=(), cancelled_payments=(prepared,),
    )
    setup.save()
    assert setup.state.required_payment_id is None
    assert setup.state.actual_payment_count == 0
    assert setup.state.required_refund_prepared_payment_sequence is None
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()
    setup.planner.assert_not_called()


def test_unsaved_prepared_payment_does_not_confirm_or_clear_another_session_candidate(confirmation):
    setup = confirmation
    setup.state.required_refund_prepared_payment_sequence = PAYMENT.payment_sequence + 1
    setup.timeline.return_value = replace(setup.timeline.return_value, payments=(), cancelled_payments=(PAYMENT,))
    setup.save()
    assert setup.state.required_payment_id is None
    assert setup.state.required_refund_prepared_payment_sequence == PAYMENT.payment_sequence + 1
    setup.product.assert_not_called()


def test_b2_first_actual_saved_sequence_is_irrevocable_despite_future_forced_candidate(confirmation):
    setup = confirmation
    ordinary = replace(PAYMENT, payment_sequence=10, provider_reference="fixed-42-10")
    setup.session.prepared_payments = (ordinary, PAYMENT)
    setup.timeline.return_value = replace(
        setup.timeline.return_value, payments=(SavedTimelinePayment(ordinary, 600), SavedTimelinePayment(PAYMENT, 501)),
    )
    setup.save()
    assert setup.state.required_payment_id == 600
    assert setup.state.required_refund_prepared_payment_sequence == 10
    assert setup.state.actual_payment_count == 2
    setup.product.assert_called_once()


def test_cancelled_required_candidate_can_be_satisfied_by_natural_saved_payment(confirmation):
    setup = confirmation
    ordinary = replace(PAYMENT, payment_sequence=10, provider_reference="fixed-42-10")
    setup.session.prepared_payments = (ordinary, PAYMENT)
    setup.timeline.return_value = replace(
        setup.timeline.return_value, payments=(SavedTimelinePayment(ordinary, 600),), cancelled_payments=(PAYMENT,),
    )
    setup.save()
    assert setup.state.required_payment_id == 600
    assert setup.state.required_refund_prepared_payment_sequence == 10
    assert setup.state.actual_payment_count == 1


def test_repeated_ineligible_product_is_queried_once_per_confirmation_without_invented_fallback(confirmation):
    setup = confirmation
    first = replace(PAYMENT, product_id=9)
    second = replace(first, payment_sequence=12, provider_reference="fixed-42-12")
    setup.session.prepared_payments = (first, second)
    setup.timeline.return_value = replace(
        setup.timeline.return_value, payments=(SavedTimelinePayment(first, 501), SavedTimelinePayment(second, 502)),
    )
    setup.save()
    assert setup.state.required_payment_id is None
    assert setup.state.required_refund_prepared_payment_sequence is None
    assert setup.state.actual_payment_count == 2
    assert setup.product.call_args_list == [call(connection=setup.context.connection, product_id=9)] * 3
    assert setup.eligible.call_count == 5  # Prefixes of one/two plus the complete two.


@pytest.mark.parametrize("entrypoint", ["save", "confirm"])
@pytest.mark.parametrize("mismatch", ["user", "session", "product", "reference", "sequence"])
def test_saved_result_must_match_full_original_plan(confirmation, mismatch, entrypoint):
    setup = confirmation
    changes = dict(user=dict(user_id=99), session=dict(session_id=99), product=dict(product_id=5),
                   reference=dict(provider_reference="other"), sequence=dict(payment_sequence=12))
    mismatched = replace(PAYMENT, **changes[mismatch])
    setup.timeline.return_value = replace(setup.timeline.return_value, payments=(SavedTimelinePayment(mismatched, 501),))
    with pytest.raises(RuntimeError, match="does not match the session payment plan"):
        getattr(setup, entrypoint)()
    assert setup.state.required_payment_id is None
    setup.product.assert_not_called()


@pytest.mark.parametrize("entrypoint", ["save", "confirm"])
@pytest.mark.parametrize("duplicate", ["prepared_sequence", "saved_sequence", "saved_id"])
def test_ambiguous_candidate_mapping_is_rejected(confirmation, duplicate, entrypoint):
    setup = confirmation
    second = replace(PAYMENT, payment_sequence=12, provider_reference="fixed-42-12")
    if duplicate == "prepared_sequence":
        setup.session.prepared_payments = (PAYMENT, replace(second, payment_sequence=11))
    elif duplicate == "saved_sequence":
        setup.timeline.return_value = replace(
            setup.timeline.return_value, payments=(SavedTimelinePayment(PAYMENT, 501), SavedTimelinePayment(PAYMENT, 502)),
        )
    else:
        setup.session.prepared_payments = (PAYMENT, second)
        setup.timeline.return_value = replace(
            setup.timeline.return_value, payments=(SavedTimelinePayment(PAYMENT, 501), SavedTimelinePayment(second, 501)),
        )
    with pytest.raises(RuntimeError, match="duplicate sequences|unique sequences"):
        getattr(setup, entrypoint)()
    already_observed = entrypoint == "save" and duplicate != "prepared_sequence"
    assert setup.state.required_payment_id == (501 if already_observed else None)
    assert setup.state.actual_payment_count == 0
    if already_observed:
        setup.product.assert_called_once_with(connection=setup.context.connection, product_id=3)
        setup.planner.assert_called_once_with(setup.context, setup.state, setup.timeline.return_value.payments[0])
    else:
        setup.product.assert_not_called()


def test_confirmed_id_is_kept_while_later_payments_are_saved_normally(confirmation):
    setup = confirmation
    setup.state.required_payment_id = 123
    setup.state.required_refund_prepared_payment_sequence = 2
    setup.save()
    assert setup.state.required_payment_id == 123
    assert setup.state.required_refund_prepared_payment_sequence == 2
    assert setup.state.actual_payment_count == 1
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()
    setup.planner.assert_not_called()


@pytest.mark.parametrize("paid_at", [datetime(2026, 9, 26, 9, 59, tzinfo=GAME_TIMEZONE),
                                    datetime(2026, 10, 2, tzinfo=GAME_TIMEZONE)])
def test_only_period_and_available_time_payments_can_satisfy_requirement(confirmation, paid_at):
    setup = confirmation
    setup.context = replace(setup.context, required_refund_source="balance_complaint",
                            required_refund_available_from=START.replace(hour=10))
    prepared = replace(PAYMENT, paid_at=paid_at, product_id=5)
    setup.session.prepared_payments = (prepared,)
    setup.timeline.return_value = replace(setup.timeline.return_value, payments=(SavedTimelinePayment(prepared, 501),))
    setup.save()
    assert setup.state.required_payment_id is None
    assert setup.state.required_refund_prepared_payment_sequence is None
    setup.product.assert_not_called()


def test_none_source_keeps_original_storage_inputs_result_and_rng(confirmation):
    setup = confirmation
    setup.context = replace(setup.context, required_refund_source=None)
    records, payments = setup.session.stage_records, setup.session.prepared_payments
    setup.save()
    assert setup.timeline.mock_calls == [call(
        connection=setup.context.connection, stage_records=records,
        prepared_payments=payments, mission_events=[],
    )]
    assert setup.state.actual_payment_count == 1
    assert setup.state.required_payment_id is None
    assert setup.state.required_refund_prepared_payment_sequence == 11
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()
    setup.planner.assert_not_called()


@pytest.mark.parametrize("candidate", ["required", "natural", "cancelled_required"])
def test_helper_returns_original_saved_payment_without_saving_or_counting(confirmation, candidate):
    setup = confirmation
    ordinary = replace(PAYMENT, payment_sequence=10, provider_reference="fixed-42-10")
    natural = SavedTimelinePayment(ordinary, 600)
    required = setup.timeline.return_value.payments[0]
    setup.session.prepared_payments = (ordinary, PAYMENT)
    payments = [natural, required] if candidate != "cancelled_required" else [natural]
    original_payments = payments.copy()
    if candidate == "natural":
        setup.state.required_refund_prepared_payment_sequence = None
    expected = natural  # B2 uses actual stored order, not the future forced sequence.
    records = setup.session.stage_records

    result = service._confirm_required_refund_payment(
        setup.context, setup.state, setup.session, payments,
    )

    assert result is expected
    assert payments == original_payments
    assert setup.state.required_payment_id == expected.payment_id
    assert setup.state.required_refund_prepared_payment_sequence == expected.prepared.payment_sequence
    assert setup.state.actual_payment_count == 0
    assert setup.session.stage_records is records
    assert setup.session.prepared_payments == (ordinary, PAYMENT)
    setup.timeline.assert_not_called()
    setup.product.assert_called_once_with(connection=setup.context.connection, product_id=3)
    setup.eligible.assert_called_once()


@pytest.mark.parametrize("case", ["empty", "ineligible", "other_session_candidate"])
def test_helper_returns_none_and_releases_only_current_unsatisfied_candidate(confirmation, case):
    setup = confirmation
    first = replace(PAYMENT, product_id=9)
    second = replace(first, payment_sequence=12, provider_reference="fixed-42-12")
    setup.session.prepared_payments = (first, second)
    setup.timeline.return_value = replace(setup.timeline.return_value, payments=(
        SavedTimelinePayment(first, 501), SavedTimelinePayment(second, 502),
    ) if case == "ineligible" else ())
    if case == "other_session_candidate":
        setup.state.required_refund_prepared_payment_sequence = 99

    assert setup.confirm() is None

    assert setup.state.required_payment_id is None
    assert setup.state.required_refund_prepared_payment_sequence == (
        99 if case == "other_session_candidate" else None
    )
    assert setup.state.actual_payment_count == 0
    setup.timeline.assert_not_called()
    if case == "ineligible":
        setup.product.assert_called_once_with(connection=setup.context.connection, product_id=9)
        assert setup.eligible.call_count == 2
    else:
        setup.product.assert_not_called()
        setup.eligible.assert_not_called()


@pytest.mark.parametrize("case", ["no_source", "already_confirmed"])
def test_helper_returns_none_without_queries_or_state_changes_when_not_needed(confirmation, case):
    setup = confirmation
    if case == "no_source":
        setup.context = replace(setup.context, required_refund_source=None)
    else:
        setup.state.required_payment_id = 123
    before = vars(setup.state).copy()

    assert setup.confirm() is None

    assert vars(setup.state) == before
    setup.timeline.assert_not_called()
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()


@pytest.mark.parametrize("entrypoint", ["save", "confirm"])
@pytest.mark.parametrize("payment_id", [0, -1, True, 501.0, "501", None])
def test_invalid_saved_payment_id_preserves_error_before_product_query(
    confirmation, payment_id, entrypoint,
):
    setup = confirmation
    setup.timeline.return_value = replace(
        setup.timeline.return_value, payments=(SavedTimelinePayment(PAYMENT, payment_id),),
    )

    with pytest.raises(RuntimeError, match="^saved refund payments require unique sequences and positive IDs$"):
        getattr(setup, entrypoint)()

    assert setup.state.required_payment_id is None
    assert setup.state.required_refund_prepared_payment_sequence == 11
    assert setup.state.actual_payment_count == 0  # Observation fails before Session-end counting.
    setup.product.assert_not_called()
    setup.eligible.assert_not_called()


def test_ineligible_payment_is_retried_in_next_session(confirmation):
    setup = confirmation
    ineligible = replace(PAYMENT, product_id=9)
    setup.session.prepared_payments = (ineligible,)
    setup.timeline.return_value = replace(
        setup.timeline.return_value, payments=(SavedTimelinePayment(ineligible, 501),),
    )
    setup.save()
    assert setup.state.required_payment_id is None
    assert setup.state.required_refund_prepared_payment_sequence is None

    next_start = START + timedelta(days=1)
    next_payment = replace(PAYMENT, session_id=8, paid_at=next_start, payment_sequence=12,
                           provider_reference="fixed-42-12")
    setup.session.record.update(started_at=next_start, ended_at=next_start + timedelta(minutes=30))
    setup.session.session_id = 8
    setup.session.stage_records = Mock()
    setup.session.prepared_payments = (next_payment,)
    setup.state.required_refund_prepared_payment_sequence = 12
    setup.timeline.return_value = replace(
        setup.timeline.return_value, stage_records=setup.session.stage_records,
        payments=(SavedTimelinePayment(next_payment, 502),),
    )
    setup.save()

    assert setup.state.required_payment_id == 502
    assert setup.state.required_refund_prepared_payment_sequence == 12
    assert setup.state.actual_payment_count == 2
    assert setup.product.mock_calls == [
        call(connection=setup.context.connection, product_id=9),
        call(connection=setup.context.connection, product_id=9),
        call(connection=setup.context.connection, product_id=3),
    ]
    assert setup.timeline.call_count == 2


def test_owner_confirms_after_counting_before_clearing_original_plans(confirmation, monkeypatch):
    setup = confirmation
    original_confirm = service._confirm_required_refund_payment
    records, prepared = setup.session.stage_records, setup.session.prepared_payments
    payments = setup.timeline.return_value.payments

    partial_lists = []
    def confirm(context, state, session, saved_payments, *, session_complete=True):
        assert state.actual_payment_count == (len(payments) if session_complete else 0)
        assert session.stage_records is records
        assert session.prepared_payments is prepared
        if session_complete:
            assert saved_payments is payments
        else:
            partial_lists.append(saved_payments)
            assert saved_payments[-1] is payments[0]
        return original_confirm(context, state, session, saved_payments, session_complete=session_complete)

    helper = Mock(side_effect=confirm)
    monkeypatch.setattr(service, "_confirm_required_refund_payment", helper)
    setup.save()

    assert helper.call_args_list == [
        call(setup.context, setup.state, setup.session, partial_lists[0], session_complete=False),
        call(setup.context, setup.state, setup.session, payments),
    ]
    assert setup.session.stage_records is None and setup.session.prepared_payments == ()
    assert setup.timeline.mock_calls == [call(
        connection=setup.context.connection, stage_records=records,
        prepared_payments=prepared, mission_events=[],
    )]
    setup.product.assert_called_once_with(connection=setup.context.connection, product_id=3)
    setup.planner.assert_called_once_with(setup.context, setup.state, payments[0])
