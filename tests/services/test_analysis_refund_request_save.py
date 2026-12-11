import random
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as owner


@pytest.fixture
def saving(monkeypatch):
    requested_at = datetime(2026, 9, 26, 12, tzinfo=GAME_TIMEZONE)
    request = PreparedRefundRequest(
        user_id=42, payment_id=501, refund_source="payment_error", reason="payment_error",
        amount_krw=1200, requested_at=requested_at, review_status="approved",
        completion_candidate_at=requested_at + timedelta(hours=1),
    )
    plan = PlannedAnalysisRefund(request, plan_sequence=1, is_required=True)
    original_rng = random.Random(1729)
    rng_state, global_state = original_rng.getstate(), random.getstate()
    context = owner._AnalysisPeriodContext(
        connection=Mock(spec=Connection),
        user_profile=SessionUserProfile(42, "ios", "normal", .8, 1729),
        start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
        stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={}, game_versions=[],
        incident_rule={}, behavior_probabilities={}, next_day_login_penalty_pp={},
        rng=Mock(spec=random.Random, wraps=original_rng), required_refund_source="payment_error",
    )
    state = owner._AnalysisPeriodState(
        required_payment_id=501, refund_plans=[plan], next_refund_plan_sequence=2,
    )
    service = Mock(return_value=601)
    monkeypatch.setattr(owner, "save_prepared_refund_request_with_connection", service)
    cs_service = Mock(return_value=701)
    monkeypatch.setattr(owner, "generate_and_save_required_refund_cs_ticket_with_connection", cs_service)
    setup = SimpleNamespace(context=context, state=state, plan=plan, service=service, cs_service=cs_service)
    setup.save = lambda as_of=requested_at: owner._save_analysis_refund_request_if_due(
        setup.context, state, setup.plan, as_of,
    )
    yield setup
    assert context.connection.mock_calls == []
    assert context.rng.mock_calls == []
    assert original_rng.getstate() == rng_state and random.getstate() == global_state


def snapshot(setup):
    return vars(setup.plan).copy(), vars(setup.state).copy()


@pytest.mark.parametrize("saved", [False, True])
def test_before_request_returns_none_without_service_or_memory_changes(saving, saved):
    setup = saving
    if saved:
        setup.plan.refund_id = setup.state.required_refund_id = 601
    before = snapshot(setup)

    assert setup.save(setup.plan.prepared_request.requested_at - timedelta(microseconds=1)) is None

    setup.service.assert_not_called()
    assert snapshot(setup) == before


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(microseconds=1), timedelta(days=1)])
def test_due_request_uses_original_request_and_connection_then_records_actual_id(saving, offset):
    setup = saving
    request = setup.plan.prepared_request

    def save(connection, prepared_request):
        assert connection is setup.context.connection and prepared_request is request
        assert setup.plan.refund_id is None and setup.state.required_refund_id is None
        return 601

    setup.service.side_effect = save
    assert setup.save(request.requested_at + offset) == 601

    setup.service.assert_called_once_with(connection=setup.context.connection, prepared_request=request)
    assert setup.plan.refund_id == setup.state.required_refund_id == 601
    assert setup.plan.prepared_request is request
    assert setup.plan.completion_attempted is False and setup.plan.completion_succeeded is None
    assert setup.state.required_payment_id == 501
    assert setup.state.refund_plans == [setup.plan] and setup.state.next_refund_plan_sequence == 2


def test_as_of_in_another_timezone_compares_the_same_instant(saving):
    assert saving.save(saving.plan.prepared_request.requested_at.astimezone(timezone.utc)) == 601
    saving.service.assert_called_once()


@pytest.mark.parametrize("required", [False, True])
def test_duplicate_call_returns_existing_id_without_second_insert(saving, required):
    setup = saving
    setup.plan.is_required = required
    if not required:
        setup.state.required_refund_id = 902
    assert setup.save() == 601
    before = snapshot(setup)

    assert setup.save(setup.plan.prepared_request.requested_at + timedelta(days=1)) == 601

    assert setup.service.call_count == 1
    assert snapshot(setup) == before
    assert setup.state.required_refund_id == (601 if required else 902)


def test_already_saved_required_plan_links_empty_required_id_without_service(saving):
    saving.plan.refund_id = 601

    assert saving.save() == 601

    assert saving.state.required_refund_id == 601
    saving.service.assert_not_called()


@pytest.mark.parametrize("refund_id", [None, 601])
@pytest.mark.parametrize("offset", [timedelta(0), timedelta(microseconds=-1)])
def test_conflicting_required_id_is_rejected_before_insert_or_overwrite(saving, refund_id, offset):
    setup = saving
    setup.plan.refund_id = refund_id
    setup.state.required_refund_id = 602
    before = snapshot(setup)

    with pytest.raises(RuntimeError, match="required refund request ID conflicts with the plan"):
        setup.save(setup.plan.prepared_request.requested_at + offset)

    setup.service.assert_not_called()
    assert snapshot(setup) == before


@pytest.mark.parametrize("field,value", [
    ("as_of", datetime(2026, 9, 26, 12)), ("as_of", "2026-09-26"), ("as_of", None),
    ("requested_at", datetime(2026, 9, 26, 12)), ("requested_at", date(2026, 9, 26)),
    ("completion_candidate_at", datetime(2026, 9, 27, 12)),
])
def test_invalid_times_are_rejected_without_saving_or_mutation(saving, field, value):
    setup = saving
    as_of = setup.plan.prepared_request.requested_at
    if field == "as_of":
        as_of = value
    else:
        setup.plan.prepared_request = replace(setup.plan.prepared_request, **{field: value})
    before = snapshot(setup)

    with pytest.raises(ValueError, match=field + " must be a timezone-aware datetime"):
        setup.save(as_of)

    setup.service.assert_not_called()
    assert snapshot(setup) == before


@pytest.mark.parametrize("failure", ["other_user", "unregistered", "equal_copy"])
def test_only_original_plan_registered_for_this_user_can_be_saved(saving, failure):
    setup = saving
    if failure == "other_user":
        setup.plan.prepared_request = replace(setup.plan.prepared_request, user_id=99)
        message = "does not belong to the analysis user"
    else:
        if failure == "unregistered":
            setup.state.refund_plans.clear()
        else:
            copy = replace(setup.plan)
            assert copy == setup.plan and copy is not setup.plan
            setup.plan = copy
        message = "must be registered in the analysis state"
    before = snapshot(setup)

    with pytest.raises(ValueError, match=message):
        setup.save()

    setup.service.assert_not_called()
    assert snapshot(setup) == before


@pytest.mark.parametrize("failure", ["payment", "source"])
def test_required_plan_must_match_confirmed_payment_and_source(saving, failure):
    setup = saving
    if failure == "payment":
        setup.state.required_payment_id = 502
    else:
        setup.context = replace(setup.context, required_refund_source="balance_complaint")
    before = snapshot(setup)

    with pytest.raises(RuntimeError, match="does not match the confirmed payment and source"):
        setup.save()

    setup.service.assert_not_called()
    assert snapshot(setup) == before


@pytest.mark.parametrize("field", ["refund_id", "required_refund_id"])
@pytest.mark.parametrize("value", [0, -1, True, 601.0, "601"])
def test_invalid_recorded_ids_are_rejected_without_mutation(saving, field, value):
    setup = saving
    target = setup.plan if field == "refund_id" else setup.state
    setattr(target, field, value)
    before = snapshot(setup)

    with pytest.raises(ValueError, match=field + " must be a positive integer or None"):
        setup.save()

    setup.service.assert_not_called()
    assert snapshot(setup) == before


@pytest.mark.parametrize("error", [ValueError("invalid request"), SQLAlchemyError("database failure")])
def test_service_failure_is_propagated_without_marking_memory_success(saving, error):
    setup = saving
    setup.service.side_effect = error
    before = snapshot(setup)

    with pytest.raises(type(error)) as caught:
        setup.save()

    assert caught.value is error
    assert snapshot(setup) == before
    setup.service.assert_called_once_with(
        connection=setup.context.connection, prepared_request=setup.plan.prepared_request,
    )


@pytest.mark.parametrize("invalid_id", [None, 0, True, 601.0])
def test_invalid_service_id_is_not_recorded_as_success(saving, invalid_id):
    setup = saving
    setup.service.return_value = invalid_id
    before = snapshot(setup)

    with pytest.raises(RuntimeError, match="must return a positive integer ID"):
        setup.save()

    assert snapshot(setup) == before
    setup.service.assert_called_once()
