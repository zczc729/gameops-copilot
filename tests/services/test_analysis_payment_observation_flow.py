"""The owner observes each real Timeline Payment result before the next event."""
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.models.refund_models import RefundPaymentContext
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as owner
from src.services import analysis_session_timeline_service as timeline
from test_analysis_session_timeline_service import AT, END, START, context


@pytest.fixture
def flow(context, monkeypatch):
    analysis = owner._AnalysisPeriodContext(
        connection=context.connection, user_profile=SessionUserProfile(42, "ios", "normal", .8, 1729),
        start_date=date(2026, 9, 25), end_date=date(2026, 10, 1), stage_configs_by_id={},
        required_exp_by_level={}, characters_by_id={}, game_versions=[], incident_rule={},
        behavior_probabilities={}, next_day_login_penalty_pp={}, rng=random.Random(1729),
        required_refund_source="payment_error")
    state = owner._AnalysisPeriodState(payer_profile="middle", target_payment_count=7,
                                      required_refund_prepared_payment_sequence=11)
    session = owner._PlannedAnalysisSession(
        record=dict(started_at=START, ended_at=END, end_reason="logout"), session_id=7,
        stage_records=context.saved)
    state.event_plans[START.date()] = owner._DailyAnalysisEventPlan(
        mission_reward_ticket=1, mission_session=session, mission_completed_at=AT)
    catalog = {2: ("starter_pack", "STARTER_PACK"), 3: ("diamond", "DIAMOND_SMALL"),
               5: ("gacha_pack", "ADENA_GACHA_PACK")}
    setup = SimpleNamespace(base=context, context=analysis, state=state, session=session,
                            cursors=[], observations=[], confirmations=[])
    setup.product = Mock(side_effect=lambda **kw: dict(zip(("product_type", "product_code"), catalog[kw["product_id"]])))

    def refund_context(*, connection, user_id, payment_id):
        assert connection is analysis.connection
        payment = next(item for item in setup.cursors[0].payments if item.payment_id == payment_id)
        prepared = payment.prepared
        kind, code = catalog[prepared.product_id]
        return RefundPaymentContext(user_id, payment_id, prepared.product_id, prepared.amount_krw,
            prepared.paid_at, "succeeded", kind, code, state.payer_profile,
            {resource: getattr(prepared, key) for key, resource in (
                ("grant_diamonds", "diamond"), ("grant_gold", "gold"),
                ("grant_material", "growth_material"), ("grant_tickets", "gacha_ticket"))
             if getattr(prepared, key)}, 0, 0, {})

    setup.fetch = Mock(side_effect=refund_context)
    setup.prepare = Mock(wraps=owner.prepare_refund_request)
    original_create, original_observe, original_confirm = (
        owner._create_analysis_timeline_cursor, owner._observe_saved_analysis_payment,
        owner._confirm_required_refund_payment)

    def create(**kwargs):
        cursor = original_create(**kwargs)
        setup.cursors.append(cursor)
        return cursor

    def confirm(context, state, session, payments, *, session_complete=True):
        setup.confirmations.append((session_complete, tuple(payments), state.actual_payment_count))
        assert session.prepared_payments is setup.prepared and session.stage_records is setup.records
        return original_confirm(context, state, session, payments, session_complete=session_complete)

    def observe(context, state, session, payment, payments):
        cursor = setup.cursors[0]
        assert payments is cursor.payments and payment is payments[-1]
        assert cursor.plan.events[cursor.next_event_index - 1][4] is payment.prepared
        assert state.actual_payment_count == 0 and state.required_refund_id is None
        assert not state.event_plans[START.date()].mission_saved
        assert cursor.finalized_result is None
        answer = original_observe(context, state, session, payment, payments)
        setup.observations.append((payment, tuple(payments), answer))
        return answer

    for name, value in (("fetch_payment_product_for_save", setup.product), ("fetch_refund_payment_context", setup.fetch),
                        ("prepare_refund_request", setup.prepare), ("_create_analysis_timeline_cursor", create),
                        ("_confirm_required_refund_payment", confirm), ("_observe_saved_analysis_payment", observe)):
        monkeypatch.setattr(owner, name, value)
    for mock, name in ((setup.product, "owner_product"), (setup.fetch, "owner_context"), (setup.prepare, "owner_prepare")):
        context.pipeline.attach_mock(mock, name)
    context.mocks["save_prepared_payment_with_connection"].side_effect = lambda **kw: 500 + kw["prepared"].payment_sequence
    forbidden = Mock(side_effect=AssertionError("request/completion checkpoints must not run inside the Session ledger"))
    for name in ("_run_due_analysis_refund_requests", "_save_analysis_refund_request_if_due",
                 "save_prepared_refund_request_with_connection", "_complete_analysis_refund_if_due",
                 "complete_refund_with_connection", "save_analysis_session_timeline_with_connection"):
        monkeypatch.setattr(owner, name, forbidden)
    setup.original_confirm, setup.original_observe = original_confirm, original_observe
    setup.shared_before, setup.global_before = analysis.rng.getstate(), random.getstate()
    yield setup
    forbidden.assert_not_called()
    assert setup.context.rng.getstate() == setup.shared_before and random.getstate() == setup.global_before


def configure(setup, source, scenario):
    setup.context = replace(setup.context, required_refund_source=source)
    product = 3 if source == "payment_error" else 5
    prepared = replace(setup.base.payment, payment_sequence=11, product_id=product,
                       amount_krw=1200 if product == 3 else 33000,
                       grant_diamonds=120 if product == 3 else 500,
                       grant_gold=0, grant_material=0, grant_tickets=0 if product == 3 else 30)
    natural = replace(prepared, payment_sequence=10, provider_reference="natural")
    payments = [prepared]
    if scenario in ("natural-first", "fallback", "same-time"):
        payments = [natural, replace(prepared, paid_at=AT + timedelta(seconds=scenario != "same-time"))]
        if scenario == "fallback": payments[-1] = replace(payments[-1], product_id=2)
        if scenario == "same-time": payments.reverse()  # Timeline must still order by sequence.
    elif scenario == "natural-only":
        payments = [natural]
        setup.state.required_refund_prepared_payment_sequence = None
    elif scenario == "ineligible":
        payments = [replace(prepared, product_id=2)]
    elif scenario == "empty":
        payments = []
    elif scenario == "end-payment":
        payments = [replace(prepared, paid_at=END)]
    elif scenario == "after-confirmed":
        payments.append(replace(prepared, payment_sequence=12, provider_reference="later", paid_at=AT + timedelta(seconds=1)))
    elif scenario == "crash-cancelled":
        result = setup.session.stage_records.prepared.result
        result.crash_attempt_index = 0
        result.stage_attempt_records[0]["result"] = "interrupted"
        result.stage_reward_records.clear()
        result.growth_retry_records.clear()
        setup.session.stage_records = replace(setup.session.stage_records, crash_event_id=801)
        setup.session.record.update(ended_at=AT, end_reason="crash")
        setup.base.mocks["fetch_analysis_session_for_timeline"].return_value = START, AT, "crash"
        payments = [replace(natural, paid_at=AT - timedelta(seconds=2)), prepared]
        setup.state.event_plans[START.date()].mission_completed_at = AT - timedelta(seconds=1)
    setup.session.prepared_payments = tuple(payments)
    setup.prepared, setup.records = setup.session.prepared_payments, setup.session.stage_records
    return payments


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
@pytest.mark.parametrize("scenario", ["required", "natural-first", "fallback", "same-time", "natural-only",
                                      "ineligible", "empty", "after-confirmed", "crash-cancelled", "end-payment"])
def test_owner_observes_exact_prefix_and_matches_original_session_end_selection_and_plan(flow, source, scenario):
    setup = flow
    configure(setup, source, scenario)
    old_state = deepcopy(setup.state)
    result = setup.records.prepared.result
    owner._save_analysis_session_events(setup.context, setup.state, setup.session, result)
    cursor = setup.cursors[0]
    returned = cursor.finalized_result
    assert cursor.phase is timeline._AnalysisTimelinePhase.FINALIZED and returned is not None
    assert [item[0] for item in setup.observations] == list(returned.payments)
    assert all(saved is observed[0] for saved, observed in zip(returned.payments, setup.observations))
    assert [len(item[1]) for item in setup.observations] == list(range(1, len(returned.payments) + 1))
    assert setup.state.actual_payment_count == len(returned.payments)
    assert setup.confirmations[-1] == (True, returned.payments, len(returned.payments))
    assert all(not complete and count == 0 for complete, _, count in setup.confirmations[:-1])
    assert setup.session.prepared_payments == () and setup.session.stage_records is None
    assert setup.state.event_plans[START.date()].mission_saved
    assert setup.state.required_refund_id is None

    # Reuse the previous full-list confirmation/planning, after the whole Timeline.
    for _ in returned.payments: old_state.record_successful_payment()
    old_session = owner._PlannedAnalysisSession(record=setup.session.record, session_id=7,
                                               stage_records=setup.records, prepared_payments=setup.prepared)
    selected = setup.original_confirm(setup.context, old_state, old_session, returned.payments)
    if selected is not None: owner._plan_required_analysis_refund(setup.context, old_state, selected)
    assert setup.state.required_payment_id == old_state.required_payment_id
    assert setup.state.required_refund_prepared_payment_sequence == old_state.required_refund_prepared_payment_sequence
    assert setup.state.refund_plans == old_state.refund_plans
    assert setup.state.next_refund_plan_sequence == old_state.next_refund_plan_sequence
    expected = None if scenario in ("ineligible", "empty") else 10 if scenario in (
        "natural-first", "same-time", "fallback", "natural-only", "crash-cancelled") else 11
    assert setup.state.required_payment_id == (500 + expected if expected else None)
    if scenario in ("natural-first", "fallback", "same-time"):
        assert setup.observations[0][2] is setup.state.refund_plans[0]
        assert setup.observations[1][2] is None
    assert len(setup.state.refund_plans) == int(expected is not None)


def test_observation_is_between_payment_save_and_next_economic_event_and_growth_precedes_gacha(flow, monkeypatch):
    setup = flow
    configure(setup, "payment_error", "required")
    daily = setup.state.event_plans[START.date()]
    daily.growth_session = daily.gacha_session = setup.session
    setup.records.prepared.result.stage_attempt_records[0]["stage_id"] = 3
    growth, gacha = Mock(), Mock()
    for name, mock in (("generate_and_save_daily_growth_action_with_connection", growth),
                       ("generate_and_save_gacha_pull_results_with_connection", gacha)):
        monkeypatch.setattr(owner, name, mock)
        setup.base.pipeline.attach_mock(mock, name)
    owner._save_analysis_session_events(setup.context, setup.state, setup.session, setup.records.prepared.result)
    order = [item[0] for item in setup.base.pipeline.mock_calls]
    start = order.index("save_prepared_payment_with_connection")
    assert order[start:start + 5] == ["save_prepared_payment_with_connection", "owner_product",
                                     "owner_context", "owner_prepare", "save_stage_reward_transactions"]
    assert order[-2:] == ["generate_and_save_daily_growth_action_with_connection",
                          "generate_and_save_gacha_pull_results_with_connection"]
    assert order.count("owner_prepare") == 1 and order.count("update_player_progress_state") == 1
    assert daily.growth_processed and daily.gacha_processed


@pytest.mark.parametrize("after_plan", [False, True])
def test_observer_error_stops_before_next_event_finalization_counting_and_cleanup(flow, monkeypatch, after_plan):
    setup = flow
    configure(setup, "payment_error", "required")
    marker = RuntimeError("observer failed; outer owner must roll back")
    def fail(context, state, session, payment, payments):
        if after_plan: setup.original_observe(context, state, session, payment, payments)
        raise marker
    monkeypatch.setattr(owner, "_observe_saved_analysis_payment", fail)
    with pytest.raises(RuntimeError) as caught:
        owner._save_analysis_session_events(setup.context, setup.state, setup.session, setup.records.prepared.result)
    assert caught.value is marker
    assert setup.state.actual_payment_count == 0 and setup.state.required_refund_id is None
    assert setup.session.stage_records is setup.records and setup.session.prepared_payments is setup.prepared
    assert len(setup.state.refund_plans) == int(after_plan)
    assert not setup.state.event_plans[START.date()].mission_saved
    for name in ("save_stage_reward_transactions", "save_completed_daily_mission", "save_stage_growth_retry_records",
                 "save_stage_stamina_cost_transactions", "update_player_progress_state"):
        setup.base.mocks[name].assert_not_called()
    assert setup.cursors[0].finalized_result is None
